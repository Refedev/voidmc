"""Deterministic vanilla-style Overworld caves: giant cheese caverns, winding spaghetti
tunnels, frequent surface entrances, deep ravines, Y<=-55 lava lakes, lush/dripstone cave
decorations, amethyst geodes, and abandoned mineshaft galleries.

The bulk and single-block paths share the same four-block sampling grid
and round after each axis (x, y, z).
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from ..interaction_data import interaction_data

# Half-height of the open interval at each horizontal distance from its axis.
_TUNNEL = (2, 2, 1)
_HALL = (3, 3, 2, 1)
_ENTRANCE = (4, 4, 3, 2, 1)
_ROOM = (4, 4, 3, 3, 2, 1)
_ROOM_END = (2, 2, 1)
_ROOM_SHOULDER = (3, 3, 2, 1, 1)

LAVA_OFFSET_FROM_SEA = 117  # sea=62 -> lava fills carved air at Y <= -55


@lru_cache(maxsize=1)
def cave_palette() -> dict[str, int]:
    """Lazily resolve native 26.1 block states for underground features."""
    b = interaction_data().by_name
    return {
        "lava": b["lava"].default,
        "water": b["water"].default,
        "stone": b["stone"].default,
        "deepslate": b["deepslate"].default,
        "tuff": b["tuff"].default,
        "calcite": b["calcite"].default,
        "dripstone_block": b["dripstone_block"].default,
        "drip_down_tip": b["pointed_dripstone"].state(vertical_direction="down", thickness="tip", waterlogged=False),
        "drip_down_frustum": b["pointed_dripstone"].state(vertical_direction="down", thickness="frustum", waterlogged=False),
        "drip_down_mid": b["pointed_dripstone"].state(vertical_direction="down", thickness="middle", waterlogged=False),
        "drip_down_base": b["pointed_dripstone"].state(vertical_direction="down", thickness="base", waterlogged=False),
        "drip_up_tip": b["pointed_dripstone"].state(vertical_direction="up", thickness="tip", waterlogged=False),
        "drip_up_frustum": b["pointed_dripstone"].state(vertical_direction="up", thickness="frustum", waterlogged=False),
        "drip_up_mid": b["pointed_dripstone"].state(vertical_direction="up", thickness="middle", waterlogged=False),
        "drip_up_base": b["pointed_dripstone"].state(vertical_direction="up", thickness="base", waterlogged=False),
        "moss_block": b["moss_block"].default,
        "moss_carpet": b["moss_carpet"].default,
        "azalea": b["azalea"].default,
        "flowering_azalea": b["flowering_azalea"].default,
        "clay": b["clay"].default,
        "spore_blossom": b["spore_blossom"].default,
        "cave_vine_lit": b["cave_vines"].state(age=10, berries=True),
        "cave_vine_dim": b["cave_vines"].state(age=10, berries=False),
        "cave_vine_plant_lit": b["cave_vines_plant"].state(berries=True),
        "cave_vine_plant_dim": b["cave_vines_plant"].state(berries=False),
        "glow_lichen_down": b["glow_lichen"].state(
            down=True, up=False, north=False, south=False, east=False, west=False, waterlogged=False
        ),
        "glow_lichen_up": b["glow_lichen"].state(
            down=False, up=True, north=False, south=False, east=False, west=False, waterlogged=False
        ),
        "smooth_basalt": b["smooth_basalt"].default,
        "amethyst_block": b["amethyst_block"].default,
        "budding_amethyst": b["budding_amethyst"].default,
        "oak_planks": b["oak_planks"].default,
        "oak_fence": b["oak_fence"].default,
        "rail_ns": b["rail"].state(shape="north_south", waterlogged=False),
        "rail_ew": b["rail"].state(shape="east_west", waterlogged=False),
        "cobweb": b["cobweb"].default,
        "torch": b["torch"].default,
        "gravel": b["gravel"].default,
        "bedrock": b["bedrock"].default,
    }


def lava_level(sea_level: int, min_y: int = -64) -> int:
    return max(min_y, sea_level - LAVA_OFFSET_FROM_SEA)


def _hash3(seed: int, x: int, y: int, z: int, salt: int) -> int:
    n = (
        x * 374761393
        + y * 1442695041
        + z * 668265263
        + seed * 1274126177
        + salt * 2246822519
    ) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return (n ^ (n >> 16)) & 1023


def _smooth_noise3(seed: int, x: int, y: int, z: int, sx: int, sy: int, salt: int) -> int:
    """Smoothstep-weighted integer trilinear 3D value noise in [0..1023]."""
    gx, tx = divmod(x, sx)
    gy, ty = divmod(y, sy)
    gz, tz = divmod(z, sx)
    # Apply integer smoothstep t' = (3*s - 2*t) * t^2 normalized to [0..256]
    ux = (tx * tx * (3 * sx - 2 * tx) * 256) // (sx * sx * sx)
    uy = (ty * ty * (3 * sy - 2 * ty) * 256) // (sy * sy * sy)
    uz = (tz * tz * (3 * sx - 2 * tz) * 256) // (sx * sx * sx)
    ix, iy, iz = 256 - ux, 256 - uy, 256 - uz

    c000 = _hash3(seed, gx, gy, gz, salt)
    c100 = _hash3(seed, gx + 1, gy, gz, salt)
    c010 = _hash3(seed, gx, gy + 1, gz, salt)
    c110 = _hash3(seed, gx + 1, gy + 1, gz, salt)
    c001 = _hash3(seed, gx, gy, gz + 1, salt)
    c101 = _hash3(seed, gx + 1, gy, gz + 1, salt)
    c011 = _hash3(seed, gx, gy + 1, gz + 1, salt)
    c111 = _hash3(seed, gx + 1, gy + 1, gz + 1, salt)

    x00 = (c000 * ix + c100 * ux) >> 8
    x10 = (c010 * ix + c110 * ux) >> 8
    x01 = (c001 * ix + c101 * ux) >> 8
    x11 = (c011 * ix + c111 * ux) >> 8
    y0 = (x00 * iy + x10 * uy) >> 8
    y1 = (x01 * iy + x11 * uy) >> 8
    return (y0 * iz + y1 * uz) >> 8


def _cheese_density(seed: int, sea: int, vx: int, vy: int, vz: int) -> int:
    """Signed integer density at a 4-block lattice vertex; > 0 means open mega-cavern.

    Combines huge multi-chunk vaults (48x24) with mid-scale detail (20x12) and
    vertical rock pillars so underground spaces resemble vanilla 1.18+/26.1 caves.
    """
    low_y = sea - 122  # ~-60
    high_y = sea - 6   # ~56
    if vy < low_y or vy > high_y:
        return -512
    macro = _smooth_noise3(seed, vx, vy, vz, 48, 24, 811)
    detail = _smooth_noise3(seed, vx, vy, vz, 20, 12, 823)
    combined = (macro * 3 + detail) >> 2  # [0..1023]
    # Vertical envelope: wide open across Y=-48..32, tapered at roof and floor
    penalty = 0
    if vy < sea - 108:  # below ~-46
        penalty = (sea - 108 - vy) * 20
    elif vy > sea - 24:  # above ~38
        penalty = (vy - (sea - 24)) * 14
    # Natural support pillars (high-frequency 2D-ish column noise)
    if combined - 678 <= penalty:
        return combined - 678 - penalty
    pillar = _smooth_noise3(seed, vx, vy >> 2, vz, 12, 16, 839)
    if pillar > 790:
        penalty += (pillar - 790) * 3
    return combined - 678 - penalty


def _spaghetti_density(seed: int, sea: int, vx: int, vy: int, vz: int) -> int:
    """Signed integer density at a 4-block lattice vertex; > 0 means open winding tunnel.

    Uses the intersection of two independent 3D zero-crossings to carve continuous
    3D curving tubes from deep deepslate all the way up to hillsides and the surface.
    """
    if vy < sea - 120 or vy > sea + 36:
        return -512
    a = _smooth_noise3(seed, vx, vy, vz, 28, 16, 853) - 512
    b = _smooth_noise3(seed, vx, vy, vz, 28, 16, 863) - 512
    dist = abs(a) + abs(b)
    # Slightly wider near mid-depths and in selected surface-mouth regions
    width = 112 if vy < sea - 18 else 96
    if vy < sea - 110:
        width -= (sea - 110 - vy) * 10
    d1 = width - dist
    # Secondary narrower noodle tunnels for high connectivity
    c = _smooth_noise3(seed, vx, vy, vz, 16, 12, 877) - 512
    d = _smooth_noise3(seed, vx, vy, vz, 16, 12, 887) - 512
    d2 = 70 - (abs(c) + abs(d))
    return d1 if d1 >= d2 else d2


# Neighbouring sparse queries share corners. Keys contain only integer
# coordinates and world settings, never the generator or an instance.
@lru_cache(maxsize=256)
def _vertex_open(seed: int, sea: int, vx: int, vy: int, vz: int) -> int:
    ch = _cheese_density(seed, sea, vx, vy, vz)
    sp = _spaghetti_density(seed, sea, vx, vy, vz)
    return ch if ch >= sp else sp


def noise_carved_at(seed: int, sea: int, x: int, y: int, z: int) -> bool:
    """Exact point evaluation matching the 4x4x4 trilinear chunk carver."""
    if y < ((sea - 122) & ~3) or y > sea + 36:
        return False
    bx = x & ~3
    by = y & ~3
    bz = z & ~3
    tx, ty, tz = x & 3, y & 3, z & 3
    c000 = _vertex_open(seed, sea, bx, by, bz)
    c100 = _vertex_open(seed, sea, bx + 4, by, bz)
    c010 = _vertex_open(seed, sea, bx, by + 4, bz)
    c110 = _vertex_open(seed, sea, bx + 4, by + 4, bz)
    c001 = _vertex_open(seed, sea, bx, by, bz + 4)
    c101 = _vertex_open(seed, sea, bx + 4, by, bz + 4)
    c011 = _vertex_open(seed, sea, bx, by + 4, bz + 4)
    c111 = _vertex_open(seed, sea, bx + 4, by + 4, bz + 4)
    if max(c000, c100, c010, c110, c001, c101, c011, c111) <= 0:
        return False
    if min(c000, c100, c010, c110, c001, c101, c011, c111) > 0:
        return True
    ix, iy, iz = 4 - tx, 4 - ty, 4 - tz
    x00 = c000 * ix + c100 * tx
    x10 = c010 * ix + c110 * tx
    x01 = c001 * ix + c101 * tx
    x11 = c011 * ix + c111 * tx
    y0 = x00 * iy + x10 * ty
    y1 = x01 * iy + x11 * ty
    return (y0 * iz + y1 * tz) > 0


_ROW_MASK = sum(1023 << (18 * i) for i in range(5))


def _fill_lattice_octave(seed: int, x0: int, lo_y: int, z0: int, ny: int, sx: int, sy: int, salt: int, *, y_step=4) -> list[int]:
    """Evaluate a 3D smoothstep noise octave at all (5 * 5 * ny) 4-block vertices in bulk.

    Matches `_smooth_noise3` bit-for-bit while caching anchor hashes across the chunk.
    The pillar field samples at one quarter of world Y, using y_step=1.
    """
    sx3 = sx * sx * sx
    sy3 = sy * sy * sy
    ax = [divmod(x0 + (i << 2), sx) for i in range(5)]
    az = [divmod(z0 + (i << 2), sx) for i in range(5)]
    ux = [(tx * tx * (3 * sx - 2 * tx) * 256) // sx3 for _, tx in ax]
    uz = [(tz * tz * (3 * sx - 2 * tz) * 256) // sx3 for _, tz in az]

    gx_min, gx_max = ax[0][0], ax[4][0] + 1
    gz_min, gz_max = az[0][0], az[4][0] + 1
    gy_min = lo_y // sy
    gy_max = (lo_y + (ny - 1) * y_step) // sy + 1
    nz_a = gz_max - gz_min + 1
    # Pack five X samples as separate 18-bit lanes. Each weighted sum
    # is at most 1023 * 256, so it cannot carry into the next lane.
    # Mask after each shift to match the scalar interpolator's truncation.
    mask = _ROW_MASK
    weights = [(gx - gx_min, 256 - u, u) for (gx, _), u in zip(ax, ux)]
    rows = []
    for gy in range(gy_min, gy_max + 1):
        for gz in range(gz_min, gz_max + 1):
            anchors = [_hash3(seed, gx, gy, gz, salt) for gx in range(gx_min, gx_max + 1)]
            row = 0
            for i, ix, u in weights:
                row = (row << 18) | ((anchors[i] * ix + anchors[i + 1] * u) >> 8)
            rows.append(row)

    z_weights = [(gz - gz_min, 256 - u, u) for (gz, _), u in zip(az, uz)]
    out = []
    for gy in range(ny):
        agy, ty = divmod(lo_y + gy * y_step, sy)
        uy = (ty * ty * (3 * sy - 2 * ty) * 256) // sy3
        iy = 256 - uy
        start = (agy - gy_min) * nz_a
        plane = [((rows[j] * iy + rows[j + nz_a] * uy) >> 8) & mask
                 for j in range(start, start + nz_a)]
        for i, iz, u in z_weights:
            row = (plane[i] * iz + plane[i + 1] * u) >> 8
            out.extend((row >> 72, (row >> 54) & 1023, (row >> 36) & 1023,
                        (row >> 18) & 1023, row & 1023))
    return out


# A horizontal face has 16 samples, in Z-major order. Encode the four
# bilinear weights for every sample once. The final trilinear weights sum
# to 64. The tunnel term bounds density below by -954 (or -512 outside
# its band), the cavern term bounds the maximum at 345. Bias by 65535 so
# bit 16 tests strictly positive density; no sample can carry into the next.
def _face_weights(east, south):
    return sum((x if east else 4-x) * (z if south else 4-z) << (17 * (4*z + x))
               for z in range(4) for x in range(4))


_NW, _NE, _SW, _SE = (_face_weights(x, z) for z in range(2) for x in range(2))
_DENSITY_BIAS = sum(65535 << (17*i) for i in range(16))
_OPEN_BITS = sum(65536 << (17*i) for i in range(16))


def _density_grid(seed, sea, x0, z0, lo_y, ny):
    """Release the octave buffers before the caller starts consuming spans."""
    grid = [-512] * (ny * 25)
    # The cavern field ends below the surface. Pillars use the same
    # 4-block horizontal lattice but advance by one noise unit per level.
    cavern_ny = min(ny, (sea - 6 - lo_y) // 4 + 1)
    if cavern_ny > 0:
        macro = _fill_lattice_octave(seed, x0, lo_y, z0, cavern_ny, 48, 24, 811)
        detail = _fill_lattice_octave(seed, x0, lo_y, z0, cavern_ny, 20, 12, 823)
        pillars = None
        for gy in range(cavern_ny):
            y = lo_y + gy * 4
            if y < sea - 122:
                continue
            threshold = 678 + max(0, (sea - 108 - y) * 20, (y - sea + 24) * 14)
            for i in range(gy * 25, gy * 25 + 25):
                density = ((macro[i] * 3 + detail[i]) >> 2) - threshold
                if density > 0:
                    if pillars is None:
                        pillars = _fill_lattice_octave(seed, x0, lo_y >> 2, z0, cavern_ny,
                                                       12, 16, 839, y_step=1)
                    if pillars[i] > 790:
                        density -= (pillars[i] - 790) * 3
                # Outside the tunnel band the other density is exactly -512.
                grid[i] = -512 if y < sea - 120 and density < -512 else density
        del macro, detail, pillars

    # Process each tunnel pair separately to avoid retaining six fields.
    first = max(0, (sea - 120 - lo_y + 3) // 4)
    stop = min(ny, (sea + 36 - lo_y) // 4 + 1)
    for sx, sy, salt_a, salt_b, fixed_width in ((28, 16, 853, 863, None), (16, 12, 877, 887, 70)):
        a = _fill_lattice_octave(seed, x0, lo_y, z0, stop, sx, sy, salt_a)
        b = _fill_lattice_octave(seed, x0, lo_y, z0, stop, sx, sy, salt_b)
        for gy in range(first, stop):
            width = fixed_width
            if width is None:
                y = lo_y + gy * 4
                width = (112 if y < sea - 18 else 96) - max(0, sea - 110 - y) * 10
            for i in range(gy * 25, gy * 25 + 25):
                density = width - (abs(a[i] - 512) + abs(b[i] - 512))
                if density > grid[i]:
                    grid[i] = density
        del a, b
    return grid


def noise_carve_spans(seed: int, sea: int, x0: int, z0: int, min_y: int, max_y: int):
    """Yield `(lx, lz, start_y, end_y)` open spans for noise caves inside chunk `(x0, z0)`.

    Uses bulk 3D octave evaluation and 4x4x4 corner min/max culling.
    """
    lo_y = max(min_y + 1, sea - 122) & ~3
    hi_y = min(max_y, sea + 36)
    if lo_y > hi_y:
        return
    ny = ((hi_y - lo_y) >> 2) + 2
    grid = _density_grid(seed, sea, x0, z0, lo_y, ny)
    # Bit 16 in each 17-bit lane has bit_length() == 17 * (column + 1).
    # Sweep a 4x4 face upwards. Only visit columns that actually change
    # between solid and open, in the same order as the scalar Z/X loop.
    for cz in range(4):
        lz0 = cz << 2
        for cx in range(4):
            lx0 = cx << 2
            corner = cz * 5 + cx
            runs = [0] * 16
            active = 0
            for gy in range(ny - 1):
                vy = lo_y + (gy << 2)
                i = gy * 25 + corner
                a, b, c, d = grid[i], grid[i+1], grid[i+5], grid[i+6]
                e, f, g, h = grid[i+25], grid[i+26], grid[i+30], grid[i+31]
                if max(a, b, c, d, e, f, g, h) <= 0:
                    if not active:
                        continue
                    plane, delta, levels = 0, 0, 1
                elif min(a, b, c, d, e, f, g, h) > 0:
                    if active == _OPEN_BITS:
                        continue
                    plane, delta, levels = _OPEN_BITS, 0, 1
                else:
                    bottom = a*_NW + b*_NE + c*_SW + d*_SE
                    top = e*_NW + f*_NE + g*_SW + h*_SE
                    plane = _DENSITY_BIAS + 4*bottom
                    delta = top - bottom
                    levels = min(4, hi_y - vy + 1)
                for y in range(vy, vy + levels):
                    opened = plane & _OPEN_BITS
                    plane += delta
                    changed = opened ^ active
                    while changed:
                        bit = changed & -changed
                        changed ^= bit
                        k = bit.bit_length() // 17 - 1
                        if opened & bit:
                            runs[k] = y
                        else:
                            yield lx0 + (k & 3), lz0 + (k >> 2), runs[k], y - 1
                    active = opened
            while active:
                bit = active & -active
                active ^= bit
                k = bit.bit_length() // 17 - 1
                yield lx0 + (k & 3), lz0 + (k >> 2), runs[k], hi_y


@dataclass(frozen=True, slots=True)
class Passage:
    along_x: bool
    start: int
    stop: int
    cross: int
    rise_from: int
    across: int
    rise: int
    bend: int
    profile: tuple
    lower: int
    upper: int

    def axis(self, step):
        length = max(1, self.stop - self.start)
        offset = step - self.start
        curve = 2 * min(offset, length - offset)
        return (
            self.cross + (self.across * offset + self.bend * curve) // length,
            self.rise_from + self.rise * offset // length,
        )

    def section(self, step):
        if self.profile is _ROOM:
            edge = min(step - self.start, self.stop - step)
            if edge < 2:
                return _ROOM_END if edge == 0 else _ROOM_SHOULDER
        return self.profile

    def contains(self, x, y, z):
        if y < self.lower or y > self.upper:
            return False
        span = self.span_at(x, z)
        return span is not None and span[0] <= y <= span[1]

    def span_at(self, x, z):
        step, cross = (x, z) if self.along_x else (z, x)
        if not self.start <= step <= self.stop:
            return None
        center, height = self.axis(step)
        distance = abs(cross - center)
        profile = self.section(step)
        if distance >= len(profile):
            return None
        half = profile[distance]
        return height - min(3, half), height + half

    def columns(self, x0, z0):
        along, across = (x0, z0) if self.along_x else (z0, x0)
        for step in range(max(along, self.start), min(along + 15, self.stop) + 1):
            center, y = self.axis(step)
            profile = self.section(step)
            radius = len(profile) - 1
            for c in range(max(across, center - radius), min(across + 15, center + radius) + 1):
                half = profile[abs(c - center)]
                x, z = (step, c) if self.along_x else (c, step)
                yield x - x0, z - z0, y - min(3, half), y + half


@dataclass(frozen=True, slots=True)
class Ravine:
    """Deep curving canyon/ravine breaking open onto the surface or deep underground."""

    along_x: bool
    start: int
    stop: int
    cross: int
    across: int
    bend: int
    half_width: int
    bottom_y: int
    top_y: int
    seed_bits: int

    def _span_at(self, step: int, cross: int) -> tuple[int, int] | None:
        if not self.start <= step <= self.stop:
            return None
        length = max(1, self.stop - self.start)
        off = step - self.start
        edge = min(off, length - off)
        curve = 2 * edge
        center = self.cross + (self.across * off + self.bend * curve) // length
        # Taper width smoothly toward both ends of the ravine
        taper = min(4, (edge * 4) // max(1, min(10, length // 2)))
        w = (self.half_width * taper) >> 2
        if w < 1:
            return None
        dist = abs(cross - center)
        if dist > w:
            return None
        # Slight stepped depth taper at ends and edges (dramatic cliff ledges!)
        depth = self.top_y - self.bottom_y
        end_lift = ((4 - taper) * depth) >> 3
        edge_lift = (dist * dist * 2)
        y0 = self.bottom_y + end_lift + edge_lift
        y1 = self.top_y - (dist if dist == w else 0)
        if y0 > y1:
            return None
        return y0, y1

    def contains(self, x: int, y: int, z: int) -> bool:
        if y < self.bottom_y or y > self.top_y:
            return False
        span = self.span_at(x, z)
        return span is not None and span[0] <= y <= span[1]

    def span_at(self, x, z):
        return self._span_at(x, z) if self.along_x else self._span_at(z, x)

    def columns(self, x0: int, z0: int):
        along, across = (x0, z0) if self.along_x else (z0, x0)
        for step in range(max(along, self.start), min(along + 15, self.stop) + 1):
            length = max(1, self.stop - self.start)
            off = step - self.start
            edge = min(off, length - off)
            curve = 2 * edge
            center = self.cross + (self.across * off + self.bend * curve) // length
            taper = min(4, (edge * 4) // max(1, min(10, length // 2)))
            w = (self.half_width * taper) >> 2
            if w < 1:
                continue
            depth = self.top_y - self.bottom_y
            end_lift = ((4 - taper) * depth) >> 3
            for c in range(max(across, center - w), min(across + 15, center + w) + 1):
                dist = abs(c - center)
                y0 = self.bottom_y + end_lift + dist * dist * 2
                y1 = self.top_y - (dist if dist == w else 0)
                if y0 <= y1:
                    x, z = (step, c) if self.along_x else (c, step)
                    yield x - x0, z - z0, y0, y1


@dataclass(frozen=True, slots=True)
class Cavern:
    """Large domed underground chamber with natural support pillars."""

    cx: int
    cy: int
    cz: int
    rx: int
    ry: int
    rz: int
    pillars: tuple[tuple[int, int, int], ...]  # (px, pz, pr2)

    def span_at(self, x: int, z: int) -> tuple[int, int] | None:
        dx = x - self.cx
        dz = z - self.cz
        if abs(dx) > self.rx or abs(dz) > self.rz:
            return None
        for px, pz, pr2 in self.pillars:
            if (x - px) ** 2 + (z - pz) ** 2 <= pr2:
                return None
        # Normalized elliptic radius squared scaled by 1024
        nr2 = (dx * dx * 1024) // (self.rx * self.rx) + (dz * dz * 1024) // (self.rz * self.rz)
        if nr2 >= 1024:
            return None
        # Approximate sqrt(1 - nr2/1024) via integer isqrt
        rem = 1024 - nr2
        # Slightly flatter floor (0.55*ry) and high cathedral ceiling (1.0*ry)
        import math
        s = math.isqrt(rem * 1024)  # [0..1024]
        up = (self.ry * s) >> 10
        down = (self.ry * s * 6) // 10240
        if up + down < 2:
            return None
        return self.cy - down, self.cy + up

    def contains(self, x: int, y: int, z: int) -> bool:
        if y < self.cy - self.ry or y > self.cy + self.ry:
            return False
        span = self.span_at(x, z)
        return span is not None and span[0] <= y <= span[1]

    def columns(self, x0: int, z0: int):
        for z in range(max(z0, self.cz - self.rz), min(z0 + 15, self.cz + self.rz) + 1):
            for x in range(max(x0, self.cx - self.rx), min(x0 + 15, self.cx + self.rx) + 1):
                span = self.span_at(x, z)
                if span is not None:
                    yield x - x0, z - z0, span[0], span[1]


def _link(a, b, bend=0, profile=_TUNNEL, along_x=None):
    x, y, z = a
    u, v, w = b
    if along_x is None:
        along_x = abs(u - x) >= abs(w - z)
    if not along_x:
        x, z, u, w = z, x, w, u
    if u < x:
        x, y, z, u, v, w = u, v, w, x, y, z
    return Passage(
        along_x, x, u, z, y, w - z, v - y, bend, profile,
        min(y, v) - profile[0], max(y, v) + profile[0],
    )


def region_entrances(generator, rx: int, rz: int) -> tuple[tuple[int, int, int], ...]:
    """Return world coordinates of surface cave/ravine entrances in 64x64 region `(rx, rz)`."""
    sea = generator.sea_level
    bits = generator._hash(rx, rz, 740)
    out = []
    # Two candidate surface cave mouths per 64x64 region
    for idx in range(2):
        eb = generator._hash(rx, rz, 743 + idx * 17)
        if idx == 1 and (eb & 3) != 0:
            continue  # 100% try slot 0, 25% bonus 2nd entrance
        ex = 8 + ((eb) % 48)
        ez = 8 + ((eb >> 7) % 48)
        wx, wz = rx * 64 + ex, rz * 64 + ez
        ground = generator.height_at(wx, wz)
        if ground > sea + 2:
            # Avoid carving straight through world spawn (0, 0)
            if abs(wx) < 10 and abs(wz) < 10:
                continue
            out.append((wx, ground, wz))
    if (bits >> 4) % 3 == 0:
        rb = generator._hash(rx, rz, 761)
        mx = rx * 64 + 32
        mz = rz * 64 + 18 + (rb % 28)
        if abs(mx) >= 14 or abs(mz) >= 14:
            g = generator.height_at(mx, mz)
            if g > sea + 2:
                out.append((mx, g, mz))
    return tuple(out)


def nearest_cave_entrance(generator, x: int, z: int, *, max_radius_regions: int = 8) -> tuple[int, int, int] | None:
    """Locate the closest surface cave mouth or ravine to `(x, z)`."""
    rx0, rz0 = x // 64, z // 64
    best = None
    best_d2 = 1 << 60
    for r in range(max_radius_regions + 1):
        for drx in range(-r, r + 1):
            for drz in range(-r, r + 1):
                if r and abs(drx) != r and abs(drz) != r:
                    continue
                for wx, wy, wz in region_entrances(generator, rx0 + drx, rz0 + drz):
                    d2 = (wx - x) ** 2 + (wz - z) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        best = (wx, wy, wz)
        if best is not None and r >= 1:
            break
    return best


def region(generator, rx: int, rz: int):
    """Build deterministic passages, mega-caverns, ravines, surface entrances, and seams for a 64x64 region.

    Edge coordinates depend only on the shared edge, including at negative X/Z.
    """
    passages = []
    rooms = []
    deposits = []
    sea = generator.sea_level

    # 1. Two interconnected hub-and-tunnel layers (upper Y~34, lower Y~-20)
    for layer, depth in enumerate((26, 82)):
        salt = 700 + layer * 13
        bits = generator._hash(rx, rz, salt)
        x, z = 24 + (bits & 15), 24 + ((bits >> 4) & 15)
        y = sea - depth + ((bits >> 8) & 15) - 7
        hub = (x, y, z)
        rooms.append(hub)
        if bits & 4096:
            rock = ("tuff", "tuff", "calcite", "dripstone_block")[(bits >> 15) & 3]
            deposits.append((x + ((bits >> 20) & 3) - 1, y - 3, z + 3, generator.geology[rock]))
        passages.append(_link((x - 5, y, z), (x + 5, y, z + 1), profile=_ROOM))
        for along_x in (True, False):
            for side in (0, 1):
                edge = generator._hash(
                    rx + side * along_x,
                    rz + side * (not along_x),
                    salt + (1 if along_x else 2),
                )
                if not along_x and edge % 4 == 0:
                    continue
                cross = 14 + (edge % 36)
                ey = sea - depth + ((edge >> 6) & 15) - 7
                end = (64 * side, ey, cross) if along_x else (cross, ey, 64 * side)
                passages.append(
                    _link(
                        hub,
                        end,
                        ((edge >> 10) & 15) - 7,
                        _HALL if edge & 2048 else _TUNNEL,
                        along_x,
                    )
                )

    bits = generator._hash(rx, rz, 740)
    upper, lower = rooms

    # 2. Steep vertical connector between upper & deep cavern layers (50% of regions)
    if (bits & 1) == 0:
        side = 8 if bits & 16 else 55
        top, foot = (7, upper[1], side), (56, lower[1], side)
        passages.extend((
            _link(upper, top, profile=_HALL),
            _link(top, foot, profile=_HALL),
            _link(foot, lower, profile=_HALL),
        ))

    # 3. Monumental domed underground mega-cavern (~65% of regions)
    cb = generator._hash(rx, rz, 751)
    if cb % 3 != 0:
        crx = 12 + (cb % 11)          # 12..22 block radius (24..44 wide!)
        crz = 12 + ((cb >> 5) % 11)   # 12..22 block radius
        cry = 10 + ((cb >> 10) % 11)  # 10..20 block height (16..32 tall!)
        ccx = max(crx + 1, min(62 - crx, 20 + ((cb >> 15) % 24)))
        ccz = max(crz + 1, min(62 - crz, 20 + ((cb >> 20) % 24)))
        ccy = (sea - 86 + ((cb >> 24) % 26)) if (cb & 2) else (sea - 46 + ((cb >> 24) % 22))
        pillars = []
        p_count = 1 + ((cb >> 28) & 3)
        for pi in range(p_count):
            pb = generator._hash(rx * 7 + pi, rz * 11 + pi, 757)
            px = ccx + (pb % max(3, crx)) - crx // 2
            pz = ccz + ((pb >> 6) % max(3, crz)) - crz // 2
            pr2 = 3 if (pb & 1) else 5
            pillars.append((px, pz, pr2))
        passages.append(Cavern(ccx, ccy, ccz, crx, cry, crz, tuple(pillars)))
        # Link mega-cavern to nearest hub so players can explore right into it
        anchor = lower if ccy < sea - 60 else upper
        passages.append(_link(anchor, (ccx, ccy - 2, ccz), bend=((cb >> 3) & 7) - 3, profile=_ENTRANCE))

    # 4. Frequent wide walkable surface cave entrances (1..2 per dry 64x64 region!)
    for idx in range(2):
        eb = generator._hash(rx, rz, 743 + idx * 17)
        if idx == 1 and (eb & 3) != 0:
            continue
        ex = 8 + (eb % 48)
        ez = 8 + ((eb >> 7) % 48)
        wx, wz = rx * 64 + ex, rz * 64 + ez
        if abs(wx) < 10 and abs(wz) < 10:
            continue
        ground = generator.height_at(wx, wz)
        if ground <= sea + 2:
            continue
        # Carve an inviting arched descent straight from daylight to upper hub (or deep elbow)
        mid_x = (ex + upper[0]) >> 1
        mid_z = (ez + upper[2]) >> 1
        mid_y = max(upper[1], ground - 16)
        bend = ((eb >> 14) & 9) - 4
        # Extra mouth cavern right at the surface rim so it's wide and immediately visible
        passages.append(_link((ex, ground + 2, ez), (mid_x, mid_y, mid_z), bend=bend, profile=_ENTRANCE))
        passages.append(_link((mid_x, mid_y, mid_z), upper, bend=-bend, profile=_HALL))
        # Direct plunge shaft/ramp on 50% of entrances toward lower deep caves
        if eb & (1 << 20):
            passages.append(_link((mid_x, mid_y, mid_z), lower, bend=bend, profile=_HALL))

    # 5. Deep curving canyons / ravines (1 in 3 regions, breaking open to surface on dry land!)
    if (bits >> 4) % 3 == 0:
        rb = generator._hash(rx, rz, 761)
        along_x = bool(rb & 1)
        start = 4 + ((rb >> 2) % 10)
        stop = 50 + ((rb >> 6) % 10)
        cross = 18 + ((rb >> 10) % 28)
        across = ((rb >> 15) % 17) - 8
        bend = ((rb >> 20) % 15) - 7
        half_w = 2 + ((rb >> 24) % 3)  # 2..4 -> 5..9 blocks wide!
        mx = rx * 64 + ((start + stop) >> 1 if along_x else cross)
        mz = rz * 64 + (cross if along_x else (start + stop) >> 1)
        if abs(mx) >= 14 or abs(mz) >= 14:
            ground = generator.height_at(mx, mz)
            if ground > sea + 2 and (rb & 2):
                # Surface canyon! Cuts straight from daylight down 30..48 blocks
                top_y = ground + 4
                bot_y = max(sea - 96, ground - 30 - ((rb >> 26) % 20))
            else:
                # Deep underground fissure cavern
                top_y = sea - 32 - ((rb >> 26) % 18)
                bot_y = max(sea - 118, top_y - 26 - ((rb >> 28) % 16))
            passages.append(Ravine(along_x, start, stop, cross, across, bend, half_w, bot_y, top_y, rb))

    return tuple(passages), tuple(deposits)


def cave_biome_at(generator, x: int, z: int) -> int:
    """Return underground cave style: 0=normal, 1=dripstone, 2=lush."""
    val = generator._noise(x, z, 128, 791)
    if val < 350:
        return 0
    if val < 690:
        return 1
    return 2


def nearby_spans(generator, x, y, z, low, ground):
    """Carve runs touching a block or its floor/ceiling, in stamping order."""
    sea = generator.sea_level
    top = ground if ground > sea + 2 else ground - 4
    low += 1
    if y - 1 > top:
        return []
    # Adjacent runs can share a solid ceiling/floor. Its previous decoration
    # changes which later features can anchor here. Visit older runs first.
    passages = []
    probes = {y - 1, y, y + 1}
    for passage in reversed(generator._region(x, z)):
        span = passage.span_at(x % 64, z % 64)
        if span is None:
            continue
        first, last = max(low, span[0]), min(top, span[1])
        if first <= last and any(first <= p <= last for p in probes):
            passages.append((first, last))
            probes.update((first - 2, first - 1, last + 1, last + 2))

    seed = generator.seed
    spans = []
    for probe in sorted(probes, reverse=True):
        if not low <= probe <= top:
            continue
        if spans and probe >= spans[-1][0]:
            continue
        while probe >= low and noise_carved_at(seed, sea, x, probe, z):
            first = last = probe
            while first > low and noise_carved_at(seed, sea, x, first - 1, z):
                first -= 1
            while last < top and noise_carved_at(seed, sea, x, last + 1, z):
                last += 1
            spans.append((first, last))
            probe = first - 2
    spans.reverse()
    spans.extend(reversed(passages))
    return spans


def decorate_chunk(generator, chunk, cx: int, cz: int, heights, carved_spans: dict[int, list[tuple[int, int]]], *, target=None) -> None:
    """Decorate carved caves with dripstone, lush moss/glow-berries/clay pools, glow lichen,
    amethyst geodes, and occasional abandoned mineshaft corridors.
    """
    pal = cave_palette()
    low = chunk.min_y
    high = low + chunk.height - 1
    x0, z0 = cx * 16, cz * 16
    sea = generator.sea_level
    lava_y = lava_level(sea, low)
    hosts = (pal["stone"], pal["deepslate"], pal["tuff"])

    # 1. Dripstone, lush cave, and glow lichen accents on carved ceilings/floors
    if carved_spans:
        style = cave_biome_at(generator, x0 + 8, z0 + 8)
        for col_idx, spans in carved_spans.items():
            lx, lz = col_idx & 15, col_idx >> 4
            wx, wz = x0 + lx, z0 + lz
            surf_h = heights[col_idx]
            hbits = generator._hash(wx, wz, 907)
            for s_lo, s_hi in spans:
                # Skip open-sky surface mouths (keep decorations subterranean)
                if s_hi >= surf_h - 1 or s_hi - s_lo < 3:
                    continue
                floor_y = s_lo - 1
                ceil_y = s_hi + 1
                if floor_y <= lava_y or ceil_y >= high:
                    continue
                if style == 1:
                    # Dripstone cave
                    if (hbits & 7) < 3 and chunk.get_block(lx, floor_y, lz) in hosts:
                        chunk.set_block(lx, floor_y, lz, pal["dripstone_block"])
                        if (hbits & 31) < 5 and s_hi - s_lo >= 4:
                            h_st = min(s_hi - s_lo - 2, 1 + ((hbits >> 5) & 3))
                            for dy in range(h_st):
                                if dy == h_st - 1:
                                    st = pal["drip_up_tip"]
                                elif dy == h_st - 2:
                                    st = pal["drip_up_frustum"]
                                elif dy == 0:
                                    st = pal["drip_up_base"]
                                else:
                                    st = pal["drip_up_mid"]
                                if chunk.get_block(lx, s_lo + dy, lz) == 0:
                                    chunk.set_block(lx, s_lo + dy, lz, st)
                    if ((hbits >> 8) & 7) < 3 and chunk.get_block(lx, ceil_y, lz) in hosts:
                        chunk.set_block(lx, ceil_y, lz, pal["dripstone_block"])
                        if ((hbits >> 11) & 31) < 6 and s_hi - s_lo >= 4:
                            h_st = min(s_hi - s_lo - 2, 1 + ((hbits >> 16) % 5))
                            for dy in range(h_st):
                                if dy == h_st - 1:
                                    st = pal["drip_down_tip"]
                                elif dy == h_st - 2:
                                    st = pal["drip_down_frustum"]
                                elif dy == 0:
                                    st = pal["drip_down_base"]
                                else:
                                    st = pal["drip_down_mid"]
                                if chunk.get_block(lx, s_hi - dy, lz) == 0:
                                    chunk.set_block(lx, s_hi - dy, lz, st)
                elif style == 2 and s_hi <= sea - 6:
                    # Lush cave: moss, azalea, shallow clay+water pools (axolotl habitat!), glow berry vines
                    if (hbits & 7) < 4 and chunk.get_block(lx, floor_y, lz) in hosts:
                        patch = generator._hash(wx >> 2, wz >> 2, 919)
                        if (patch & 7) == 0 and floor_y - 1 > lava_y and chunk.get_block(lx, s_lo, lz) == 0:
                            chunk.set_block(lx, floor_y, lz, pal["clay"])
                            chunk.set_block(lx, s_lo, lz, pal["water"], fluid=True)
                        else:
                            chunk.set_block(lx, floor_y, lz, pal["moss_block"])
                            dec = (hbits >> 4) & 31
                            if chunk.get_block(lx, s_lo, lz) == 0:
                                if dec < 8:
                                    chunk.set_block(lx, s_lo, lz, pal["moss_carpet"])
                                elif dec == 9:
                                    chunk.set_block(lx, s_lo, lz, pal["flowering_azalea"])
                                elif dec == 10:
                                    chunk.set_block(lx, s_lo, lz, pal["azalea"])
                    if ((hbits >> 10) & 7) < 3 and chunk.get_block(lx, ceil_y, lz) in hosts:
                        chunk.set_block(lx, ceil_y, lz, pal["moss_block"])
                        vroll = (hbits >> 14) & 31
                        if vroll < 5 and s_hi - s_lo >= 4:
                            vlen = min(s_hi - s_lo - 2, 2 + ((hbits >> 19) % 6))
                            for dy in range(vlen):
                                wy = s_hi - dy
                                if chunk.get_block(lx, wy, lz) != 0:
                                    break
                                lit = ((hbits >> (22 + (dy & 3))) & 3) == 0
                                if dy == vlen - 1:
                                    st = pal["cave_vine_lit"] if (lit or dy == 1) else pal["cave_vine_dim"]
                                else:
                                    st = pal["cave_vine_plant_lit"] if lit else pal["cave_vine_plant_dim"]
                                chunk.set_block(lx, wy, lz, st)
                        elif vroll == 6 and chunk.get_block(lx, s_hi, lz) == 0:
                            chunk.set_block(lx, s_hi, lz, pal["spore_blossom"])
                else:
                    # Standard cave: subtle glow lichen patches for ambient visibility
                    if (hbits & 63) == 0 and chunk.get_block(lx, floor_y, lz) in hosts and chunk.get_block(lx, s_lo, lz) == 0:
                        chunk.set_block(lx, s_lo, lz, pal["glow_lichen_down"])
                    elif (hbits & 63) == 1 and chunk.get_block(lx, ceil_y, lz) in hosts and chunk.get_block(lx, s_hi, lz) == 0:
                        chunk.set_block(lx, s_hi, lz, pal["glow_lichen_up"])

    # 2. Rare Amethyst Geodes (~1 in 14 chunks, confined inside a single chunk so no edge seams)
    gb = generator._hash(cx, cz, 941)
    if gb % 14 == 0:
        rad = 4 + (gb & 1)  # 4 or 5 (diameter 9..11, fits comfortably in 0..15)
        gcx = rad + 1 + ((gb >> 2) % max(1, 14 - 2 * rad))
        gcz = rad + 1 + ((gb >> 6) % max(1, 14 - 2 * rad))
        gcy = max(low + rad + 6, sea - 104 + ((gb >> 10) % 64))
        if (target is None or (target[0] - gcx)**2 + (target[1] - gcz)**2 <= rad**2) and gcy + rad < min(heights) - 8:
            r2_out = rad * rad
            r2_mid = (rad - 1) * (rad - 1)
            r2_in = (rad - 2) * (rad - 2)
            for dy in range(-rad, rad + 1):
                wy = gcy + dy
                if not low + 1 < wy < high:
                    continue
                dy2 = dy * dy
                for dz in (range(-rad, rad + 1) if target is None else (target[1] - gcz,)):
                    dzy2 = dy2 + dz * dz
                    if dzy2 > r2_out:
                        continue
                    lz = gcz + dz
                    for dx in (range(-rad, rad + 1) if target is None else (target[0] - gcx,)):
                        d2 = dzy2 + dx * dx
                        if d2 > r2_out:
                            continue
                        lx = gcx + dx
                        # Small cracked entrance notch facing +x
                        if dx >= rad - 2 and abs(dy) <= 1 and abs(dz) <= 1:
                            chunk.set_block(lx, wy, lz, 0)
                        elif d2 >= r2_mid:
                            chunk.set_block(lx, wy, lz, pal["smooth_basalt"])
                        elif d2 >= r2_in:
                            chunk.set_block(lx, wy, lz, pal["calcite"])
                        elif d2 >= max(1, (rad - 3) * (rad - 3)):
                            bud = ((lx * 13 + wy * 7 + lz * 19 + gb) & 7) == 0
                            chunk.set_block(lx, wy, lz, pal["budding_amethyst"] if bud else pal["amethyst_block"])
                        else:
                            chunk.set_block(lx, wy, lz, 0)

    # 3. Abandoned Mineshaft corridors (~1 in 6 64x64 regions, intersecting chunks neatly)
    rx, rz = cx >> 2, cz >> 2
    mb = generator._hash(rx, rz, 971)
    if mb % 6 == 0:
        my = max(lava_y + 10, sea - 84 + ((mb >> 4) % 44))
        along_x = bool(mb & 1)
        lane = 4 + ((mb >> 10) & 7)
        if target is not None and abs(target[1 if along_x else 0] - lane) > 1:
            return
        if my + 4 < min(heights) - 6:
            lcx, lcz = cx & 3, cz & 3
            planks, fence, cobweb, torch = pal["oak_planks"], pal["oak_fence"], pal["cobweb"], pal["torch"]
            if (along_x and lcz == 1) or (not along_x and lcx == 1):
                rail = pal["rail_ew"] if along_x else pal["rail_ns"]
                for step in (range(16) if target is None else (target[0 if along_x else 1],)):
                    for off in (-1, 0, 1):
                        lx, lz = (step, lane + off) if along_x else (lane + off, step)
                        # Solid oak plank bridge if crossing a cavern chasm
                        if chunk.get_block(lx, my - 1, lz) == 0:
                            chunk.set_block(lx, my - 1, lz, planks)
                        # Clear 3x3 corridor
                        for dy in range(3):
                            chunk.set_block(lx, my + dy, lz, 0)
                    # Timber frame every 4 blocks
                    if (step & 3) == 0:
                        for off in (-1, 1):
                            lx, lz = (step, lane + off) if along_x else (lane + off, step)
                            chunk.set_block(lx, my, lz, fence)
                            chunk.set_block(lx, my + 1, lz, fence)
                            chunk.set_block(lx, my + 2, lz, planks)
                        mx, mz = (step, lane) if along_x else (lane, step)
                        chunk.set_block(mx, my + 2, mz, planks)
                        if (step & 7) == 0:
                            chunk.set_block(mx, my + 1, mz, torch)
                    else:
                        mx, mz = (step, lane) if along_x else (lane, step)
                        if ((step + mb) % 5) != 0:
                            chunk.set_block(mx, my, mz, rail)
                        if ((step * 7 + mb) % 13) == 0:
                            cx_w, cz_w = (step, lane - 1) if along_x else (lane - 1, step)
                            chunk.set_block(cx_w, my + 2, cz_w, cobweb)


def seam_half_height(dx: int, dz: int) -> int:
    # Flattened, asymmetric mineral lens in the chamber floor and side wall.
    radius = dx * dx + (dz * 2 + dx // 2) ** 2
    return 1 if radius <= 8 else 0 if radius <= 23 else -1
