"""Crossbow loading, Quick Charge, Multishot & firing via ArrowsModule (zero idle tasks)."""
from __future__ import annotations

from dataclasses import dataclass
import math
import random
import time

from ..events import (
    InventoryChangeEvent,
    InventoryPacketEvent,
    PlayerDeathEvent,
    PlayerLeaveEvent,
    PlayerShootEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.gameplay import BlockAck, ItemStack, PlayerDigging, UseItem
from ..world.arrow_physics import bow_data, launch_velocity
from ..world.durability import damage_stack
from ..world.experience import f32
from .inventory import copy_inventory, snapshot
from .item_damage import publish_equipment_damage


@dataclass(slots=True)
class _Charge:
    player: object
    inventory: object
    instance: object
    slot: int
    hand: int
    item: ItemStack
    started: float
    ready_at: float


@dataclass(slots=True)
class _Loaded:
    item: ItemStack
    multishot: bool
    piercing: int


class CrossbowModule:
    """Event-driven crossbows with Quick Charge, Multishot, durability wear, and zero idle loops."""

    def __init__(
        self,
        inventory,
        vitals,
        arrows,
        *,
        max_loaded: int = 256,
        max_users: int = 1024,
        clock=time.monotonic,
        rng=None,
    ) -> None:
        if type(max_loaded) is not int or not 1 <= max_loaded <= 4096:
            raise ValueError("max_loaded must be 1..4096")
        if type(max_users) is not int or not 1 <= max_users <= 4096:
            raise ValueError("max_users must be 1..4096")
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.vitals = vitals
        self.arrows = arrows
        self.max_loaded = max_loaded
        self.max_users = max_users
        self.clock = clock
        self.rng = random.Random() if rng is None else rng

        self._context = None
        self.server = None
        self._active = False
        self._crossbow_id = -1
        self._max_damage = 465
        self._arrow_item = -1
        self._ammo_items: frozenset[int] = frozenset()
        self._eye_heights: dict[str, float] = {}
        self._eye_offset: float = 0.1
        self._enchs: dict[str, int] = {}
        self._charging: dict[object, _Charge] = {}
        self._loaded: dict[tuple[object, int], _Loaded] = {}

    def setup(self, context) -> None:
        if self._active or self._context is not None:
            raise ValueError("crossbow module already installed")
        parent = self.inventory._context
        if (
            parent is None
            or parent._closed
            or parent.server is not context.server
            or not self.vitals._active
            or self.vitals.server is not context.server
            or not self.arrows._active
            or self.arrows.server is not context.server
        ):
            raise ValueError("install inventory, vitals, and arrows first")
        self._context = context
        self.server = context.server
        self._active = True
        context.provide("crossbows", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)

        gd = game_data()
        self._crossbow_id = gd.item_id("crossbow")
        self._max_damage = gd.item_info(self._crossbow_id)[0]
        bd = bow_data()
        self._arrow_item = int(bd["arrow_item"])
        self._ammo_items = bd["ammo_items"]
        self._firework_id = gd.item_id("firework_rocket")
        self._eye_heights = dict(bd["eye_heights"])
        self._eye_offset = float(bd["eye_offset"])
        for name in ("quick_charge", "multishot", "piercing", "unbreaking"):
            try:
                self._enchs[name] = context.server.registries.index_of("minecraft:enchantment", f"minecraft:{name}")
            except KeyError:
                self._enchs[name] = -1

        context.on(InventoryPacketEvent, self.on_packet, priority=-34)
        context.on(InventoryChangeEvent, self.on_inventory)
        context.on(PlayerLeaveEvent, self.on_leave)
        context.on(PlayerDeathEvent, self.on_leave)
        context.on(PlayerWorldResetEvent, self.on_leave)

    def _clear(self) -> None:
        self._active = False
        self._charging.clear()
        self._loaded.clear()
        self.server = None
        self._context = None

    def _live(self, player) -> bool:
        return (
            self._active
            and player.connection.play_joined
            and not player.connection.closing
            and self.vitals.can_act(player)
        )

    @staticmethod
    def _enchant_level(stack: ItemStack, ench_id: int) -> int:
        if ench_id < 0:
            return 0
        best = 0
        for eid, lvl in stack.enchantments:
            if eid == ench_id and lvl > best:
                best = lvl
        return best

    def _find_ammo(self, inv) -> tuple[int, ItemStack] | tuple[None, None]:
        off = inv.slots[45]
        if off is not None and off.item_id == self._firework_id:
            return 45, off
        for slot in (45, *range(36, 45), *range(9, 36)):
            item = inv.slots[slot]
            if item is not None and (item.item_id in self._ammo_items or item.item_id == self._firework_id):
                return slot, item
        return None, None

    def _loaded_entry(self, player, slot: int, item: ItemStack | None) -> _Loaded | None:
        key = (player, slot)
        entry = self._loaded.get(key)
        if entry is None:
            return None
        if item is None or item != entry.item:
            self._loaded.pop(key, None)
            return None
        return entry

    def is_loaded(self, player, slot: int | None = None) -> bool:
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return False
        target_slot = (36 + inv.selected) if slot is None else slot
        if not 0 <= target_slot < len(inv.slots):
            return False
        return self._loaded_entry(player, target_slot, inv.slots[target_slot]) is not None

    def _pose(self, player):
        motion = getattr(self.server, "_player_motion", None)
        state = motion._ensure(player) if motion is not None else None
        pose = state.pose if state is not None else "standing"
        movement = state.known if state is not None else (0.0, 0.0, 0.0)
        return player.position, player.rotation, pose, movement

    async def _sound(self, instance, point, name: str, pitch: float = 1.0) -> None:
        pkt = NamedSound(name, 7, point, 1.0, pitch)
        for p in tuple(instance.players):
            if p.connection.play_joined and not p.connection.closing:
                if sum((a - b) ** 2 for a, b in zip(p.position, point)) < 256.0:
                    try:
                        await p.connection.send(pkt)
                    except OSError:
                        pass

    def _drop_player(self, player) -> None:
        self._charging.pop(player, None)
        for key in tuple(k for k in self._loaded if k[0] is player):
            self._loaded.pop(key, None)

    def on_leave(self, event) -> None:
        self._drop_player(event.player)

    def on_inventory(self, event) -> None:
        player = event.player
        charge = self._charging.get(player)
        if charge is not None:
            inv = self.inventory.inventories.get(player)
            if inv is None or inv is not charge.inventory or inv.slots[charge.slot] != charge.item:
                self._charging.pop(player, None)
        inv = self.inventory.inventories.get(player)
        if inv is not None:
            for key in tuple(k for k in self._loaded if k[0] is player):
                slot = key[1]
                if not 0 <= slot < len(inv.slots) or inv.slots[slot] != self._loaded[key].item:
                    self._loaded.pop(key, None)

    def begin(self, player, hand: int = 0) -> bool:
        if hand not in (0, 1) or not self._live(player) or self.inventory.menu_token(player) is not None:
            return False
        if len(self._charging) >= self.max_users and player not in self._charging:
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return False
        slot = 45 if hand else 36 + inv.selected
        item = inv.slots[slot]
        if item is None or item.item_id != self._crossbow_id or item.damage >= self._max_damage:
            return False
        if self._loaded_entry(player, slot, item) is not None:
            return False
        _, ammo = self._find_ammo(inv)
        if ammo is None and player.game_mode != 1:
            return False
        qc = self._enchant_level(item, self._enchs.get("quick_charge", -1))
        charge_seconds = max(0.25, 1.25 - 0.25 * qc)
        now = self.clock()
        self._charging[player] = _Charge(player, inv, player.instance, slot, hand, item, now, now + charge_seconds)
        return True

    async def finish_load(self, player, *, force: bool = False) -> bool:
        charge = self._charging.get(player)
        if charge is None:
            return False
        now = self.clock()
        if not force and now < charge.ready_at:
            self._charging.pop(player, None)
            return False
        self._charging.pop(player, None)
        if not self._live(player) or charge.instance is not player.instance:
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None or inv is not charge.inventory or inv.slots[charge.slot] != charge.item:
            return False
        if not charge.hand and charge.slot != 36 + inv.selected:
            return False
        if len(self._loaded) >= self.max_loaded and (player, charge.slot) not in self._loaded:
            return False

        before = snapshot(inv)
        ammo_slot, ammo = self._find_ammo(inv)
        if ammo is None and player.game_mode != 1:
            return False
        plan = copy_inventory(inv)
        if player.game_mode != 1 and ammo is not None and ammo_slot is not None:
            plan.slots[ammo_slot] = None if ammo.count <= 1 else ammo.with_count(ammo.count - 1)
        if snapshot(inv) != before:
            return False
        inv.slots[:] = plan.slots
        projectile_stack = ItemStack(self._arrow_item, 1) if ammo is None else ammo.with_count(1)
        ms = self._enchant_level(charge.item, self._enchs.get("multishot", -1)) > 0
        piercing = self._enchant_level(charge.item, self._enchs.get("piercing", -1))
        loaded_item = charge.item.with_charged_projectiles(
            (projectile_stack, projectile_stack, projectile_stack) if ms else (projectile_stack,)
        )
        inv.slots[charge.slot] = loaded_item
        inv.bump()
        self._loaded[(player, charge.slot)] = _Loaded(item=loaded_item, multishot=ms, piercing=piercing)
        if self.inventory.menu_token(player) is not None:
            if ammo_slot is not None:
                await self.inventory.sync_player_slot(player, ammo_slot)
            await self.inventory.sync_player_slot(player, charge.slot)
        else:
            await self.inventory.refresh_inventory(player)
        await self._sound(player.instance, player.position, "minecraft:item.crossbow.loading_end", 1.0)
        return True

    async def fire(self, player, hand: int = 0) -> bool:
        if hand not in (0, 1) or not self._live(player):
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return False
        slot = 45 if hand else 36 + inv.selected
        item = inv.slots[slot]
        loaded = self._loaded_entry(player, slot, item)
        if loaded is None or item is None:
            return False

        pos, rot, pose, movement = self._pose(player)
        eye_h = self._eye_heights.get(pose, 1.62)
        origin = (pos[0], pos[1] + eye_h - self._eye_offset, pos[2])
        charged = item.charged_projectiles
        projectile = charged[0] if charged else ItemStack(self._arrow_item, 1)
        is_firework = projectile.item_id == self._firework_id
        offsets = (-10.0, 0.0, 10.0) if loaded.multishot else (0.0,)
        unloaded_item = item.with_charged_projectiles(())
        if is_firework:
            gear = getattr(self.server, "_special_gear", None)
            if self.server.events.has(PlayerShootEvent):
                vel0 = launch_velocity(rot[0], rot[1], 1.0, movement, player.on_ground, self.rng)
                event = await self.server.events.emit(PlayerShootEvent(player, hand, item, projectile, 1.0, vel0))
                if event.cancelled:
                    return False
            if inv.slots[slot] != item:
                return False
            wear = 3
            after = (
                unloaded_item
                if player.game_mode == 1
                else damage_stack(unloaded_item, wear, self._max_damage, self._enchs.get("unbreaking", -1), self.rng)
            )
            inv.slots[slot] = after
            inv.bump()
            self._loaded.pop((player, slot), None)
            if gear is not None and gear._active:
                for offset in offsets:
                    raw_vel = launch_velocity(rot[0] + offset, rot[1], 1.0, movement, player.on_ground, self.rng)
                    vel = tuple(v * (1.6 / 3.0) for v in raw_vel)
                    await gear.launch_firework(player.instance, origin, vel, projectile, shooter=player, shot_at_angle=True)
            await self.inventory.refresh_inventory(player)
            await publish_equipment_damage(self.inventory, player, ((slot, after is None, 48 if hand else 47),))
            pitch = f32(1.0 / f32(self.rng.random() * 0.4 + 1.2) + 0.5)
            await self._sound(player.instance, origin, "minecraft:item.crossbow.shoot", pitch)
            return True

        leases = []
        committed = False
        try:
            for offset in offsets:
                raw_vel = launch_velocity(rot[0] + offset, rot[1], 1.0, movement, player.on_ground, self.rng)
                vel = tuple(v * (3.15 / 3.0) for v in raw_vel)
                pickup = "creative_only" if (player.game_mode == 1 or offset != 0.0) else "allowed"
                lease = self.arrows.reserve(
                    player.instance,
                    origin,
                    vel,
                    owner=player,
                    stack=projectile,
                    weapon=item,
                    base_damage=3.0,
                    punch=0,
                    critical=True,
                    pickup=pickup,
                )
                leases.append((lease, vel))
            if self.server.events.has(PlayerShootEvent):
                event = await self.server.events.emit(PlayerShootEvent(player, hand, item, projectile, 1.0, leases[0][1]))
                if event.cancelled:
                    return False

            if inv.slots[slot] != item:
                return False
            wear = 3 if loaded.multishot else 1
            after = (
                unloaded_item
                if player.game_mode == 1
                else damage_stack(unloaded_item, wear, self._max_damage, self._enchs.get("unbreaking", -1), self.rng)
            )
            inv.slots[slot] = after
            inv.bump()
            self._loaded.pop((player, slot), None)
            for lease, _ in leases:
                lease.commit()
            committed = True
        except (MemoryError, ValueError):
            return False
        finally:
            for lease, _ in leases:
                lease.abort()

        if committed:
            for lease, _ in leases:
                await lease.publish()
            await self.inventory.refresh_inventory(player)
            await publish_equipment_damage(self.inventory, player, ((slot, after is None, 48 if hand else 47),))
            pitch = f32(1.0 / f32(self.rng.random() * 0.4 + 1.2) + 0.5)
            await self._sound(player.instance, origin, "minecraft:item.crossbow.shoot", pitch)
        return committed

    async def on_packet(self, event) -> None:
        if event.handled or not self._active:
            return
        player, packet = event.player, event.packet
        if isinstance(packet, PlayerDigging) and packet.status == 5 and player in self._charging:
            event.handled = True
            try:
                await self.finish_load(player)
            finally:
                if packet.sequence >= 0:
                    await self.vitals._send(player, BlockAck(packet.sequence))
            return
        if not isinstance(packet, UseItem) or packet.hand not in (0, 1):
            return
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return
        slot = 45 if packet.hand else 36 + inv.selected
        item = inv.slots[slot]
        if item is None or item.item_id != self._crossbow_id:
            return
        event.handled = True
        try:
            if (
                packet.sequence >= 0
                and all(math.isfinite(v) for v in (packet.yaw, packet.pitch))
                and -90 <= packet.pitch <= 90
                and self._live(player)
            ):
                handler = player._handler
                previous = handler._position_snapshot()
                handler.yaw = packet.yaw % 360
                if handler.yaw >= 180:
                    handler.yaw -= 360
                handler.pitch = packet.pitch
                await handler._notify_position(previous, reset_movement=False)

            if self._loaded_entry(player, slot, item) is not None:
                await self.fire(player, packet.hand)
            else:
                self.begin(player, packet.hand)
        finally:
            if packet.sequence >= 0:
                await self.vitals._send(player, BlockAck(packet.sequence))

    async def close(self) -> None:
        self._active = False
        self._charging.clear()
        self._loaded.clear()


__all__ = ["CrossbowModule"]
