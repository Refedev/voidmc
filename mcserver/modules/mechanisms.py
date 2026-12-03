"""Opt-in redstone & interactive mechanisms: Observer, Dispenser, Dropper, Note Block, Composter, Jukebox, Respawn Anchor & Rails."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (
    BlocksChangedEvent,
    InventoryChangeEvent,
    InventoryPacketEvent,
    InventoryScreenEvent,
    PlayerDeathEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerRespawnEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
)
from ..interaction_data import interaction_data
from ..protocol import nbt
from ..protocol.packets.gameplay import (
    BlockAck,
    CloseContainer,
    CloseScreen,
    ContainerClick,
    ContainerContent,
    ItemStack,
    LevelEvent,
    OpenScreen,
    UseItemOn,
)
from ..protocol.packets.play import SystemChat
from ..world.durability import damage_stack
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import DIRECTION, FACES, offset
from .inventory import InventoryClicks, prepare_drops, snapshot

DISPENSER_MENU_ID = 6

_NOTE_INSTRUMENTS = {
    "oak_planks": "bass", "spruce_planks": "bass", "birch_planks": "bass",
    "jungle_planks": "bass", "acacia_planks": "bass", "dark_oak_planks": "bass",
    "crimson_planks": "bass", "warped_planks": "bass", "mangrove_planks": "bass",
    "cherry_planks": "bass", "pale_oak_planks": "bass", "bamboo_planks": "bass",
    "oak_log": "bass", "chest": "bass", "trapped_chest": "bass", "crafting_table": "bass",
    "sand": "snare", "red_sand": "snare", "gravel": "snare", "concrete_powder": "snare",
    "glass": "hat", "tinted_glass": "hat", "sea_lantern": "hat", "beacon": "hat",
    "stone": "basedrum", "cobblestone": "basedrum", "obsidian": "basedrum", "netherrack": "basedrum",
    "bedrock": "basedrum", "deepslate": "basedrum", "blackstone": "basedrum",
    "gold_block": "bell",
    "clay": "flute", "packed_ice": "chime", "white_wool": "guitar",
    "bone_block": "xylophone", "iron_block": "iron_xylophone", "soul_sand": "cow_bell",
    "pumpkin": "didgeridoo", "emerald_block": "bit", "hay_block": "banjo", "glowstone": "pling",
}

_COMPOST_CHANCES = {
    "beetroot_seeds": 0.3, "melon_seeds": 0.3, "pumpkin_seeds": 0.3, "wheat_seeds": 0.3,
    "torchflower_seeds": 0.3, "pitcher_pod": 0.3, "sweet_berries": 0.3, "glow_berries": 0.3,
    "short_grass": 0.3, "fern": 0.5, "kelp": 0.3, "dried_kelp": 0.3, "seagrass": 0.3,
    "oak_sapling": 0.3, "spruce_sapling": 0.3, "birch_sapling": 0.3, "jungle_sapling": 0.3,
    "acacia_sapling": 0.3, "dark_oak_sapling": 0.3, "cherry_sapling": 0.3, "mangrove_propagule": 0.3,
    "pale_oak_sapling": 0.3,
    "oak_leaves": 0.3, "spruce_leaves": 0.3, "birch_leaves": 0.3, "jungle_leaves": 0.3,
    "acacia_leaves": 0.3, "dark_oak_leaves": 0.3, "cherry_leaves": 0.3, "azalea_leaves": 0.3,
    "sugar_cane": 0.5, "cactus": 0.5, "vine": 0.5, "tall_grass": 0.5, "large_fern": 0.5,
    "dried_kelp_block": 0.5, "melon_slice": 0.5,
    "apple": 0.65, "beetroot": 0.65, "carrot": 0.65, "potato": 0.65, "wheat": 0.65,
    "pumpkin": 0.65, "carved_pumpkin": 0.65, "melon": 0.65, "moss_block": 0.65,
    "lily_pad": 0.65, "red_mushroom": 0.65, "brown_mushroom": 0.65, "cocoa_beans": 0.65,
    "dandelion": 0.65, "poppy": 0.65, "blue_orchid": 0.65, "allium": 0.65,
    "azure_bluet": 0.65, "oxeye_daisy": 0.65, "cornflower": 0.65, "lily_of_the_valley": 0.65,
    "sunflower": 0.65, "lilac": 0.65, "rose_bush": 0.65, "peony": 0.65,
    "baked_potato": 0.85, "bread": 0.85, "cookie": 0.85, "hay_block": 0.85,
    "flowering_azalea": 0.85, "nether_wart_block": 0.85, "warped_wart_block": 0.85,
    "cake": 1.0, "pumpkin_pie": 1.0,
}


@dataclass(slots=True, eq=False)
class _DispenserSession:
    player: object
    inventory: object
    window: int
    instance: object
    position: tuple[int, int, int]
    slots: list
    state: int = 0
    drag: int = -1
    drag_slots: int = 0
    closed: bool = False


class _DispenserPlan(InventoryClicks):
    __slots__ = ("slots", "cursor", "state", "drag", "drag_slots", "creative")

    def __init__(self, session: _DispenserSession) -> None:
        inv = session.inventory
        self.creative = session.player.game_mode == 1 if hasattr(session, "player") else inv.creative
        self.slots = [*session.slots, *inv.slots[9:45], inv.slots[45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag = session.drag
        self.drag_slots = session.drag_slots

    def slot_range(self):
        return range(45)

    def quick_move_targets(self, slot: int):
        if slot < 9:
            return range(44, 8, -1)
        return range(9)

    def hotbar_slot(self, button: int) -> int:
        return 45 if button == 40 else 36 + button

    def capacity(self, slot: int, item: ItemStack, data) -> int:
        return data.item_stacks[item.item_id]

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF


class MechanismsModule:
    """Lazy DeadlineQueue-driven Observer, Dispenser, Dropper, Note Block, Composter, Jukebox, Respawn Anchor & Rails."""

    def __init__(
        self,
        inventory,
        *,
        items=None,
        entities=None,
        activators=None,
        max_devices: int = 512,
        max_screens: int = 256,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.items = items
        self.entities = entities
        self.activators = activators
        self.max_devices = max_devices
        self.max_screens = max_screens
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)
        self.queue = DeadlineQueue(self._tick, capacity=max_devices + 256, fanout=4, auto=auto_tick, clock=clock)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None
        self.receiver_states: frozenset[int] = frozenset()
        self._dispensers: dict[tuple[object, tuple[int, int, int]], list] = {}
        self._jukeboxes: dict[tuple[object, tuple[int, int, int]], ItemStack] = {}
        self._anchor_spawns: dict[object, tuple[object, tuple[int, int, int]]] = {}
        self._sessions: dict[object, _DispenserSession] = {}
        self._watchers: list = []

        self._egg_map: dict[int, str] = {}
        self._disc_ids: frozenset[int] = frozenset()
        self._glowstone_id = -1
        self._bonemeal_id = -1
        self._flint_id = -1
        self._charge_id = -1
        self._tnt_id = -1
        self._bucket_id = -1
        self._water_bucket_id = -1
        self._lava_bucket_id = -1
        self._unbreaking = -1

    def setup(self, context) -> None:
        server = context.server
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if server.has_service("mechanisms") or hasattr(server, "_mechanisms"):
            raise ValueError("only one mechanisms module may be installed")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        data = self.inventory.data

        def _try_item(name: str) -> int:
            try:
                return data.item_id(name)
            except ValueError:
                return -1

        recv: list[int] = []
        for bname in ("dispenser", "dropper", "note_block", "powered_rail", "activator_rail"):
            blk = self._interactions.by_name.get(bname)
            if blk is not None:
                recv.extend(range(blk.minimum, blk.maximum + 1))
        self.receiver_states = frozenset(recv)

        self._glowstone_id = _try_item("glowstone")
        self._bonemeal_id = _try_item("bone_meal")
        self._flint_id = _try_item("flint_and_steel")
        self._charge_id = _try_item("fire_charge")
        self._tnt_id = _try_item("tnt")
        self._bucket_id = _try_item("bucket")
        self._water_bucket_id = _try_item("water_bucket")
        self._lava_bucket_id = _try_item("lava_bucket")
        self._unbreaking = server.registries.index_of("minecraft:enchantment", "minecraft:unbreaking")

        discs = []
        for iid in range(len(data.item_stacks)):
            iname = data.item_name(iid).removeprefix("minecraft:")
            if iname.startswith("music_disc_"):
                discs.append(iid)
            elif iname.endswith("_spawn_egg"):
                self._egg_map[iid] = iname.removesuffix("_spawn_egg")
        self._disc_ids = frozenset(discs)

        server._mechanisms = self
        context.provide("mechanisms", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-41)
        context.on(InventoryScreenEvent, self.on_screen)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(PlayerRespawnEvent, self.on_respawn, priority=90)
        context.on(PlayerLeaveEvent, self.on_leave, priority=-10)
        context.on(PlayerWorldResetEvent, self.on_reset, priority=-50)
        context.on(PlayerDeathEvent, self.on_reset, priority=-50)

    def _clear(self) -> None:
        self._active = False
        self._unwatch()
        if self.server is not None and getattr(self.server, "_mechanisms", None) is self:
            delattr(self.server, "_mechanisms")
        self._dispensers.clear()
        self._jukeboxes.clear()
        self._anchor_spawns.clear()
        self._sessions.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.queue.pending):
            if len(key) >= 2 and key[1] is instance:
                self.queue.discard(key)
        for key in tuple(self._dispensers):
            if key[0] is instance:
                self._dispensers.pop(key, None)
        for key in tuple(self._jukeboxes):
            if key[0] is instance:
                self._jukeboxes.pop(key, None)
        for pid, (inst, _) in tuple(self._anchor_spawns.items()):
            if inst is instance:
                self._anchor_spawns.pop(pid, None)

    def _watch(self) -> None:
        if self._sessions and not self._watchers and self._context is not None and not self._context._closed:
            events = self._context.server.events
            for kind, cb in ((PlayerPositionEvent, self.on_view), (PlayerViewEvent, self.on_view)):
                self._watchers.append(events.on(kind, cb))
        elif not self._sessions:
            self._unwatch()

    def _unwatch(self) -> None:
        for remove in self._watchers:
            remove()
        self._watchers.clear()

    @staticmethod
    def _inside(world, pos: tuple[int, int, int]) -> bool:
        e = world.encoder
        x, y, z = pos
        return abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height

    async def _apply_block(self, world, pos: tuple[int, int, int], expected: int, new_state: int) -> bool:
        if new_state == expected:
            return True
        if not world.set_blocks(((*pos, new_state, False),), expected={pos: expected}):
            return False
        if self.server is not None and self.server.events.has(BlocksChangedEvent):
            await self.server.events.emit(BlocksChangedEvent(world, ((pos, expected, new_state),)))
        await broadcast_changes(world, {pos: new_state}, previous={pos: expected})
        return True

    def _schedule(self, kind: str, world, pos: tuple[int, int, int], delay: float = 0.05) -> None:
        if not self._active:
            return
        try:
            self.queue.set((kind, world, pos), self.clock() + delay)
        except RuntimeError:
            pass

    def power_check(self, world, pos: tuple[int, int, int]) -> None:
        """Called by RedstoneModule when a dispenser, dropper, note_block, or powered rail sees a signal change."""
        if not self._active or not self._inside(world, pos):
            return
        st = world.get_block(*pos)
        bname = self._interactions.block(st).name
        if bname in ("dispenser", "dropper", "note_block", "powered_rail", "activator_rail"):
            self._schedule("redstone", world, pos, 0.05)

    # ------------------------------------------------------------------ Note Block
    def _note_instrument(self, world, pos: tuple[int, int, int]) -> str:
        x, y, z = pos
        if y - 1 < world.encoder.min_y:
            return "harp"
        below = world.get_block(x, y - 1, z)
        bname = self._interactions.block(below).name
        if bname in _NOTE_INSTRUMENTS:
            return _NOTE_INSTRUMENTS[bname]
        if bname.endswith(("_planks", "_log", "_wood", "_slab", "_stairs", "_fence", "_fence_gate", "_sign", "_door")):
            if not any(t in bname for t in ("stone", "brick", "iron", "copper", "cobble")):
                return "bass"
        if bname.endswith(("_sand", "_concrete_powder")):
            return "snare"
        if bname.endswith("_glass"):
            return "hat"
        if bname.endswith("_wool"):
            return "guitar"
        return "harp"

    async def _play_note(self, world, pos: tuple[int, int, int], note: int, inst_name: str) -> None:
        x, y, z = pos
        if y + 1 < world.encoder.min_y + world.encoder.height and world.get_block(x, y + 1, z) != 0:
            return
        pitch = 2.0 ** ((note - 12) / 12.0)
        await broadcast_block_sound(world, pos, (f"minecraft:block.note_block.{inst_name}", 3, 3.0, pitch, 48.0))

    # ------------------------------------------------------------------ Dispenser / Dropper
    def _dispenser_slots(self, world, pos: tuple[int, int, int]) -> list:
        key = (world, pos)
        slots = self._dispensers.get(key)
        if slots is None:
            slots = [None] * 9
            if len(self._dispensers) < self.max_devices:
                self._dispensers[key] = slots
        return slots

    async def _eject_item(self, world, pos: tuple[int, int, int], front_dir: tuple[int, int, int], stack: ItemStack) -> None:
        if self.items is None or not self.items._active:
            return
        dx, dy, dz = front_dir
        origin = (pos[0] + 0.5 + dx * 0.65, pos[1] + 0.5 + dy * 0.65, pos[2] + 0.5 + dz * 0.65)
        vel = (dx * 0.2, max(0.1, dy * 0.2), dz * 0.2)
        try:
            await self.items.spawn(world, stack.with_count(1), origin, vel)
        except MemoryError:
            pass

    async def _fire_dispenser(self, world, pos: tuple[int, int, int], state: int) -> None:
        blk = self._interactions.block(state)
        facing = blk.properties(state)["facing"]
        dx, dy, dz = FACES[DIRECTION[facing]]
        front = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
        slots = self._dispenser_slots(world, pos)
        non_empty = [i for i, s in enumerate(slots) if s is not None]
        if not non_empty:
            await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.fail", 8, 1.0, 1.0, 16.0))
            return
        idx = self.rng.choice(non_empty)
        item = slots[idx]
        is_dropper = blk.name == "dropper"

        if not is_dropper and self._inside(world, front):
            front_state = world.get_block(*front)
            front_name = self._interactions.block(front_state).name
            # 1. Flint & Steel / Fire Charge
            if item.item_id in (self._flint_id, self._charge_id):
                is_flint = item.item_id == self._flint_id
                tnt = getattr(self.server, "_tnt", None)
                portals = getattr(self.server, "_nether_portals", None)
                fire_phys = self.server.service("fire_physics")
                acted = False
                if front_name == "tnt" and tnt is not None and tnt._active:
                    await tnt.prime(world, front)
                    acted = True
                elif portals is not None and await portals.activate(world, front) is not None:
                    acted = True
                elif front_state == 0:
                    fstate = fire_phys.compute_fire_state(world, front, age=0) if fire_phys is not None and fire_phys._active else self._interactions.by_name["fire"].default
                    if fstate != 0:
                        await self._apply_block(world, front, 0, fstate)
                        acted = True
                if acted:
                    if is_flint:
                        maximum = self.inventory.data.item_info(item.item_id)[0]
                        slots[idx] = damage_stack(item, 1, maximum, self._unbreaking, self.rng)
                    else:
                        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                    await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.dispense", 8, 1.0, 1.0, 16.0))
                    await self._sync_open_dispensers(world, pos)
                    return

            # 2. TNT placement + prime
            if item.item_id == self._tnt_id:
                tnt = getattr(self.server, "_tnt", None)
                if tnt is not None and tnt._active and front_state == 0:
                    tnt_st = self._interactions.by_name["tnt"].default
                    if await self._apply_block(world, front, 0, tnt_st):
                        await tnt.prime(world, front)
                        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                        await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.dispense", 8, 1.0, 1.0, 16.0))
                        await self._sync_open_dispensers(world, pos)
                        return

            # 3. Water / Lava buckets
            if item.item_id in (self._water_bucket_id, self._lava_bucket_id) and front_state == 0:
                fluid_name = "water" if item.item_id == self._water_bucket_id else "lava"
                await self._apply_block(world, front, 0, self._interactions.by_name[fluid_name].default)
                slots[idx] = ItemStack(self._bucket_id, 1)
                await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.dispense", 8, 1.0, 1.0, 16.0))
                await self._sync_open_dispensers(world, pos)
                return

            if item.item_id == self._bucket_id and front_name in ("water", "lava"):
                props = self._interactions.block(front_state).properties(front_state)
                if props.get("level") == 0:
                    filled_id = self._water_bucket_id if front_name == "water" else self._lava_bucket_id
                    await self._apply_block(world, front, front_state, 0)
                    slots[idx] = ItemStack(filled_id, 1)
                    await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.dispense", 8, 1.0, 1.0, 16.0))
                    await self._sync_open_dispensers(world, pos)
                    return

            # 4. Spawn Egg
            if (species := self._egg_map.get(item.item_id)) is not None and self.entities is not None and self.entities._active:
                try:
                    mob = self.entities.create(world, species, (front[0] + 0.5, float(front[1]), front[2] + 0.5))
                except (MemoryError, ValueError):
                    mob = None
                if mob is not None:
                    if self.activators is not None:
                        self.activators.activate(mob)
                    await self.entities.refresh(instance=world)
                    slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                    await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.dispense", 8, 1.0, 1.0, 16.0))
                    await self._sync_open_dispensers(world, pos)
                    return

        # Default: eject 1 item
        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
        await self._eject_item(world, pos, (dx, dy, dz), item)
        await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.dispense", 8, 1.0, 1.0, 16.0))
        await self._sync_open_dispensers(world, pos)

    async def _sync_open_dispensers(self, world, pos: tuple[int, int, int]) -> None:
        for sess in tuple(self._sessions.values()):
            if sess.instance is world and sess.position == pos and self._valid_session(sess):
                await self._sync_session(sess)

    # ------------------------------------------------------------------ Powered Rails propagation
    async def _update_rail_power(self, world, pos: tuple[int, int, int]) -> None:
        redstone = getattr(self.server, "_redstone", None)
        if redstone is None or not redstone._active:
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        if blk.name not in ("powered_rail", "activator_rail"):
            return
        want = bool(redstone.powered_at(world, pos))
        if blk.properties(st)["powered"] != want:
            new_st = blk.state(st, powered=want)
            if await self._apply_block(world, pos, st, new_st):
                # Propagate along same rail type up to 8 blocks
                for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    for dist in range(1, 9):
                        for dy in (0, 1, -1):
                            npos = (pos[0] + dx * dist, pos[1] + dy, pos[2] + dz * dist)
                            if not self._inside(world, npos):
                                continue
                            nst = world.get_block(*npos)
                            nblk = self._interactions.block(nst)
                            if nblk is blk:
                                if nblk.properties(nst)["powered"] != want:
                                    await self._apply_block(world, npos, nst, nblk.state(nst, powered=want))
                                break

    # ------------------------------------------------------------------ Scheduler Tick
    async def _tick(self, key: tuple) -> None:
        if not self._active:
            return
        kind, world, pos = key
        if self.server is None or self.server.instances.get(world.name) is not world or not self._inside(world, pos):
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        bname = blk.name

        if kind == "obs_on" and bname == "observer":
            if not blk.properties(st)["powered"]:
                new_st = blk.state(st, powered=True)
                await self._apply_block(world, pos, st, new_st)
                self._schedule("obs_off", world, pos, 0.10)
        elif kind == "obs_off" and bname == "observer":
            if blk.properties(st)["powered"]:
                new_st = blk.state(st, powered=False)
                await self._apply_block(world, pos, st, new_st)
        elif kind == "compost_ready" and bname == "composter":
            if blk.properties(st)["level"] == 7:
                await self._apply_block(world, pos, st, blk.state(st, level=8))
                await broadcast_block_sound(world, pos, ("minecraft:block.composter.ready", 8, 1.0, 1.0, 16.0))
        elif kind == "redstone":
            redstone = getattr(self.server, "_redstone", None)
            powered = bool(redstone.powered_at(world, pos)) if redstone is not None and redstone._active else False
            if bname in ("dispenser", "dropper"):
                props = blk.properties(st)
                if powered and not props["triggered"]:
                    new_st = blk.state(st, triggered=True)
                    await self._apply_block(world, pos, st, new_st)
                    await self._fire_dispenser(world, pos, new_st)
                elif not powered and props["triggered"]:
                    await self._apply_block(world, pos, st, blk.state(st, triggered=False))
            elif bname == "note_block":
                props = blk.properties(st)
                if powered and not props["powered"]:
                    inst_name = self._note_instrument(world, pos)
                    note = props["note"]
                    await self._apply_block(world, pos, st, blk.state(st, powered=True, instrument=inst_name))
                    await self._play_note(world, pos, note, inst_name)
                elif not powered and props["powered"]:
                    await self._apply_block(world, pos, st, blk.state(st, powered=False))
            elif bname in ("powered_rail", "activator_rail"):
                await self._update_rail_power(world, pos)

    # ------------------------------------------------------------------ Container Screens
    def _live(self, player) -> bool:
        return (
            self._active
            and self._context is not None
            and not self._context._closed
            and self.inventory.inventories.get(player) is not None
            and player.game_mode in (0, 1, 2)
            and player.can_interact
        )

    def _valid_session(self, session: _DispenserSession) -> bool:
        p = session.player
        if (
            session.closed
            or self._sessions.get(p) is not session
            or not self._live(p)
            or self.inventory.menu_token(p) != (self, session.window)
            or p.instance is not session.instance
            or not self.inventory.reachable(p, session.position)
        ):
            return False
        bname = self._interactions.block(p.instance.get_block(*session.position)).name
        return bname in ("dispenser", "dropper")

    async def _send(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    async def _sync_session(self, session: _DispenserSession) -> None:
        if not self._valid_session(session):
            return
        inv = session.inventory
        session.state = (session.state + 1) & 0x7FFFFFFF
        wire_slots = (*session.slots, *inv.slots[9:45])
        await self._send(session.player, ContainerContent(session.state, wire_slots, inv.cursor, session.window))

    async def open_dispenser(self, player, pos: tuple[int, int, int], title: str) -> bool:
        if not self._live(player) or len(self._sessions) >= self.max_screens:
            return False
        await self.inventory.flush_returns(player)
        if self.inventory.pending_items(player):
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        slots = self._dispenser_slots(player.instance, pos)
        session = _DispenserSession(player, self.inventory.inventories[player], window, player.instance, pos, slots)
        self._sessions[player] = session
        self._watch()
        sent = await self._send(player, OpenScreen(window, DISPENSER_MENU_ID, nbt.text_component(title)))
        if not sent:
            await self.close_player(player, send=False)
            return False
        await self._sync_session(session)
        return self._valid_session(session)

    async def close_player(self, player, *, send: bool = True) -> None:
        session = self._sessions.pop(player, None)
        if session is None:
            return
        session.closed = True
        self.inventory.release_menu(player, self, session.window)
        self._watch()
        await self.inventory.flush_returns(player)
        inv = self.inventory.inventories.get(player)
        if inv is not None:
            if inv.cursor is not None:
                await self.inventory.return_cursor(player, inv, "inventory_close")
            if send and not player.connection.closing:
                await self._send(player, CloseScreen(session.window))
                await self.inventory.refresh_inventory(player)

    async def _handle_click(self, session: _DispenserSession, packet: ContainerClick) -> None:
        player, inv = session.player, session.inventory
        plan = _DispenserPlan(session)
        drops: list[ItemStack] = []
        before = snapshot(inv)
        if not plan.click(packet.slot, packet.button, packet.mode, self.inventory.data, drops=drops):
            session.drag, session.drag_slots = plan.drag, plan.drag_slots
            return
        if drops:
            batch = await prepare_drops(player, inv, tuple(drops), "dispenser_drop")
            if batch is None or not self._valid_session(session) or snapshot(inv) != before:
                await self._sync_session(session)
                return
            batch.commit()
            try:
                await self._commit_click(session, plan)
            finally:
                await batch.publish()
        else:
            await self._commit_click(session, plan)

    async def _commit_click(self, session: _DispenserSession, plan: _DispenserPlan) -> None:
        inv = session.inventory
        session.slots[:] = plan.slots[:9]
        session.drag, session.drag_slots = plan.drag, plan.drag_slots
        inv.slots[9:45] = plan.slots[9:45]
        inv.slots[45] = plan.slots[45]
        inv.cursor = plan.cursor
        inv.bump()
        await self._sync_session(session)
        await self.inventory._notify_changes(session.player)

    # ------------------------------------------------------------------ Interactive Block Use
    async def _consume_held(self, player, inv, slot: int, item: ItemStack) -> None:
        if player.game_mode == 1:
            return
        inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
        inv.bump()
        await self.inventory.refresh_inventory(player)

    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled:
            return
        player, inv, packet = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return
        menu = self.inventory.menu_token(player)
        session = self._sessions.get(player)

        if isinstance(packet, UseItemOn):
            if (
                inv.sneaking
                or not self._live(player)
                or not self.inventory.in_view(player, packet.location)
                or packet.sequence < 0
                or packet.hand not in (0, 1)
                or not 0 <= packet.face < 6
                or packet.border_hit
                or not all(math.isfinite(v) and 0 <= v <= 1 for v in packet.cursor)
            ):
                return
            pos = packet.location
            world = player.instance
            state = world.get_block(*pos)
            blk = self._interactions.block(state)
            bname = blk.name
            if bname not in ("dispenser", "dropper", "note_block", "composter", "jukebox", "respawn_anchor"):
                return
            event.handled = True
            slot = 36 + inv.selected if packet.hand == 0 else 45
            held = inv.slots[slot]
            try:
                if not self.inventory.reachable(player, pos):
                    return
                if bname in ("dispenser", "dropper"):
                    await self.open_dispenser(player, pos, "Dispenser" if bname == "dispenser" else "Dropper")
                elif bname == "note_block":
                    props = blk.properties(state)
                    next_note = (props["note"] + 1) % 25
                    inst_name = self._note_instrument(world, pos)
                    await self._apply_block(world, pos, state, blk.state(state, note=next_note, instrument=inst_name))
                    await self._play_note(world, pos, next_note, inst_name)
                elif bname == "composter":
                    lvl = blk.properties(state)["level"]
                    if lvl == 8:
                        await self._apply_block(world, pos, state, blk.state(state, level=0))
                        if self._bonemeal_id >= 0 and self.items is not None and self.items._active:
                            try:
                                await self.items.spawn(world, ItemStack(self._bonemeal_id, 1), (pos[0] + 0.5, pos[1] + 1.0, pos[2] + 0.5), (0.0, 0.1, 0.0))
                            except MemoryError:
                                pass
                        await broadcast_block_sound(world, pos, ("minecraft:block.composter.empty", 8, 1.0, 1.0, 16.0))
                    elif lvl < 7 and held is not None:
                        iname = self.inventory.data.item_name(held.item_id).removeprefix("minecraft:")
                        chance = _COMPOST_CHANCES.get(iname)
                        if chance is not None:
                            await self._consume_held(player, inv, slot, held)
                            if self.rng.random() < chance:
                                new_lvl = lvl + 1
                                await self._apply_block(world, pos, state, blk.state(state, level=new_lvl))
                                await broadcast_block_sound(world, pos, ("minecraft:block.composter.fill_success", 8, 1.0, 1.0, 16.0))
                                if new_lvl == 7:
                                    self._schedule("compost_ready", world, pos, 0.5)
                            else:
                                await broadcast_block_sound(world, pos, ("minecraft:block.composter.fill", 8, 1.0, 1.0, 16.0))
                elif bname == "jukebox":
                    props = blk.properties(state)
                    if props["has_record"]:
                        disc = self._jukeboxes.pop((world, pos), None)
                        await self._apply_block(world, pos, state, blk.state(state, has_record=False))
                        for peer in tuple(world.players):
                            if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                                await self._send(peer, LevelEvent(1011, pos, 0))
                        if disc is not None and self.items is not None and self.items._active:
                            try:
                                await self.items.spawn(world, disc.with_count(1), (pos[0] + 0.5, pos[1] + 1.1, pos[2] + 0.5), (0.0, 0.15, 0.0))
                            except MemoryError:
                                pass
                    elif held is not None and held.item_id in self._disc_ids:
                        disc = held.with_count(1)
                        self._jukeboxes[(world, pos)] = disc
                        await self._consume_held(player, inv, slot, held)
                        await self._apply_block(world, pos, state, blk.state(state, has_record=True))
                        for peer in tuple(world.players):
                            if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                                await self._send(peer, LevelEvent(1010, pos, 0))
                elif bname == "respawn_anchor":
                    charges = blk.properties(state)["charges"]
                    if held is not None and held.item_id == self._glowstone_id and charges < 4:
                        await self._consume_held(player, inv, slot, held)
                        await self._apply_block(world, pos, state, blk.state(state, charges=charges + 1))
                        await broadcast_block_sound(world, pos, ("minecraft:block.respawn_anchor.charge", 8, 1.0, 1.0, 16.0))
                    elif charges > 0:
                        if world.encoder.dimension == "minecraft:the_nether":
                            self._anchor_spawns[player.uuid] = (world, pos)
                            await self._send(player, SystemChat(nbt.text_component("Respawn point set")))
                            await broadcast_block_sound(world, pos, ("minecraft:block.respawn_anchor.set_spawn", 8, 1.0, 1.0, 16.0))
                        else:
                            await self._apply_block(world, pos, state, 0)
                            explosions = getattr(self.server, "_explosions", None)
                            if explosions is not None and explosions._active:
                                await explosions.explode(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), radius=5.0)
                            fire_phys = self.server.service("fire_physics")
                            if fire_phys is not None and fire_phys._active:
                                await fire_phys.ignite_radius(world, pos, radius=3, chance=0.33)
            finally:
                await self._send(player, BlockAck(packet.sequence))
            return

        if not isinstance(packet, (ContainerClick, CloseContainer)):
            return
        if menu is not None and menu[0] is not self:
            return
        if session is None:
            return
        event.handled = True
        if not self._valid_session(session):
            await self.close_player(player)
            return
        if isinstance(packet, CloseContainer):
            if packet.window == session.window:
                await self.close_player(player)
        elif isinstance(packet, ContainerClick) and packet.window == session.window:
            await self._handle_click(session, packet)

    async def on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        world = event.instance
        changed = {pos for pos, _, _ in event.changes}
        for session in tuple(self._sessions.values()):
            if session.instance is world and session.position in changed:
                if not self._valid_session(session):
                    await self.close_player(session.player)

        for pos, old, new in event.changes:
            if old == new:
                continue
            bname = self._interactions.block(new).name
            if (world, pos) in self._dispensers and bname not in ("dispenser", "dropper"):
                slots = self._dispensers.pop((world, pos))
                if self.items is not None and self.items._active:
                    drops = tuple((it, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), (0.0, 0.1, 0.0)) for it in slots if it is not None)
                    if drops:
                        try:
                            with self.items.reserve(world, drops) as batch:
                                batch.commit()
                                await batch.publish()
                        except MemoryError:
                            pass
            if (world, pos) in self._jukeboxes and bname != "jukebox":
                disc = self._jukeboxes.pop((world, pos))
                if self.items is not None and self.items._active:
                    try:
                        await self.items.spawn(world, disc, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), (0.0, 0.1, 0.0))
                    except MemoryError:
                        pass

            # Do not let an observer's own powered toggle trigger itself
            if self._interactions.block(old).name == "observer" and bname == "observer":
                continue
            for dx, dy, dz in FACES:
                npos = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                if not self._inside(world, npos):
                    continue
                nst = world.get_block(*npos)
                nblk = self._interactions.block(nst)
                if nblk.name == "observer":
                    nprops = nblk.properties(nst)
                    if not nprops["powered"] and offset(npos, FACES[DIRECTION[nprops["facing"]]]) == pos:
                        self._schedule("obs_on", world, npos, 0.05)

    def on_respawn(self, event: PlayerRespawnEvent) -> None:
        if not self._active:
            return
        entry = self._anchor_spawns.get(event.player.uuid)
        if entry is None:
            return
        world, pos = entry
        if self.server is None or self.server.instances.get(world.name) is not world or not self._inside(world, pos):
            self._anchor_spawns.pop(event.player.uuid, None)
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        if blk.name != "respawn_anchor":
            self._anchor_spawns.pop(event.player.uuid, None)
            return
        charges = blk.properties(st)["charges"]
        if charges <= 0:
            self._anchor_spawns.pop(event.player.uuid, None)
            return
        new_st = blk.state(st, charges=charges - 1)
        if charges - 1 == 0:
            self._anchor_spawns.pop(event.player.uuid, None)
        world.set_blocks(((*pos, new_st, False),), expected={pos: st})
        event.instance = world
        event.position = (pos[0] + 0.5, pos[1] + 1.0, pos[2] + 0.5)

    async def on_screen(self, event: InventoryScreenEvent) -> None:
        if event.owner is not self:
            await self.close_player(event.player)

    async def on_inventory_change(self, event: InventoryChangeEvent) -> None:
        session = self._sessions.get(event.player)
        if session is not None and self._valid_session(session):
            await self._sync_session(session)

    async def on_reset(self, event) -> None:
        await self.close_player(event.player)

    async def on_leave(self, event: PlayerLeaveEvent) -> None:
        await self.close_player(event.player, send=False)

    async def on_view(self, event) -> None:
        session = self._sessions.get(event.player)
        if session is not None and not self._valid_session(session):
            await self.close_player(event.player)

    async def close(self) -> None:
        self._active = False
        self._unwatch()
        await self.queue.close()
        for player in tuple(self._sessions):
            await self.close_player(player, send=False)
        self._dispensers.clear()
        self._jukeboxes.clear()
        self._anchor_spawns.clear()
        self._sessions.clear()
