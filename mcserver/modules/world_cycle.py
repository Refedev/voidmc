"""Natural world cycle: leaf decay, sapling/plant/amethyst/dripstone/chorus growth,
ice/snow melting, sponge absorption, cauldron washing/extinguishing & beehive silk-touch/anger.
Zero idle tasks or threads when nothing is pending.
"""
from __future__ import annotations

from collections import deque
import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (
    BlockLootEvent,
    BlocksChangedEvent,
    InventoryPacketEvent,
    PlayerPositionEvent,
)
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..protocol.packets.gameplay import BlockAck, ItemStack, UseItemOn
from ..world.blocks import AIR_STATES
from ..world.trees import SAPLING_BLOCKS, grow_tree_changes
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import FACES, offset


_LIGHT_EMITTERS = frozenset((
    "torch", "wall_torch", "soul_torch", "soul_wall_torch",
    "glowstone", "lantern", "soul_lantern", "sea_lantern",
    "campfire", "soul_campfire", "lava", "fire", "shroomlight",
    "jack_o_lantern", "redstone_lamp", "magma_block",
))

_WATER_SUBMERGED = frozenset(("water", "bubble_column", "kelp", "kelp_plant", "seagrass", "tall_seagrass"))

_AMETHYST_STAGES = (
    "small_amethyst_bud",
    "medium_amethyst_bud",
    "large_amethyst_bud",
    "amethyst_cluster",
)

_LEAF_SAP = {
    "oak_leaves": ("oak_sapling", 0.05, True),
    "birch_leaves": ("birch_sapling", 0.05, False),
    "spruce_leaves": ("spruce_sapling", 0.05, False),
    "jungle_leaves": ("jungle_sapling", 0.025, False),
    "acacia_leaves": ("acacia_sapling", 0.05, False),
    "dark_oak_leaves": ("dark_oak_sapling", 0.05, True),
    "cherry_leaves": ("cherry_sapling", 0.05, False),
    "pale_oak_leaves": ("pale_oak_sapling", 0.05, False),
    "mangrove_leaves": ("mangrove_propagule", 0.05, False),
    "azalea_leaves": ("azalea", 0.05, False),
    "flowering_azalea_leaves": ("flowering_azalea", 0.05, False),
}

_EXTENDED_GROWTH_BLOCKS = frozenset(SAPLING_BLOCKS) | frozenset((
    "grass_block",
    "mycelium",
    "bamboo_sapling",
    "bamboo",
    "kelp",
    "cactus",
    "vine",
    "weeping_vines",
    "twisting_vines",
    "cave_vines",
    "sweet_berry_bush",
    "chorus_flower",
    "budding_amethyst",
    "pointed_dripstone",
))

_HORIZ_FACES = (
    ("north", (0, 0, -1)),
    ("south", (0, 0, 1)),
    ("east", (1, 0, 0)),
    ("west", (-1, 0, 0)),
)


def _is_wood(name: str) -> bool:
    return (
        name.endswith(("_log", "_wood", "_stem", "_hyphae"))
        or name in ("mangrove_roots", "muddy_mangrove_roots")
    )


