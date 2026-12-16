"""End gateway layout, seeded order and safe arrival geometry."""
import math

from .end import EndGenerator
from .sleep import sleep_rules


def gateway_ring(seed):
    """Java 26.1 EnderDragonFight consumes the shuffled list from the end."""
    mask = (1 << 48) - 1
    state = (seed ^ 0x5DEECE66D) & mask
    order = list(range(20))
    for n in range(20, 1, -1):
        while True:
            state = (state * 0x5DEECE66D + 11) & mask
            bits = state >> 17
            if n & (n - 1) == 0:
                j = (bits * n) >> 31
                break
            j = bits % n
            if bits - j + n <= 1 << 31:
                break
        order[n-1], order[j] = order[j], order[n-1]
    for i in reversed(order):
        angle = 2 * (-math.pi + math.pi / 20 * i)
        yield math.floor(96 * math.cos(angle)), 75, math.floor(96 * math.sin(angle))


def frame(center, gateway, bedrock):
    x, y, z = center
    for dz in (-1, 0, 1):
        for dy in range(-2, 3):
            for dx in (-1, 0, 1):
                distance = abs(dx) + abs(dz)
                if dy == 0:
                    state = gateway if distance == 0 else 0
                else:
                    state = bedrock if distance + abs(dy) <= 2 else 0
                yield x+dx, y+dy, z+dz, state


def outer_sites(generator, source):
    """Bounded search on our existing island grid, without generating a corridor."""
    x, _, z = source
    scale = 1024 / math.hypot(x, z)
    x, z = x * scale, z * scale
    gx, gz = math.floor(x / 96), math.floor(z / 96)
    centers = (generator.island_center(i, j) for i in range(gx-1, gx+2) for j in range(gz-1, gz+2))
    for a, b in sorted(centers, key=lambda p: (p[0]-x)**2 + (p[1]-z)**2):
        top = generator._column(a, b)[1]
        if top >= 0:
            yield a, top+10, b


def bounds(world):
    border = getattr(world.server, '_world_border', None)
    return border.bounds(world) if border is not None else (-30000000, 30000000, -30000000, 30000000)


def inside(limits, x, z, margin=0.):
    left, right, near, far = limits
    return left+margin <= x < right-margin and near+margin <= z < far-margin


def landing(world, target, bedrock, limits, size=None):
    """Highest safe surface within five blocks, then the cap above the gate."""
    x, y, z = target
    if not inside(limits, x+.5, z+.5):
        return None
    margin = .3 if size is None else size[0]/2
    rules = sleep_rules()
    cache, chunks = {}, {}
    best = None
    for a in range(x-5, x+6):
        for b in range(z-5, z+6):
            if (a == x and b == z) or not inside(limits, a+.5, b+.5, margin):
                continue
            key = a//16, b//16
            blocks = world._modified.get(key)
            if blocks is None and type(world.generator) is EndGenerator:
                top = world.generator._column(a, b)[1]
            else:
                if blocks is None:
                    if key not in chunks:
                        chunks[key] = world._read_blocks(*key, cache=False)
                    blocks = chunks[key]
                top = blocks.get_height(a%16, b%16)-1
            if (top < world.encoder.min_y or top+2 >= world.encoder.min_y+world.encoder.height
                    or (best is not None and top+1 <= best[1]) or world.get_block(a, top, b) == bedrock):
                continue
            point = rules._stand(world, a, top+1, b, cache, True, size=size)
            if point is not None:
                best = point
    if best is not None:
        return best
    if inside(limits, x+.5, z+.5, margin) and world.get_block(x, y+2, z) == bedrock:
        return rules._stand(world, x, y+3, z, cache, True, size=size)
