"""Special dynamic crafting recipes (-1..-13) matching Vanilla Java 26.1."""
from __future__ import annotations

from dataclasses import dataclass

from ..potions import POTION_CONTENTS
from ..protocol.packets.gameplay import ItemStack


_DYE_RGB = {
    "white_dye": 0xF9FFFE,
    "orange_dye": 0xF9801D,
    "magenta_dye": 0xC74EBD,
    "light_blue_dye": 0x3AB3DA,
    "yellow_dye": 0xFED83D,
    "lime_dye": 0x80C71F,
    "pink_dye": 0xF38BAA,
    "gray_dye": 0x474F52,
    "light_gray_dye": 0x9D9D97,
    "cyan_dye": 0x169C9C,
    "purple_dye": 0x8932B8,
    "blue_dye": 0x3C44AA,
    "brown_dye": 0x835432,
    "green_dye": 0x5E7C16,
    "red_dye": 0xB02E26,
    "black_dye": 0x1D1D21,
}

_DYEABLE_ARMOR = frozenset((
    "leather_helmet",
    "leather_chestplate",
    "leather_leggings",
    "leather_boots",
    "leather_horse_armor",
    "wolf_armor",
))

_STAR_SHAPES = {
    "fire_charge": 1,
    "gold_nugget": 2,
    "feather": 4,
    "skeleton_skull": 3,
    "wither_skeleton_skull": 3,
    "zombie_head": 3,
    "creeper_head": 3,
    "piglin_head": 3,
    "player_head": 3,
    "dragon_head": 3,
    "carved_pumpkin": 3,
}

# Effect IDs aligned with mcserver/potions.py & mcserver/data/effects.json
_STEW_FLOWERS = {
    "allium": (11, 80),           # fire_resistance
    "azure_bluet": (14, 160),     # blindness
    "blue_orchid": (22, 7),       # saturation
    "dandelion": (22, 7),         # saturation
    "cornflower": (7, 120),       # jump_boost
    "lily_of_the_valley": (18, 240),  # poison
    "oxeye_daisy": (9, 160),      # regeneration
    "poppy": (15, 100),           # night_vision
    "torchflower": (15, 100),     # night_vision
    "pink_tulip": (17, 180),      # weakness
    "orange_tulip": (17, 180),    # weakness
    "red_tulip": (17, 180),       # weakness
    "white_tulip": (17, 180),     # weakness
    "wither_rose": (19, 160),     # wither
    "open_eyeblossom": (14, 140), # blindness
    "closed_eyeblossom": (16, 140),  # hunger
}


@dataclass(frozen=True, slots=True)
class SpecialRecipe:
    index: int
    width: int
    height: int
    count: int
    result: ItemStack
    tokens: tuple = ()


@dataclass(frozen=True, slots=True)
class SpecialCraftMatch:
    recipe: SpecialRecipe
    slots: tuple
    keep_slots: tuple = ()


def _blend_dyes(base_rgb: int | None, dye_rgbs: list[int]) -> int:
    total_r = 0
    total_g = 0
    total_b = 0
    max_sum = 0
    count = 0
    if base_rgb is not None:
        r = (base_rgb >> 16) & 0xFF
        g = (base_rgb >> 8) & 0xFF
        b = base_rgb & 0xFF
        total_r += r
        total_g += g
        total_b += b
        max_sum += max(r, g, b)
        count += 1
    for rgb in dye_rgbs:
        r = (rgb >> 16) & 0xFF
        g = (rgb >> 8) & 0xFF
        b = rgb & 0xFF
        total_r += r
        total_g += g
        total_b += b
        max_sum += max(r, g, b)
        count += 1
    avg_r = total_r // count
    avg_g = total_g // count
    avg_b = total_b // count
    avg_max = max_sum / count
    max_channel = max(avg_r, avg_g, avg_b)
    if max_channel > 0:
        avg_r = int(avg_r * avg_max / max_channel)
        avg_g = int(avg_g * avg_max / max_channel)
        avg_b = int(avg_b * avg_max / max_channel)
    return (max(0, min(255, avg_r)) << 16) | (max(0, min(255, avg_g)) << 8) | max(0, min(255, avg_b))


def _dye_color_prefix(dye_name: str) -> str:
    return dye_name.removesuffix("_dye")


