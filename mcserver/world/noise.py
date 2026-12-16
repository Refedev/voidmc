"""Integer interpolation shared by terrain generators."""
from functools import lru_cache


@lru_cache(maxsize=8)
def _curve(scale):
    return tuple(t*t*(3*scale-2*t) for t in range(scale))


def lattice_sample(hash_value, x, z, scale, salt):
    gx, tx = divmod(x, scale)
    gz, tz = divmod(z, scale)
    curve, unit = _curve(scale), scale**3
    tx, tz = curve[tx], curve[tz]
    a = hash_value(gx,gz,salt) & 1023
    b = hash_value(gx+1,gz,salt) & 1023
    c = hash_value(gx,gz+1,salt) & 1023
    d = hash_value(gx+1,gz+1,salt) & 1023
    return ((a*(unit-tx)+b*tx)*(unit-tz)+(c*(unit-tx)+d*tx)*tz)//(unit*unit)


def _half_chunk_lattice(hash_value, cx, cz, salt):
    """Four 8x8 interpolation cells share nine corners across a full chunk."""
    field = []
    curve, unit = _curve(8), 8**3
    denom = unit*unit
    corners = tuple(hash_value(2*cx+x, 2*cz+z, salt) & 1023
                    for z in range(3) for x in range(3))
    for row in (0, 3):
        for tz in curve:
            left = corners[row]*(unit-tz) + corners[row+3]*tz
            for i in (row+1, row+2):
                right = corners[i]*(unit-tz) + corners[i+3]*tz
                base, delta = left*unit, right-left
                field.extend((base+delta*t)//denom for t in curve)
                left = right
    return field


def lattice_chunk(hash_value, cx, cz, scale, salt):
    """Interpolate 256 columns from four anchors. Scales align with chunks."""
    if scale == 8:
        return _half_chunk_lattice(hash_value, cx, cz, salt)
    gx, ox = divmod(cx*16, scale)
    gz, oz = divmod(cz*16, scale)
    curve, unit = _curve(scale), scale**3
    a = hash_value(gx,gz,salt) & 1023
    b = hash_value(gx+1,gz,salt) & 1023
    c = hash_value(gx,gz+1,salt) & 1023
    d = hash_value(gx+1,gz+1,salt) & 1023
    values, denom = [], unit*unit
    weights = curve[ox:ox+16]
    for tz in curve[oz:oz+16]:
        left, right = a*(unit-tz)+c*tz, b*(unit-tz)+d*tz
        base, delta = left*unit, right-left
        values.extend((base+delta*weight)//denom for weight in weights)
    return values