class WorldCycleModule:
    """Lazy DeadlineQueue-driven extended natural world cycle with zero idle tasks."""

    def __init__(
        self,
        inventory,
        items=None,
        fire=None,
        *,
        max_tracked: int = 4096,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self._items_explicit = items
        self.fire = fire
        self.max_tracked = max_tracked
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.server = None
        self._idata = None
        self._active = False
        self.queue: DeadlineQueue | None = None
        self._growth_tracked: dict[tuple[object, tuple[int, int, int]], str] = {}
        self._tracked_states: dict[int, str] = {}
        self._silk_id = -1
        self._commit_unwatch = None
        self._sponge_guard = False

    def setup(self, context) -> None:
        self.server = context.server
        self._idata = interaction_data()
        self._active = True
        self.queue = DeadlineQueue(
            self._handle_due,
            capacity=self.max_tracked + 64,
            fanout=8,
            auto=self.auto_tick,
            clock=self.clock,
        )
        try:
            self._silk_id = self.server.registries.index_of("minecraft:enchantment", "minecraft:silk_touch")
        except (ValueError, KeyError):
            self._silk_id = -1

        tracked: dict[int, str] = {}
        for bname, bt in self._idata.by_name.items():
            if bname in _EXTENDED_GROWTH_BLOCKS:
                for st in range(bt.minimum, bt.maximum + 1):
                    tracked[st] = bname
        self._tracked_states = tracked

        context.provide("world_cycle", self)
        self.server._world_cycle = self
        self._commit_unwatch = self.server.observe_block_commits(self._on_block_commits)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.server.observe_instance_removals(self._remove_instance))

        context.on(BlocksChangedEvent, self._on_blocks_changed)
        context.on(BlockLootEvent, self._on_block_loot)
        context.on(InventoryPacketEvent, self._on_inventory_packet, priority=-52)
        context.on(PlayerPositionEvent, self._on_player_move)

    def _clear(self) -> None:
        self._active = False
        if self._commit_unwatch is not None:
            self._commit_unwatch()
            self._commit_unwatch = None
        if getattr(self.server, "_world_cycle", None) is self:
            delattr(self.server, "_world_cycle")
        self._growth_tracked.clear()
        self.server = None

    async def close(self) -> None:
        self._active = False
        if self.queue is not None:
            await self.queue.close()
        self._growth_tracked.clear()

    def _remove_instance(self, inst) -> None:
        if self.queue is not None:
            for k in tuple(self.queue.pending):
                if len(k) >= 2 and k[1] is inst:
                    self.queue.discard(k)
        for k in [k for k in self._growth_tracked if k[0] is inst]:
            self._growth_tracked.pop(k, None)

    def _items(self):
        return self._items_explicit or getattr(self.inventory, "_item_service", None)

    @staticmethod
    def _in_bounds(world, x: int, y: int, z: int) -> bool:
        e = world.encoder
        return e.min_y <= y < e.min_y + e.height and abs(x) < 30_000_000 and abs(z) < 30_000_000

    async def _apply_changes(self, world, changes: dict[tuple[int, int, int], int], expected: dict[tuple[int, int, int], int] | None = None) -> bool:
        if not changes:
            return False
        items_list = list(changes.items())
        for idx in range(0, len(items_list), 64):
            batch = items_list[idx:idx + 64]
            exp = {p: expected[p] for p, _ in batch if expected and p in expected} if expected else None
            payload = ((p[0], p[1], p[2], st, self._idata.block(st).name == "water") for p, st in batch)
            if not world.set_blocks(payload, expected=exp):
                return False
        if self.server is not None and self.server.events.has(BlocksChangedEvent):
            await self.server.events.emit(
                BlocksChangedEvent(world, tuple((p, (expected or {}).get(p, 0), st) for p, st in changes.items()))
            )
        await broadcast_changes(world, changes, previous=expected or {})
        return True

    # ------------------------------------------------------------------ Lazy Block Commit Tracking
    def _on_block_commits(self, world, changes, reset) -> None:
        if not self._active or self.queue is None:
            return
        if changes is None:
            for k in [k for k in self._growth_tracked if k[0] is world and (reset is None or (k[1][0] // 16, k[1][2] // 16) == reset)]:
                self._growth_tracked.pop(k, None)
                self.queue.discard(("grow", *k))
            return
        for x, y, z, state in changes:
            kind = self._tracked_states.get(state)
            key = (world, (x, y, z))
            if kind is not None:
                if key in self._growth_tracked or len(self._growth_tracked) < self.max_tracked:
                    self._growth_tracked[key] = kind
                    self._schedule_growth(world, (x, y, z))
            elif key in self._growth_tracked:
                self._growth_tracked.pop(key, None)
                self.queue.discard(("grow", world, (x, y, z)))

    def _schedule_growth(self, world, pos: tuple[int, int, int]) -> None:
        if self.queue is None or not self._active:
            return
        if not world.players:
            return
        speed = min(64, world_game_rule(world, "random_tick_speed", 3))
        if speed <= 0:
            return
        delay = max(0.25, (4096.0 / (20.0 * max(1, speed))) * max(0.2, -math.log1p(-self.rng.random() * 0.99)))
        self.queue.set(("grow", world, pos), self.clock() + delay)

    # ------------------------------------------------------------------ Deadline Handler
    async def _handle_due(self, key) -> None:
        if not self._active:
            return
        kind = key[0]
        if kind == "leaf_decay":
            _, world, pos = key
            await self._do_leaf_decay(world, pos)
        elif kind == "melt":
            _, world, pos = key
            await self._do_melt(world, pos)
        elif kind == "grow":
            _, world, pos = key
            await self.step_block(world, pos)

    # ------------------------------------------------------------------ Events
    async def _on_blocks_changed(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        world = event.instance
        wood_or_leaf: list[tuple[int, int, int]] = []
        sponges: list[tuple[int, int, int]] = []
        wet_sponges: list[tuple[int, int, int]] = []
        light_sources: list[tuple[int, int, int]] = []
        check_water_sponge = False

        for pos, old, new in event.changes:
            old_name = self._idata.block(old).name
            new_name = self._idata.block(new).name
            if old_name.endswith("_leaves") or _is_wood(old_name) or new_name.endswith("_leaves") or _is_wood(new_name):
                wood_or_leaf.append(pos)
            if new_name == "sponge":
                sponges.append(pos)
            elif new_name == "wet_sponge":
                wet_sponges.append(pos)
            elif new_name in _WATER_SUBMERGED or self._idata.block(new).properties(new).get("waterlogged") is True:
                check_water_sponge = True
            if new_name in _LIGHT_EMITTERS:
                light_sources.append(pos)

            gkind = self._tracked_states.get(new)
            key = (world, pos)
            if gkind is not None:
                if key in self._growth_tracked or len(self._growth_tracked) < self.max_tracked:
                    self._growth_tracked[key] = gkind
                    self._schedule_growth(world, pos)
            elif key in self._growth_tracked:
                self._growth_tracked.pop(key, None)
                if self.queue is not None:
                    self.queue.discard(("grow", world, pos))

        if wood_or_leaf:
            await self._recompute_leaf_distances(world, wood_or_leaf)
        if not self._sponge_guard:
            for spos in sponges:
                await self.absorb_sponge(world, spos)
            for wpos in wet_sponges:
                if world.encoder.dimension == "minecraft:the_nether":
                    await self._dry_wet_sponge(world, wpos)
            if check_water_sponge:
                for pos, _, _ in event.changes:
                    for face in FACES:
                        nb = offset(pos, face)
                        if self._in_bounds(world, *nb) and self._idata.block(world.get_block(*nb)).name == "sponge":
                            await self.absorb_sponge(world, nb)
        if light_sources and self.queue is not None:
            for lp in light_sources:
                self._schedule_melt_around(world, lp)

    async def _on_block_loot(self, event: BlockLootEvent) -> None:
        if event.cancelled or not self._active:
            return
        blk = self._idata.block(event.previous_state)
        if blk.name not in ("bee_nest", "beehive"):
            return
        hl = blk.properties(event.previous_state).get("honey_level", 0)
        has_silk = False
        if event.tool is not None and self._silk_id >= 0:
            has_silk = dict(event.tool.enchantments).get(self._silk_id, 0) > 0
        if has_silk:
            hive_id = self.inventory.data.item_id(blk.name)
            st = ItemStack(hive_id, 1).with_block_state({"honey_level": str(hl)})
            event.stacks = (st,)
            return

        # Anger nearby bees or spawn angry defenders if mined without silk touch
        world = event.player.instance
        mob_ab = getattr(self.server, "_mob_abilities", None)
        living = self.server.service("entities") if self.server is not None else None
        if living is not None and getattr(living, "_active", True):
            px, py, pz = event.position
            found_bees = [
                e for e in tuple(living._entities.values())
                if e.instance is world and not e.dead and e.kind.name == "bee"
                and (e.position[0] - px) ** 2 + (e.position[1] - py) ** 2 + (e.position[2] - pz) ** 2 <= 256.0
            ]
            if not found_bees and len(living._entities) < living.max_entities:
                try:
                    bee = await living.spawn(world, "bee", (px + 0.5, float(py), pz + 0.5), max_health=10.0)
                    found_bees.append(bee)
                except Exception:
                    pass
            if mob_ab is not None and getattr(mob_ab, "_active", False):
                for bee in found_bees:
                    mob_ab.anger_bee(bee, event.player)

    async def _on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, p = event.player, event.inventory, event.packet
        if not isinstance(p, UseItemOn) or self.inventory.inventories.get(player) is not inv:
            return
        if (p.sequence < 0 or p.hand not in (0, 1) or not 0 <= p.face < 6 or p.border_hit
                or not self.inventory.reachable(player, p.location)):
            return
        world = player.instance
        pos = p.location
        state = world.get_block(*pos)
        blk = self._idata.block(state)
        if blk.name != "water_cauldron":
            return
        slot = 45 if p.hand == 1 else 36 + inv.selected
        item = inv.slots[slot]
        if item is None:
            return
        iname = self.inventory.data.item_name(item.item_id).removeprefix("minecraft:")
        lvl = blk.properties(state).get("level", 0)
        if lvl <= 0:
            return

        new_item: ItemStack | None = None
        if item.dyed_color is not None and (iname.startswith("leather_") or iname == "wolf_armor"):
            new_item = item.with_dyed_color(None)
        elif iname.endswith("_shulker_box"):
            new_item = ItemStack(self.inventory.data.item_id("shulker_box"), item.count, item.components)
        elif iname.endswith("_banner") and item.banner_patterns:
            new_item = item.with_banner_patterns(item.banner_patterns[:-1])
        else:
            return

        event.handled = True
        try:
            if not player.can_interact:
                return
            if lvl > 1:
                next_cauldron = blk.state(state, level=lvl - 1)
            else:
                next_cauldron = self._idata.by_name["cauldron"].default
            world.set_block(*pos, next_cauldron)
            await broadcast_changes(world, {pos: next_cauldron}, previous={pos: state})
            inv.slots[slot] = new_item
            inv.bump()
            await self.inventory.refresh_inventory(player)
            await broadcast_block_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), ("minecraft:item.bucket.empty", 8, 1.0, 1.0, 16.0))
        finally:
            await player.connection.send(BlockAck(p.sequence))

    async def _on_player_move(self, event: PlayerPositionEvent) -> None:
        if not self._active:
            return
        player = event.player
        fire = self.fire or (self.server.service("fire") if self.server is not None else None)
        if fire is None or not getattr(fire, "_active", False) or not fire.is_burning(player):
            return
        world = player.instance
        bx, by, bz = math.floor(player.position[0]), math.floor(player.position[1]), math.floor(player.position[2])
        if not self._in_bounds(world, bx, by, bz):
            return
        st = world.get_block(bx, by, bz)
        blk = self._idata.block(st)
        if blk.name != "water_cauldron":
            return
        lvl = blk.properties(st).get("level", 0)
        if lvl <= 0:
            return
        await fire.extinguish(player)
        next_st = blk.state(st, level=lvl - 1) if lvl > 1 else self._idata.by_name["cauldron"].default
        world.set_block(bx, by, bz, next_st)
        await broadcast_changes(world, {(bx, by, bz): next_st}, previous={(bx, by, bz): st})

    # ------------------------------------------------------------------ Sponge Absorption
    async def absorb_sponge(self, world, pos: tuple[int, int, int]) -> int:
        """Absorb up to 65 connected water blocks within Manhattan distance 6; returns absorbed count."""
        state = world.get_block(*pos)
        if self._idata.block(state).name != "sponge":
            return 0
        self._sponge_guard = True
        try:
            absorbed: dict[tuple[int, int, int], int] = {}
            previous: dict[tuple[int, int, int], int] = {}
            q = deque([(pos, 0)])
            seen = {pos}
            while q and len(absorbed) < 65:
                cur, dist = q.popleft()
                if dist >= 6:
                    continue
                for face in FACES:
                    nb = offset(cur, face)
                    if nb in seen or not self._in_bounds(world, *nb):
                        continue
                    seen.add(nb)
                    nst = world.get_block(*nb)
                    nblk = self._idata.block(nst)
                    if nblk.name in _WATER_SUBMERGED:
                        previous[nb] = nst
                        absorbed[nb] = 0
                        q.append((nb, dist + 1))
                        if len(absorbed) >= 65:
                            break
                    elif nblk.properties(nst).get("waterlogged") is True:
                        previous[nb] = nst
                        absorbed[nb] = nblk.state(nst, waterlogged=False)
                        q.append((nb, dist + 1))
                        if len(absorbed) >= 65:
                            break
            if not absorbed:
                return 0
            wet = self._idata.by_name["wet_sponge"].default
            previous[pos] = state
            absorbed[pos] = wet
            await self._apply_changes(world, absorbed, previous)
            await broadcast_block_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), ("minecraft:block.sponge.absorb", 8, 1.0, 1.0, 16.0))
            return len(absorbed) - 1
        finally:
            self._sponge_guard = False

    async def _dry_wet_sponge(self, world, pos: tuple[int, int, int]) -> None:
        state = world.get_block(*pos)
        if self._idata.block(state).name != "wet_sponge":
            return
        dry = self._idata.by_name["sponge"].default
        self._sponge_guard = True
        try:
            await self._apply_changes(world, {pos: dry}, {pos: state})
            await broadcast_block_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), ("minecraft:block.fire.extinguish", 8, 1.0, 1.0, 16.0))
        finally:
            self._sponge_guard = False

    # ------------------------------------------------------------------ Ice & Snow Melting
    def _schedule_melt_around(self, world, light_pos: tuple[int, int, int]) -> None:
        if self.queue is None:
            return
        lx, ly, lz = light_pos
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                for dz in range(-3, 4):
                    if abs(dx) + abs(dy) + abs(dz) > 3:
                        continue
                    px, py, pz = lx + dx, ly + dy, lz + dz
                    if not self._in_bounds(world, px, py, pz):
                        continue
                    bname = self._idata.block(world.get_block(px, py, pz)).name
                    if bname in ("ice", "snow"):
                        self.queue.set(("melt", world, (px, py, pz)), self.clock() + self.rng.uniform(0.5, 2.0))

    async def _do_melt(self, world, pos: tuple[int, int, int]) -> None:
        state = world.get_block(*pos)
        bname = self._idata.block(state).name
        if bname not in ("ice", "snow"):
            return
        has_emitter = False
        px, py, pz = pos
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                for dz in range(-3, 4):
                    if abs(dx) + abs(dy) + abs(dz) > 3:
                        continue
                    if self._in_bounds(world, px + dx, py + dy, pz + dz):
                        if self._idata.block(world.get_block(px + dx, py + dy, pz + dz)).name in _LIGHT_EMITTERS:
                            has_emitter = True
                            break
                if has_emitter:
                    break
            if has_emitter:
                break
        if not has_emitter:
            return
        if bname == "snow":
            new_state = 0
        else:
            new_state = 0 if world.encoder.dimension == "minecraft:the_nether" else self._idata.by_name["water"].default
        await self._apply_changes(world, {pos: new_state}, {pos: state})

    # ------------------------------------------------------------------ Leaf Decay
    async def _recompute_leaf_distances(self, world, seeds: list[tuple[int, int, int]]) -> None:
        if self.queue is None:
            return
        # Collect nearby non-persistent leaves within 6 blocks of edits
        region: dict[tuple[int, int, int], tuple[int, object]] = {}
        woods: deque[tuple[tuple[int, int, int], int]] = deque()
        visited = set(seeds)
        q = deque((p, 0) for p in seeds)
        while q and len(visited) < 512:
            cur, d = q.popleft()
            if d > 6:
                continue
            for face in FACES:
                nb = offset(cur, face)
                if nb in visited or not self._in_bounds(world, *nb):
                    continue
                visited.add(nb)
                st = world.get_block(*nb)
                blk = self._idata.block(st)
                if _is_wood(blk.name):
                    woods.append((nb, 0))
                    if d + 1 <= 6:
                        q.append((nb, d + 1))
                elif blk.name.endswith("_leaves") and blk.has("distance") and blk.properties(st).get("persistent") is False:
                    region[nb] = (st, blk)
                    if d + 1 <= 6:
                        q.append((nb, d + 1))
        for p in seeds:
            if self._in_bounds(world, *p):
                st = world.get_block(*p)
                blk = self._idata.block(st)
                if _is_wood(blk.name):
                    woods.append((p, 0))
                elif blk.name.endswith("_leaves") and blk.has("distance") and blk.properties(st).get("persistent") is False:
                    region[p] = (st, blk)

        if not region:
            return

        # Expand 1 layer outside region for wood blocks supporting outer leaves
        for lpos in tuple(region):
            for face in FACES:
                nb = offset(lpos, face)
                if nb not in region and self._in_bounds(world, *nb):
                    if _is_wood(self._idata.block(world.get_block(*nb)).name):
                        woods.append((nb, 0))

        dist_map: dict[tuple[int, int, int], int] = {p: 0 for p, _ in woods}
        while woods:
            cur, d = woods.popleft()
            if d >= 6:
                continue
            for face in FACES:
                nb = offset(cur, face)
                if nb in region and (nb not in dist_map or dist_map[nb] > d + 1):
                    dist_map[nb] = d + 1
                    woods.append((nb, d + 1))

        updates: dict[tuple[int, int, int], int] = {}
        previous: dict[tuple[int, int, int], int] = {}
        for lpos, (old_st, blk) in region.items():
            new_dist = min(7, dist_map.get(lpos, 7))
            new_st = blk.state(old_st, distance=new_dist)
            if new_st != old_st:
                previous[lpos] = old_st
                updates[lpos] = new_st
            if new_dist == 7:
                self.queue.set(("leaf_decay", world, lpos), self.clock() + self.rng.uniform(0.5, 2.0))
            else:
                self.queue.discard(("leaf_decay", world, lpos))

        if updates:
            await self._apply_changes(world, updates, previous)

    async def _do_leaf_decay(self, world, pos: tuple[int, int, int]) -> None:
        if not self._in_bounds(world, *pos):
            return
        state = world.get_block(*pos)
        blk = self._idata.block(state)
        if not blk.name.endswith("_leaves") or not blk.has("distance"):
            return
        props = blk.properties(state)
        if props.get("persistent") is True or props.get("distance", 1) < 7:
            return
        await self._apply_changes(world, {pos: 0}, {pos: state})
        items_svc = self._items()
        if items_svc is None or not getattr(items_svc, "_active", True):
            return
        spec = _LEAF_SAP.get(blk.name)
        if spec is None:
            return
        sap_name, sap_prob, drops_apple = spec
        origin = (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)
        try:
            if self.rng.random() < sap_prob:
                iid = self.inventory.data.item_id(sap_name)
                await items_svc.spawn(world, ItemStack(iid, 1), origin, (0.0, 0.1, 0.0))
            elif self.rng.random() < 0.02:
                iid = self.inventory.data.item_id("stick")
                await items_svc.spawn(world, ItemStack(iid, 1), origin, (0.0, 0.1, 0.0))
            if drops_apple and self.rng.random() < 0.005:
                iid = self.inventory.data.item_id("apple")
                await items_svc.spawn(world, ItemStack(iid, 1), origin, (0.0, 0.1, 0.0))
        except Exception:
            pass

    # ------------------------------------------------------------------ Extended Plant / Crystal / Dripstone Growth
    async def step_block(self, world, pos: tuple[int, int, int]) -> bool:
        """Advance natural world-cycle growth/spreading at `pos` once; returns True if block state changed."""
        if not self._active or not self._in_bounds(world, *pos):
            return False
        state = world.get_block(*pos)
        blk = self._idata.block(state)
        bname = blk.name
        x, y, z = pos

        if bname not in _EXTENDED_GROWTH_BLOCKS:
            self._growth_tracked.pop((world, pos), None)
            return False

        changed = False
        if bname in SAPLING_BLOCKS:
            props = blk.properties(state)
            if "stage" in props and props["stage"] == 0:
                new_st = blk.state(state, stage=1)
                changed = await self._apply_changes(world, {pos: new_st}, {pos: state})
            else:
                e = world.encoder
                tree = grow_tree_changes(lambda p: world.get_block(*p) if self._in_bounds(world, *p) else 0, pos, bname, self.rng, min_y=e.min_y, max_y=e.min_y + e.height - 1)
                if tree:
                    expected = {tp: world.get_block(*tp) for tp in tree}
                    changed = await self._apply_changes(world, tree, expected)
            self._schedule_growth(world, pos)
            return changed

        if bname in ("grass_block", "mycelium"):
            above = (x, y + 1, z)
            if self._in_bounds(world, *above):
                ast = world.get_block(*above)
                ablk = self._idata.block(ast)
                if ablk.name != "air" and (ablk.name in _WATER_SUBMERGED or ablk.name == "lava"):
                    dirt = self._idata.by_name["dirt"].default
                    await self._apply_changes(world, {pos: dirt}, {pos: state})
                    return True
            dirt_st = self._idata.by_name["dirt"].default
            target_st = blk.default
            updates: dict[tuple[int, int, int], int] = {}
            prevs: dict[tuple[int, int, int], int] = {}
            for _ in range(4):
                tx = x + self.rng.randint(-1, 1)
                ty = y + self.rng.randint(-3, 1)
                tz = z + self.rng.randint(-1, 1)
                tp = (tx, ty, tz)
                ap = (tx, ty + 1, tz)
                if self._in_bounds(world, *ap) and world.get_block(*tp) == dirt_st and world.get_block(*ap) in AIR_STATES:
                    prevs[tp] = dirt_st
                    updates[tp] = target_st
            if updates:
                changed = await self._apply_changes(world, updates, prevs)
            self._schedule_growth(world, pos)
            return changed

        if bname == "bamboo_sapling":
            above = (x, y + 1, z)
            if self._in_bounds(world, *above) and world.get_block(*above) in AIR_STATES:
                bam = self._idata.by_name["bamboo"].state(age=0, leaves="small", stage=0)
                changed = await self._apply_changes(world, {pos: bam, above: bam}, {pos: state, above: 0})
            self._schedule_growth(world, pos)
            return changed

        if bname == "bamboo":
            top_y = y
            while top_y - y < 16 and self._idata.block(world.get_block(x, top_y + 1, z)).name == "bamboo":
                top_y += 1
            above = (x, top_y + 1, z)
            if top_y - y < 15 and self._in_bounds(world, *above) and world.get_block(*above) in AIR_STATES:
                bam = self._idata.by_name["bamboo"].state(age=1, leaves="large", stage=1)
                changed = await self._apply_changes(world, {above: bam}, {above: 0})
            self._schedule_growth(world, pos)
            return changed

        if bname == "kelp":
            age = blk.properties(state).get("age", 25)
            above = (x, y + 1, z)
            if age < 25 and self._in_bounds(world, *above) and self._idata.block(world.get_block(*above)).name == "water":
                kelp_top = blk.state(state, age=min(25, age + 1))
                kelp_stem = self._idata.by_name["kelp_plant"].default
                changed = await self._apply_changes(world, {pos: kelp_stem, above: kelp_top}, {pos: state, above: world.get_block(*above)})
            self._schedule_growth(world, pos)
            return changed

        if bname == "cactus":
            h = 1
            while y - h >= world.encoder.min_y and self._idata.block(world.get_block(x, y - h, z)).name == "cactus":
                h += 1
            above = (x, y + 1, z)
            if h < 3 and self._in_bounds(world, *above) and world.get_block(*above) in AIR_STATES:
                if all(world.get_block(x + dx, y + 1, z + dz) in AIR_STATES for _, (dx, _, dz) in _HORIZ_FACES):
                    cac = self._idata.by_name["cactus"].default
                    changed = await self._apply_changes(world, {above: cac}, {above: 0})
            self._schedule_growth(world, pos)
            return changed

        if bname in ("vine", "weeping_vines", "cave_vines"):
            below = (x, y - 1, z)
            if self._in_bounds(world, *below) and world.get_block(*below) in AIR_STATES:
                if bname == "cave_vines":
                    plant = self._idata.by_name["cave_vines_plant"].state(berries=bool(blk.properties(state).get("berries")))
                    tip = blk.state(state, age=min(25, blk.properties(state).get("age", 0) + 1), berries=(self.rng.randrange(9) == 0))
                    changed = await self._apply_changes(world, {pos: plant, below: tip}, {pos: state, below: 0})
                elif bname == "weeping_vines":
                    age = blk.properties(state).get("age", 25)
                    if age < 25:
                        changed = await self._apply_changes(world, {pos: self._idata.by_name["weeping_vines_plant"].default, below: blk.state(state, age=age + 1)}, {pos: state, below: 0})
                else:
                    changed = await self._apply_changes(world, {below: state}, {below: 0})
            self._schedule_growth(world, pos)
            return changed

        if bname == "twisting_vines":
            above = (x, y + 1, z)
            age = blk.properties(state).get("age", 25)
            if age < 25 and self._in_bounds(world, *above) and world.get_block(*above) in AIR_STATES:
                changed = await self._apply_changes(world, {pos: self._idata.by_name["twisting_vines_plant"].default, above: blk.state(state, age=age + 1)}, {pos: state, above: 0})
            self._schedule_growth(world, pos)
            return changed

        if bname == "sweet_berry_bush":
            age = blk.properties(state).get("age", 3)
            if age < 3:
                new_st = blk.state(state, age=age + 1)
                changed = await self._apply_changes(world, {pos: new_st}, {pos: state})
            self._schedule_growth(world, pos)
            return changed

        if bname == "chorus_flower":
            age = blk.properties(state).get("age", 5)
            above = (x, y + 1, z)
            if age < 5 and self._in_bounds(world, *above) and world.get_block(*above) in AIR_STATES:
                cp = self._idata.by_name["chorus_plant"].state(down=True, up=True)
                cf = blk.state(state, age=age + 1)
                changed = await self._apply_changes(world, {pos: cp, above: cf}, {pos: state, above: 0})
            self._schedule_growth(world, pos)
            return changed

        if bname == "budding_amethyst":
            dirs = (("down", (0, -1, 0)), ("up", (0, 1, 0)), *_HORIZ_FACES)
            f_name, (dx, dy, dz) = self.rng.choice(dirs)
            nb = (x + dx, y + dy, z + dz)
            if self._in_bounds(world, *nb):
                nst = world.get_block(*nb)
                nblk = self._idata.block(nst)
                if nblk.name in ("air", "water"):
                    sm = self._idata.by_name[_AMETHYST_STAGES[0]]
                    nxt = sm.state(facing=f_name, waterlogged=(nblk.name == "water"))
                    changed = await self._apply_changes(world, {nb: nxt}, {nb: nst})
                elif nblk.name in _AMETHYST_STAGES[:3]:
                    idx = _AMETHYST_STAGES.index(nblk.name)
                    if nblk.properties(nst).get("facing") == f_name:
                        nbt = self._idata.by_name[_AMETHYST_STAGES[idx + 1]]
                        nxt = nbt.state(facing=f_name, waterlogged=bool(nblk.properties(nst).get("waterlogged")))
                        changed = await self._apply_changes(world, {nb: nxt}, {nb: nst})
            self._schedule_growth(world, pos)
            return changed

        if bname == "pointed_dripstone":
            props = blk.properties(state)
            if props.get("vertical_direction") == "down" and props.get("thickness") == "tip":
                # Locate dripstone_block + fluid above tip
                scan_y = y + 1
                while scan_y < world.encoder.min_y + world.encoder.height and self._idata.block(world.get_block(x, scan_y, z)).name == "pointed_dripstone":
                    scan_y += 1
                if self._in_bounds(world, x, scan_y + 1, z) and self._idata.block(world.get_block(x, scan_y, z)).name == "dripstone_block":
                    fluid_name = self._idata.block(world.get_block(x, scan_y + 1, z)).name
                    if fluid_name in ("water", "lava"):
                        # 1. Fill cauldron up to 10 blocks below
                        for cy in range(y - 1, max(world.encoder.min_y, y - 11), -1):
                            cst = world.get_block(x, cy, z)
                            cblk = self._idata.block(cst)
                            if cblk.name == "cauldron":
                                fill = self._idata.by_name["water_cauldron"].state(level=1) if fluid_name == "water" else self._idata.by_name["lava_cauldron"].default
                                changed = await self._apply_changes(world, {(x, cy, z): fill}, {(x, cy, z): cst})
                                break
                            if cblk.name == "water_cauldron" and fluid_name == "water":
                                clvl = cblk.properties(cst).get("level", 3)
                                if clvl < 3:
                                    changed = await self._apply_changes(world, {(x, cy, z): cblk.state(cst, level=clvl + 1)}, {(x, cy, z): cst})
                                break
                            if cst != 0:
                                break
                        # 2. Grow tip down 1 block occasionally if water above
                        below = (x, y - 1, z)
                        if not changed and fluid_name == "water" and self._in_bounds(world, *below) and world.get_block(*below) in AIR_STATES:
                            if self.rng.randrange(4) == 0:
                                frustum = blk.state(state, thickness="frustum")
                                tip = blk.state(state, thickness="tip")
                                changed = await self._apply_changes(world, {pos: frustum, below: tip}, {pos: state, below: 0})
            self._schedule_growth(world, pos)
            return changed

        return False
