"""Vanilla 26.1 biome wildlife, bee nests, fish, aquatic creatures, bats, and Nether/End spawning."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import math
import random

from ..events import (
    EntityDeathEvent, GameRulesChangedEvent, NaturalSpawnEvent, PlayerGameModeChangedEvent,
    PlayerLeaveEvent, PlayerViewEvent, PlayerWorldResetEvent,
)
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..log import get_logger
from ..world.item_physics import ItemPhysics
from ..world.landscape import LandscapeGenerator
from ..world.spawning import monster_brightness, monster_light_limits, monster_light_roll
from ..world.weather_climate import WORLD_SURFACE, column_height
from .entities import living_entity_types

_DIMENSIONS = frozenset(("minecraft:overworld", "minecraft:overworld_caves", "minecraft:the_nether", "minecraft:the_end"))

_LAND_BIOMES: dict[str, tuple[tuple[int, str, int, int], ...]] = {
    "minecraft:plains": ((10, "horse", 2, 4), (12, "donkey", 1, 2)),
    "minecraft:flower_forest": ((10, "rabbit", 2, 3), (15, "bee", 1, 2)),
    "minecraft:meadow": ((6, "donkey", 1, 2), (14, "rabbit", 2, 4), (18, "bee", 1, 2)),
    "minecraft:cherry_grove": ((10, "rabbit", 2, 3), (15, "bee", 1, 2)),
    "minecraft:forest": ((10, "wolf", 2, 4),),
    "minecraft:dark_forest": ((10, "wolf", 2, 4),),
    "minecraft:taiga": ((10, "wolf", 2, 4), (18, "fox", 2, 4), (24, "rabbit", 2, 3)),
    "minecraft:snowy_plains": ((12, "rabbit", 2, 3), (16, "polar_bear", 1, 2)),
    "minecraft:desert": ((10, "rabbit", 2, 3),),
    "minecraft:savanna": ((4, "horse", 2, 4), (6, "donkey", 1, 1), (16, "armadillo", 2, 3), (24, "llama", 2, 4)),
    "minecraft:badlands": ((10, "armadillo", 1, 2),),
    "minecraft:swamp": ((10, "frog", 2, 4),),
    "minecraft:beach": ((10, "turtle", 2, 4),),
    "minecraft:stony_peaks": ((10, "goat", 1, 3),),
    "minecraft:jungle": ((18, "parrot", 1, 2), (26, "panda", 1, 2), (30, "ocelot", 1, 2)),
}

_WATER_AMBIENT_BIOMES: dict[str, tuple[tuple[int, str, int, int], ...]] = {
    "minecraft:river": ((10, "salmon", 2, 5),),
    "minecraft:ocean": ((12, "cod", 3, 6), (15, "salmon", 2, 4)),
    "minecraft:cold_ocean": ((12, "cod", 3, 6), (24, "salmon", 2, 5)),
    "minecraft:warm_ocean": ((25, "tropical_fish", 4, 8), (35, "pufferfish", 1, 3), (42, "cod", 3, 5)),
    "minecraft:swamp": ((6, "cod", 1, 3), (14, "tadpole", 2, 4)),
}

_WATER_CREATURE_BIOMES: dict[str, tuple[tuple[int, str, int, int], ...]] = {
    "minecraft:river": ((10, "squid", 1, 3),),
    "minecraft:ocean": ((8, "squid", 1, 4), (13, "dolphin", 1, 2)),
    "minecraft:cold_ocean": ((8, "squid", 1, 4), (13, "dolphin", 1, 2)),
    "minecraft:warm_ocean": ((8, "squid", 1, 2), (16, "dolphin", 1, 2)),
}

_NETHER_BIOMES: dict[str, tuple[tuple[int, str, int, int], ...]] = {
    "minecraft:nether_wastes": ((40, "zombified_piglin", 2, 4), (55, "piglin", 2, 3), (65, "ghast", 1, 1), (72, "magma_cube", 1, 2), (75, "enderman", 1, 1)),
    "minecraft:crimson_forest": ((25, "zombified_piglin", 2, 4), (45, "piglin", 2, 3), (65, "hoglin", 1, 3)),
    "minecraft:warped_forest": ((45, "enderman", 2, 4), (60, "strider", 1, 2)),
    "minecraft:soul_sand_valley": ((35, "skeleton", 2, 3), (55, "ghast", 1, 1), (62, "enderman", 1, 2)),
    "minecraft:basalt_deltas": ((45, "magma_cube", 2, 4), (60, "ghast", 1, 1), (70, "strider", 1, 2)),
}

_OVERWORLD_EXTRA_HOSTILE: dict[str, tuple[tuple[int, str, int, int], ...]] = {
    "minecraft:desert": ((50, "husk", 1, 3), (85, "spider", 1, 2), (92, "enderman", 1, 2), (96, "witch", 1, 1)),
    "minecraft:snowy_plains": ((50, "stray", 1, 3), (85, "spider", 1, 2), (92, "enderman", 1, 2), (96, "witch", 1, 1)),
    "minecraft:swamp": ((35, "bogged", 1, 2), (55, "slime", 1, 2), (85, "spider", 1, 2), (92, "enderman", 1, 2), (97, "witch", 1, 1)),
}
_DEFAULT_OVERWORLD_EXTRA = ((60, "spider", 1, 2), (72, "enderman", 1, 2), (76, "witch", 1, 1))

_NEST_FRONT = {"north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}
_NEST_CHECKED = 1
_PACK_CHECKED = 2
_LAND_SPECIES = frozenset((
    "horse", "donkey", "mule", "wolf", "fox", "rabbit", "polar_bear", "armadillo",
    "llama", "frog", "turtle", "goat", "parrot", "panda", "ocelot", "bee",
))
_WATER_AMBIENT_SPECIES = frozenset(("cod", "salmon", "tropical_fish", "pufferfish", "tadpole"))
_WATER_CREATURE_SPECIES = frozenset(("squid", "dolphin"))
_UNDERGROUND_WATER_SPECIES = frozenset(("glow_squid", "axolotl"))
_AMBIENT_SPECIES = frozenset(("bat",))
_MONSTER_SPECIES = frozenset((
    "spider", "enderman", "witch", "husk", "stray", "bogged", "slime", "drowned",
    "zombified_piglin", "piglin", "hoglin", "ghast", "magma_cube", "strider", "skeleton",
))

_LAND_FLOORS = frozenset((
    "grass_block", "snowy_grass_block", "podzol", "sand", "red_sand", "terracotta",
    "orange_terracotta", "yellow_terracotta", "mud", "stone", "snow_block", "gravel",
    "dirt", "mycelium", "moss_block",
))
_FLOWER_BLOCKS = frozenset((
    "poppy", "dandelion", "allium", "cornflower", "oxeye_daisy", "azure_bluet",
    "lily_of_the_valley", "blue_orchid", "pink_petals", "wildflowers",
))

_SPECIES_HP = {
    "horse": 22.0, "donkey": 22.0, "wolf": 8.0, "fox": 10.0, "rabbit": 3.0,
    "polar_bear": 30.0, "armadillo": 12.0, "llama": 22.0, "trader_llama": 22.0,
    "frog": 10.0, "turtle": 30.0, "goat": 10.0, "parrot": 6.0, "panda": 20.0,
    "ocelot": 10.0, "bee": 10.0, "cod": 3.0, "salmon": 3.0, "tropical_fish": 3.0,
    "pufferfish": 3.0, "tadpole": 6.0, "squid": 10.0, "glow_squid": 10.0,
    "dolphin": 10.0, "axolotl": 14.0, "bat": 6.0, "spider": 16.0, "enderman": 40.0,
    "witch": 26.0, "husk": 20.0, "stray": 20.0, "bogged": 16.0, "slime": 16.0,
    "drowned": 20.0, "zombified_piglin": 20.0, "piglin": 16.0, "hoglin": 40.0,
    "ghast": 10.0, "magma_cube": 16.0, "strider": 20.0, "skeleton": 20.0,
    "wandering_trader": 20.0,
}


def _weighted_pick(entries: tuple[tuple[int, str, int, int], ...], rng: random.Random):
    draw = rng.randrange(entries[-1][0])
    for stop, kind, lo, hi in entries:
        if draw < stop:
            return kind, lo, hi
    return entries[0][1], entries[0][2], entries[0][3]


class WildlifeSpawningModule:
    """Natural 26.1 biome spawning for wildlife, bees, fish, squids, bats & Nether/End mobs."""

    def __init__(
        self,
        entities,
        *instances,
        lighting=None,
        activate=None,
        vitals=None,
        max_land: int = 28,
        max_water_ambient: int = 24,
        max_water_creature: int = 8,
        max_underground_water: int = 6,
        max_ambient: int = 10,
        max_monsters: int = 16,
        radius: int = 56,
        interval: float = 1.5,
        auto_tick: bool = True,
        random_source=None,
    ) -> None:
        self.entities = entities
        self.lighting = lighting
        self.activate = activate
        self.vitals = vitals
        self.max_land = max_land
        self.max_water_ambient = max_water_ambient
        self.max_water_creature = max_water_creature
        self.max_underground_water = max_underground_water
        self.max_ambient = max_ambient
        self.max_monsters = max_monsters
        self.radius = radius
        self.interval = float(interval)
        self.auto_tick = bool(auto_tick)
        self.random = random_source if random_source is not None else random.Random()

        self._requested = instances
        self._selected: set[str] = set()
        self._owned: set[object] = set()
        self._visited: OrderedDict[tuple[str, int, int], int] = OrderedDict()
        self._active = False
        self._ticking = False
        self._worker = None
        self._context = None
        self._wake = asyncio.Event()
        self.worker_error: str | None = None
        self._data = None
        self._collision = None
        self._kinds = None
        self._light_limits = {}
        self._water_id = -1
        self._lava_id = -1
        self._land_floor_ids: frozenset[int] = frozenset()

    def setup(self, context) -> None:
        if self._active or not self.entities._active or self.entities.server is not context.server:
            raise ValueError("install matching LivingEntitiesModule first")
        self._data = interaction_data()
        b = self._data.by_name
        self._water_id = b["water"].default
        self._lava_id = b["lava"].default
        self._land_floor_ids = frozenset(b[n].default for n in _LAND_FLOORS if n in b)
        self._collision = ItemPhysics()
        self._kinds = living_entity_types()

        worlds = self._requested or tuple(
            w for w in context.server.instances.values() if w.encoder.dimension in _DIMENSIONS
        )
        for world in worlds:
            inst = context.server.instances[world] if isinstance(world, str) else world
            if inst.encoder.dimension in _DIMENSIONS:
                if inst.encoder.dimension in ("minecraft:overworld", "minecraft:overworld_caves"):
                    self._light_limits[inst.encoder.dimension] = monster_light_limits(inst)
                self._selected.add(inst.name)
        self._requested = ()
        self._active = True
        self._context = context
        context.provide("wildlife", self)
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.add_cleanup(context.server.observe_instance_removals(self._on_instance_removed))
        context.on(EntityDeathEvent, lambda event: self._forget(event.entity))
        context.on(PlayerViewEvent, self._on_view)
        context.on(GameRulesChangedEvent, self._on_rules)
        context.on(PlayerGameModeChangedEvent, self._on_mode)
        context.on(PlayerLeaveEvent, lambda e: self._on_departure(e.player.instance))
        context.on(PlayerWorldResetEvent, lambda e: self._on_departure(e.previous_instance))
        self._ensure_worker()

    def _release(self) -> None:
        self._active = False
        self._visited.clear()
        self._selected.clear()
        self._context = None

    def _forget(self, entity) -> None:
        self._owned.discard(entity)
        self._ensure_worker()

    def _on_instance_removed(self, world) -> None:
        self._selected.discard(world.name)
        for key in tuple(self._visited):
            if key[0] == world.name:
                self._visited.pop(key, None)
        for ent in tuple(self._owned):
            if ent.instance is world:
                self.entities._retire(ent)
        self._wake.set()

    def _world_ok(self, world) -> bool:
        return (
            self._active
            and self.entities._active
            and world is not None
            and world.name in self._selected
            and self.entities.server.instances.get(world.name) is world
            and world_game_rule(world, "spawn_mobs", True)
        )

    def _players(self):
        if not self._active:
            return ()
        out = []
        for name in self._selected:
            world = self.entities.server.instances.get(name)
            if not self._world_ok(world) or not world.players:
                continue
            for p in world.players:
                if p.game_mode != 3 and p.can_interact and not p.connection.closing and p.connection.play_joined:
                    px, _, pz = p.position
                    if p.has_chunk(math.floor(px) // 16, math.floor(pz) // 16):
                        out.append(p)
        return out

    def _counts(self, world) -> dict[str, int]:
        c = {"land": 0, "wa": 0, "wc": 0, "uwc": 0, "amb": 0, "mon": 0, "trader": 0}
        for ent in self.entities._entities.values():
            if ent.dead or ent.instance is not world:
                continue
            k = ent.kind.name
            if k in _LAND_SPECIES:
                c["land"] += 1
            elif k in _WATER_AMBIENT_SPECIES:
                c["wa"] += 1
            elif k in _WATER_CREATURE_SPECIES:
                c["wc"] += 1
            elif k in _UNDERGROUND_WATER_SPECIES:
                c["uwc"] += 1
            elif k in _AMBIENT_SPECIES:
                c["amb"] += 1
            elif k in _MONSTER_SPECIES:
                c["mon"] += 1
            elif k == "wandering_trader":
                c["trader"] += 1
        return c

    def _biome_name(self, world, x: int, y: int, z: int) -> str | None:
        # Use the quart cell sent to clients, including live biome edits.
        bid = world.get_biome(x, y, z)
        for name, identity in world.encoder.biome_ids.items():
            if identity == bid:
                return name
        return None

    def _clear_space(self, world, kind: str, point: tuple[float, float, float], *, cache=None) -> bool:
        dim = self._kinds.get(kind)
        if dim is None:
            return False
        x, y, z = point
        r = dim.width * 0.5
        body = (x - r, y, z - r, x + r, y + dim.height, z + r)
        if y < world.encoder.min_y or y + dim.height > world.encoder.min_y + world.encoder.height:
            return False
        if self.entities._intersects_body(world, body):
            return False
        return self._collision.clear(world, body, cache if cache is not None else {})

    def _spawn_now(self, world, kind: str, point: tuple[float, float, float]) -> object | None:
        if len(self.entities._entities) >= self.entities.max_entities:
            return None
        hp = _SPECIES_HP.get(kind, 20.0)
        try:
            ent = self.entities.create(
                world,
                kind,
                point,
                max_health=hp,
                rotation=(self.random.random() * 360.0, 0.0),
            )
        except (MemoryError, ValueError):
            return None
        if self.activate is not None:
            try:
                self.activate(ent)
            except MemoryError:
                pass
        if self.entities.contains(ent):
            self._owned.add(ent)
            return ent
        return None

    async def try_spawn_species(self, world, species: str, position: tuple[int, int, int]):
        """Public/test helper to spawn a wildlife/aquatic species safely at integer position."""
        if not self._world_ok(world) or not isinstance(species, str):
            return None
        x, y, z = position
        if not self._in_bounds(world, x, y, z):
            return None
        species = species.removeprefix("minecraft:")
        point = (x + 0.5, float(y), z + 0.5)
        if not self._clear_space(world, species, point):
            return None
        ent = self._spawn_now(world, species, point)
        if ent is not None:
            await self.entities.refresh(instance=world)
        return ent

    def _distance_ok(self, world, point: tuple[float, float, float], min_dist: float = 20.0, max_dist: float = 96.0) -> bool:
        nearest = math.inf
        min2, max2 = min_dist * min_dist, max_dist * max_dist
        for p in world.players:
            if p.game_mode == 3 or p.connection.closing or not p.connection.play_joined:
                continue
            d2 = sum((a - b) ** 2 for a, b in zip(point, p.position))
            if d2 < min2:
                return False
            if d2 < nearest:
                nearest = d2
        return nearest <= max2

    def _in_bounds(self, world, x: int, y: int, z: int) -> bool:
        e = world.encoder
        return abs(x) < 29_999_999 and abs(z) < 29_999_999 and e.min_y + 1 < y < e.min_y + e.height - 2

    def _mark_visited(self, key, flag):
        self._visited[key] = self._visited.get(key, 0) | flag
        if len(self._visited) > 4096:
            self._visited.popitem(last=False)

    def _spawn_nests_in_chunk(self, world, cx: int, cz: int, c_land: int) -> int:
        gen = world.generator
        if not isinstance(gen, LandscapeGenerator):
            return 0
        key = (world.name, cx, cz)
        if self._visited.get(key, 0) & _NEST_CHECKED:
            return 0
        room = min(self.max_land + 8 - c_land, self.entities.max_entities - len(self.entities._entities))
        if room <= 0:
            return 0
        self._mark_visited(key, _NEST_CHECKED)
        added = 0
        for nx, ny, nz in gen.bee_nests_in_chunk(cx, cz):
            # Generation supplies candidates only. Players can remove a nest,
            # turn its entrance into a wall or already have animals outside.
            state = world.get_block(nx, ny, nz)
            block = self._data.block(state)
            if block.name != "bee_nest":
                continue
            dx, dz = _NEST_FRONT[block.properties(state)["facing"]]
            fx, fz = nx + dx, nz + dz
            if not self._in_bounds(world, fx, ny, fz) or world.get_block(fx, ny, fz):
                continue
            cache = {}
            group = min(room - added, self.random.randint(2, 3))
            # At most three distinct cells in front of the nest. Reuse
            # collision reads only within this attempt.
            for side in (0, -1, 1):
                x, z = fx + side * dz, fz - side * dx
                if side and (not self._in_bounds(world, x, ny, z) or world.get_block(x, ny, z)):
                    continue
                pt = (x + 0.5, ny + 0.125, z + 0.5)
                if self._clear_space(world, "bee", pt, cache=cache) and self._spawn_now(world, "bee", pt) is not None:
                    added += 1
                    group -= 1
                    if not group:
                        break
            if added >= room:
                break
        return added

    def _try_land_pack(self, player, world, anchor_x: int, anchor_z: int, counts: dict[str, int]) -> int:
        if counts["land"] >= self.max_land:
            return 0
        if not self._in_bounds(world, anchor_x, 64, anchor_z) or not player.has_chunk(anchor_x // 16, anchor_z // 16):
            return 0
        top_y = column_height(world, anchor_x, anchor_z, WORLD_SURFACE) - 1
        while top_y > world.encoder.min_y + 2 and self._data.block(world.get_block(anchor_x, top_y, anchor_z)).name in ("short_grass", "tall_dry_grass", "short_dry_grass", "fern", "poppy", "dandelion", "pink_petals", "wildflowers", "snow"):
            top_y -= 1
        if not self._in_bounds(world, anchor_x, top_y + 1, anchor_z):
            return 0
        floor_st = world.get_block(anchor_x, top_y, anchor_z)
        if floor_st not in self._land_floor_ids:
            return 0
        bname = self._biome_name(world, anchor_x, top_y + 1, anchor_z)
        entries = _LAND_BIOMES.get(bname)
        if not entries:
            return 0
        kind, lo, hi = _weighted_pick(entries, self.random)
        pack_size = self.random.randint(lo, hi)
        spawned = 0
        for step in range(max(4, pack_size * 2)):
            if counts["land"] + spawned >= self.max_land or spawned >= pack_size:
                break
            px = anchor_x + (self.random.randint(-4, 4) if step else 0)
            pz = anchor_z + (self.random.randint(-4, 4) if step else 0)
            if not player.has_chunk(px // 16, pz // 16):
                continue
            fy = column_height(world, px, pz, WORLD_SURFACE) - 1
            if not self._in_bounds(world, px, fy + 1, pz):
                continue
            fst = world.get_block(px, fy, pz)
            if fst not in self._land_floor_ids or world.get_block(px, fy + 1, pz) in (self._water_id, self._lava_id):
                continue
            py = fy + 1.5 if kind == "bee" else float(fy + 1)
            pt = (px + 0.5, py, pz + 0.5)
            if not self._distance_ok(world, pt, 16.0, 96.0):
                continue
            if not self._clear_space(world, kind, pt):
                continue
            if self._spawn_now(world, kind, pt) is not None:
                spawned += 1
        return spawned

    def _try_aquatic_pack(self, player, world, ax: int, az: int, counts: dict[str, int]) -> int:
        if (counts["wa"] >= self.max_water_ambient and counts["wc"] >= self.max_water_creature
                and counts["uwc"] >= self.max_underground_water):
            return 0
        if not player.has_chunk(ax // 16, az // 16) or abs(ax) >= 29_999_999 or abs(az) >= 29_999_999:
            return 0
        sea = world.sea_level
        # Pick either surface water or underground cave water
        underground = self.random.randrange(5) == 0 and counts["uwc"] < self.max_underground_water
        if underground:
            wy = self.random.randint(max(world.encoder.min_y + 4, sea - 55), sea - 18)
            if world.get_block(ax, wy, az) != self._water_id or world.get_block(ax, wy + 1, az) != self._water_id:
                return 0
            below = self._data.block(world.get_block(ax, wy - 1, az)).name
            kind = "axolotl" if below == "clay" or self.random.randrange(3) == 0 else "glow_squid"
            lo, hi = 2, 3
            bucket = "uwc"
            cap = self.max_underground_water
        else:
            bname = self._biome_name(world, ax, sea - 1, az)
            if counts["wa"] < self.max_water_ambient and bname in _WATER_AMBIENT_BIOMES and (counts["wc"] >= self.max_water_creature or self.random.randrange(3) != 0):
                entries = _WATER_AMBIENT_BIOMES[bname]
                kind, lo, hi = _weighted_pick(entries, self.random)
                bucket, cap = "wa", self.max_water_ambient
            elif counts["wc"] < self.max_water_creature and bname in _WATER_CREATURE_BIOMES:
                entries = _WATER_CREATURE_BIOMES[bname]
                kind, lo, hi = _weighted_pick(entries, self.random)
                bucket, cap = "wc", self.max_water_creature
            else:
                return 0
            wy = sea - 1 - self.random.randint(0, 3)
            if wy <= world.encoder.min_y + 2 or world.get_block(ax, wy, az) != self._water_id:
                return 0

        target = self.random.randint(lo, hi)
        spawned = 0
        cache = {}
        for _ in range(target * 2):
            if counts[bucket] + spawned >= cap or spawned >= target:
                break
            fx = ax + self.random.randint(-3, 3)
            fy = wy + self.random.randint(-1, 1)
            fz = az + self.random.randint(-3, 3)
            if not self._in_bounds(world, fx, fy, fz) or not player.has_chunk(fx // 16, fz // 16):
                continue
            if self._collision.state(world, fx, fy, fz, cache) != self._water_id:
                continue
            pt = (fx + 0.5, float(fy), fz + 0.5)
            if not self._distance_ok(world, pt, 10.0, 64.0 if bucket == "wa" else 112.0):
                continue
            if not self._clear_space(world, kind, pt, cache=cache):
                continue
            if self._spawn_now(world, kind, pt) is not None:
                spawned += 1
        counts[bucket] += spawned
        return spawned

    def _monsters_allowed(self, world, count):
        return (count < self.max_monsters and world_game_rule(world, "spawn_monsters", True)
                and (self.vitals is None or self.vitals.difficulty != 0)
                and any(p.game_mode in (0, 2) and p.can_interact for p in world.players))

    async def _try_monster_or_ambient(self, player, world, ax: int, az: int, counts: dict[str, int]) -> int:
        if not player.has_chunk(ax // 16, az // 16) or abs(ax) >= 29_999_999 or abs(az) >= 29_999_999:
            return 0
        dim = world.encoder.dimension
        allow_monsters = self._monsters_allowed(world, counts["mon"])
        if dim == "minecraft:the_end":
            if not allow_monsters:
                return 0
            y = column_height(world, ax, az, WORLD_SURFACE)
            if y <= world.encoder.min_y + 4 or not self._in_bounds(world, ax, y, az):
                return 0
            pt = (ax + 0.5, float(y), az + 0.5)
            if not self._distance_ok(world, pt, 24.0, 112.0) or not self._clear_space(world, "enderman", pt):
                return 0
            return 1 if self._spawn_now(world, "enderman", pt) is not None else 0

        if dim == "minecraft:the_nether":
            if not allow_monsters:
                return 0
            bname = self._biome_name(world, ax, 64, az)
            entries = _NETHER_BIOMES.get(bname) or _NETHER_BIOMES["minecraft:nether_wastes"]
            kind, lo, hi = _weighted_pick(entries, self.random)
            y = self.random.randint(32, 110)
            while y > 10 and world.get_block(ax, y, az) != 0:
                y -= 1
            while y > 10 and world.get_block(ax, y - 1, az) == 0:
                y -= 1
            if not self._in_bounds(world, ax, y, az):
                return 0
            floor_b = world.get_block(ax, y - 1, az)
            if kind == "strider":
                if floor_b != self._lava_id:
                    return 0
            elif floor_b == self._lava_id or floor_b == 0:
                return 0
            pt = (ax + 0.5, float(y), az + 0.5)
            if not self._distance_ok(world, pt, 20.0, 96.0) or not self._clear_space(world, kind, pt):
                return 0
            return 1 if self._spawn_now(world, kind, pt) is not None else 0

        # Overworld dark cave ambient bat OR extra hostiles
        upper = min(world.encoder.min_y + world.encoder.height - 2, column_height(world, ax, az, WORLD_SURFACE))
        y = self.random.randint(world.encoder.min_y + 2, max(world.encoder.min_y + 2, upper))
        if not self._in_bounds(world, ax, y, az):
            return 0
        if y < world.sea_level - 4 and counts["amb"] < self.max_ambient and self.random.randrange(5) == 0:
            if world.get_block(ax, y, az) == 0 and world.get_block(ax, y + 1, az) == 0:
                pt = (ax + 0.5, float(y), az + 0.5)
                if self._distance_ok(world, pt, 12.0, 64.0) and self._clear_space(world, "bat", pt):
                    return 1 if self._spawn_now(world, "bat", pt) is not None else 0
        if not allow_monsters:
            return 0
        bname = self._biome_name(world, ax, y, az)
        st = world.get_block(ax, y, az)
        if st == self._water_id and y < world.sea_level - 2:
            kind = "drowned"
        elif st == 0:
            floor = world.get_block(ax, y - 1, az)
            if floor not in self._land_floor_ids and not self._data.full_cube(floor):
                return 0
            entries = _OVERWORLD_EXTRA_HOSTILE.get(bname, _DEFAULT_OVERWORLD_EXTRA)
            kind, _, _ = _weighted_pick(entries, self.random)
        else:
            return 0
        pt = (ax + 0.5, float(y), az + 0.5)
        if not self._distance_ok(world, pt, 24.0, 96.0):
            return 0
        # The same bounded lighting service handles cold and warm chunks.
        # Edits while a cold query is suspended invalidate the candidate.
        light = self.lighting
        if light is None or not light._active or world.lighting is not light:
            return 0
        revision = world._edit_revision
        try:
            sky, block = await light.levels(world, ax, y, az)
        except MemoryError:
            return 0
        except RuntimeError:
            if not self._active or not light._active or world.lighting is not light:
                return 0
            raise
        if (not self._world_ok(world) or world._edit_revision != revision
                or world.lighting is not light or player.instance is not world
                or not player.can_interact or not player.has_chunk(ax // 16, az // 16)
                or not self._monsters_allowed(world, self._counts(world)["mon"])
                or not self._distance_ok(world, pt, 24.0, 96.0)):
            return 0
        threshold = monster_light_roll(sky, block, self.random, *self._light_limits[dim])
        if threshold is None or monster_brightness(world, sky, block) > threshold:
            return 0
        if not self._clear_space(world, kind, pt):
            return 0
        return 1 if self._spawn_now(world, kind, pt) is not None else 0

    def _try_wandering_trader(self, player, world, counts: dict[str, int]) -> int:
        if not world_game_rule(world, "spawn_wandering_traders", True):
            return 0
        if counts["trader"] >= 1 or world.encoder.dimension not in ("minecraft:overworld", "minecraft:overworld_caves"):
            return 0
        if self.random.randrange(40) != 0:
            return 0
        ax = math.floor(player.position[0]) + self.random.randint(-36, 36)
        az = math.floor(player.position[2]) + self.random.randint(-36, 36)
        if not player.has_chunk(ax // 16, az // 16) or abs(ax) >= 29_999_999 or abs(az) >= 29_999_999:
            return 0
        y = column_height(world, ax, az, WORLD_SURFACE)
        if y <= world.sea_level + 1 or not self._in_bounds(world, ax, y, az):
            return 0
        pt = (ax + 0.5, float(y), az + 0.5)
        if not self._distance_ok(world, pt, 20.0, 48.0) or not self._clear_space(world, "wandering_trader", pt):
            return 0
        trader = self._spawn_now(world, "wandering_trader", pt)
        if trader is None:
            return 0
        llamas = []
        for dx in (1.5, -1.5):
            point = (pt[0] + dx, pt[1], pt[2])
            if not player.has_chunk(math.floor(point[0]) // 16, az // 16):
                continue
            if not self._clear_space(world, "trader_llama", point):
                continue
            llama = self._spawn_now(world, "trader_llama", point)
            if llama is not None:
                llamas.append(llama)
        wb = getattr(self.entities.server, "_wildlife_behaviors", None)
        if wb is not None and getattr(wb, "_active", False):
            if not wb.register_trader(trader, llamas):
                for llama in llamas:
                    self.entities._retire(llama)
                self.entities._retire(trader)
                return 0
        return 1 + len(llamas)

    def _despawn_distant(self, world) -> bool:
        changed = False
        peers = tuple(p for p in world.players if p.game_mode != 3 and not p.connection.closing)
        for ent in tuple(self._owned):
            if ent.instance is not world:
                continue
            if not self.entities.contains(ent) or ent.dead:
                self._owned.discard(ent)
                continue
            k = ent.kind.name
            if k in _LAND_SPECIES:
                continue  # Persistent passive wildlife (like PassiveSpawningModule)
            limit = 64.0 ** 2 if k in _WATER_AMBIENT_SPECIES else 128.0 ** 2
            if not peers or min(sum((a - b) ** 2 for a, b in zip(p.position, ent.position)) for p in peers) > limit:
                self.entities._retire(ent)
                self._owned.discard(ent)
                changed = True
        return changed

    async def tick(self) -> int:
        if not self._active or self._ticking:
            return 0
        self._ticking = True
        total_spawned = 0
        try:
            players = self._players()
            if not players:
                return 0
            touched_worlds = set()
            for world_name in tuple(self._selected):
                w = self.entities.server.instances.get(world_name)
                if w is not None and self._despawn_distant(w):
                    touched_worlds.add(w)
            for _ in range(4):
                if not players or not self._active:
                    break
                player = self.random.choice(players)
                world = player.instance
                if not self._world_ok(world):
                    continue
                counts = self._counts(world)
                ax = math.floor(player.position[0]) + self.random.randint(-self.radius, self.radius)
                az = math.floor(player.position[2]) + self.random.randint(-self.radius, self.radius)
                added = 0
                if world.encoder.dimension in ("minecraft:overworld", "minecraft:overworld_caves"):
                    if player.has_chunk(ax // 16, az // 16):
                        added = self._spawn_nests_in_chunk(world, ax // 16, az // 16, counts["land"])
                        counts["land"] += added
                    added += self._try_aquatic_pack(player, world, ax, az, counts)
                    added += self._try_land_pack(player, world, ax, az, counts)
                    added += self._try_wandering_trader(player, world, counts)
                added += await self._try_monster_or_ambient(player, world, ax, az, counts)
                if added:
                    total_spawned += added
                    touched_worlds.add(world)
            for w in touched_worlds:
                await self.entities.refresh(instance=w)
            return total_spawned
        finally:
            self._ticking = False

    async def _on_view(self, event: PlayerViewEvent) -> None:
        if not self._active:
            return
        player = event.player
        world = player.instance
        if player.game_mode == 3 or not self._world_ok(world):
            return
        self._ensure_worker()
        if not event.confirmed or world.encoder.dimension not in ("minecraft:overworld", "minecraft:overworld_caves"):
            return
        counts = self._counts(world)
        added = 0
        for cx, cz in event.confirmed:
            if not self._active or player.instance is not world:
                break
            n_nests = self._spawn_nests_in_chunk(world, cx, cz, counts["land"])
            if n_nests:
                counts["land"] += n_nests
                added += n_nests
            key = (world.name, cx, cz)
            if self._visited.get(key, 0) & _PACK_CHECKED:
                continue
            # Only eligible chunks need a separate pack marker.
            if (hash((cx, cz, getattr(world.generator, "seed", 42))) & 3) == 0:
                self._mark_visited(key, _PACK_CHECKED)
                n_land = self._try_land_pack(player, world, cx * 16 + 8, cz * 16 + 8, counts)
                counts["land"] += n_land
                added += n_land
                added += self._try_aquatic_pack(player, world, cx * 16 + 8, cz * 16 + 8, counts)
        if added:
            await self.entities.refresh(instance=world)

    def _on_departure(self, world):
        # With no players the periodic worker exits before its next cleanup pass.
        if self.auto_tick and world is not None and world.name in self._selected and not world.players:
            self._despawn_distant(world)
        self._wake.set()

    def _on_mode(self, event):
        self._wake.set()
        self._ensure_worker()

    def _on_rules(self, event: GameRulesChangedEvent) -> None:
        if event.instance.name in self._selected:
            self._wake.set()
            self._ensure_worker()

    def _ensure_worker(self) -> None:
        if not self.auto_tick or self._worker is not None or self.worker_error or not self._players():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="wildlife-spawning")
        self._worker.add_done_callback(self._finished)

    def _finished(self, task) -> None:
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = "CancelledError: wildlife spawning cancelled"

    async def _run(self) -> None:
        try:
            while self._active and self._players():
                await self.tick()
                if not self._active or not self._players():
                    break
                try:
                    await asyncio.wait_for(self._wake.wait(), self.interval)
                except asyncio.TimeoutError:
                    pass
                finally:
                    self._wake.clear()
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = "CancelledError: wildlife spawning cancelled"
            raise
        except Exception as error:
            self.worker_error = f"{type(error).__name__}: {error}"
            get_logger("wildlife").exception("Wildlife spawning stopped; use resume()")
        finally:
            self._worker = None

    def resume(self) -> None:
        self.worker_error = None
        self._ensure_worker()

    async def close(self) -> None:
        self._release()
        worker = self._worker
        sender = self.entities._sending.get(asyncio.current_task())
        if worker is not None and worker is not asyncio.current_task() and sender is None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        worlds = set()
        for ent in tuple(self._owned):
            if self.entities._retire(ent):
                worlds.add(ent.instance)
        self._owned.clear()
        for w in worlds:
            if self.entities._active:
                await self.entities.refresh(instance=w)
