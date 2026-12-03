"""Opt-in lazy block fire physics: directional attachment, burn-out, rain extinguish, spread & lava ignition."""
from __future__ import annotations

import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import BlocksChangedEvent
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import FACES, offset

_SOUL_BASES = frozenset(("soul_sand", "soul_soil"))
_ETERNAL_BASES = frozenset(("netherrack", "magma_block"))

_NON_FLAMMABLE_PREFIXES = ("crimson_", "warped_", "petrified_", "iron_", "stone_", "copper_", "nether_brick_")

_WOOD_PLANK_SUFFIXES = (
    "_planks", "_slab", "_stairs", "_fence", "_fence_gate", "_sign", "_hanging_sign", "_door", "_trapdoor",
)

_HIGH_PLANT_NAMES = frozenset((
    "tall_grass", "short_grass", "fern", "large_fern", "dead_bush", "sweet_berry_bush",
    "bamboo", "bamboo_sapling", "scaffolding", "hanging_roots", "azalea", "flowering_azalea",
    "moss_block", "pale_moss_block", "dandelion", "poppy", "blue_orchid", "allium",
    "azure_bluet", "oxeye_daisy", "cornflower", "lily_of_the_valley", "sunflower",
    "lilac", "rose_bush", "peony", "pink_petals", "wildflowers", "leaf_litter",
    "short_dry_grass", "tall_dry_grass", "bush", "firefly_bush",
))

_MID_WOOD_BLOCKS = frozenset((
    "chiseled_bookshelf", "lectern", "composter", "beehive", "bee_nest", "barrel",
    "crafting_table", "note_block", "jukebox", "loom", "cartography_table",
    "fletching_table", "smithing_table", "bamboo_block", "stripped_bamboo_block",
    "bamboo_mosaic", "bamboo_mosaic_slab", "bamboo_mosaic_stairs",
))

_DIRS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("north", (0, 0, -1)),
    ("south", (0, 0, 1)),
    ("west", (-1, 0, 0)),
    ("east", (1, 0, 0)),
    ("up", (0, 1, 0)),
)


def _flammability(name: str) -> tuple[int, int]:
    """Return (encouragement, burn_chance) for a block name, or (0, 0)."""
    if not name or name in ("air", "cave_air", "void_air", "water", "lava", "fire", "soul_fire"):
        return (0, 0)
    if name.startswith(_NON_FLAMMABLE_PREFIXES):
        return (0, 0)
    if name == "bookshelf":
        return (30, 20)
    if name == "tnt":
        return (15, 100)
    if name == "vine":
        return (15, 100)
    if name == "coal_block":
        return (5, 5)
    if name == "dried_kelp_block":
        return (30, 60)
    if name == "target":
        return (15, 20)
    if name == "hay_block":
        return (60, 20)
    if name.endswith("_leaves"):
        return (30, 60)
    if name.endswith("_wool"):
        return (30, 60)
    if name.endswith("_carpet") or name in ("moss_carpet", "pale_moss_carpet"):
        return (60, 20)
    if name.endswith("_bed"):
        return (15, 30)
    if name.endswith("_tulip") or name in _HIGH_PLANT_NAMES:
        return (60, 100)
    if name.endswith(("_log", "_wood")):
        return (5, 5)
    if name in _MID_WOOD_BLOCKS:
        return (5, 20)
    if name.endswith(_WOOD_PLANK_SUFFIXES):
        # Exclude stone/mineral/brick slabs/stairs/walls
        mineral_tokens = (
            "stone", "cobble", "brick", "granite", "diorite", "andesite", "deepslate",
            "tuff", "quartz", "prismarine", "purpur", "sandstone", "basalt", "blackstone",
            "mud", "resin", "smooth_", "cut_", "polished_", "waxed_",
        )
        if not any(tok in name for tok in mineral_tokens):
            return (5, 20)
    return (0, 0)