def match_special(recipes_data, grid, width: int, *, map_zoom_allocator=None) -> SpecialCraftMatch | None:
    """Try matching any of the 13 Vanilla dynamic crafting recipes (-1..-13)."""
    occupied = [i for i, item in enumerate(grid) if item is not None]
    if not occupied:
        return None
    gd = recipes_data.items
    names = [gd.item_name(grid[i].item_id).removeprefix("minecraft:") for i in occupied]
    items = [grid[i] for i in occupied]

    # -3: Tipped Arrow (8 arrows around lingering_potion in 3x3 center)
    if width == 3 and len(occupied) == 9 and all(item is not None for item in grid):
        center = grid[4]
        if gd.item_name(center.item_id).removeprefix("minecraft:") == "lingering_potion" and all(
            gd.item_name(grid[k].item_id).removeprefix("minecraft:") == "arrow" for k in range(9) if k != 4
        ):
            payload = center._component(POTION_CONTENTS)
            if payload is not None:
                res = ItemStack(gd.item_id("tipped_arrow"), 8, ((POTION_CONTENTS, payload),))
                return SpecialCraftMatch(SpecialRecipe(-3, 3, 3, 9, res), tuple(occupied))

    # -11: Map Zoom (8 paper around filled_map in 3x3 center)
    if width == 3 and len(occupied) == 9 and all(item is not None for item in grid):
        center = grid[4]
        if gd.item_name(center.item_id).removeprefix("minecraft:") == "filled_map" and center.map_id is not None and all(
            gd.item_name(grid[k].item_id).removeprefix("minecraft:") == "paper" for k in range(9) if k != 4
        ):
            mid = center.map_id
            new_mid = map_zoom_allocator(mid) if callable(map_zoom_allocator) else (mid + 1)
            res = ItemStack(center.item_id, 1).with_map_id(new_mid)
            return SpecialCraftMatch(SpecialRecipe(-11, 3, 3, 9, res), tuple(occupied))

    # Separate dyes from non-dyes for dye-based recipes
    dyes = [(slot, name, item) for slot, name, item in zip(occupied, names, items) if name in _DYE_RGB]
    non_dyes = [(slot, name, item) for slot, name, item in zip(occupied, names, items) if name not in _DYE_RGB]

    # -1: Leather / Wolf Armor Dyeing
    if dyes and len(non_dyes) == 1 and non_dyes[0][1] in _DYEABLE_ARMOR:
        _, _, src = non_dyes[0]
        rgbs = [_DYE_RGB[n] for _, n, _ in dyes]
        res = src.with_count(1).with_dyed_color(_blend_dyes(src.dyed_color, rgbs))
        return SpecialCraftMatch(SpecialRecipe(-1, 0, 0, len(occupied), res), tuple(occupied))

    # -12: Shulker Box Dyeing (1 shulker_box + 1 dye, preserves container/custom_name/components)
    if len(dyes) == 1 and len(non_dyes) == 1 and (
        non_dyes[0][1] == "shulker_box" or non_dyes[0][1].endswith("_shulker_box")
    ):
        color = _dye_color_prefix(dyes[0][1])
        try:
            target_id = gd.item_id(f"{color}_shulker_box")
        except ValueError:
            target_id = None
        if target_id is not None:
            _, _, src = non_dyes[0]
            res = ItemStack(target_id, 1, src.components)
            return SpecialCraftMatch(SpecialRecipe(-12, 0, 0, 2, res), tuple(occupied))

    # -13: Bundle Dyeing (1 bundle + 1 dye, preserves bundle_contents/custom_name/components)
    if len(dyes) == 1 and len(non_dyes) == 1 and (
        non_dyes[0][1] == "bundle" or non_dyes[0][1].endswith("_bundle")
    ):
        color = _dye_color_prefix(dyes[0][1])
        try:
            target_id = gd.item_id(f"{color}_bundle")
        except ValueError:
            target_id = None
        if target_id is not None:
            _, _, src = non_dyes[0]
            res = ItemStack(target_id, 1, src.components)
            return SpecialCraftMatch(SpecialRecipe(-13, 0, 0, 2, res), tuple(occupied))

    # -5: Firework Star Fade (1 firework_star with explosion + >=1 dyes)
    if dyes and len(non_dyes) == 1 and non_dyes[0][1] == "firework_star":
        _, _, star = non_dyes[0]
        exp = star.firework_explosion
        if exp is not None:
            shape, colors, _, trail, twinkle = exp
            fades = tuple(_DYE_RGB[n] for _, n, _ in dyes)
            res = ItemStack(star.item_id, 1).with_firework_explosion((shape, colors, fades, trail, twinkle))
            return SpecialCraftMatch(SpecialRecipe(-5, 0, 0, len(occupied), res), tuple(occupied))

    # -4: Firework Star (1 gunpowder + >=1 dyes + optional shape + optional diamond + optional glowstone_dust)
    if dyes and non_dyes:
        gunpowder = 0
        shape = 0
        has_shape = False
        trail = False
        twinkle = False
        valid = True
        for _, n, _ in non_dyes:
            if n == "gunpowder":
                gunpowder += 1
            elif n in _STAR_SHAPES and not has_shape:
                shape = _STAR_SHAPES[n]
                has_shape = True
            elif n == "diamond" and not trail:
                trail = True
            elif n == "glowstone_dust" and not twinkle:
                twinkle = True
            else:
                valid = False
                break
        if valid and gunpowder == 1:
            colors = tuple(_DYE_RGB[n] for _, n, _ in dyes)
            res = ItemStack(gd.item_id("firework_star"), 1).with_firework_explosion((shape, colors, (), trail, twinkle))
            return SpecialCraftMatch(SpecialRecipe(-4, 0, 0, len(occupied), res), tuple(occupied))

    # -6: Firework Rocket (1 paper + 1..3 gunpowder + 0..7 firework_star)
    if not dyes and 2 <= len(occupied) <= 9:
        paper = 0
        gunpowder = 0
        explosions = []
        valid = True
        for n, it in zip(names, items):
            if n == "paper":
                paper += 1
            elif n == "gunpowder":
                gunpowder += 1
            elif n == "firework_star":
                exp = it.firework_explosion
                if exp is not None:
                    explosions.append(exp)
            else:
                valid = False
                break
        if valid and paper == 1 and 1 <= gunpowder <= 3 and len(explosions) <= 7:
            res = ItemStack(gd.item_id("firework_rocket"), 3).with_fireworks(gunpowder, tuple(explosions))
            return SpecialCraftMatch(SpecialRecipe(-6, 0, 0, len(occupied), res), tuple(occupied))

    # -2: Item Repair Combine (2 identical damageable items)
    if len(occupied) == 2 and items[0].item_id == items[1].item_id:
        max_dur = gd.item_info(items[0].item_id)[0]
        if max_dur > 0:
            rem0 = max_dur - items[0].damage
            rem1 = max_dur - items[1].damage
            new_rem = min(max_dur, rem0 + rem1 + max_dur // 20)
            new_dmg = max(0, max_dur - new_rem)
            res = ItemStack(items[0].item_id, 1).with_damage(new_dmg)
            return SpecialCraftMatch(SpecialRecipe(-2, 0, 0, 2, res), tuple(occupied))

    # -7: Banner Copy (1 patterned banner + 1 blank banner of same item_id)
    if len(occupied) == 2 and items[0].item_id == items[1].item_id and names[0].endswith("_banner"):
        p0, p1 = items[0].banner_patterns, items[1].banner_patterns
        if bool(p0) != bool(p1):
            src_slot, src_pat = (occupied[0], p0) if p0 else (occupied[1], p1)
            res = ItemStack(items[0].item_id, 1).with_banner_patterns(src_pat)
            return SpecialCraftMatch(SpecialRecipe(-7, 0, 0, 2, res), tuple(occupied), keep_slots=(src_slot,))

    # -8: Written Book Copy (1 written_book with gen < 2 + 1..8 writable_book)
    if len(occupied) >= 2:
        written = [(s, it) for s, n, it in zip(occupied, names, items) if n == "written_book"]
        writable = [s for s, n in zip(occupied, names) if n == "writable_book"]
        if len(written) == 1 and len(writable) == len(occupied) - 1:
            src_slot, src = written[0]
            wb = src.written_book
            if wb is not None:
                title, author, pages, gen, resolved = wb
                if gen < 2:
                    res = ItemStack(src.item_id, len(writable)).with_written_book(
                        title, author, pages, generation=gen + 1, resolved=resolved
                    )
                    return SpecialCraftMatch(SpecialRecipe(-8, 0, 0, len(occupied), res), tuple(occupied), keep_slots=(src_slot,))

    # -9: Suspicious Stew (bowl + red_mushroom + brown_mushroom + 1 stew flower)
    if len(occupied) == 4 and "bowl" in names and "red_mushroom" in names and "brown_mushroom" in names:
        flowers = [n for n in names if n in _STEW_FLOWERS]
        if len(flowers) == 1:
            eff_id, dur = _STEW_FLOWERS[flowers[0]]
            res = ItemStack(gd.item_id("suspicious_stew"), 1).with_stew_effects(((eff_id, dur),))
            return SpecialCraftMatch(SpecialRecipe(-9, 0, 0, 4, res), tuple(occupied))

    # -10: Map Clone (1 filled_map + 1..8 empty map)
    if len(occupied) >= 2:
        filled = [it for n, it in zip(names, items) if n == "filled_map" and it.map_id is not None]
        empty_maps = [s for s, n in zip(occupied, names) if n == "map"]
        if len(filled) == 1 and len(empty_maps) == len(occupied) - 1:
            res = ItemStack(filled[0].item_id, len(empty_maps) + 1).with_map_id(filled[0].map_id)
            return SpecialCraftMatch(SpecialRecipe(-10, 0, 0, len(occupied), res), tuple(occupied))

    return None
