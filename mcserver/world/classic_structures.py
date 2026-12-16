"""Classic Overworld structures: Desert Pyramid, Jungle Temple, Woodland Mansion, Pillager Outpost,
Igloo, Trail Ruins, Ocean Monument, Shipwreck, Ocean Ruins, Buried Treasure, and Dungeons.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math

from ..interaction_data import interaction_data
from .structure_blocks import StructureBlocks


_PLAIN, _FOREST, _DESERT, _TAIGA, _SNOW = 0, 1, 2, 3, 4
_BEACH, _OCEAN, _RIVER, _ROCK = 5, 6, 7, 8
_BIRCH, _SAVANNA, _SWAMP = 9, 10, 11
_JUNGLE, _FLOWER_FOREST, _CHERRY, _MEADOW, _DARK_FOREST = 12, 13, 14, 15, 16
_BADLANDS, _WARM_OCEAN, _COLD_OCEAN = 17, 18, 19

OCEAN_REGION_CHUNKS = 16
OCEAN_REGION_BLOCKS = OCEAN_REGION_CHUNKS * 16
DUNGEON_REGION_CHUNKS = 6
DUNGEON_REGION_BLOCKS = DUNGEON_REGION_CHUNKS * 16


@dataclass(frozen=True, slots=True)
class StructureInfo:
    kind: str
    center: tuple[int, int, int]
    bbox: tuple[int, int, int, int, int, int]
    blocks: StructureBlocks
    spawns: tuple[tuple[int, int, int, str, str | None], ...]
    chests: tuple[tuple[int, int, int, str], ...]
    spawners: tuple[tuple[int, int, int, str], ...] = ()

    @property
    def fluids(self):
        return frozenset(self.blocks.positions(fluid_only=True))


def _splitmix64(x: int) -> int:
    x = (x + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return x ^ (x >> 31)


@lru_cache(maxsize=1)
def _classic_palette() -> dict[str, int]:
    b = interaction_data().by_name
    return {
        "air": 0,
        "water": b["water"].default,
        "sand": b["sand"].default,
        "gravel": b["gravel"].default,
        "sus_sand": b["suspicious_sand"].state(dusted=0),
        "sus_gravel": b["suspicious_gravel"].state(dusted=0),
        "sandstone": b["sandstone"].default,
        "cut_sandstone": b["cut_sandstone"].default,
        "chiseled_sandstone": b["chiseled_sandstone"].default,
        "orange_terracotta": b["orange_terracotta"].default,
        "blue_terracotta": b["blue_terracotta"].default,
        "terracotta": b["terracotta"].default,
        "yellow_terracotta": b["yellow_terracotta"].default,
        "light_blue_terracotta": b["light_blue_terracotta"].default,
        "tnt": b["tnt"].state(unstable=False),
        "stone_plate": b["stone_pressure_plate"].state(powered=False),
        "cobblestone": b["cobblestone"].default,
        "mossy_cobblestone": b["mossy_cobblestone"].default,
        "stone_bricks": b["stone_bricks"].default,
        "mossy_stone_bricks": b["mossy_stone_bricks"].default,
        "chiseled_stone_bricks": b["chiseled_stone_bricks"].default,
        "mud_bricks": b["mud_bricks"].default,
        "coarse_dirt": b["coarse_dirt"].default,
        "dispenser_w": b["dispenser"].state(facing="west", triggered=False),
        "hook_s": b["tripwire_hook"].state(attached=True, facing="south", powered=False),
        "hook_n": b["tripwire_hook"].state(attached=True, facing="north", powered=False),
        "tripwire_ns": b["tripwire"].state(attached=True, disarmed=False, north=True, south=True, east=False, west=False, powered=False),
        "lever_n": b["lever"].state(face="wall", facing="north", powered=False),
        "dark_oak_log": b["dark_oak_log"].state(axis="y"),
        "dark_oak_planks": b["dark_oak_planks"].default,
        "birch_planks": b["birch_planks"].default,
        "spruce_planks": b["spruce_planks"].default,
        "spruce_log": b["spruce_log"].state(axis="y"),
        "oak_planks": b["oak_planks"].default,
        "oak_log": b["oak_log"].state(axis="y"),
        "oak_fence": b["oak_fence"].default,
        "dark_oak_fence": b["dark_oak_fence"].default,
        "iron_bars": b["iron_bars"].default,
        "glass_pane": b["glass_pane"].default,
        "bookshelf": b["bookshelf"].default,
        "red_carpet": b["red_carpet"].default,
        "white_carpet": b["white_carpet"].default,
        "snow_block": b["snow_block"].default,
        "ice": b["ice"].default,
        "red_bed_foot": b["red_bed"].state(facing="north", occupied=False, part="foot"),
        "red_bed_head": b["red_bed"].state(facing="north", occupied=False, part="head"),
        "furnace": b["furnace"].state(facing="south", lit=False),
        "crafting_table": b["crafting_table"].default,
        "brewing_stand": b["brewing_stand"].default,
        "cauldron": b["cauldron"].default,
        "redstone_torch": b["redstone_torch"].state(lit=True),
        "ladder_s": b["ladder"].state(facing="south", waterlogged=False),
        "trapdoor": b["oak_trapdoor"].state(facing="south", half="top", open=False, powered=False, waterlogged=False),
        "white_banner": b["white_banner"].state(rotation=0),
        "black_banner": b["black_banner"].state(rotation=0),
        "white_wool": b["white_wool"].default,
        "white_concrete": b["white_concrete"].default,
        "target": b["target"].default,
        "prismarine": b["prismarine"].default,
        "prismarine_bricks": b["prismarine_bricks"].default,
        "dark_prismarine": b["dark_prismarine"].default,
        "sea_lantern": b["sea_lantern"].default,
        "wet_sponge": b["wet_sponge"].default,
        "gold_block": b["gold_block"].default,
        "torch": b["torch"].default,
        "lantern": b["lantern"].state(hanging=False, waterlogged=False),
        "chest_s": b["chest"].state(facing="south", type="single", waterlogged=False),
        "chest_n": b["chest"].state(facing="north", type="single", waterlogged=False),
        "chest_e": b["chest"].state(facing="east", type="single", waterlogged=False),
        "chest_w": b["chest"].state(facing="west", type="single", waterlogged=False),
        "spawner": b["spawner"].default,
    }


def _pack_info(
    kind: str,
    center: tuple[int, int, int],
    out: dict[tuple[int, int, int], int],
    fluids: set[tuple[int, int, int]],
    spawns: list[tuple[int, int, int, str, str | None]],
    chests: list[tuple[int, int, int, str]],
    spawners: list[tuple[int, int, int, str]] = (),
) -> StructureInfo:
    xs = [k[0] for k in out]
    ys = [k[1] for k in out]
    zs = [k[2] for k in out]
    return StructureInfo(
        kind=kind,
        center=center,
        bbox=(min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)),
        blocks=StructureBlocks(out, fluids),
        spawns=tuple(spawns),
        chests=tuple(chests),
        spawners=tuple(spawners),
    )


def _fill_base(out: dict, x0: int, x1: int, y_base: int, z0: int, z1: int, col_fn, block_id: int) -> None:
    for wx in range(x0, x1 + 1):
        for wz in range(z0, z1 + 1):
            gh, _ = col_fn(wx, wz)
            for gy in range(max(-60, gh), y_base + 1):
                out.setdefault((wx, gy, wz), block_id)


def _build_desert_pyramid(sx: int, sy: int, sz: int, col_fn) -> StructureInfo:
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    chests: list[tuple[int, int, int, str]] = []
    _fill_base(out, sx - 10, sx + 10, sy, sz - 10, sz + 10, col_fn, p["sandstone"])

    # Stepped 21x21 sandstone pyramid
    for dy in range(10):
        r = 10 - dy
        for dx in range(-r, r + 1):
            for dz in range(-r, r + 1):
                if abs(dx) == r or abs(dz) == r or dy == 9:
                    mat = p["chiseled_sandstone"] if (dy == 9 and dx == 0 and dz == 0) else p["sandstone"]
                    if dy == 4 and abs(dx) in (0, 2) and abs(dz) == r:
                        mat = p["orange_terracotta"]
                    out[(sx + dx, sy + dy, sz + dz)] = mat
                elif dy >= 1:
                    out[(sx + dx, sy + dy, sz + dz)] = p["air"]

    # Central ankh floor pattern + blue center terracotta above shaft
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            if abs(dx) == 2 or abs(dz) == 2:
                out[(sx + dx, sy, sz + dz)] = p["orange_terracotta"]
            elif dx == 0 and dz == 0:
                out[(sx + dx, sy, sz + dz)] = p["blue_terracotta"]
            else:
                out[(sx + dx, sy, sz + dz)] = p["cut_sandstone"]

    # Front doorway
    for dy in (1, 2, 3):
        out[(sx, sy + dy, sz - 8)] = p["air"]
        out[(sx, sy + dy, sz - 9)] = p["air"]
        out[(sx, sy + dy, sz - 10)] = p["air"]

    # Two front towers (flanking south/north face at -Z)
    for tx in (sx - 8, sx + 8):
        for dy in range(1, 10):
            for dx in range(-2, 3):
                for dz in range(-2, 3):
                    if abs(dx) == 2 or abs(dz) == 2 or dy in (1, 9):
                        out[(tx + dx, sy + dy, sz - 8 + dz)] = p["orange_terracotta"] if (dy == 6 and (dx == 0 or dz == 0)) else p["cut_sandstone"]

    # Sunken treasure chamber (10 blocks down from sy) with stone plate + 9 TNT + 4 chests
    floor_y = sy - 10
    for wy in range(floor_y - 2, sy):
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                if wy == floor_y - 2:
                    out[(sx + dx, wy, sz + dz)] = p["sandstone"]
                elif wy == floor_y - 1:
                    out[(sx + dx, wy, sz + dz)] = p["tnt"] if (abs(dx) <= 1 and abs(dz) <= 1) else p["cut_sandstone"]
                elif abs(dx) == 2 or abs(dz) == 2:
                    out[(sx + dx, wy, sz + dz)] = p["cut_sandstone"]
                else:
                    out[(sx + dx, wy, sz + dz)] = p["air"]
    out[(sx, floor_y, sz)] = p["stone_plate"]
    for cx, cz, cstate in (
        (sx + 1, sz, p["chest_w"]),
        (sx - 1, sz, p["chest_e"]),
        (sx, sz + 1, p["chest_n"]),
        (sx, sz - 1, p["chest_s"]),
    ):
        out[(cx, floor_y, cz)] = cstate
        chests.append((cx, floor_y, cz, "desert_pyramid"))

    # Adjacent side archaeology pit filled with suspicious_sand
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            for dy in range(-2, 1):
                out[(sx + 4 + dx, sy + dy, sz + 3 + dz)] = p["sus_sand"] if (dy == 0 or (dx + dz) % 2 == 0) else p["sand"]

    return _pack_info("desert_pyramid", (sx, sy + 1, sz), out, set(), [], chests)


def _build_jungle_temple(sx: int, sy: int, sz: int, col_fn) -> StructureInfo:
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    chests: list[tuple[int, int, int, str]] = []
    _fill_base(out, sx - 6, sx + 6, sy, sz - 7, sz + 7, col_fn, p["mossy_cobblestone"])

    for dy in range(9):
        inset = 0 if dy < 5 else 1 if dy < 7 else 2
        for dx in range(-6 + inset, 7 - inset):
            for dz in range(-7 + inset, 8 - inset):
                if abs(dx) == 6 - inset or abs(dz) == 7 - inset or dy in (0, 4, 8):
                    mat = p["mossy_cobblestone"] if ((dx + dy + dz) & 1) == 0 else p["cobblestone"]
                    out[(sx + dx, sy + dy, sz + dz)] = mat
                else:
                    out[(sx + dx, sy + dy, sz + dz)] = p["air"]

    # Entrance on -Z side
    for dy in (1, 2, 3):
        out[(sx, sy + dy, sz - 7)] = p["air"]

    # Basement dungeon (sy - 4 .. sy - 1) with tripwire + dispenser arrow trap + 3-lever puzzle + 2 chests
    base_y = sy - 4
    for wy in range(base_y - 1, sy):
        for dx in range(-5, 6):
            for dz in range(-6, 7):
                if wy == base_y - 1 or abs(dx) == 5 or abs(dz) == 6:
                    out[(sx + dx, wy, sz + dz)] = p["chiseled_stone_bricks"] if (dx == 0 and wy == base_y + 1) else p["mossy_cobblestone"]
                else:
                    out[(sx + dx, wy, sz + dz)] = p["air"]

    # Stair hole from sy down to base_y
    for step in range(4):
        out[(sx - 3, sy - step, sz + 3 - step)] = p["cobblestone"]
        out[(sx - 3, sy + 1 - step, sz + 3 - step)] = p["air"]
        out[(sx - 3, sy + 2 - step, sz + 3 - step)] = p["air"]

    # Tripwire corridor at sx + 3
    out[(sx + 3, base_y, sz - 3)] = p["hook_s"]
    for dz in (-2, -1, 0, 1):
        out[(sx + 3, base_y, sz + dz)] = p["tripwire_ns"]
    out[(sx + 3, base_y, sz + 2)] = p["hook_n"]
    out[(sx + 4, base_y, sz)] = p["dispenser_w"]

    # 3 levers on north inner wall & puzzle chest
    for ldx in (-1, 0, 1):
        out[(sx + ldx, base_y + 1, sz + 5)] = p["lever_n"]
    out[(sx, base_y, sz + 4)] = p["chest_n"]
    out[(sx + 3, base_y, sz + 4)] = p["chest_w"]
    chests.append((sx, base_y, sz + 4, "jungle_temple"))
    chests.append((sx + 3, base_y, sz + 4, "jungle_temple"))

    return _pack_info("jungle_temple", (sx, sy + 1, sz), out, set(), [], chests)


def _build_woodland_mansion(sx: int, sy: int, sz: int, col_fn) -> StructureInfo:
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    chests: list[tuple[int, int, int, str]] = []
    spawns: list[tuple[int, int, int, str, str | None]] = []
    _fill_base(out, sx - 14, sx + 14, sy, sz - 14, sz + 14, col_fn, p["cobblestone"])

    for wy in range(sy, sy + 14):
        for dx in range(-14, 15):
            for dz in range(-14, 15):
                edge = abs(dx) == 14 or abs(dz) == 14
                corner = abs(dx) in (13, 14) and abs(dz) in (13, 14)
                if wy in (sy, sy + 6, sy + 12):
                    mat = p["cobblestone"] if wy == sy else p["dark_oak_planks"]
                    if edge and wy > sy:
                        mat = p["dark_oak_log"]
                    out[(sx + dx, wy, sz + dz)] = mat
                elif wy == sy + 13:
                    if edge or abs(dx) % 4 == 0:
                        out[(sx + dx, wy, sz + dz)] = p["dark_oak_log"]
                elif corner or (edge and (abs(dx) % 5 == 0 or abs(dz) % 5 == 0)):
                    out[(sx + dx, wy, sz + dz)] = p["dark_oak_log"]
                elif edge:
                    if wy in (sy + 2, sy + 3, sy + 8, sy + 9) and ((dx + dz) & 1 == 0):
                        out[(sx + dx, wy, sz + dz)] = p["glass_pane"]
                    else:
                        out[(sx + dx, wy, sz + dz)] = p["dark_oak_planks"]
                else:
                    out[(sx + dx, wy, sz + dz)] = p["air"]

    # Grand entrance & red carpet
    for dx in (-1, 0, 1):
        for dy in (1, 2, 3):
            out[(sx + dx, sy + dy, sz - 14)] = p["air"]
        for dz in range(-13, 10):
            out[(sx + dx, sy + 1, sz + dz)] = p["red_carpet"]

    # Interior stairwell & library shelves + storage chest
    for step in range(6):
        out[(sx - 6, sy + 1 + step, sz + 4 - step)] = p["birch_planks"]
        out[(sx - 6, sy + 7, sz + 4 - step)] = p["air"]
    for dz in (-4, -3, -2):
        out[(sx + 10, sy + 1, sz + dz)] = p["bookshelf"]
        out[(sx + 10, sy + 2, sz + dz)] = p["bookshelf"]
        out[(sx + 10, sy + 7, sz + dz)] = p["bookshelf"]
    out[(sx + 11, sy + 1, sz + 8)] = p["chest_n"]
    out[(sx - 11, sy + 7, sz + 8)] = p["chest_s"]
    out[(sx + 11, sy + 7, sz - 8)] = p["chest_w"]
    chests.extend([
        (sx + 11, sy + 1, sz + 8, "woodland_mansion"),
        (sx - 11, sy + 7, sz + 8, "woodland_mansion"),
        (sx + 11, sy + 7, sz - 8, "woodland_mansion"),
    ])

    # Caged allays + Illager guards
    for dy in (1, 2, 3):
        for dx in range(-2, 3):
            for dz in range(9, 13):
                if abs(dx) == 2 or dz in (9, 12):
                    out[(sx - 8 + dx, sy + dy, sz + dz - 6)] = p["dark_oak_fence"]
    spawns.extend([
        (sx, sy + 1, sz + 4, "evoker", None),
        (sx + 5, sy + 7, sz, "evoker", None),
        (sx - 4, sy + 1, sz - 4, "vindicator", None),
        (sx + 4, sy + 1, sz - 4, "vindicator", None),
        (sx - 4, sy + 1, sz + 4, "vindicator", None),
        (sx - 4, sy + 7, sz, "vindicator", None),
        (sx + 6, sy + 7, sz + 5, "vindicator", None),
        (sx - 8, sy + 1, sz + 4, "allay", None),
        (sx - 7, sy + 1, sz + 5, "allay", None),
    ])
    return _pack_info("woodland_mansion", (sx, sy + 1, sz), out, set(), spawns, chests)


def _build_pillager_outpost(sx: int, sy: int, sz: int, col_fn) -> StructureInfo:
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    chests: list[tuple[int, int, int, str]] = []
    spawns: list[tuple[int, int, int, str, str | None]] = []
    _fill_base(out, sx - 5, sx + 5, sy, sz - 5, sz + 5, col_fn, p["cobblestone"])

    for wy in range(sy, sy + 13):
        for dx in range(-4, 5):
            for dz in range(-4, 5):
                edge = abs(dx) == 4 or abs(dz) == 4
                corner = abs(dx) == 4 and abs(dz) == 4
                if wy in (sy, sy + 4, sy + 8, sy + 12):
                    mat = p["cobblestone"] if wy <= sy + 4 else p["dark_oak_planks"]
                    out[(sx + dx, wy, sz + dz)] = p["dark_oak_log"] if corner else mat
                elif corner:
                    out[(sx + dx, wy, sz + dz)] = p["dark_oak_log"]
                elif wy == sy + 13:
                    pass
                elif edge:
                    if wy in (sy + 5, sy + 6, sy + 9, sy + 10) and ((dx + dz) & 1):
                        out[(sx + dx, wy, sz + dz)] = p["dark_oak_fence"]
                    elif wy <= sy + 3:
                        out[(sx + dx, wy, sz + dz)] = p["cobblestone"]
                    else:
                        out[(sx + dx, wy, sz + dz)] = p["birch_planks"]
                else:
                    out[(sx + dx, wy, sz + dz)] = p["air"]

    # Battlement banners + chest at top
    for dx in (-4, 0, 4):
        out[(sx + dx, sy + 13, sz - 4)] = p["black_banner"]
        out[(sx + dx, sy + 13, sz + 4)] = p["black_banner"]
    out[(sx, sy + 1, sz - 4)] = p["air"]
    out[(sx, sy + 2, sz - 4)] = p["air"]
    out[(sx + 2, sy + 9, sz + 2)] = p["chest_s"]
    chests.append((sx + 2, sy + 9, sz + 2, "pillager_outpost"))

    # Adjacent cage & archery target
    cage_x, cage_z = sx + 9, sz
    _fill_base(out, cage_x - 2, cage_x + 2, sy, cage_z - 2, cage_z + 2, col_fn, p["cobblestone"])
    for dy in range(1, 5):
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                if abs(dx) == 2 or abs(dz) == 2 or dy == 4:
                    out[(cage_x + dx, sy + dy, cage_z + dz)] = p["dark_oak_log"] if dy == 4 else p["dark_oak_fence"]
                else:
                    out[(cage_x + dx, sy + dy, cage_z + dz)] = p["air"]
    out[(sx - 8, sy + 1, sz)] = p["oak_fence"]
    out[(sx - 8, sy + 2, sz)] = p["target"]

    spawns.extend([
        (cage_x, sy + 1, cage_z, "iron_golem", None),
        (sx, sy + 9, sz, "pillager", None),
        (sx - 2, sy + 1, sz - 6, "pillager", None),
        (sx + 2, sy + 1, sz - 6, "pillager", None),
        (sx, sy + 1, sz + 6, "pillager", None),
        (sx + 5, sy + 1, sz + 2, "pillager", None),
    ])
    return _pack_info("pillager_outpost", (sx, sy + 9, sz), out, set(), spawns, chests)


def _build_igloo(sx: int, sy: int, sz: int, h_val: int, col_fn) -> StructureInfo:
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    chests: list[tuple[int, int, int, str]] = []
    spawns: list[tuple[int, int, int, str, str | None]] = []
    _fill_base(out, sx - 4, sx + 4, sy, sz - 4, sz + 4, col_fn, p["snow_block"])

    for dx in range(-3, 4):
        for dz in range(-3, 4):
            d2 = dx * dx + dz * dz
            if d2 <= 10:
                out[(sx + dx, sy, sz + dz)] = p["white_carpet"] if (abs(dx) <= 1 and abs(dz) <= 1) else p["snow_block"]
                for dy in range(1, 5):
                    if d2 <= 4 and dy <= 3:
                        out[(sx + dx, sy + dy, sz + dz)] = p["air"]
                    elif (dy <= 3 and d2 <= 10) or (dy == 4 and d2 <= 5):
                        out[(sx + dx, sy + dy, sz + dz)] = p["ice"] if (dy == 2 and dz == 0 and abs(dx) == 3) else p["snow_block"]
    # Entry + red carpet + furnishings
    out[(sx, sy + 1, sz - 3)] = p["air"]
    out[(sx, sy + 2, sz - 3)] = p["air"]
    out[(sx, sy + 1, sz - 1)] = p["red_carpet"]
    out[(sx + 1, sy + 1, sz + 1)] = p["red_bed_foot"]
    out[(sx + 1, sy + 1, sz + 2)] = p["red_bed_head"]
    out[(sx - 2, sy + 1, sz)] = p["crafting_table"]
    out[(sx - 2, sy + 1, sz + 1)] = p["furnace"]
    out[(sx + 2, sy + 1, sz)] = p["redstone_torch"]

    # 50% secret basement lab
    if (h_val >> 42) & 1:
        out[(sx, sy, sz)] = p["trapdoor"]
        lab_y = sy - 10
        for wy in range(lab_y, sy):
            out[(sx, wy, sz)] = p["ladder_s"]
            for ax, az in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                out[(sx + ax, wy, sz + az)] = p["stone_bricks"]
        for wy in range(lab_y - 1, lab_y + 4):
            for dx in range(-3, 4):
                for dz in range(-2, 7):
                    if wy == lab_y - 1 or wy == lab_y + 3 or abs(dx) == 3 or dz in (-2, 6):
                        out[(sx + dx, wy, sz + dz)] = p["mossy_stone_bricks"] if ((dx + dz) & 1) else p["stone_bricks"]
                    elif not (dx == 0 and dz == 0):
                        out[(sx + dx, wy, sz + dz)] = p["air"]
        out[(sx + 2, lab_y, sz + 2)] = p["brewing_stand"]
        out[(sx + 2, lab_y, sz + 3)] = p["cauldron"]
        out[(sx - 2, lab_y, sz + 2)] = p["chest_e"]
        chests.append((sx - 2, lab_y, sz + 2, "igloo_chest"))
        for dx in (-2, 0, 2):
            for dy in (0, 1, 2):
                out[(sx + dx, lab_y + dy, sz + 4)] = p["iron_bars"]
        spawns.append((sx - 1, lab_y, sz + 5, "villager", "cleric"))
        spawns.append((sx + 1, lab_y, sz + 5, "zombie_villager", None))

    return _pack_info("igloo", (sx, sy + 1, sz), out, set(), spawns, chests)


def _build_trail_ruins(sx: int, sy: int, sz: int, col_fn) -> StructureInfo:
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    terr = (p["terracotta"], p["orange_terracotta"], p["yellow_terracotta"], p["light_blue_terracotta"])
    for wy in range(sy - 5, sy + 2):
        for dx in range(-5, 6):
            for dz in range(-5, 6):
                h_local = _splitmix64((sx + dx) * 19349663 ^ (sz + dz) * 83492791 ^ wy)
                edge = abs(dx) == 5 or abs(dz) == 5
                if wy == sy - 5:
                    out[(sx + dx, wy, sz + dz)] = p["mud_bricks"] if (h_local & 1) else p["cobblestone"]
                elif wy >= sy and (abs(dx) > 2 or abs(dz) > 2):
                    continue
                elif edge and (h_local & 3) != 0:
                    out[(sx + dx, wy, sz + dz)] = terr[h_local & 3] if (wy > sy - 3) else p["mud_bricks"]
                elif (h_local & 7) in (0, 1):
                    out[(sx + dx, wy, sz + dz)] = p["sus_gravel"]
                elif (h_local & 7) == 2:
                    out[(sx + dx, wy, sz + dz)] = p["coarse_dirt"]
                else:
                    out[(sx + dx, wy, sz + dz)] = p["gravel"]
    return _pack_info("trail_ruins", (sx, sy + 1, sz), out, set(), [], [])


def classic_land_structure(
    seed: int, sea_level: int, rx: int, rz: int, sx: int, h: int, sz: int, kind: int, h_val: int, col_fn
) -> StructureInfo | None:
    """Select and build biome-matched classic Overworld surface/buried structures."""
    sub = (h_val >> 40) & 3
    if kind == _DESERT:
        if sub == 0:
            return _build_desert_pyramid(sx, h, sz, col_fn)
        if sub == 2:
            return _build_pillager_outpost(sx, h, sz, col_fn)
        return None
    if kind == _JUNGLE:
        if sub in (0, 1):
            return _build_jungle_temple(sx, h, sz, col_fn)
        if sub == 2:
            return _build_trail_ruins(sx, h, sz, col_fn)
        return None
    if kind == _DARK_FOREST:
        if sub in (0, 1):
            return _build_woodland_mansion(sx, h, sz, col_fn)
        if sub == 2:
            return _build_pillager_outpost(sx, h, sz, col_fn)
        return None
    if kind in (_SNOW, _TAIGA):
        if sub == 0:
            return _build_igloo(sx, h, sz, h_val, col_fn)
        if sub == 1:
            return _build_pillager_outpost(sx, h, sz, col_fn)
        if sub == 2 and kind == _TAIGA:
            return _build_trail_ruins(sx, h, sz, col_fn)
        return None
    if kind in (_FOREST, _BIRCH, _FLOWER_FOREST):
        if sub == 0:
            return _build_trail_ruins(sx, h, sz, col_fn)
        if sub == 1:
            return _build_pillager_outpost(sx, h, sz, col_fn)
        return None
    if kind in (_PLAIN, _SAVANNA, _MEADOW, _CHERRY, _BADLANDS, _ROCK):
        if sub in (0, 1):
            return _build_pillager_outpost(sx, h, sz, col_fn)
    return None


@lru_cache(maxsize=16)
def ocean_structure(seed: int, sea_level: int, rx: int, rz: int, col_fn) -> StructureInfo | None:
    """Return deterministic Ocean Monument, Shipwreck, Ocean Ruin, or Buried Treasure in a 16x16 region."""
    h_val = _splitmix64(seed ^ (rx * 6364136223846793005) ^ (rz * 1442695040888963407) ^ 0x0CE410)
    span = OCEAN_REGION_BLOCKS - 64
    sx = rx * OCEAN_REGION_BLOCKS + 32 + (h_val % span)
    sz = rz * OCEAN_REGION_BLOCKS + 32 + ((h_val >> 20) % span)
    if (sx // 16, sz // 16) == (0, 0):
        return None
    h, kind = col_fn(sx, sz)
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    fluids: set[tuple[int, int, int]] = set()
    spawns: list[tuple[int, int, int, str, str | None]] = []
    chests: list[tuple[int, int, int, str]] = []

    if kind == _BEACH:
        roll = (h_val >> 36) & 1
        if roll == 0:
            cy = max(-58, h - 4)
            out[(sx, cy, sz)] = p["chest_n"]
            for dy in range(1, 5):
                out[(sx, cy + dy, sz)] = p["sand"]
            chests.append((sx, cy, sz, "buried_treasure"))
            return _pack_info("buried_treasure", (sx, cy + 1, sz), out, fluids, spawns, chests)
        # Beached shipwreck
        sy = max(sea_level - 1, h)
        for dx in range(-2, 3):
            for dz in range(-5, 6):
                out[(sx + dx, sy, sz + dz)] = p["spruce_planks"]
                if abs(dx) == 2 or abs(dz) == 5:
                    out[(sx + dx, sy + 1, sz + dz)] = p["spruce_log"]
                    out[(sx + dx, sy + 2, sz + dz)] = p["spruce_planks"]
        for my in range(1, 7):
            out[(sx, sy + my, sz)] = p["spruce_log"]
            if my >= 3:
                out[(sx + 1, sy + my, sz)] = p["white_wool"]
                out[(sx - 1, sy + my, sz)] = p["white_wool"]
        out[(sx + 1, sy + 1, sz + 3)] = p["chest_s"]
        out[(sx - 1, sy + 1, sz - 3)] = p["chest_n"]
        chests.extend([(sx + 1, sy + 1, sz + 3, "shipwreck_map"), (sx - 1, sy + 1, sz - 3, "shipwreck_treasure")])
        return _pack_info("shipwreck", (sx, sy + 2, sz), out, fluids, spawns, chests)

    if kind not in (_OCEAN, _WARM_OCEAN, _COLD_OCEAN) or h >= sea_level - 4:
        return None

    roll = (h_val >> 36) & 3
    if roll == 0:
        # Ocean Monument (submerged cleanly below sea_level)
        base_y = max(-40, min(h, sea_level - 13))
        for wy in range(base_y, base_y + 13):
            r = 12 if wy <= base_y + 3 else 9 if wy <= base_y + 8 else 5
            for dx in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    edge = abs(dx) == r or abs(dz) == r
                    if wy == base_y or edge or wy == base_y + 12:
                        mat = p["dark_prismarine"] if (edge and wy in (base_y + 4, base_y + 8)) else (p["prismarine_bricks"] if wy > base_y + 3 else p["prismarine"])
                        if (abs(dx) == 4 or abs(dz) == 4) and wy in (base_y + 2, base_y + 6, base_y + 10):
                            mat = p["sea_lantern"]
                        out[(sx + dx, wy, sz + dz)] = mat
                    else:
                        out[(sx + dx, wy, sz + dz)] = p["water"]
                        fluids.add((sx + dx, wy, sz + dz))
        # Arch entrance (-Z)
        for dx in (-1, 0, 1):
            for wy in range(base_y + 1, base_y + 4):
                out[(sx + dx, wy, sz - 12)] = p["water"]
                fluids.add((sx + dx, wy, sz - 12))
        # Treasure vault: 2x2x2 gold_block encased in dark_prismarine at center
        for dx in (-1, 0, 1, 2):
            for dy in (1, 2, 3, 4):
                for dz in (-1, 0, 1, 2):
                    inner = dx in (0, 1) and dy in (2, 3) and dz in (0, 1)
                    out[(sx + dx, base_y + dy, sz + dz)] = p["gold_block"] if inner else p["dark_prismarine"]
        # Sponge room (2nd tier)
        for dx in (-3, -2, -1):
            for dy in (9, 10):
                for dz in (-1, 0):
                    out[(sx + dx, base_y + dy, sz + dz)] = p["wet_sponge"]
        spawns.extend([
            (sx, base_y + 9, sz, "elder_guardian", None),
            (sx - 6, base_y + 5, sz, "elder_guardian", None),
            (sx + 6, base_y + 5, sz, "elder_guardian", None),
            (sx, base_y + 3, sz - 14, "guardian", None),
            (sx - 10, base_y + 4, sz, "guardian", None),
            (sx + 10, base_y + 4, sz, "guardian", None),
            (sx, base_y + 4, sz + 10, "guardian", None),
        ])
        return _pack_info("ocean_monument", (sx, base_y + 6, sz), out, fluids, spawns, chests)

    if roll == 1:
        # Sunken Shipwreck
        sy = max(-40, h)
        for dx in range(-2, 3):
            for dz in range(-6, 7):
                out[(sx + dx, sy, sz + dz)] = p["oak_planks"]
                if abs(dx) == 2 or abs(dz) == 6:
                    out[(sx + dx, sy + 1, sz + dz)] = p["oak_log"]
                    out[(sx + dx, sy + 2, sz + dz)] = p["oak_planks"]
                else:
                    out[(sx + dx, sy + 1, sz + dz)] = p["water"]
                    fluids.add((sx + dx, sy + 1, sz + dz))
        for my in range(1, 8):
            out[(sx, sy + my, sz)] = p["oak_log"]
        out[(sx + 1, sy + 1, sz + 4)] = p["chest_s"]
        out[(sx - 1, sy + 1, sz - 4)] = p["chest_n"]
        out[(sx, sy + 1, sz + 1)] = p["chest_e"]
        chests.extend([
            (sx + 1, sy + 1, sz + 4, "shipwreck_map"),
            (sx - 1, sy + 1, sz - 4, "shipwreck_supply"),
            (sx, sy + 1, sz + 1, "shipwreck_treasure"),
        ])
        return _pack_info("shipwreck", (sx, sy + 2, sz), out, fluids, spawns, chests)

    # Ocean Ruin (warm -> sandstone + suspicious_sand, cold -> stone_bricks + suspicious_gravel)
    sy = max(-40, h)
    warm = kind == _WARM_OCEAN
    wall = p["cut_sandstone"] if warm else p["mossy_stone_bricks"]
    sus = p["sus_sand"] if warm else p["sus_gravel"]
    for wy in range(sy, sy + 4):
        for dx in range(-3, 4):
            for dz in range(-3, 4):
                edge = abs(dx) == 3 or abs(dz) == 3
                if wy == sy:
                    out[(sx + dx, wy, sz + dz)] = sus if ((dx + dz) & 1 and not edge) else wall
                elif edge:
                    out[(sx + dx, wy, sz + dz)] = wall
                else:
                    out[(sx + dx, wy, sz + dz)] = p["water"]
                    fluids.add((sx + dx, wy, sz + dz))
    out[(sx, sy + 1, sz + 2)] = p["chest_n"]
    chests.append((sx, sy + 1, sz + 2, "ocean_ruin"))
    spawns.extend([(sx - 1, sy + 1, sz, "drowned", None), (sx + 1, sy + 1, sz - 1, "drowned", None), (sx, sy + 1, sz - 2, "drowned", None)])
    return _pack_info("ocean_ruin", (sx, sy + 1, sz), out, fluids, spawns, chests)


@lru_cache(maxsize=16)
def dungeon_structure(seed: int, sea_level: int, rx: int, rz: int, col_fn) -> StructureInfo | None:
    """Return an underground Monster Room (dungeon) in a 6x6 chunk grid."""
    h_val = _splitmix64(seed ^ (rx * 2654435761) ^ (rz * 2246822519) ^ 0xD016E01)
    if (h_val & 1) != 0:
        return None
    span = DUNGEON_REGION_BLOCKS - 16
    sx = rx * DUNGEON_REGION_BLOCKS + 8 + (h_val % span)
    sz = rz * DUNGEON_REGION_BLOCKS + 8 + ((h_val >> 16) % span)
    h, _ = col_fn(sx, sz)
    sy = -36 + ((h_val >> 28) % 68)
    if sy + 8 >= h:
        return None
    p = _classic_palette()
    out: dict[tuple[int, int, int], int] = {}
    for wy in range(sy, sy + 5):
        for dx in range(-3, 4):
            for dz in range(-3, 4):
                edge = abs(dx) == 3 or abs(dz) == 3
                if wy == sy:
                    r = _splitmix64((sx + dx) * 19349663 ^ (sz + dz) * 83492791) & 3
                    out[(sx + dx, wy, sz + dz)] = p["mossy_cobblestone"] if r != 0 else p["cobblestone"]
                elif edge or wy == sy + 4:
                    out[(sx + dx, wy, sz + dz)] = p["cobblestone"]
                else:
                    out[(sx + dx, wy, sz + dz)] = p["air"]
    spawner_kind = ("zombie", "skeleton", "spider")[(h_val >> 40) % 3]
    out[(sx, sy + 1, sz)] = p["spawner"]
    out[(sx - 2, sy + 1, sz)] = p["chest_e"]
    chests = [(sx - 2, sy + 1, sz, "simple_dungeon")]
    if (h_val >> 44) & 1:
        out[(sx, sy + 1, sz - 2)] = p["chest_s"]
        chests.append((sx, sy + 1, sz - 2, "simple_dungeon"))
    return _pack_info("dungeon", (sx, sy + 1, sz), out, set(), [], chests, spawners=[(sx, sy + 1, sz, spawner_kind)])