class FirePhysicsModule:
    """Lazy DeadlineQueue-driven block fire spread, burn-out, rain extinguish & lava ignition."""

    def __init__(
        self,
        *,
        precipitation=None,
        tnt=None,
        nether_portals=None,
        max_pending: int = 2048,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
    ) -> None:
        self.precipitation = precipitation
        self.tnt = tnt
        self.nether_portals = nether_portals
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.queue = DeadlineQueue(
            self._tick_fire, capacity=max_pending, fanout=8, auto=auto_tick, clock=clock
        )
        self._context = None
        self.server = None
        self._active = False
        self.interactions = None
        self._fire_block = None
        self._fire_states: frozenset[int] = frozenset()
        self._soul_fire_default = 0
        self._flammable_cache: dict[str, tuple[int, int]] = {}

    def setup(self, context) -> None:
        server = context.server
        if self._active or server.has_service("fire_physics") or hasattr(server, "_fire_physics"):
            raise ValueError("only one fire_physics module may be installed")
        self._context = context
        self.server = server
        self._active = True
        self.interactions = interaction_data()
        self._fire_block = self.interactions.by_name["fire"]
        self._fire_states = frozenset(range(self._fire_block.minimum, self._fire_block.maximum + 1))
        self._soul_fire_default = self.interactions.by_name["soul_fire"].default

        server._fire_physics = self
        context.provide("fire_physics", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.on(BlocksChangedEvent, self.on_blocks)

    def _clear(self) -> None:
        self._active = False
        if self.server is not None and getattr(self.server, "_fire_physics", None) is self:
            delattr(self.server, "_fire_physics")
        self.server = None
        self._context = None

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.queue.pending):
            if key[0] is instance or (len(key) >= 2 and key[1] is instance):
                self.queue.discard(key)

    def _flam(self, name: str) -> tuple[int, int]:
        cached = self._flammable_cache.get(name)
        if cached is None:
            cached = _flammability(name)
            self._flammable_cache[name] = cached
        return cached

    @staticmethod
    def _inside(world, pos: tuple[int, int, int]) -> bool:
        e = world.encoder
        x, y, z = pos
        return abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height

    def _is_eternal(self, world, pos: tuple[int, int, int]) -> bool:
        x, y, z = pos
        if y - 1 < world.encoder.min_y:
            return False
        below_name = self.interactions.block(world.get_block(x, y - 1, z)).name
        if below_name in _ETERNAL_BASES:
            return True
        return below_name == "bedrock" and world.encoder.dimension == "minecraft:the_end"

    def is_flammable_state(self, state: int) -> bool:
        return state != 0 and self._flam(self.interactions.block(state).name)[0] > 0

    def has_support(self, world, pos: tuple[int, int, int]) -> bool:
        x, y, z = pos
        e = world.encoder
        if y - 1 >= e.min_y:
            below = world.get_block(x, y - 1, z)
            if self.interactions.supports(below, 1):
                return True
        for _, (dx, dy, dz) in _DIRS:
            npos = (x + dx, y + dy, z + dz)
            if self._inside(world, npos):
                st = world.get_block(*npos)
                if st != 0 and self._flam(self.interactions.block(st).name)[0] > 0:
                    return True
        return False

    def compute_fire_state(self, world, pos: tuple[int, int, int], *, age: int = 0) -> int:
        """Compute valid fire/soul_fire block state with directional faces, or 0 if unsupported."""
        if not self._inside(world, pos):
            return 0
        x, y, z = pos
        e = world.encoder
        below = world.get_block(x, y - 1, z) if y - 1 >= e.min_y else 0
        below_name = self.interactions.block(below).name
        if below_name in _SOUL_BASES:
            return self._soul_fire_default
        age = max(0, min(15, int(age)))
        if self.interactions.supports(below, 1):
            return self._fire_block.state(age=age, north=False, south=False, east=False, west=False, up=False)
        flags: dict[str, bool] = {}
        any_flammable = False
        for prop, (dx, dy, dz) in _DIRS:
            npos = (x + dx, y + dy, z + dz)
            is_f = False
            if self._inside(world, npos):
                st = world.get_block(*npos)
                if st != 0 and self._flam(self.interactions.block(st).name)[0] > 0:
                    is_f = True
                    any_flammable = True
            flags[prop] = is_f
        if not any_flammable:
            return 0
        return self._fire_block.state(age=age, **flags)

    def _max_encouragement(self, world, pos: tuple[int, int, int]) -> int:
        x, y, z = pos
        best = 0
        for dx, dy, dz in FACES:
            npos = (x + dx, y + dy, z + dz)
            if self._inside(world, npos):
                st = world.get_block(*npos)
                if st != 0:
                    enc, _ = self._flam(self.interactions.block(st).name)
                    if enc > best:
                        best = enc
        return best

    def _raining_around(self, world, pos: tuple[int, int, int]) -> bool:
        if self.precipitation is None or not getattr(self.precipitation, "_active", False):
            return False
        x, y, z = pos
        for ox, oz in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            if self.precipitation.raining_at(world, (x + ox, y, z + oz)):
                return True
        return False

    def _schedule_key(self, key, delay: float) -> None:
        if not self._active:
            return
        try:
            self.queue.set(key, self.clock() + delay)
        except RuntimeError:
            pass

    def schedule_fire(self, world, pos: tuple[int, int, int], delay: float | None = None) -> None:
        """Queue a fire cell tick explicitly or with randomized vanilla jitter."""
        if not self._active or not self._inside(world, pos):
            return
        d = (1.5 + self.rng.random() * 0.5) if delay is None else max(0.05, float(delay))
        self._schedule_key(("fire", world, pos), d)

    def on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        world = event.instance
        for pos, _old, new in event.changes:
            if not self._inside(world, pos):
                continue
            bname = self.interactions.block(new).name
            if bname == "fire":
                self.schedule_fire(world, pos)
            elif bname == "soul_fire":
                self._schedule_key(("fire", world, pos), 0.05)
            elif bname == "lava":
                self._schedule_key(("lava", world, pos), 1.0 + self.rng.random() * 1.5)
            for dx, dy, dz in FACES:
                npos = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                if self._inside(world, npos):
                    nst = world.get_block(*npos)
                    nb = self.interactions.block(nst).name
                    if nb in ("fire", "soul_fire"):
                        self._schedule_key(("fire", world, npos), 0.05)

    async def _apply_block(self, world, pos: tuple[int, int, int], expected_state: int, new_state: int) -> bool:
        if new_state == expected_state:
            return True
        if not world.set_blocks(((*pos, new_state, False),), expected={pos: expected_state}):
            return False
        if self.server is not None and self.server.events.has(BlocksChangedEvent):
            await self.server.events.emit(BlocksChangedEvent(world, ((pos, expected_state, new_state),)))
        await broadcast_changes(world, {pos: new_state}, previous={pos: expected_state})
        return True

    async def _tick_lava(self, world, pos: tuple[int, int, int]) -> None:
        if not self._inside(world, pos):
            return
        if self.interactions.block(world.get_block(*pos)).name != "lava":
            return
        if not self._within_spread_radius(world, pos):
            return
        checks = self.rng.randint(1, 3)
        x, y, z = pos
        for _ in range(checks):
            tx = x + self.rng.randint(-1, 1)
            ty = y + self.rng.randint(1, 2)
            tz = z + self.rng.randint(-1, 1)
            tpos = (tx, ty, tz)
            if not self._inside(world, tpos):
                continue
            if world.get_block(tx, ty, tz) != 0:
                continue
            if self._max_encouragement(world, tpos) > 0:
                fstate = self.compute_fire_state(world, tpos, age=0)
                if fstate != 0:
                    await self._apply_block(world, tpos, 0, fstate)
                    self.schedule_fire(world, tpos)
                break

    def _within_spread_radius(self, world, pos: tuple[int, int, int]) -> bool:
        radius = world_game_rule(world, "fire_spread_radius_around_player", 128)
        if radius == 0:
            return False
        if radius < 0:
            return True
        r2 = float(radius) * float(radius)
        px, _, pz = pos
        return any(
            (p.position[0] - px) ** 2 + (p.position[2] - pz) ** 2 <= r2
            for p in world.players
            if p.instance is world
        )

    async def _tick_fire(self, key: tuple) -> None:
        if not self._active:
            return
        kind = key[0]
        world, pos = key[1], key[2]
        if self.server is None or self.server.instances.get(world.name) is not world:
            return
        if kind == "lava":
            await self._tick_lava(world, pos)
            return

        if not self._inside(world, pos):
            return
        state = world.get_block(*pos)
        if state == self._soul_fire_default:
            below = world.get_block(pos[0], pos[1] - 1, pos[2]) if pos[1] - 1 >= world.encoder.min_y else 0
            if self.interactions.block(below).name not in _SOUL_BASES:
                await self._apply_block(world, pos, state, 0)
            return
        if state not in self._fire_states:
            return

        props = self._fire_block.properties(state)
        age = props["age"]
        expected_state = self.compute_fire_state(world, pos, age=age)
        if expected_state == 0:
            await self._apply_block(world, pos, state, 0)
            return
        if expected_state != state:
            if await self._apply_block(world, pos, state, expected_state):
                state = expected_state

        eternal = self._is_eternal(world, pos)
        raining = self._raining_around(world, pos)
        if raining and self.rng.random() < (0.2 + age * 0.05):
            if await self._apply_block(world, pos, state, 0):
                await broadcast_block_sound(world, pos, ("minecraft:block.fire.extinguish", 8, 1.0, 1.0, 16.0))
            return

        difficulty = getattr(self.server.service("vitals"), "difficulty", 2)
        can_spread = self._within_spread_radius(world, pos)
        if can_spread:
            # Consume adjacent flammable blocks
            rain_reduce = 50 if raining else 0
            for dx, dy, dz in FACES:
                npos = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                if not self._inside(world, npos):
                    continue
                nst = world.get_block(*npos)
                if nst == 0:
                    continue
                bname = self.interactions.block(nst).name
                _, burn = self._flam(bname)
                if burn <= 0:
                    continue
                thresh = (250 if dy != 0 else 300) - rain_reduce
                if self.rng.randrange(max(1, thresh)) < burn:
                    tnt_svc = self.tnt if self.tnt is not None else getattr(self.server, "_tnt", None)
                    if bname == "tnt" and tnt_svc is not None and tnt_svc._active:
                        await tnt_svc.prime(world, npos)
                    else:
                        if not raining and self.rng.randrange(age + 10) < 5:
                            new_age = min(15, age + self.rng.randrange(5) // 4)
                            repl = self.compute_fire_state(world, npos, age=new_age)
                        else:
                            repl = 0
                        if await self._apply_block(world, npos, nst, repl) and repl != 0:
                            self.schedule_fire(world, npos)

            # Spread into 3x6x3 neighborhood
            px, py, pz = pos
            for dy in range(-1, 5):
                for dx in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        if dx == 0 and dy == 0 and dz == 0:
                            continue
                        tpos = (px + dx, py + dy, pz + dz)
                        if not self._inside(world, tpos):
                            continue
                        if world.get_block(*tpos) != 0:
                            continue
                        enc = self._max_encouragement(world, tpos)
                        if enc <= 0:
                            continue
                        mult = 100 + (dy - 1) * 50 if dy > 1 else 100
                        chance = (enc + 40 + difficulty * 7) // (age + 30)
                        if chance > 0 and self.rng.randrange(mult) <= chance and not self._raining_around(world, tpos):
                            portals = self.nether_portals if self.nether_portals is not None else getattr(self.server, "_nether_portals", None)
                            if portals is not None and portals._owned(world):
                                if await portals.activate(world, tpos) is not None:
                                    continue
                            new_age = min(15, age + self.rng.randrange(5) // 4)
                            fstate = self.compute_fire_state(world, tpos, age=new_age)
                            if fstate != 0 and await self._apply_block(world, tpos, 0, fstate):
                                self.schedule_fire(world, tpos)

        state = world.get_block(*pos)
        if state not in self._fire_states:
            return
        max_enc = self._max_encouragement(world, pos)
        if not eternal:
            below_st = world.get_block(pos[0], pos[1] - 1, pos[2]) if pos[1] - 1 >= world.encoder.min_y else 0
            below_flammable = self._flam(self.interactions.block(below_st).name)[0] > 0
            supports_floor = below_st != 0 and self.interactions.supports(below_st, 1)
            if max_enc == 0 and (not supports_floor or age > 3):
                await self._apply_block(world, pos, state, 0)
                return
            if age == 15 and not below_flammable and self.rng.randrange(4) == 0:
                await self._apply_block(world, pos, state, 0)
                return
            next_age = min(15, age + self.rng.randrange(0, 4))
            if next_age != age:
                next_state = self._fire_block.state(state, age=next_age)
                await self._apply_block(world, pos, state, next_state)
            self.schedule_fire(world, pos)
        elif can_spread and max_enc > 0:
            self.schedule_fire(world, pos)

    async def ignite_radius(self, world, center: tuple[int, int, int], *, radius: int = 3, chance: float = 0.33) -> int:
        """Scatter fire around explosion/ignition sites on valid supports."""
        if not self._active or self.server is None or self.server.instances.get(world.name) is not world:
            return 0
        cx, cy, cz = center
        placed = 0
        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                for dz in range(-radius, radius + 1):
                    if dx * dx + dy * dy + dz * dz > radius * radius:
                        continue
                    pos = (cx + dx, cy + dy, cz + dz)
                    if not self._inside(world, pos) or world.get_block(*pos) != 0:
                        continue
                    if self.rng.random() >= chance:
                        continue
                    fstate = self.compute_fire_state(world, pos, age=0)
                    if fstate != 0 and await self._apply_block(world, pos, 0, fstate):
                        self.schedule_fire(world, pos)
                        placed += 1
        return placed

    async def step(self) -> int:
        return await self.queue.step()

    async def close(self) -> None:
        self._active = False
        await self.queue.close()
        self._flammable_cache.clear()
