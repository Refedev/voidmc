"""Shared 26.1 vanilla block surface, fluid current, bubble column & entity-push physics helpers."""
from __future__ import annotations

import math

_SLIPPERY: dict[str, float] = {
    "ice": 0.98,
    "packed_ice": 0.98,
    "frosted_ice": 0.98,
    "blue_ice": 0.989,
    "slime_block": 0.8,
}

_SPEED_FACTOR: dict[str, float] = {
    "soul_sand": 0.4,
    "honey_block": 0.4,
}

_STUCK: dict[str, tuple[float, float, float]] = {
    "cobweb": (0.25, 0.05, 0.25),
    "sweet_berry_bush": (0.8, 0.75, 0.8),
    "powder_snow": (0.9, 1.5, 0.9),
}

_CLIMBABLE: frozenset[str] = frozenset((
    "ladder",
    "vine",
    "weeping_vines",
    "weeping_vines_plant",
    "twisting_vines",
    "twisting_vines_plant",
    "cave_vines",
    "cave_vines_plant",
    "scaffolding",
))

_WATER_PLANTS: frozenset[str] = frozenset((
    "kelp",
    "kelp_plant",
    "seagrass",
    "tall_seagrass",
    "bubble_column",
))

_CARDINALS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))


def aabb_overlaps(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    """Strict 3D AABB intersection matching Vanilla AABB.intersects."""
    return a[3] > b[0] and a[0] < b[3] and a[4] > b[1] and a[1] < b[4] and a[5] > b[2] and a[2] < b[5]


def block_friction(data, state: int, default: float = 0.6) -> float:
    """Vanilla Block.getFriction(): 0.6 default, 0.8 slime, 0.98 ice, 0.989 blue_ice."""
    if not state:
        return default
    return _SLIPPERY.get(data.block(state).name, default)


def block_speed_factor(data, state: int) -> float:
    """Vanilla Block.getSpeedFactor(): 0.4 on soul_sand / honey_block, else 1.0."""
    if not state:
        return 1.0
    return _SPEED_FACTOR.get(data.block(state).name, 1.0)


def stuck_multiplier(data, state: int) -> tuple[float, float, float] | None:
    """Vanilla Entity.makeStuckInBlock multiplier for cobweb, sweet_berry_bush, powder_snow."""
    if not state:
        return None
    return _STUCK.get(data.block(state).name)


def is_climbable(data, state: int) -> bool:
    """Vanilla BlockTags.CLIMBABLE membership check."""
    return bool(state) and data.block(state).name in _CLIMBABLE


def is_water(data, state: int) -> bool:
    """True if block state contains water (fluid, waterlogged block, kelp/seagrass/bubble_column)."""
    if not state:
        return False
    name = data.block(state).name
    if name == "water" or name in _WATER_PLANTS:
        return True
    return bool(data.properties(state).get("waterlogged", False))


def is_lava(data, state: int) -> bool:
    """True if block state is lava."""
    return bool(state) and data.block(state).name == "lava"


def fluid_level_amount(data, state: int, kind: str) -> int | None:
    """Effective fluid height 1..8 (8 for source/falling/waterlogged), or None."""
    if not state:
        return None
    name = data.block(state).name
    if kind == "water":
        if name == "water":
            lvl = int(data.properties(state).get("level", 0))
            return 8 if (lvl == 0 or lvl >= 8) else max(1, 8 - lvl)
        if name in _WATER_PLANTS or bool(data.properties(state).get("waterlogged", False)):
            return 8
        return None
    if kind == "lava" and name == "lava":
        lvl = int(data.properties(state).get("level", 0))
        return 8 if (lvl == 0 or lvl >= 8) else max(1, 8 - lvl)
    return None


def fluid_flow_vector(
    instance,
    bx: int,
    by: int,
    bz: int,
    kind: str,
    data,
    state_fn,
    cache: dict,
) -> tuple[float, float, float]:
    """Normalized 3D Vanilla FlowingFluid.getFlow() vector for (bx, by, bz)."""
    own_st = state_fn(instance, bx, by, bz, cache)
    own = fluid_level_amount(data, own_st, kind)
    if own is None:
        return (0.0, 0.0, 0.0)
    enc = getattr(instance, "encoder", None)
    min_y = enc.min_y if enc is not None else -64
    max_y = (enc.min_y + enc.height) if enc is not None else 320

    fx = 0.0
    fy = 0.0
    fz = 0.0
    for dx, dz in _CARDINALS:
        nx, nz = bx + dx, bz + dz
        if abs(nx) >= 30_000_000 or abs(nz) >= 30_000_000:
            continue
        nst = state_fn(instance, nx, by, nz, cache)
        nb = fluid_level_amount(data, nst, kind)
        if nb is not None:
            diff = own - nb
            if diff != 0:
                fx += dx * diff
                fz += dz * diff
        elif not any(data.boxes(nst)):
            if by - 1 >= min_y:
                below = state_fn(instance, nx, by - 1, nz, cache)
                nb_below = fluid_level_amount(data, below, kind)
                if nb_below is not None:
                    diff = own - (nb_below - 8)
                    fx += dx * diff
                    fz += dz * diff

    # Falling fluid downward pull when flowing down alongside a solid wall
    if own_st and data.block(own_st).name == kind and int(data.properties(own_st).get("level", 0)) >= 8:
        solid_adj = False
        for dx, dz in _CARDINALS:
            nx, nz = bx + dx, bz + dz
            if abs(nx) >= 30_000_000 or abs(nz) >= 30_000_000:
                continue
            if any(data.boxes(state_fn(instance, nx, by, nz, cache))):
                solid_adj = True
                break
            if by + 1 < max_y and any(data.boxes(state_fn(instance, nx, by + 1, nz, cache))):
                solid_adj = True
                break
        if solid_adj:
            mag = math.hypot(fx, fz)
            if mag > 1e-8:
                fx /= mag
                fz /= mag
            fy -= 6.0

    total = math.sqrt(fx * fx + fy * fy + fz * fz)
    if total < 1e-8:
        return (0.0, 0.0, 0.0)
    return (fx / total, fy / total, fz / total)


def bubble_column_info(
    instance,
    bx: int,
    by: int,
    bz: int,
    data,
    state_fn,
    cache: dict,
) -> tuple[bool, bool] | None:
    """Return `(drag_down, at_surface)` if inside a bubble column, else None."""
    st = state_fn(instance, bx, by, bz, cache)
    if not st:
        return None
    enc = getattr(instance, "encoder", None)
    min_y = enc.min_y if enc is not None else -64
    max_y = (enc.min_y + enc.height) if enc is not None else 320
    above_st = state_fn(instance, bx, by + 1, bz, cache) if by + 1 < max_y else 0
    at_surface = not is_water(data, above_st)

    bname = data.block(st).name
    if bname == "bubble_column":
        return (bool(data.properties(st).get("drag", False)), at_surface)
    if not is_water(data, st):
        return None

    y = by - 1
    steps = 0
    while y >= min_y and steps < 32:
        bst = state_fn(instance, bx, y, bz, cache)
        if is_water(data, bst):
            if bst and data.block(bst).name == "bubble_column":
                return (bool(data.properties(bst).get("drag", False)), at_surface)
            y -= 1
            steps += 1
            continue
        if bst:
            below_name = data.block(bst).name
            if below_name == "soul_sand":
                return (False, at_surface)
            if below_name == "magma_block":
                return (True, at_surface)
        break
    return None


def entity_push_vector(
    ax: float,
    az: float,
    bx: float,
    bz: float,
    fallback: tuple[float, float] = (0.0, 0.0),
) -> tuple[float, float]:
    """Exact Vanilla `Entity.push(Entity)` horizontal delta pushing actor B away from A."""
    dx = bx - ax
    dz = bz - az
    m = max(abs(dx), abs(dz))
    if m < 0.009999999776482582:
        fx, fz = fallback
        fm = math.hypot(fx, fz)
        if fm < 1e-6:
            return (0.0, 0.0)
        return (fx / fm * 0.05000000074505806, fz / fm * 0.05000000074505806)
    m = math.sqrt(m)
    dx /= m
    dz /= m
    scale = min(1.0, 1.0 / m)
    return (dx * scale * 0.05000000074505806, dz * scale * 0.05000000074505806)


__all__ = [
    "aabb_overlaps",
    "block_friction",
    "block_speed_factor",
    "bubble_column_info",
    "entity_push_vector",
    "fluid_flow_vector",
    "fluid_level_amount",
    "is_climbable",
    "is_lava",
    "is_water",
    "stuck_multiplier",
]
