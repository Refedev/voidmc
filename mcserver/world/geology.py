"""Small ore clusters anchored in world coordinates, shared by direct reads and generation."""

# Each 16 x 32 x 16 cell has one candidate. The anchor can cross a chunk
# boundary, but its height leaves room on both sides inside its own cell.
_SHAPE = ((-2,0,0), (-1,0,0), (0,0,0), (1,0,0), (2,1,0),
          (1,1,0), (0,1,0), (0,0,1), (-1,-1,0), (-1,0,-1))
_SHAPES = tuple(tuple((dz if swap else dx, dy, (dx if swap else dz) * sign)
                      for dx, dy, dz in _SHAPE)
                for swap in (False, True) for sign in (-1, 1))
_UPPER = ('coal', 'coal', 'coal', 'copper', 'copper', 'iron', 'iron', 'gold',
          'coal', 'copper', 'iron', 'lapis', 'iron', 'coal', 'copper', 'emerald')
_LOWER = ('iron', 'redstone', 'iron', 'lapis', 'gold', 'iron', 'diamond', 'redstone',
          'iron', 'gold', 'redstone', 'lapis', 'iron', 'redstone', 'gold', 'iron')


def clusters(generator, x0, x1, z0, z1, band):
    for cz in range((z0 - 2) // 16, (z1 + 2) // 16 + 1):
        for cx in range((x0 - 2) // 16, (x1 + 2) // 16 + 1):
            bits = generator._hash(cx, cz, 211 + 31 * band)
            x = cx * 16 + (bits & 15)
            z = cz * 16 + ((bits >> 4) & 15)
            if x + 2 < x0 or x - 2 > x1 or z + 2 < z0 or z - 2 > z1:
                continue
            y = band * 32 + 2 + ((bits >> 8) & 255) % 28
            choices = _LOWER if y < generator.rock_boundary else _UPPER
            yield x, y, z, choices[(bits >> 16) & 15], _SHAPES[(bits >> 20) & 3]


def state_at(generator, x, y, z):
    deep = y < generator.rock_boundary
    table = generator.geology
    result = table['deepslate'] if deep else generator.materials['stone']
    for cx, cy, cz, mineral, offsets in clusters(generator, x, x, z, z, y // 32):
        if abs(cy - y) <= 1 and (x - cx, y - cy, z - cz) in offsets:
            result = table[('deepslate_' if deep else '') + mineral + '_ore']
    return result


def decorate(generator, chunk, cx, cz):
    x0, z0 = cx * 16, cz * 16
    low, high = chunk.min_y + 1, generator.sea_level - 15
    for band in range(low // 32, high // 32 + 1):
        for x, y, z, mineral, offsets in clusters(generator, x0, x0+15, z0, z0+15, band):
            for dx, dy, dz in offsets:
                lx, wy, lz = x + dx - x0, y + dy, z + dz - z0
                if 0 <= lx < 16 and 0 <= lz < 16 and low <= wy <= high:
                    if generator.caves and chunk.get_block(lx,wy,lz) == 0:
                        continue
                    prefix = 'deepslate_' if wy < generator.rock_boundary else ''
                    chunk.set_block(lx, wy, lz, generator.geology[prefix + mineral + '_ore'])
