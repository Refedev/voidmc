"""Opt-in advanced 26.1 workstations: Enchanting Table, Brewing Stand, Beacon, Loom & Cartography Table."""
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
    PacketReceiveEvent,
    PlayerDeathEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
)
from ..interaction_data import interaction_data
from ..potions import POTION_CONTENTS, plain_potion_id, potion_id, potion_payload, potion_registry
from ..protocol import nbt
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.gameplay import (
    BlockAck,
    CloseContainer,
    CloseScreen,
    ContainerButtonClick,
    ContainerClick,
    ContainerContent,
    ItemStack,
    OpenScreen,
    UseItemOn,
)
from ..protocol.packets.processing import WindowProperty
from ..protocol.packets.protocol_extra import SetBeaconEffect
from .block_interaction import broadcast_block_sound, broadcast_changes
from .inventory import InventoryClicks, prepare_drops, snapshot

BEACON_MENU_ID = 9
BREWING_MENU_ID = 11
ENCHANTING_MENU_ID = 13
LOOM_MENU_ID = 18
CARTOGRAPHY_MENU_ID = 23

_BEACON_BASES = frozenset((
    "iron_block",
    "gold_block",
    "emerald_block",
    "diamond_block",
    "netherite_block",
))

_MATERIALS = ("wooden", "stone", "copper", "iron", "golden", "diamond", "netherite")
_BANNER_COLORS = (
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
    "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
)


@dataclass(slots=True)
class _BrewStand:
    slots: list
    fuel: int = 0
    brew_ticks: int = 0
    max_ticks: int = 0


@dataclass(slots=True)
class _BeaconData:
    primary: int | None = None
    secondary: int | None = None
    tier: int = 0


@dataclass(slots=True, eq=False)
class _ExtraSession:
    kind: str  # "enchanting", "brewing", "beacon", "loom", "cartography"
    player: object
    inventory: object
    window: int
    instance: object
    position: tuple[int, int, int]
    slots: list
    stand: _BrewStand | None = None
    state: int = 0
    drag: int = -1
    drag_slots: int = 0
    closed: bool = False


