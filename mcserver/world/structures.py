"""Deterministic region-based Overworld structures: multi-building biome villages,
desert wells, watchtowers, swamp witch huts, and ruined portals.

Provides `decorate_chunk`, `block_at`, `spawns_in_chunk`, `chests_in_chunk`, and
`nearest_structure` without any runtime dependencies beyond 26.1 interaction data.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import weakref

from ..interaction_data import interaction_data
from .structure_blocks import StructureBlocks, chunk_population
from .end_portal import EndPortalSquare
from .classic_structures import (
    DUNGEON_REGION_CHUNKS,
    OCEAN_REGION_CHUNKS,
    StructureInfo,
    _splitmix64,
    classic_land_structure,
    dungeon_structure,
    ocean_structure,
)

REGION_CHUNKS = 14  # 224x224 blocks per region
REGION_BLOCKS = REGION_CHUNKS * 16
MARGIN = 38  # Keeps the full ~68x68 village footprint inside its own region

# Biome indices matching landscape.py
_PLAIN, _FOREST, _DESERT, _TAIGA, _SNOW = 0, 1, 2, 3, 4
_BIRCH, _SAVANNA, _SWAMP = 9, 10, 11
_FLOWER_FOREST, _MEADOW, _DARK_FOREST = 13, 15, 16
_VILLAGE_BIOMES = frozenset((_PLAIN, _DESERT, _SAVANNA, _TAIGA, _SNOW, _MEADOW, _FLOWER_FOREST, _BIRCH))
_OCEAN_KINDS = frozenset(("ocean_monument", "shipwreck", "ocean_ruin", "buried_treasure"))


@lru_cache(maxsize=1)
def _palette() -> dict[str, int]:
    b = interaction_data().by_name
    return {
        "air": 0,
        "water": b["water"].default,
        "lava": b["lava"].default,
        "cobblestone": b["cobblestone"].default,
        "mossy_cobblestone": b["mossy_cobblestone"].default,
        "dirt_path": b["dirt_path"].default,
        "snow_block": b["snow_block"].default,
        "sandstone": b["sandstone"].default,
        "cut_sandstone": b["cut_sandstone"].default,
        "smooth_sandstone": b["smooth_sandstone"].default,
        "sandstone_slab_bot": b["sandstone_slab"].state(type="bottom", waterlogged=False),
        "sandstone_slab_top": b["sandstone_slab"].state(type="top", waterlogged=False),
        "oak_planks": b["oak_planks"].default,
        "oak_log": b["oak_log"].state(axis="y"),
        "oak_slab_top": b["oak_slab"].state(type="top", waterlogged=False),
        "oak_slab_bot": b["oak_slab"].state(type="bottom", waterlogged=False),
        "oak_fence": b["oak_fence"].default,
        "oak_door_low": b["oak_door"].state(facing="north", half="lower", hinge="left", open=False, powered=False),
        "oak_door_high": b["oak_door"].state(facing="north", half="upper", hinge="left", open=False, powered=False),
        "spruce_planks": b["spruce_planks"].default,
        "spruce_log": b["spruce_log"].state(axis="y"),
        "spruce_slab_top": b["spruce_slab"].state(type="top", waterlogged=False),
        "spruce_slab_bot": b["spruce_slab"].state(type="bottom", waterlogged=False),
        "spruce_fence": b["spruce_fence"].default,
        "spruce_door_low": b["spruce_door"].state(facing="north", half="lower", hinge="left", open=False, powered=False),
        "spruce_door_high": b["spruce_door"].state(facing="north", half="upper", hinge="left", open=False, powered=False),
        "acacia_planks": b["acacia_planks"].default,
        "acacia_log": b["acacia_log"].state(axis="y"),
        "acacia_slab_top": b["acacia_slab"].state(type="top", waterlogged=False),
        "acacia_slab_bot": b["acacia_slab"].state(type="bottom", waterlogged=False),
        "acacia_fence": b["acacia_fence"].default,
        "acacia_door_low": b["acacia_door"].state(facing="north", half="lower", hinge="left", open=False, powered=False),
        "acacia_door_high": b["acacia_door"].state(facing="north", half="upper", hinge="left", open=False, powered=False),
        "glass_pane": b["glass_pane"].default,
        "torch": b["torch"].default,
        "lantern": b["lantern"].state(hanging=False, waterlogged=False),
        "hanging_lantern": b["lantern"].state(hanging=True, waterlogged=False),
        "crafting_table": b["crafting_table"].default,
        "barrel": b["barrel"].state(facing="up", open=False),
        "chest": b["chest"].state(facing="south", type="single", waterlogged=False),
        "bell": b["bell"].state(attachment="floor", facing="north", powered=False),
        "hay_block": b["hay_block"].default,
        "farmland": b["farmland"].state(moisture=7),
        "wheat": b["wheat"].state(age=7),
        "carrots": b["carrots"].state(age=7),
        "potatoes": b["potatoes"].state(age=7),
        "beetroots": b["beetroots"].state(age=3),
        "composter": b["composter"].state(level=4),
        "blast_furnace": b["blast_furnace"].state(facing="south", lit=True),
        "grindstone": b["grindstone"].state(face="floor", facing="north"),
        "anvil": b["anvil"].state(facing="north"),
        "iron_bars": b["iron_bars"].default,
        "lectern": b["lectern"].state(facing="south", has_book=False, powered=False),
        "bookshelf": b["bookshelf"].default,
        "brewing_stand": b["brewing_stand"].default,
        "smoker": b["smoker"].state(facing="south", lit=True),
        "fletching_table": b["fletching_table"].default,
        "smithing_table": b["smithing_table"].default,
        "stonecutter": b["stonecutter"].state(facing="south"),
        "loom": b["loom"].state(facing="south"),
        "cartography_table": b["cartography_table"].default,
        "cauldron": b["cauldron"].default,
        "campfire": b["campfire"].state(facing="north", lit=True, signal_fire=False, waterlogged=False),
        "ladder_n": b["ladder"].state(facing="south", waterlogged=False),
        "white_bed_foot": b["white_bed"].state(facing="north", occupied=False, part="foot"),
        "white_bed_head": b["white_bed"].state(facing="north", occupied=False, part="head"),
        "yellow_bed_foot": b["yellow_bed"].state(facing="north", occupied=False, part="foot"),
        "yellow_bed_head": b["yellow_bed"].state(facing="north", occupied=False, part="head"),
        "red_bed_foot": b["red_bed"].state(facing="north", occupied=False, part="foot"),
        "red_bed_head": b["red_bed"].state(facing="north", occupied=False, part="head"),
        "terracotta": b["terracotta"].default,
        "netherrack": b["netherrack"].default,
        "magma_block": b["magma_block"].default,
        "obsidian": b["obsidian"].default,
        "crying_obsidian": b["crying_obsidian"].default,
        "gold_block": b["gold_block"].default,
        "red_mushroom": b["red_mushroom"].default,
        "stone_bricks": b["stone_bricks"].default,
        "mossy_stone_bricks": b["mossy_stone_bricks"].default,
        "cracked_stone_bricks": b["cracked_stone_bricks"].default,
        "spawner": b["spawner"].default,
        "oak_slab_oak": b["oak_slab"].state(type="top", waterlogged=False),
        "epf_n0": b["end_portal_frame"].state(facing="north", eye=False),
        "epf_n1": b["end_portal_frame"].state(facing="north", eye=True),
        "epf_s0": b["end_portal_frame"].state(facing="south", eye=False),
        "epf_s1": b["end_portal_frame"].state(facing="south", eye=True),
        "epf_e0": b["end_portal_frame"].state(facing="east", eye=False),
        "epf_e1": b["end_portal_frame"].state(facing="east", eye=True),
        "epf_w0": b["end_portal_frame"].state(facing="west", eye=False),
        "epf_w1": b["end_portal_frame"].state(facing="west", eye=True),
    }


def _village_theme(kind: int, p: dict[str, int]) -> dict[str, int]:
    if kind == _DESERT:
        return {
            "wall": p["cut_sandstone"],
            "pillar": p["sandstone"],
            "floor": p["smooth_sandstone"],
            "foundation": p["sandstone"],
            "roof_main": p["smooth_sandstone"],
            "roof_eave": p["sandstone_slab_top"],
            "roof_cap": p["sandstone_slab_bot"],
            "fence": p["oak_fence"],
            "door_low": p["oak_door_low"],
            "door_high": p["oak_door_high"],
            "road": p["smooth_sandstone"],
            "bed_foot": p["yellow_bed_foot"],
            "bed_head": p["yellow_bed_head"],
            "lamp_top": p["torch"],
        }
    if kind == _SAVANNA:
        return {
            "wall": p["acacia_planks"],
            "pillar": p["acacia_log"],
            "floor": p["cobblestone"],
            "foundation": p["cobblestone"],
            "roof_main": p["acacia_planks"],
            "roof_eave": p["acacia_slab_top"],
            "roof_cap": p["acacia_slab_bot"],
            "fence": p["acacia_fence"],
            "door_low": p["acacia_door_low"],
            "door_high": p["acacia_door_high"],
            "road": p["dirt_path"],
            "bed_foot": p["red_bed_foot"],
            "bed_head": p["red_bed_head"],
            "lamp_top": p["torch"],
        }
    if kind == _TAIGA:
        return {
            "wall": p["spruce_planks"],
            "pillar": p["spruce_log"],
            "floor": p["mossy_cobblestone"],
            "foundation": p["cobblestone"],
            "roof_main": p["spruce_planks"],
            "roof_eave": p["spruce_slab_top"],
            "roof_cap": p["spruce_slab_bot"],
            "fence": p["spruce_fence"],
            "door_low": p["spruce_door_low"],
            "door_high": p["spruce_door_high"],
            "road": p["dirt_path"],
            "bed_foot": p["red_bed_foot"],
            "bed_head": p["red_bed_head"],
            "lamp_top": p["lantern"],
        }
    if kind == _SNOW:
        return {
            "wall": p["spruce_planks"],
            "pillar": p["spruce_log"],
            "floor": p["cobblestone"],
            "foundation": p["cobblestone"],
            "roof_main": p["snow_block"],
            "roof_eave": p["spruce_slab_top"],
            "roof_cap": p["spruce_slab_bot"],
            "fence": p["spruce_fence"],
            "door_low": p["spruce_door_low"],
            "door_high": p["spruce_door_high"],
            "road": p["dirt_path"],
            "bed_foot": p["white_bed_foot"],
            "bed_head": p["white_bed_head"],
            "lamp_top": p["lantern"],
        }
    return {
        "wall": p["oak_planks"],
        "pillar": p["oak_log"],
        "floor": p["cobblestone"],
        "foundation": p["cobblestone"],
        "roof_main": p["oak_planks"],
        "roof_eave": p["oak_slab_top"],
        "roof_cap": p["oak_slab_bot"],
        "fence": p["oak_fence"],
        "door_low": p["oak_door_low"],
        "door_high": p["oak_door_high"],
        "road": p["dirt_path"],
        "bed_foot": p["white_bed_foot"],
        "bed_head": p["white_bed_head"],
        "lamp_top": p["lantern"],
    }


def _fill_foundation(
    ox: int,
    oy: int,
    oz: int,
    dx0: int,
    dx1: int,
    dz0: int,
    dz1: int,
    clear_h: int,
    floor_block: int,
    skirt_block: int,
    col_fn,
    out: dict[tuple[int, int, int], int],
) -> None:
    """Clear interior volume above `(dx0..dx1, dz0..dz1)` and build terrain skirt downward."""
    for dx in range(dx0, dx1 + 1):
        wx = ox + dx
        for dz in range(dz0, dz1 + 1):
            wz = oz + dz
            ground = col_fn(wx, wz)[0]
            down = max(oy - 7, min(oy - 1, ground))
            for wy in range(down, oy):
                out[(wx, wy, wz)] = skirt_block
            out[(wx, oy, wz)] = floor_block
            for dy in range(1, clear_h + 1):
                out[(wx, oy + dy, wz)] = 0


def _build_desert_well(ox: int, oy: int, oz: int, p: dict[str, int], out: dict, fluids: set) -> None:
    ss = p["sandstone"]
    slab = p["sandstone_slab_bot"]
    wat = p["water"]
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy - 1, oz + dz)] = ss
            out[(ox + dx, oy, oz + dz)] = ss
            for dy in range(1, 5):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dx, dz in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
        pos = (ox + dx, oy, oz + dz)
        out[pos] = wat
        fluids.add(pos)
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        out[(ox + dx, oy + 1, oz + dz)] = slab
    for dx in (-1, 1):
        for dz in (-1, 1):
            out[(ox + dx, oy + 2, oz + dz)] = ss
            out[(ox + dx, oy + 3, oz + dz)] = ss
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            out[(ox + dx, oy + 4, oz + dz)] = slab
    out[(ox, oy + 4, oz)] = ss


def _build_watchtower(ox: int, oy: int, oz: int, p: dict[str, int], out: dict) -> None:
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy - 1, oz + dz)] = p["mossy_cobblestone"]
            out[(ox + dx, oy, oz + dz)] = p["mossy_cobblestone"] if max(abs(dx), abs(dz)) <= 2 else p["cobblestone"]
            for dy in range(1, 9):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dx in (-2, 2):
        for dz in (-2, 2):
            for dy in range(1, 8):
                out[(ox + dx, oy + dy, oz + dz)] = p["oak_log"] if dy > 2 else p["mossy_cobblestone"]
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy + 5, oz + dz)] = p["oak_planks"]
            if abs(dx) == 2 or abs(dz) == 2:
                out[(ox + dx, oy + 6, oz + dz)] = p["oak_fence"]
            out[(ox + dx, oy + 8, oz + dz)] = p["oak_slab_bot"]
    out[(ox, oy + 6, oz)] = p["lantern"]


def _build_witch_hut(ox: int, oy: int, oz: int, p: dict[str, int], col_fn, out: dict, spawns: list) -> None:
    by = oy + 3
    # Stilts down to swamp ground
    for dx in (-2, 2):
        for dz in (-2, 3):
            g = col_fn(ox + dx, oz + dz)[0]
            for wy in range(min(g, by - 1), by):
                out[(ox + dx, wy, oz + dz)] = p["oak_log"]
    for dx in range(-2, 3):
        for dz in range(-2, 4):
            out[(ox + dx, by, oz + dz)] = p["spruce_planks"]
            for dy in range(1, 5):
                out[(ox + dx, by + dy, oz + dz)] = 0
    for dy in range(1, 4):
        for dx in range(-2, 3):
            for dz in range(-2, 4):
                if abs(dx) == 2 or dz in (-2, 3):
                    out[(ox + dx, by + dy, oz + dz)] = p["spruce_planks"]
    out[(ox, by + 1, oz - 2)] = 0
    out[(ox, by + 2, oz - 2)] = 0
    out[(ox, by + 1, oz + 3)] = p["glass_pane"]
    for dx in range(-2, 3):
        for dz in range(-2, 4):
            out[(ox + dx, by + 4, oz + dz)] = p["spruce_slab_bot"]
    out[(ox - 1, by + 1, oz + 2)] = p["cauldron"]
    out[(ox + 1, by + 1, oz + 2)] = p["crafting_table"]
    out[(ox - 1, by + 1, oz)] = p["red_mushroom"]
    spawns.append((ox, by + 1, oz + 1, "witch", None))


def _build_ruined_portal(ox: int, oy: int, oz: int, p: dict[str, int], out: dict) -> None:
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            out[(ox + dx, oy, oz + dz)] = p["magma_block"] if (dx + dz) % 5 == 0 else p["netherrack"]
            for dy in range(1, 6):
                out[(ox + dx, oy + dy, oz + dz)] = 0
    for dx in (-1, 0, 1, 2):
        out[(ox + dx, oy, oz)] = p["obsidian"]
    for dy in range(1, 5):
        out[(ox - 1, oy + dy, oz)] = p["crying_obsidian"] if dy == 3 else p["obsidian"]
    for dy in range(1, 4):
        out[(ox + 2, oy + dy, oz)] = p["obsidian"]
    out[(ox - 1, oy + 5, oz)] = p["obsidian"]
    out[(ox, oy + 5, oz)] = p["crying_obsidian"]
    out[(ox + 1, oy + 1, oz + 1)] = p["gold_block"]


def _build_plaza_well(ox: int, oy: int, oz: int, t: dict[str, int], p: dict[str, int], col_fn, out: dict, fluids: set) -> None:
    """Central village plaza with cobblestone/sandstone well, meeting bell, lamps, and hay."""
    _fill_foundation(ox, oy, oz, -4, 4, -4, 4, 6, t["road"], t["foundation"], col_fn, out)
    # 3x3 well rim centered at (ox, oy, oz)
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            out[(ox + dx, oy + 1, oz + dz)] = t["foundation"]
            out[(ox + dx, oy + 4, oz + dz)] = t["roof_cap"]
    for dy in range(oy - 3, oy + 2):
        pos = (ox, dy, oz)
        out[pos] = p["water"]
        fluids.add(pos)
    out[(ox, oy - 4, oz)] = t["foundation"]
    for dx in (-1, 1):
        for dz in (-1, 1):
            out[(ox + dx, oy + 2, oz + dz)] = t["fence"]
            out[(ox + dx, oy + 3, oz + dz)] = t["fence"]
    # Meeting bell on post beside well
    out[(ox + 3, oy + 1, oz)] = p["bell"]
    # Plaza lanterns on corner fence posts + hay bales
    for dx, dz in ((-3, -3), (3, 3)):
        out[(ox + dx, oy + 1, oz + dz)] = t["pillar"]
        out[(ox + dx, oy + 2, oz + dz)] = t["fence"]
        out[(ox + dx, oy + 3, oz + dz)] = t["lamp_top"]
    out[(ox - 3, oy + 1, oz + 2)] = p["hay_block"]
    out[(ox - 3, oy + 1, oz + 3)] = p["hay_block"]
    out[(ox - 3, oy + 2, oz + 3)] = p["hay_block"]


def _build_house(
    ox: int,
    oy: int,
    oz: int,
    t: dict[str, int],
    p: dict[str, int],
    col_fn,
    out: dict,
    chests: list,
    spawns: list,
    workstation_key: str,
    profession: str,
    *,
    with_chest: bool = False,
    with_bed: bool = True,
) -> None:
    """7x6x7 biome-styled villager house with foundation, door, windows, roof, bed, workstation & optional chest."""
    _fill_foundation(ox, oy, oz, -3, 3, -3, 3, 6, t["floor"], t["foundation"], col_fn, out)
    for dy in range(1, 4):
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                if abs(dx) == 2 or abs(dz) == 2:
                    out[(ox + dx, oy + dy, oz + dz)] = (
                        t["pillar"] if (abs(dx) == 2 and abs(dz) == 2) else t["wall"]
                    )
    # Front door facing north (-z) + step
    out[(ox, oy + 1, oz - 2)] = t["door_low"]
    out[(ox, oy + 2, oz - 2)] = t["door_high"]
    out[(ox, oy, oz - 3)] = t["road"]
    # Windows
    out[(ox, oy + 2, oz + 2)] = p["glass_pane"]
    out[(ox - 2, oy + 2, oz)] = p["glass_pane"]
    out[(ox + 2, oy + 2, oz)] = p["glass_pane"]
    # Gabled biome roof
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            out[(ox + dx, oy + 4, oz + dz)] = t["roof_main"] if max(abs(dx), abs(dz)) <= 2 else t["roof_eave"]
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            out[(ox + dx, oy + 5, oz + dz)] = t["roof_cap"]
    # Interior furnishings
    out[(ox - 1, oy + 1, oz + 1)] = p[workstation_key]
    if workstation_key == "librarian" or profession == "librarian":
        out[(ox - 1, oy + 1, oz)] = p["bookshelf"]
        out[(ox - 1, oy + 2, oz)] = p["bookshelf"]
        out[(ox - 1, oy + 1, oz - 1)] = p["bookshelf"]
    if with_bed:
        out[(ox + 1, oy + 1, oz + 1)] = t["bed_foot"]
        out[(ox + 1, oy + 1, oz)] = t["bed_head"]
    if with_chest:
        out[(ox - 1, oy + 1, oz)] = p["chest"]
        chests.append((ox - 1, oy + 1, oz, "village_house"))
    else:
        out[(ox + 1, oy + 1, oz - 1)] = p["crafting_table"]
    out[(ox, oy + 3, oz)] = p["torch"]
    spawns.append((ox, oy + 1, oz, "villager", profession))


def _build_blacksmith(
    ox: int,
    oy: int,
    oz: int,
    t: dict[str, int],
    p: dict[str, int],
    col_fn,
    out: dict,
    fluids: set,
    chests: list,
    spawns: list,
) -> None:
    """Classic open forge + enclosed armory room with blast furnace, grindstone, anvil, lava & chest."""
    _fill_foundation(ox, oy, oz, -4, 4, -3, 3, 6, t["floor"], t["foundation"], col_fn, out)
    # Enclosed back/right smith room (-4..0 in x, -2..2 in z)
    for dy in range(1, 4):
        for dx in range(-4, 1):
            for dz in range(-2, 3):
                if dx in (-4, 0) or dz in (-2, 2):
                    out[(ox + dx, oy + dy, oz + dz)] = (
                        t["pillar"] if (dx in (-4, 0) and dz in (-2, 2)) else t["wall"]
                    )
    out[(ox - 2, oy + 1, oz - 2)] = t["door_low"]
    out[(ox - 2, oy + 2, oz - 2)] = t["door_high"]
    out[(ox - 1, oy + 2, oz + 2)] = p["glass_pane"]
    # Roof over full forge + room
    for dx in range(-4, 5):
        for dz in range(-3, 4):
            out[(ox + dx, oy + 4, oz + dz)] = t["foundation"]
    # Open porch pillars
    for dz in (-2, 2):
        for dy in range(1, 4):
            out[(ox + 4, oy + dy, oz + dz)] = t["pillar"]
    # Lava forge basin (on porch right side)
    for dx in range(1, 4):
        out[(ox + dx, oy + 1, oz + 1)] = t["foundation"]
        out[(ox + dx, oy + 1, oz + 2)] = t["foundation"]
    lava_pos = (ox + 2, oy + 1, oz + 1)
    out[lava_pos] = p["lava"]
    fluids.add(lava_pos)
    out[(ox + 2, oy + 2, oz + 1)] = p["iron_bars"]
    out[(ox + 1, oy + 1, oz)] = p["blast_furnace"]
    out[(ox + 3, oy + 1, oz - 1)] = p["anvil"]
    out[(ox + 1, oy + 1, oz - 1)] = p["grindstone"]
    # Blacksmith loot chest inside room
    chest_pos = (ox - 3, oy + 1, oz + 1)
    out[chest_pos] = p["chest"]
    chests.append((*chest_pos, "blacksmith"))
    out[(ox - 1, oy + 1, oz + 1)] = t["bed_foot"]
    out[(ox - 1, oy + 1, oz)] = t["bed_head"]
    out[(ox - 2, oy + 3, oz)] = p["torch"]
    spawns.append((ox + 2, oy + 1, oz - 2, "villager", "armorer"))


def _build_church(
    ox: int,
    oy: int,
    oz: int,
    t: dict[str, int],
    p: dict[str, int],
    col_fn,
    out: dict,
    spawns: list,
) -> None:
    """Cobblestone/sandstone cleric temple tower with brewing stand & stained lantern spire."""
    _fill_foundation(ox, oy, oz, -3, 3, -3, 3, 10, t["foundation"], t["foundation"], col_fn, out)
    for dy in range(1, 9):
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                if abs(dx) == 2 or abs(dz) == 2:
                    if dy <= 5 or abs(dx) <= 2:
                        out[(ox + dx, oy + dy, oz + dz)] = t["foundation"]
    out[(ox, oy + 1, oz - 2)] = t["door_low"]
    out[(ox, oy + 2, oz - 2)] = t["door_high"]
    out[(ox, oy + 3, oz + 2)] = p["glass_pane"]
    out[(ox - 2, oy + 3, oz)] = p["glass_pane"]
    out[(ox + 2, oy + 3, oz)] = p["glass_pane"]
    # Battlements at dy=9
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            if (abs(dx) == 2 or abs(dz) == 2) and ((dx + dz) & 1) == 0:
                out[(ox + dx, oy + 9, oz + dz)] = t["foundation"]
            else:
                out[(ox + dx, oy + 8, oz + dz)] = t["floor"]
    # Brewing altar + ladder
    out[(ox, oy + 1, oz + 1)] = t["foundation"]
    out[(ox, oy + 2, oz + 1)] = p["brewing_stand"]
    for dy in range(1, 9):
        out[(ox - 1, oy + dy, oz - 1)] = p["ladder_n"]
    out[(ox, oy + 9, oz)] = p["lantern"]
    spawns.append((ox + 1, oy + 1, oz, "villager", "cleric"))


def _build_farm(
    ox: int,
    oy: int,
    oz: int,
    t: dict[str, int],
    p: dict[str, int],
    col_fn,
    out: dict,
    fluids: set,
    spawns: list,
    crop_a: str,
    crop_b: str,
) -> None:
    """9x7 irrigated village farm plot with water trench, mature crops & composter."""
    _fill_foundation(ox, oy, oz, -4, 4, -3, 3, 4, p["farmland"], t["foundation"], col_fn, out)
    # Log border around perimeter
    for dx in range(-4, 5):
        out[(ox + dx, oy, oz - 3)] = t["pillar"]
        out[(ox + dx, oy, oz + 3)] = t["pillar"]
    for dz in range(-3, 4):
        out[(ox - 4, oy, oz + dz)] = t["pillar"]
        out[(ox + 4, oy, oz + dz)] = t["pillar"]
    # Central water canal
    for dx in range(-3, 4):
        wpos = (ox + dx, oy, oz)
        out[wpos] = p["water"]
        fluids.add(wpos)
        out[(ox + dx, oy + 1, oz - 2)] = p[crop_a]
        out[(ox + dx, oy + 1, oz - 1)] = p[crop_a]
        out[(ox + dx, oy + 1, oz + 1)] = p[crop_b]
        out[(ox + dx, oy + 1, oz + 2)] = p[crop_b]
    out[(ox - 4, oy + 1, oz)] = p["composter"]
    out[(ox + 4, oy + 1, oz)] = t["lamp_top"]
    spawns.append((ox, oy + 1, oz - 2, "villager", "farmer"))


def _build_butcher_pen(
    ox: int,
    oy: int,
    oz: int,
    t: dict[str, int],
    p: dict[str, int],
    col_fn,
    out: dict,
    spawns: list,
    roll: int,
) -> None:
    """Butcher smokehouse + fenced livestock yard."""
    _build_house(ox, oy, oz, t, p, col_fn, out, [], spawns, "smoker", "butcher", with_bed=True)
    # Adjacent fenced pen at oz + 4 .. oz + 8
    _fill_foundation(ox, oy, oz, -3, 3, 4, 8, 3, t["road"], t["foundation"], col_fn, out)
    for dx in range(-3, 4):
        for dz in range(4, 9):
            if dx in (-3, 3) or dz == 8:
                out[(ox + dx, oy + 1, oz + dz)] = t["fence"]
    out[(ox, oy + 1, oz + 8)] = 0
    out[(ox - 2, oy + 1, oz + 7)] = p["hay_block"]
    spawns.append((ox - 1, oy + 1, oz + 6, "cow" if (roll & 1) else "pig", None))
    spawns.append((ox + 1, oy + 1, oz + 6, "sheep", None))


def _carve_road(
    sx: int,
    sz: int,
    dx: int,
    dz: int,
    length: int,
    sea_level: int,
    ref_y: int,
    t: dict[str, int],
    col_fn,
    out: dict,
) -> None:
    """Lay a 3-wide stepped road segment hugging terrain height without filling water."""
    road = t["road"]
    base = t["foundation"]
    for step in range(4, length + 1):
        cx = sx + dx * step
        cz = sz + dz * step
        for w in (-1, 0, 1):
            wx = cx + (dz * w)
            wz = cz + (dx * w)
            gy = col_fn(wx, wz)[0]
            if gy <= sea_level or abs(gy - ref_y) > 9:
                continue
            out[(wx, gy - 1, wz)] = base
            out[(wx, gy, wz)] = road
            for dy in range(1, 5):
                if (wx, gy + dy, wz) not in out:
                    out[(wx, gy + dy, wz)] = 0
        if step % 9 == 0:
            side = 2
            lx = cx + (dz * side)
            lz = cz + (dx * side)
            gy = col_fn(lx, lz)[0]
            if gy > sea_level and abs(gy - ref_y) <= 8:
                out[(lx, gy + 1, lz)] = t["fence"]
                out[(lx, gy + 2, lz)] = t["lamp_top"]


def _build_village(sx: int, sy: int, sz: int, kind: int, sea_level: int, h_val: int, col_fn) -> StructureInfo:
    p = _palette()
    t = _village_theme(kind, p)
    out: dict[tuple[int, int, int], int] = {}
    fluids: set[tuple[int, int, int]] = set()
    spawns: list[tuple[int, int, int, str, str | None]] = []
    chests: list[tuple[int, int, int, str]] = []

    # 1. Central Plaza + Bell + Well
    _build_plaza_well(sx, sy, sz, t, p, col_fn, out, fluids)

    # 2. Four Cardinal Roads
    for rdx, rdz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        _carve_road(sx, sz, rdx, rdz, 25, sea_level, sy, t, col_fn, out)

    def plot_ok(bx: int, bz: int, margin: int = 4) -> int | None:
        by = col_fn(bx, bz)[0]
        if by <= sea_level + 1 or abs(by - sy) > 8:
            return None
        for cx, cz in ((bx - margin, bz - margin), (bx + margin, bz + margin)):
            if col_fn(cx, cz)[0] <= sea_level:
                return None
        return by

    # 3. Core Village Districts along Roads (offsets chosen so buildings never collide!)
    extra_pool_a = (
        ("fletching_table", "fletcher"),
        ("smithing_table", "toolsmith"),
        ("grindstone", "weaponsmith"),
        ("stonecutter", "mason"),
    )
    extra_pool_b = (
        ("loom", "shepherd"),
        ("cartography_table", "cartographer"),
        ("barrel", "fisherman"),
        ("cauldron", "leatherworker"),
    )
    ws_a, prof_a = extra_pool_a[(h_val >> 24) & 3]
    ws_b, prof_b = extra_pool_b[(h_val >> 26) & 3]

    if (by := plot_ok(sx + 13, sz - 9, 4)) is not None:
        _build_blacksmith(sx + 13, by, sz - 9, t, p, col_fn, out, fluids, chests, spawns)
    if (by := plot_ok(sx - 13, sz - 9, 3)) is not None:
        _build_house(sx - 13, by, sz - 9, t, p, col_fn, out, chests, spawns, "lectern", "librarian", with_chest=True)
    if (by := plot_ok(sx + 13, sz + 9, 3)) is not None:
        _build_church(sx + 13, by, sz + 9, t, p, col_fn, out, spawns)
    if (by := plot_ok(sx - 13, sz + 9, 3)) is not None:
        _build_butcher_pen(sx - 13, by, sz + 9, t, p, col_fn, out, spawns, h_val)
    if (by := plot_ok(sx - 21, sz, 4)) is not None:
        _build_farm(sx - 21, by, sz, t, p, col_fn, out, fluids, spawns, "wheat", "carrots")
    if (by := plot_ok(sx + 21, sz, 4)) is not None:
        _build_farm(sx + 21, by, sz, t, p, col_fn, out, fluids, spawns, "potatoes", "beetroots")
    if (by := plot_ok(sx, sz - 17, 3)) is not None:
        _build_house(sx, by, sz - 17, t, p, col_fn, out, chests, spawns, ws_a, prof_a, with_chest=True)
    if (by := plot_ok(sx, sz + 17, 3)) is not None:
        _build_house(sx, by, sz + 17, t, p, col_fn, out, chests, spawns, ws_b, prof_b)

    # 4. Town Defenders & Ambient Pets in Central Plaza
    spawns.append((sx + 2, sy + 1, sz - 2, "iron_golem", None))
    spawns.append((sx - 2, sy + 1, sz - 2, "cat", None))
    if kind == _DESERT:
        spawns.append((sx + 2, sy + 1, sz + 2, "camel", None))

    xs = [k[0] for k in out]
    ys = [k[1] for k in out]
    zs = [k[2] for k in out]
    bbox = (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))
    return StructureInfo(
        kind="village",
        center=(sx, sy + 1, sz),
        bbox=bbox,
        blocks=StructureBlocks(out, fluids),
        spawns=tuple(spawns),
        chests=tuple(chests),
    )


def _starter_village_region(seed: int, sea_level: int, col_fn) -> tuple[int, int] | None:
    """Pick a deterministic cardinal neighbor of (0,0) for a starter village near spawn."""
    candidates = ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1))
    order_start = _splitmix64(seed ^ 0x51A7E1) & 7
    span = REGION_BLOCKS - 2 * MARGIN
    for i in range(8):
        rx, rz = candidates[(order_start + i) & 7]
        h_val = _splitmix64(seed ^ (rx * 341873128712) ^ (rz * 132897987541))
        sx = rx * REGION_BLOCKS + MARGIN + (h_val % span)
        sz = rz * REGION_BLOCKS + MARGIN + ((h_val >> 20) % span)
        h, kind = col_fn(sx, sz)
        if h > sea_level + 1 and kind in _VILLAGE_BIOMES:
            corners = [col_fn(sx + dx, sz + dz)[0] for dx in (-6, 6) for dz in (-6, 6)]
            if max(corners) - min(corners) <= 4 and min(corners) > sea_level:
                return (rx, rz)
    return None


@lru_cache(maxsize=16)
def _region_structure(seed: int, sea_level: int, caves: bool, rx: int, rz: int, gen_fn) -> StructureInfo | None:
    """Return StructureInfo or None for a 14x14 chunk region."""
    if rx == 0 and rz == 0:
        return None
    h_val = _splitmix64(seed ^ (rx * 341873128712) ^ (rz * 132897987541))
    span = REGION_BLOCKS - 2 * MARGIN
    sx = rx * REGION_BLOCKS + MARGIN + (h_val % span)
    sz = rz * REGION_BLOCKS + MARGIN + ((h_val >> 20) % span)
    h, kind = gen_fn(sx, sz)
    if h <= sea_level + 1 and kind != _SWAMP:
        return None
    corners = [gen_fn(sx + dx, sz + dz)[0] for dx in (-4, 4) for dz in (-4, 4)]

    # Check if this region is the starter village near spawn or rolls a village
    starter = (-1 <= rx <= 1 and -1 <= rz <= 1) and _starter_village_region(seed, sea_level, gen_fn) == (rx, rz)
    if kind in _VILLAGE_BIOMES and h > sea_level + 1 and (starter or (h_val >> 36) & 1 == 0):
        if max(corners) - min(corners) <= 5 and min(corners) > sea_level:
            return _build_village(sx, h, sz, kind, sea_level, h_val, gen_fn)

    p = _palette()
    out: dict[tuple[int, int, int], int] = {}
    fluids: set[tuple[int, int, int]] = set()
    spawns: list[tuple[int, int, int, str, str | None]] = []

    if kind == _SWAMP:
        _build_witch_hut(sx, max(h, sea_level), sz, p, gen_fn, out, spawns)
        skind = "witch_hut"
    else:
        if min(corners) > sea_level and max(corners) - min(corners) <= 5:
            classic = classic_land_structure(seed, sea_level, rx, rz, sx, h, sz, kind, h_val, gen_fn)
            if classic is not None:
                return classic
        if max(corners) - min(corners) > 2 or min(corners) <= sea_level:
            return None
        if ((h_val >> 40) & 3) == 0 or kind == _SNOW:
            _build_ruined_portal(sx, h, sz, p, out)
            skind = "ruined_portal"
        elif kind == _DESERT:
            _build_desert_well(sx, h, sz, p, out, fluids)
            skind = "desert_well"
        elif kind in (_FOREST, _BIRCH, _TAIGA, _FLOWER_FOREST, _DARK_FOREST):
            _build_watchtower(sx, h, sz, p, out)
            skind = "watchtower"
        else:
            _build_ruined_portal(sx, h, sz, p, out)
            skind = "ruined_portal"

    xs = [k[0] for k in out]
    ys = [k[1] for k in out]
    zs = [k[2] for k in out]
    return StructureInfo(
        kind=skind,
        center=(sx, h + 1, sz),
        bbox=(min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)),
        blocks=StructureBlocks(out, fluids),
        spawns=tuple(spawns),
        chests=(),
    )


@lru_cache(maxsize=32)
def _weak_column(source):
    # All callers hold the generator for the duration of a synchronous lookup.
    # A bound method in the region/chunk LRU keys would retain its sample cache.
    def column(x, z):
        return source()._column(x, z)
    return column


def _column_reader(gen):
    try:
        source = weakref.ref(gen)
    except TypeError:  # Custom slotted terrain providers without weak reference support.
        return gen._column
    return _weak_column(source)


def _get(gen, rx: int, rz: int) -> StructureInfo | None:
    return _region_structure(gen.seed, gen.sea_level, bool(gen.caves), rx, rz, _column_reader(gen))


# ---------------------------------------------------------------------
# Underground Strongholds (Ring 1: 3 at r=640..960, Ring 2: 6 at r=1600..2200)
# ---------------------------------------------------------------------
_STRONGHOLD_RINGS = ((3, 640, 960, 0x7310), (6, 1600, 2200, 0x9E42))
# Conservative inner square, accounting for rounding and the bounding boxes.
_STRONGHOLD_CLEAR = math.floor(min(r[1] for r in _STRONGHOLD_RINGS) / math.sqrt(2)) - 19


def _portal_center(sx, sy, sz):
    return sx + 11, sy + 3, sz


@lru_cache(maxsize=16)
def _stronghold_centers(seed: int) -> tuple[tuple[int, int, int, int, int, int, int, int], ...]:
    """Return compact bounding metadata `(bx0, bz0, bx1, bz1, idx, sx, sy, sz)` for 9 seeded strongholds."""
    out = []
    idx = 0
    for count, rmin, rmax, salt in _STRONGHOLD_RINGS:
        angle0 = ((_splitmix64(seed ^ salt) & 0xFFFF) / 65536.0) * math.tau
        for i in range(count):
            h = _splitmix64(seed ^ salt ^ (i * 0x9E3779B1))
            ang = angle0 + i * (math.tau / count) + (((h & 0xFF) / 255.0) - 0.5) * 0.35
            dist = rmin + ((h >> 8) % (rmax - rmin + 1))
            sx = round(math.cos(ang) * dist)
            sz = round(math.sin(ang) * dist)
            sy = -18
            out.append((sx - 18, sz - 15, sx + 18, sz + 15, idx, sx, sy, sz))
            idx += 1
    return tuple(out)


def _sb_wall(p: dict[str, int], seed: int, x: int, y: int, z: int) -> int:
    r = _splitmix64((x * 73856093) ^ (y * 19349663) ^ (z * 83492791) ^ seed) & 7
    if r == 0:
        return p["mossy_stone_bricks"]
    if r == 1:
        return p["cracked_stone_bricks"]
    return p["stone_bricks"]


def _carve_stronghold_box(
    out: dict[tuple[int, int, int], int],
    seed: int,
    p: dict[str, int],
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    z0: int,
    z1: int,
) -> None:
    for wx in range(x0, x1 + 1):
        for wz in range(z0, z1 + 1):
            for wy in range(y0, y1 + 1):
                if wy == y0 or wy == y1 or wx in (x0, x1) or wz in (z0, z1):
                    out[(wx, wy, wz)] = _sb_wall(p, seed, wx, wy, wz)
                else:
                    out[(wx, wy, wz)] = p["air"]


@lru_cache(maxsize=16)
def _build_stronghold(seed: int, idx: int, sx: int, sy: int, sz: int) -> StructureInfo:
    """Build deterministic underground Stronghold: Entry Hall, Portal Room (12 inward frames), Library, Storeroom."""
    p = _palette()
    out: dict[tuple[int, int, int], int] = {}
    fluids: set[tuple[int, int, int]] = set()
    spawns: list[tuple[int, int, int, str, str | None]] = []
    chests: list[tuple[int, int, int, str]] = []
    spawners: list[tuple[int, int, int, str]] = []

    # 1. Central crossing hall (9x5x9)
    _carve_stronghold_box(out, seed, p, sx - 4, sx + 4, sy, sy + 4, sz - 4, sz + 4)
    out[(sx - 2, sy + 3, sz - 2)] = p["torch"]
    out[(sx + 2, sy + 3, sz + 2)] = p["torch"]

    # 2. East Wing: End Portal Room (x: sx+4 .. sx+16, z: sz-5 .. sz+5)
    _carve_stronghold_box(out, seed, p, sx + 4, sx + 16, sy, sy + 6, sz - 5, sz + 5)
    # Open 3x3 doorway at x = sx+4
    for dz in (-1, 0, 1):
        for dy in (1, 2, 3):
            out[(sx + 4, sy + dy, sz + dz)] = p["air"]
    # Steps leading up toward the 3x3 portal dais (center at sx+11, sy+3, sz)
    px, py, pz = _portal_center(sx, sy, sz)
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            out[(px + dx, sy + 1, pz + dz)] = p["lava"]
            fluids.add((px + dx, sy + 1, pz + dz))
            out[(px + dx, sy + 2, pz + dz)] = p["air"]
            out[(px + dx, sy + 3, pz + dz)] = p["air"]
    # Step stairs & spawner at sx+8, sy+2, sz
    for dz in (-2, -1, 0, 1, 2):
        out[(sx + 7, sy + 1, sz + dz)] = p["stone_bricks"]
        out[(sx + 8, sy + 1, sz + dz)] = p["stone_bricks"]
        out[(sx + 8, sy + 2, sz + dz)] = p["stone_bricks"]
    sp_pos = (sx + 8, sy + 2, sz)
    out[sp_pos] = p["spawner"]
    spawners.append((*sp_pos, "silverfish"))
    spawns.append((sx + 7, sy + 2, sz + 1, "silverfish", None))
    spawns.append((sx + 7, sy + 2, sz - 1, "silverfish", None))

    # 12 End Portal Frames oriented strictly inward matching end_portal.py
    h_base = _splitmix64(seed ^ (idx * 0x55AA55AA))
    for frame_idx, ((fx, fy, fz), direction) in enumerate(EndPortalSquare((px, py, pz)).frame()):
        fdir = direction[0]
        has_eye = ((h_base >> (frame_idx * 4)) & 15) == 0
        out[(fx, fy, fz)] = p[f"epf_{fdir}{'1' if has_eye else '0'}"]
        out[(fx, fy - 1, fz)] = p["stone_bricks"]
        out[(fx, fy - 2, fz)] = p["stone_bricks"]

    # Decorative iron-bar grates on portal room side walls
    for dz in (-2, 0, 2):
        out[(sx + 16, sy + 3, sz + dz)] = p["iron_bars"]
        out[(sx + 16, sy + 4, sz + dz)] = p["iron_bars"]
    out[(px - 3, sy + 4, pz - 4)] = p["torch"]
    out[(px - 3, sy + 4, pz + 4)] = p["torch"]

    # 3. West Wing: Library (x: sx-16 .. sx-4, z: sz-6 .. sz+6)
    _carve_stronghold_box(out, seed, p, sx - 16, sx - 4, sy, sy + 6, sz - 6, sz + 6)
    for dz in (-1, 0, 1):
        for dy in (1, 2, 3):
            out[(sx - 4, sy + dy, sz + dz)] = p["air"]
    for bx in (sx - 14, sx - 10, sx - 6):
        for bz in (sz - 4, sz + 4):
            for wy in range(sy + 1, sy + 5):
                out[(bx, wy, bz)] = p["bookshelf"]
    # Second-tier oak plank walkway & library chest
    for wx in range(sx - 15, sx - 11):
        for wz in range(sz - 5, sz + 6):
            out[(wx, sy + 3, wz)] = p["oak_planks"]
    lib_chest = (sx - 14, sy + 4, sz)
    out[lib_chest] = p["chest"]
    chests.append((*lib_chest, "stronghold_library"))
    out[(sx - 12, sy + 5, sz)] = p["torch"]

    # 4. North Wing: Storeroom (x: sx-4 .. sx+4, z: sz-14 .. sz-4)
    _carve_stronghold_box(out, seed, p, sx - 4, sx + 4, sy, sy + 4, sz - 14, sz - 4)
    for dx in (-1, 0, 1):
        for dy in (1, 2, 3):
            out[(sx + dx, sy + dy, sz - 4)] = p["iron_bars"] if (dx != 0 and dy == 3) else p["air"]
    store_chest = (sx, sy + 1, sz - 12)
    out[store_chest] = p["chest"]
    chests.append((*store_chest, "stronghold_corridor"))
    out[(sx + 2, sy + 2, sz - 12)] = p["torch"]

    # 5. South Wing: Corridor & Fountain (x: sx-4 .. sx+4, z: sz+4 .. sz+14)
    _carve_stronghold_box(out, seed, p, sx - 4, sx + 4, sy, sy + 4, sz + 4, sz + 14)
    for dx in (-1, 0, 1):
        for dy in (1, 2, 3):
            out[(sx + dx, sy + dy, sz + 4)] = p["air"]
    for dx in range(-1, 2):
        for dz in range(-1, 2):
            out[(sx + dx, sy + 1, sz + 9 + dz)] = p["mossy_stone_bricks"]
    out[(sx, sy + 2, sz + 9)] = p["stone_bricks"]
    out[(sx, sy + 3, sz + 9)] = p["water"]
    fluids.add((sx, sy + 3, sz + 9))
    spawns.append((sx + 2, sy + 1, sz + 10, "silverfish", None))

    return StructureInfo(
        kind="stronghold",
        center=(px, py, pz),
        bbox=(sx - 16, sy, sz - 14, sx + 16, sy + 6, sz + 14),
        blocks=StructureBlocks(out, fluids),
        spawns=tuple(spawns),
        chests=tuple(chests),
        spawners=tuple(spawners),
    )


def _add_strongholds(hits, seed, x0, z0, x1, z1):
    if max(abs(x0), abs(x1), abs(z0), abs(z1)) < _STRONGHOLD_CLEAR:
        return
    for bx0, bz0, bx1, bz1, idx, sx, sy, sz in _stronghold_centers(seed):
        if bx1 >= x0 and bx0 <= x1 and bz1 >= z0 and bz0 <= z1:
            hits.append(_build_stronghold(seed, idx, sx, sy, sz))


def _get_ocean(gen, rx: int, rz: int) -> StructureInfo | None:
    return ocean_structure(gen.seed, gen.sea_level, rx, rz, _column_reader(gen))


def _get_dungeon(gen, rx: int, rz: int) -> StructureInfo | None:
    return dungeon_structure(gen.seed, gen.sea_level, rx, rz, _column_reader(gen))


@lru_cache(maxsize=256)
def _chunk_structures_cached(
    seed: int, sea_level: int, caves: bool, cx: int, cz: int, gen_fn
) -> tuple[StructureInfo, ...]:
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    hits = []
    rx, rz = cx // REGION_CHUNKS, cz // REGION_CHUNKS
    orx, orz = cx // OCEAN_REGION_CHUNKS, cz // OCEAN_REGION_CHUNKS
    drx, drz = cx // DUNGEON_REGION_CHUNKS, cz // DUNGEON_REGION_CHUNKS
    for entry in (
        _region_structure(seed, sea_level, caves, rx, rz, gen_fn),
        ocean_structure(seed, sea_level, orx, orz, gen_fn),
        dungeon_structure(seed, sea_level, drx, drz, gen_fn),
    ):
        if entry is not None:
            bx0, _, bz0, bx1, _, bz1 = entry.bbox
            if bx1 >= x0 and bx0 <= x1 and bz1 >= z0 and bz0 <= z1:
                hits.append(entry)
    _add_strongholds(hits, seed, x0, z0, x1, z1)
    return tuple(hits)


def _structures_for_chunk(gen, cx: int, cz: int) -> tuple[StructureInfo, ...]:
    if not getattr(gen, "structures", False):
        return ()
    return _chunk_structures_cached(gen.seed, gen.sea_level, getattr(gen, "caves", False), cx, cz, _column_reader(gen))


def block_at(gen, x: int, y: int, z: int) -> int | None:
    """Return exact structure block state (or None if outside any structure)."""
    # The last stamped structure wins, just as it does in decorate_chunk.
    for entry in reversed(_structures_for_chunk(gen, x // 16, z // 16)):
        bx0, by0, bz0, bx1, by1, bz1 = entry.bbox
        if bx0 <= x <= bx1 and by0 <= y <= by1 and bz0 <= z <= bz1:
            hit = entry.blocks.get((x, y, z))
            if hit is not None:
                return hit
    return None


def decorate_chunk(gen, chunk, cx: int, cz: int) -> None:
    """Stamp any deterministic structure intersecting chunk `(cx, cz)`."""
    for entry in _structures_for_chunk(gen, cx, cz):
        entry.blocks.stamp(chunk, cx, cz)


def population_in_chunk(gen, cx: int, cz: int):
    return chunk_population(_structures_for_chunk(gen, cx, cz), cx, cz)


def spawns_in_chunk(gen, cx: int, cz: int) -> tuple[tuple[int, int, int, str, str | None], ...]:
    """Return initial `(wx, wy, wz, species, profession)` spawns inside `(cx, cz)`."""
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    out = []
    for entry in _structures_for_chunk(gen, cx, cz):
        if entry.spawns:
            out.extend(row for row in entry.spawns if x0 <= row[0] <= x1 and z0 <= row[2] <= z1)
    return tuple(out)


def chests_in_chunk(gen, cx: int, cz: int) -> tuple[tuple[int, int, int, str], ...]:
    """Return structure chest anchors `(wx, wy, wz, loot_table)` inside `(cx, cz)`."""
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    out = []
    for entry in _structures_for_chunk(gen, cx, cz):
        if entry.chests:
            out.extend(row for row in entry.chests if x0 <= row[0] <= x1 and z0 <= row[2] <= z1)
    return tuple(out)


def spawners_in_chunk(gen, cx: int, cz: int) -> tuple[tuple[int, int, int, str], ...]:
    """Return structure spawner positions `(wx, wy, wz, mob_kind)` inside `(cx, cz)`."""
    x0, z0 = cx * 16, cz * 16
    x1, z1 = x0 + 15, z0 + 15
    out = []
    for entry in _structures_for_chunk(gen, cx, cz):
        if entry.spawners:
            out.extend(row for row in entry.spawners if x0 <= row[0] <= x1 and z0 <= row[2] <= z1)
    return tuple(out)


def nearest_structure(
    gen, x: int, z: int, kind: str | None = None, *, max_radius_regions: int = 8
) -> tuple[str, int, int, int] | None:
    """Locate the closest matching structure `(kind, x, y, z)` around `(x, z)`."""
    if not getattr(gen, "structures", False):
        return None
    best = None
    best_d2 = 1 << 60
    if kind in (None, "stronghold"):
        for _, _, _, _, idx, sx, sy, sz in _stronghold_centers(gen.seed):
            px, py, pz = _portal_center(sx, sy, sz)
            d2 = (px - x) ** 2 + (pz - z) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best = ("stronghold", px, py, pz)
        if kind == "stronghold":
            return best

    def _scan(grid_chunks: int, getter, radius_cap: int) -> None:
        nonlocal best, best_d2
        rx0 = (int(x) // 16) // grid_chunks
        rz0 = (int(z) // 16) // grid_chunks
        local_best = None
        local_d2 = best_d2
        for r in range(radius_cap + 1):
            for drx in range(-r, r + 1):
                for drz in range(-r, r + 1):
                    if r and abs(drx) != r and abs(drz) != r:
                        continue
                    entry = getter(gen, rx0 + drx, rz0 + drz)
                    if entry is None or (kind is not None and entry.kind != kind):
                        continue
                    sx, sy, sz = entry.center
                    d2 = (sx - x) ** 2 + (sz - z) ** 2
                    if d2 < local_d2:
                        local_d2 = d2
                        local_best = (entry.kind, sx, sy, sz)
            if local_best is not None and r >= 1:
                break
        if local_best is not None and local_d2 < best_d2:
            best_d2 = local_d2
            best = local_best

    if kind == "dungeon":
        _scan(DUNGEON_REGION_CHUNKS, _get_dungeon, max_radius_regions)
    elif kind in _OCEAN_KINDS:
        _scan(OCEAN_REGION_CHUNKS, _get_ocean, max_radius_regions)
    elif kind is not None:
        _scan(REGION_CHUNKS, _get, max_radius_regions)
    else:
        _scan(REGION_CHUNKS, _get, max_radius_regions)
        _scan(OCEAN_REGION_CHUNKS, _get_ocean, max_radius_regions)
        _scan(DUNGEON_REGION_CHUNKS, _get_dungeon, max_radius_regions)
    return best