class _ExtraPlan(InventoryClicks):
    __slots__ = ("station_size", "output_slot", "slots", "cursor", "state", "drag", "drag_slots", "creative")

    def __init__(self, session: _ExtraSession, *, output_slot: int = -1) -> None:
        self.station_size = len(session.slots)
        self.output_slot = output_slot
        inv = session.inventory
        self.creative = session.player.game_mode == 1 if hasattr(session, "player") else inv.creative
        self.slots = [*session.slots, *inv.slots[9:45], inv.slots[45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag = session.drag
        self.drag_slots = session.drag_slots

    def slot_range(self):
        return range(self.station_size + 36)

    def quick_move_targets(self, slot: int):
        if slot < self.station_size:
            return range(self.station_size + 35, self.station_size - 1, -1)
        limit = self.output_slot if self.output_slot >= 0 else self.station_size
        return range(limit)

    def hotbar_slot(self, button: int) -> int:
        return self.station_size + 36 if button == 40 else self.station_size + 27 + button

    def capacity(self, slot: int, item: ItemStack, data) -> int:
        if slot == self.output_slot:
            return 0
        return data.item_stacks[item.item_id]

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF


class AdvancedWorkstationsModule:
    """Lazy UI & simulation for Enchanting Table, Brewing Stand, Beacon, Loom & Cartography Table."""

    def __init__(
        self,
        inventory,
        *,
        items=None,
        experience=None,
        effects=None,
        brew_seconds: float = 20.0,
        max_stands: int = 256,
        max_screens: int = 256,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        if type(max_stands) is not int or not 1 <= max_stands <= 4096:
            raise ValueError("max_stands must be 1..4096")
        if type(max_screens) is not int or not 1 <= max_screens <= 4096:
            raise ValueError("max_screens must be 1..4096")
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.items = items
        self.experience = experience
        self.effects = effects
        self.brew_seconds = max(0.05, float(brew_seconds))
        self.max_stands = max_stands
        self.max_screens = max_screens
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)
        self.queue = DeadlineQueue(self._tick, capacity=max_stands + 128, fanout=4, auto=auto_tick, clock=clock)

        self._context = None
        self._active = False
        self._interactions = None
        self._sessions: dict[object, _ExtraSession] = {}
        self._stands: dict[tuple[object, tuple[int, int, int]], _BrewStand] = {}
        self._beacons: dict[tuple[object, tuple[int, int, int]], _BeaconData] = {}
        self._ench_seeds: dict[object, int] = {}
        self._watchers: list = []

        self._enchant_ids: dict[str, int] = {}
        self._category_enchs: dict[str, tuple[tuple[int, int], ...]] = {}
        self._item_category: dict[int, str] = {}
        self._book_id = -1
        self._enchanted_book_id = -1
        self._lapis_id = -1
        self._potion_id = -1
        self._splash_id = -1
        self._lingering_id = -1
        self._blaze_powder_id = -1
        self._beacon_payments: frozenset[int] = frozenset()
        self._filled_map_id = -1
        self._map_id = -1
        self._paper_id = -1
        self._glass_pane_id = -1
        self._banners: frozenset[int] = frozenset()
        self._dyes: frozenset[int] = frozenset()
        self._potion_names: tuple[str, ...] = ()
        self._awkward_recipes: dict[int, str] = {}
        self._fermented_map: dict[str, str] = {}

    def setup(self, context) -> None:
        server = context.server
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if server.has_service("advanced_workstations"):
            raise ValueError("only one advanced_workstations module may be installed")
        self._context = context
        self._active = True
        self._interactions = interaction_data()
        data = self.inventory.data

        def _try_item(name: str) -> int:
            try:
                return data.item_id(name)
            except ValueError:
                return -1

        def _try_ench(name: str) -> int | None:
            try:
                return server.registries.index_of("minecraft:enchantment", "minecraft:" + name)
            except (KeyError, ValueError):
                return None

        self._book_id = _try_item("book")
        self._enchanted_book_id = _try_item("enchanted_book")
        self._lapis_id = _try_item("lapis_lazuli")
        self._potion_id = _try_item("potion")
        self._splash_id = _try_item("splash_potion")
        self._lingering_id = _try_item("lingering_potion")
        self._blaze_powder_id = _try_item("blaze_powder")
        self._beacon_payments = frozenset(
            i for n in ("iron_ingot", "gold_ingot", "emerald", "diamond", "netherite_ingot") if (i := _try_item(n)) >= 0
        )
        self._filled_map_id = _try_item("filled_map")
        self._map_id = _try_item("map")
        self._paper_id = _try_item("paper")
        self._glass_pane_id = _try_item("glass_pane")
        self._banners = frozenset(i for c in _BANNER_COLORS if (i := _try_item(f"{c}_banner")) >= 0)
        self._dyes = frozenset(i for c in _BANNER_COLORS if (i := _try_item(f"{c}_dye")) >= 0)

        ench_pools = {
            "sword": (("sharpness", 5), ("smite", 5), ("bane_of_arthropods", 5), ("knockback", 2), ("fire_aspect", 2), ("looting", 3), ("sweeping_edge", 3), ("unbreaking", 3)),
            "tool": (("efficiency", 5), ("unbreaking", 3), ("fortune", 3), ("silk_touch", 1)),
            "axe": (("efficiency", 5), ("sharpness", 5), ("unbreaking", 3), ("fortune", 3), ("silk_touch", 1)),
            "bow": (("power", 5), ("punch", 2), ("flame", 1), ("infinity", 1), ("unbreaking", 3)),
            "helmet": (("protection", 4), ("fire_protection", 4), ("blast_protection", 4), ("projectile_protection", 4), ("respiration", 3), ("aqua_affinity", 1), ("unbreaking", 3)),
            "boots": (("protection", 4), ("fire_protection", 4), ("blast_protection", 4), ("projectile_protection", 4), ("feather_falling", 4), ("unbreaking", 3)),
            "armor": (("protection", 4), ("fire_protection", 4), ("blast_protection", 4), ("projectile_protection", 4), ("unbreaking", 3)),
            "book": (("sharpness", 5), ("protection", 4), ("efficiency", 5), ("unbreaking", 3), ("power", 5), ("fortune", 3), ("looting", 3), ("feather_falling", 4)),
        }
        for cat, rows in ench_pools.items():
            resolved = []
            for ename, max_lvl in rows:
                eid = _try_ench(ename)
                if eid is not None:
                    self._enchant_ids[ename] = eid
                    resolved.append((eid, max_lvl))
            self._category_enchs[cat] = tuple(resolved)

        for mat in _MATERIALS:
            if (iid := _try_item(f"{mat}_sword")) >= 0:
                self._item_category[iid] = "sword"
            for suffix in ("pickaxe", "shovel", "hoe"):
                if (iid := _try_item(f"{mat}_{suffix}")) >= 0:
                    self._item_category[iid] = "tool"
            if (iid := _try_item(f"{mat}_axe")) >= 0:
                self._item_category[iid] = "axe"
        for mat in ("leather", "chainmail", "iron", "golden", "diamond", "netherite", "copper"):
            if (iid := _try_item(f"{mat}_helmet")) >= 0:
                self._item_category[iid] = "helmet"
            if (iid := _try_item(f"{mat}_boots")) >= 0:
                self._item_category[iid] = "boots"
            for part in ("chestplate", "leggings"):
                if (iid := _try_item(f"{mat}_{part}")) >= 0:
                    self._item_category[iid] = "armor"
        if (tid := _try_item("turtle_helmet")) >= 0:
            self._item_category[tid] = "helmet"
        if (bid := _try_item("bow")) >= 0:
            self._item_category[bid] = "bow"
        if self._book_id >= 0:
            self._item_category[self._book_id] = "book"

        self._potion_names, _ = potion_registry()
        awk_map = (
            ("sugar", "minecraft:swiftness"),
            ("rabbit_foot", "minecraft:leaping"),
            ("blaze_powder", "minecraft:strength"),
            ("glistering_melon_slice", "minecraft:healing"),
            ("spider_eye", "minecraft:poison"),
            ("ghast_tear", "minecraft:regeneration"),
            ("magma_cream", "minecraft:fire_resistance"),
            ("pufferfish", "minecraft:water_breathing"),
            ("golden_carrot", "minecraft:night_vision"),
            ("phantom_membrane", "minecraft:slow_falling"),
            ("turtle_helmet", "minecraft:turtle_master"),
            ("breeze_rod", "minecraft:wind_charged"),
            ("cobweb", "minecraft:weaving"),
            ("slime_block", "minecraft:oozing"),
            ("stone", "minecraft:infested"),
        )
        for in_name, out_potion in awk_map:
            if (iid := _try_item(in_name)) >= 0:
                self._awkward_recipes[iid] = out_potion
        self._fermented_map = {
            "minecraft:swiftness": "minecraft:slowness",
            "minecraft:leaping": "minecraft:slowness",
            "minecraft:long_swiftness": "minecraft:long_slowness",
            "minecraft:long_leaping": "minecraft:long_slowness",
            "minecraft:healing": "minecraft:harming",
            "minecraft:poison": "minecraft:harming",
            "minecraft:strong_healing": "minecraft:strong_harming",
            "minecraft:strong_poison": "minecraft:strong_harming",
            "minecraft:night_vision": "minecraft:invisibility",
            "minecraft:long_night_vision": "minecraft:long_invisibility",
        }

        context.provide("advanced_workstations", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-42)
        context.on(PacketReceiveEvent, self.on_packet_receive, priority=-20)
        context.on(InventoryScreenEvent, self.on_screen)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(PlayerLeaveEvent, self.on_leave, priority=-10)
        context.on(PlayerWorldResetEvent, self.on_reset, priority=-50)
        context.on(PlayerDeathEvent, self.on_reset, priority=-50)

    def _clear(self) -> None:
        self._active = False
        self._unwatch()
        self._sessions.clear()
        self._stands.clear()
        self._beacons.clear()
        self._ench_seeds.clear()
        self._context = None

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.queue.pending):
            if len(key) >= 2 and key[1] is instance:
                self.queue.discard(key)
        for key in tuple(self._stands):
            if key[0] is instance:
                self._stands.pop(key, None)
        for key in tuple(self._beacons):
            if key[0] is instance:
                self._beacons.pop(key, None)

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

    def _live(self, player) -> bool:
        return (
            self._active
            and self._context is not None
            and not self._context._closed
            and self.inventory.inventories.get(player) is not None
            and player.game_mode in (0, 1, 2)
            and player.can_interact
        )

    def _valid_session(self, session: _ExtraSession) -> bool:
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
        expected_block = {
            "enchanting": "enchanting_table",
            "brewing": "brewing_stand",
            "beacon": "beacon",
            "loom": "loom",
            "cartography": "cartography_table",
        }[session.kind]
        return bname == expected_block

    async def _send(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    # ------------------------------------------------------------------ Enchanting Table
    def _bookshelves(self, world, pos: tuple[int, int, int]) -> int:
        x, y, z = pos
        e = world.encoder
        b_def = self._interactions.by_name["bookshelf"].default
        count = 0
        for dy in (0, 1):
            if not e.min_y <= y + dy < e.min_y + e.height:
                continue
            for dx in range(-2, 3):
                for dz in range(-2, 3):
                    if max(abs(dx), abs(dz)) != 2:
                        continue
                    ix, iz = x + (1 if dx > 0 else (-1 if dx < 0 else 0)), z + (1 if dz > 0 else (-1 if dz < 0 else 0))
                    if world.get_block(ix, y + dy, iz) != 0:
                        continue
                    wx, wz = x + dx, z + dz
                    if abs(wx) < 30_000_000 and abs(wz) < 30_000_000 and world.get_block(wx, y + dy, wz) == b_def:
                        count += 1
                        if count >= 15:
                            return 15
        return count

    def _enchant_offers(self, player, world, pos: tuple[int, int, int], item: ItemStack | None):
        if item is None or item.enchantments or item.stored_enchantments:
            return (0, 0, 0), (-1, -1, -1), (-1, -1, -1)
        cat = self._item_category.get(item.item_id)
        pool = self._category_enchs.get(cat) if cat is not None else None
        if not pool:
            return (0, 0, 0), (-1, -1, -1), (-1, -1, -1)
        shelves = self._bookshelves(world, pos)
        seed = self._ench_seeds.setdefault(player, self.rng.randrange(1, 0x7FFFFFFF))
        prng = random.Random((seed ^ item.item_id ^ (shelves << 8)) & 0x7FFFFFFF)
        base = prng.randint(1, 8) + (shelves // 2) + prng.randint(0, shelves)
        costs = (
            max(base // 3, 1),
            (base * 2) // 3 + 1,
            max(base, shelves * 2),
        )
        pids = []
        plvls = []
        for tier in range(3):
            eid, max_lvl = prng.choice(pool)
            lvl = max(1, min(max_lvl, 1 + (tier + (shelves >= 10)) // 2))
            pids.append(eid)
            plvls.append(lvl)
        return costs, tuple(pids), tuple(plvls)

    async def _enchant_click(self, session: _ExtraSession, button: int) -> bool:
        if button not in (0, 1, 2):
            return False
        player, inv = session.player, session.inventory
        item = session.slots[0]
        if item is None or item.enchantments or item.stored_enchantments:
            return False
        cat = self._item_category.get(item.item_id)
        pool = self._category_enchs.get(cat) if cat is not None else None
        if not pool:
            return False
        costs, pids, plvls = self._enchant_offers(player, session.instance, session.position, item)
        cost = costs[button]
        if cost <= 0:
            return False
        lapis = session.slots[1]
        creative = player.game_mode == 1
        needed_lapis = button + 1
        if not creative:
            if lapis is None or lapis.item_id != self._lapis_id or lapis.count < needed_lapis:
                return False
            if self.experience is not None:
                vitals = self.experience.vitals
                vstate = vitals.get(player)
                if vstate is not None:
                    if vstate.level < cost:
                        return False
                    await vitals.set_experience(
                        player, vstate.progress, level=vstate.level - needed_lapis, total=vstate.experience
                    )
            session.slots[1] = lapis.with_count(lapis.count - needed_lapis) if lapis.count > needed_lapis else None

        chosen = {pids[button]: plvls[button]}
        if button >= 1 and len(pool) > 1 and self.rng.random() < (0.35 + 0.3 * button):
            alt_eid, alt_max = self.rng.choice(pool)
            if alt_eid not in chosen:
                chosen[alt_eid] = max(1, min(alt_max, button + 1))

        if item.item_id == self._book_id and self._enchanted_book_id >= 0:
            session.slots[0] = ItemStack(self._enchanted_book_id, 1).with_stored_enchantments(chosen.items())
        else:
            session.slots[0] = item.with_enchantments(chosen.items())
        self._ench_seeds[player] = self.rng.randrange(1, 0x7FFFFFFF)
        await broadcast_block_sound(
            session.instance, session.position, ("minecraft:block.enchantment_table.use", 8, 1.0, 1.0, 16.0)
        )
        await self._sync_session(session)
        return True

    # ------------------------------------------------------------------ Brewing Stand
    def _stand_for(self, instance, pos: tuple[int, int, int]) -> _BrewStand:
        key = (instance, pos)
        stand = self._stands.get(key)
        if stand is None:
            stand = _BrewStand(slots=[None] * 5)
            if len(self._stands) < self.max_stands:
                self._stands[key] = stand
        return stand

    def _brew_result(self, bottle: ItemStack | None, ingredient: ItemStack | None) -> ItemStack | None:
        if bottle is None or ingredient is None:
            return None
        in_id = ingredient.item_id

        # Gunpowder & Dragon Breath container transform
        if bottle.item_id == self._potion_id and in_id == self._try_cached("gunpowder"):
            return ItemStack(self._splash_id, 1, bottle.components)
        if bottle.item_id == self._splash_id and in_id == self._try_cached("dragon_breath"):
            return ItemStack(self._lingering_id, 1, bottle.components)

        if bottle.item_id not in (self._potion_id, self._splash_id, self._lingering_id):
            return None
        payload = bottle._component(POTION_CONTENTS)
        if payload is None:
            return None
        base_id = plain_potion_id(payload)
        if base_id is None:
            return None
        base_name = self._potion_names[base_id]
        target_name: str | None = None

        if base_name == "minecraft:water":
            if in_id == self._try_cached("nether_wart"):
                target_name = "minecraft:awkward"
            elif in_id == self._try_cached("fermented_spider_eye"):
                target_name = "minecraft:weakness"
        elif base_name == "minecraft:awkward":
            target_name = self._awkward_recipes.get(in_id)
        elif in_id == self._try_cached("fermented_spider_eye"):
            target_name = self._fermented_map.get(base_name)
        elif in_id == self._try_cached("redstone"):
            cand = "minecraft:long_" + base_name.removeprefix("minecraft:")
            if cand in self._potion_names:
                target_name = cand
        elif in_id == self._try_cached("glowstone_dust"):
            cand = "minecraft:strong_" + base_name.removeprefix("minecraft:")
            if cand in self._potion_names:
                target_name = cand

        if target_name is None:
            return None
        return bottle.with_potion(target_name)

    def _try_cached(self, item_name: str) -> int:
        try:
            return self.inventory.data.item_id(item_name)
        except ValueError:
            return -1

    def _can_brew(self, stand: _BrewStand) -> bool:
        ing = stand.slots[3]
        if ing is None:
            return False
        return any(self._brew_result(stand.slots[i], ing) is not None for i in range(3))

    async def _update_stand_block(self, instance, pos: tuple[int, int, int], stand: _BrewStand) -> None:
        if self._context is None or self._context.server.instances.get(instance.name) is not instance:
            return
        cur = instance.get_block(*pos)
        block = self._interactions.block(cur)
        if block.name != "brewing_stand":
            return
        new_st = block.state(
            cur,
            has_bottle_0=stand.slots[0] is not None,
            has_bottle_1=stand.slots[1] is not None,
            has_bottle_2=stand.slots[2] is not None,
        )
        if new_st != cur and instance.set_blocks(((*pos, new_st, False),), expected={pos: cur}):
            await broadcast_changes(instance, {pos: new_st}, previous={pos: cur})

    def _evaluate_stand(self, instance, pos: tuple[int, int, int], stand: _BrewStand) -> None:
        key = ("brew", instance, pos)
        if self._can_brew(stand):
            if stand.fuel <= 0 and stand.slots[4] is not None and stand.slots[4].item_id == self._blaze_powder_id:
                bp = stand.slots[4]
                stand.slots[4] = bp.with_count(bp.count - 1) if bp.count > 1 else None
                stand.fuel = 20
            if stand.fuel > 0:
                if stand.brew_ticks <= 0:
                    total = max(1, int(round(self.brew_seconds * 20)))
                    stand.max_ticks = total
                    stand.brew_ticks = total
                try:
                    self.queue.set(key, self.clock() + 0.05)
                except RuntimeError:
                    pass
                return
        stand.brew_ticks = 0
        stand.max_ticks = 0
        self.queue.discard(key)

    async def finish_brew(self, instance, pos: tuple[int, int, int]) -> bool:
        """Complete an active brew step immediately (also called by worker on timer expiry)."""
        stand = self._stands.get((instance, pos))
        if stand is None or not self._can_brew(stand) or stand.fuel <= 0:
            return False
        ing = stand.slots[3]
        changed = False
        for i in range(3):
            res = self._brew_result(stand.slots[i], ing)
            if res is not None:
                stand.slots[i] = res
                changed = True
        if not changed:
            return False
        stand.slots[3] = ing.with_count(ing.count - 1) if ing.count > 1 else None
        stand.fuel -= 1
        stand.brew_ticks = 0
        stand.max_ticks = 0
        self.queue.discard(("brew", instance, pos))
        await broadcast_block_sound(instance, pos, ("minecraft:block.brewing_stand.brew", 8, 1.0, 1.0, 16.0))
        await self._update_stand_block(instance, pos, stand)
        self._evaluate_stand(instance, pos, stand)
        for sess in tuple(self._sessions.values()):
            if sess.kind == "brewing" and sess.stand is stand:
                await self._sync_session(sess)
        return True

    # ------------------------------------------------------------------ Beacon
    def _beacon_tier(self, world, pos: tuple[int, int, int]) -> int:
        x, y, z = pos
        e = world.encoder
        tier = 0
        for level in range(1, 5):
            ly = y - level
            if ly < e.min_y:
                break
            ok = True
            for dx in range(-level, level + 1):
                for dz in range(-level, level + 1):
                    wx, wz = x + dx, z + dz
                    if abs(wx) >= 30_000_000 or abs(wz) >= 30_000_000:
                        ok = False
                        break
                    if self._interactions.block(world.get_block(wx, ly, wz)).name not in _BEACON_BASES:
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                tier = level
            else:
                break
        return tier

    async def _pulse_beacon(self, instance, pos: tuple[int, int, int]) -> None:
        if not self._active or self._context is None or self._context.server.instances.get(instance.name) is not instance:
            return
        if self._interactions.block(instance.get_block(*pos)).name != "beacon":
            self._beacons.pop((instance, pos), None)
            return
        data = self._beacons.get((instance, pos))
        if data is None or data.primary is None:
            return
        tier = self._beacon_tier(instance, pos)
        data.tier = tier
        if tier <= 0:
            return
        if self.effects is not None and self.effects._active:
            reach = 10 + tier * 10
            dur = (9 + tier * 2) * 20
            amp = 1 if (tier >= 4 and data.secondary == data.primary) else 0
            additions = [(data.primary, amp, dur, 5)]
            if tier >= 4 and data.secondary is not None and data.secondary != data.primary:
                additions.append((data.secondary, 0, dur, 5))
            bx, by, bz = pos
            for pl in tuple(instance.players):
                if pl.instance is instance and pl.game_mode != 3 and self.effects.vitals.can_act(pl):
                    px, py, pz = pl.position
                    if abs(px - bx) <= reach and abs(pz - bz) <= reach and abs(py - by) <= reach + 256:
                        batch = await self.effects.prepare(pl, tuple(additions))
                        if batch is not None:
                            try:
                                if batch.valid():
                                    batch.commit()
                                    await batch.publish()
                            finally:
                                batch.abort()
        try:
            self.queue.set(("beacon", instance, pos), self.clock() + 4.0)
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ Cartography & Loom outputs
    def _cartography_output(self, slot0: ItemStack | None, slot1: ItemStack | None) -> ItemStack | None:
        if slot0 is None or slot1 is None or slot0.item_id != self._filled_map_id:
            return None
        if slot1.item_id == self._map_id:
            return ItemStack(self._filled_map_id, 2, slot0.components)
        if slot1.item_id in (self._paper_id, self._glass_pane_id):
            return ItemStack(self._filled_map_id, 1, slot0.components)
        return None

    def _loom_output(self, slot0: ItemStack | None, slot1: ItemStack | None) -> ItemStack | None:
        if slot0 is None or slot1 is None:
            return None
        if slot0.item_id in self._banners and slot1.item_id in self._dyes:
            return ItemStack(slot0.item_id, 1, slot0.components)
        return None

    # ------------------------------------------------------------------ Shared Screen Lifecycle
    def _recompute(self, session: _ExtraSession) -> None:
        if session.kind == "loom":
            session.slots[3] = self._loom_output(session.slots[0], session.slots[1])
        elif session.kind == "cartography":
            session.slots[2] = self._cartography_output(session.slots[0], session.slots[1])

    async def _sync_session(self, session: _ExtraSession) -> None:
        if not self._valid_session(session):
            return
        self._recompute(session)
        slots = session.stand.slots if session.kind == "brewing" and session.stand is not None else session.slots
        inv = session.inventory
        session.state = (session.state + 1) & 0x7FFFFFFF
        if session.kind == "enchanting":
            costs, pids, plvls = self._enchant_offers(
                session.player, session.instance, session.position, slots[0]
            )
            seed = self._ench_seeds.setdefault(session.player, 1) & 0x7FFF
            for i in range(3):
                await self._send(session.player, WindowProperty(session.window, i, costs[i]))
                await self._send(session.player, WindowProperty(session.window, 4 + i, pids[i]))
                await self._send(session.player, WindowProperty(session.window, 7 + i, plvls[i]))
            await self._send(session.player, WindowProperty(session.window, 3, seed))
        elif session.kind == "brewing" and session.stand is not None:
            await self._send(session.player, WindowProperty(session.window, 0, session.stand.brew_ticks))
            await self._send(session.player, WindowProperty(session.window, 1, session.stand.fuel))
        elif session.kind == "beacon":
            bdata = self._beacons.get((session.instance, session.position))
            tier = self._beacon_tier(session.instance, session.position)
            if bdata is not None:
                bdata.tier = tier
            await self._send(session.player, WindowProperty(session.window, 0, tier))
            await self._send(session.player, WindowProperty(session.window, 1, bdata.primary if bdata and bdata.primary is not None else -1))
            await self._send(session.player, WindowProperty(session.window, 2, bdata.secondary if bdata and bdata.secondary is not None else -1))

        wire_slots = (*slots, *inv.slots[9:45])
        await self._send(
            session.player,
            ContainerContent(session.state, wire_slots, inv.cursor, session.window),
        )

    async def open_station(self, player, kind: str, position: tuple[int, int, int]) -> bool:
        meta = {
            "enchanting": (2, ENCHANTING_MENU_ID, "Enchant"),
            "brewing": (5, BREWING_MENU_ID, "Brewing Stand"),
            "beacon": (1, BEACON_MENU_ID, "Beacon"),
            "loom": (4, LOOM_MENU_ID, "Loom"),
            "cartography": (3, CARTOGRAPHY_MENU_ID, "Cartography Table"),
        }.get(kind)
        if meta is None:
            raise ValueError(f"unknown workstation kind: {kind}")
        if not self._live(player) or len(self._sessions) >= self.max_screens:
            return False
        await self.inventory.flush_returns(player)
        if self.inventory.pending_items(player):
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        slot_count, menu_id, title = meta
        stand = self._stand_for(player.instance, position) if kind == "brewing" else None
        slots = stand.slots if stand is not None else [None] * slot_count
        session = _ExtraSession(
            kind=kind,
            player=player,
            inventory=self.inventory.inventories[player],
            window=window,
            instance=player.instance,
            position=position,
            slots=slots,
            stand=stand,
        )
        self._sessions[player] = session
        self._watch()
        sent = await self._send(player, OpenScreen(window, menu_id, nbt.text_component(title)))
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
        if session.kind != "brewing":
            end_idx = len(session.slots) - 1 if session.kind in ("loom", "cartography") else len(session.slots)
            leftover = tuple(item for item in session.slots[:end_idx] if item is not None)
            session.slots[:] = [None] * len(session.slots)
        else:
            leftover = ()
        self.inventory.release_menu(player, self, session.window)
        self._watch()
        if leftover:
            self.inventory.hold_returns(player, leftover)
        await self.inventory.flush_returns(player)
        inv = self.inventory.inventories.get(player)
        if inv is not None:
            if inv.cursor is not None:
                await self.inventory.return_cursor(player, inv, "inventory_close")
            if send and not player.connection.closing:
                await self._send(player, CloseScreen(session.window))
                await self.inventory.refresh_inventory(player)

    async def _take_output(self, session: _ExtraSession, packet: ContainerClick, out_slot: int) -> bool:
        self._recompute(session)
        output = session.slots[out_slot]
        if output is None:
            return False
        player, inv = session.player, session.inventory
        plan = _ExtraPlan(session, output_slot=out_slot)
        data = self.inventory.data
        if packet.mode == 0 and packet.button in (0, 1):
            cursor = plan.cursor
            if cursor is not None and (
                not output.same_item(cursor) or cursor.count + output.count > data.item_stacks[output.item_id]
            ):
                return False
            plan.cursor = output.with_count(cursor.count + output.count) if cursor is not None else output
        elif packet.mode == 1:
            targets = range(plan.station_size, plan.station_size + 36)
            saved = list(plan.slots)
            if plan._merge(output, targets, data) is not None:
                plan.slots = saved
                return False
        else:
            return False
        for idx in range(out_slot):
            if idx == 2 and session.kind == "loom":
                continue  # Loom pattern is not consumed
            s = plan.slots[idx]
            if s is not None:
                plan.slots[idx] = s.with_count(s.count - 1) if s.count > 1 else None
        session.slots[:] = plan.slots[: plan.station_size]
        inv.slots[9:45] = plan.slots[plan.station_size : plan.station_size + 36]
        inv.slots[45] = plan.slots[plan.station_size + 36]
        inv.cursor = plan.cursor
        inv.bump()
        await self._sync_session(session)
        await self.inventory._notify_changes(player)
        return True

    async def _handle_click(self, session: _ExtraSession, packet: ContainerClick) -> None:
        out_slot = 3 if session.kind == "loom" else (2 if session.kind == "cartography" else -1)
        if out_slot >= 0 and packet.slot == out_slot:
            if not await self._take_output(session, packet, out_slot):
                await self._sync_session(session)
            return

        player, inv = session.player, session.inventory
        plan = _ExtraPlan(session, output_slot=out_slot)
        drops: list[ItemStack] = []
        before = snapshot(inv)
        if not plan.click(packet.slot, packet.button, packet.mode, self.inventory.data, drops=drops):
            session.drag, session.drag_slots = plan.drag, plan.drag_slots
            return
        if drops:
            batch = await prepare_drops(player, inv, tuple(drops), "workstation_drop")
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

    async def _commit_click(self, session: _ExtraSession, plan: _ExtraPlan) -> None:
        inv = session.inventory
        target_slots = session.stand.slots if session.kind == "brewing" and session.stand is not None else session.slots
        target_slots[:] = plan.slots[: plan.station_size]
        session.drag, session.drag_slots = plan.drag, plan.drag_slots
        inv.slots[9:45] = plan.slots[plan.station_size : plan.station_size + 36]
        inv.slots[45] = plan.slots[plan.station_size + 36]
        inv.cursor = plan.cursor
        inv.bump()
        if session.kind == "brewing" and session.stand is not None:
            await self._update_stand_block(session.instance, session.position, session.stand)
            self._evaluate_stand(session.instance, session.position, session.stand)
        await self._sync_session(session)
        await self.inventory._notify_changes(session.player)

    async def _tick(self, key: tuple) -> None:
        if not self._active:
            return
        kind, instance, pos = key
        if kind == "beacon":
            await self._pulse_beacon(instance, pos)
            return
        if kind == "brew":
            stand = self._stands.get((instance, pos))
            if stand is None or not self._can_brew(stand) or stand.fuel <= 0:
                return
            if stand.brew_ticks <= 1:
                await self.finish_brew(instance, pos)
            else:
                stand.brew_ticks -= 1
                try:
                    self.queue.set(key, self.clock() + 0.05)
                except RuntimeError:
                    pass
                for sess in tuple(self._sessions.values()):
                    if sess.kind == "brewing" and sess.stand is stand and self._valid_session(sess):
                        await self._send(sess.player, WindowProperty(sess.window, 0, stand.brew_ticks))

    # ------------------------------------------------------------------ Events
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
            state = player.instance.get_block(*packet.location)
            bname = self._interactions.block(state).name
            kind = {
                "enchanting_table": "enchanting",
                "brewing_stand": "brewing",
                "beacon": "beacon",
                "loom": "loom",
                "cartography_table": "cartography",
            }.get(bname)
            if kind is None:
                return
            event.handled = True
            try:
                if self.inventory.reachable(player, packet.location):
                    await self.open_station(player, kind, packet.location)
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

    async def on_packet_receive(self, event: PacketReceiveEvent) -> None:
        if event.cancelled or not self._active:
            return
        packet = event.packet
        if not isinstance(packet, (ContainerButtonClick, SetBeaconEffect)):
            return
        conn = event.connection
        if not conn.play_joined or conn.play is None:
            return
        player = conn.play.player
        session = self._sessions.get(player)
        if session is None:
            return
        if not self._valid_session(session):
            await self.close_player(player)
            return
        if isinstance(packet, ContainerButtonClick) and session.kind == "enchanting":
            if packet.window == session.window:
                await self._enchant_click(session, packet.button)
        elif isinstance(packet, SetBeaconEffect) and session.kind == "beacon":
            tier = self._beacon_tier(session.instance, session.position)
            pay = session.slots[0]
            if tier <= 0 or (player.game_mode != 1 and (pay is None or pay.item_id not in self._beacon_payments)):
                return
            if player.game_mode != 1 and pay is not None:
                session.slots[0] = pay.with_count(pay.count - 1) if pay.count > 1 else None
            self._beacons[(session.instance, session.position)] = _BeaconData(
                primary=packet.primary_effect,
                secondary=packet.secondary_effect if tier >= 4 else None,
                tier=tier,
            )
            await self._sync_session(session)
            await self._pulse_beacon(session.instance, session.position)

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
        self._ench_seeds.pop(event.player, None)
        await self.close_player(event.player, send=False)

    async def on_view(self, event) -> None:
        session = self._sessions.get(event.player)
        if session is not None and not self._valid_session(session):
            await self.close_player(event.player)

    async def on_blocks(self, event: BlocksChangedEvent) -> None:
        inst = event.instance
        changed = {pos for pos, _, _ in event.changes}
        for session in tuple(self._sessions.values()):
            if session.instance is inst and session.position in changed:
                if not self._valid_session(session):
                    await self.close_player(session.player)
        for pos, _old, new in event.changes:
            bname = self._interactions.block(new).name
            if (inst, pos) in self._stands and bname != "brewing_stand":
                stand = self._stands.pop((inst, pos))
                self.queue.discard(("brew", inst, pos))
                if self.items is not None and self.items._active:
                    drops = tuple((it, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), (0.0, 0.1, 0.0)) for it in stand.slots if it is not None)
                    if drops:
                        try:
                            with self.items.reserve(inst, drops) as batch:
                                batch.commit()
                                await batch.publish()
                        except MemoryError:
                            pass
            if (inst, pos) in self._beacons and bname != "beacon":
                self._beacons.pop((inst, pos), None)
                self.queue.discard(("beacon", inst, pos))

    async def close(self) -> None:
        self._active = False
        self._unwatch()
        await self.queue.close()
        for player in tuple(self._sessions):
            await self.close_player(player, send=False)
        self._sessions.clear()
        self._stands.clear()
        self._beacons.clear()
        self._ench_seeds.clear()
