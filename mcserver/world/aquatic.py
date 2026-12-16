"""Shared column templates for submerged vegetation and small tropical reefs."""

_COLORS = ('tube', 'brain', 'bubble', 'fire', 'horn')


def add_materials(materials, blocks):
    """Resolve 26.1 states once, before numbering the terrain palette."""
    wet = {
        'seagrass': blocks['seagrass'].default,
        'tall_seagrass_lower': blocks['tall_seagrass'].state(half='lower'),
        'tall_seagrass_upper': blocks['tall_seagrass'].state(half='upper'),
        'kelp_plant': blocks['kelp_plant'].default,
    }
    for n in range(4):
        # KelpFeature places heads with ages 20..23.
        wet[f'kelp_{20+n}'] = blocks['kelp'].state(age=20+n)
        wet[f'sea_pickle_{1+n}'] = blocks['sea_pickle'].state(pickles=1+n, waterlogged=True)
    for color in _COLORS:
        name = color + '_coral'
        materials[name + '_block'] = blocks[name + '_block'].default
        wet[name] = blocks[name].state(waterlogged=True)
        wet[name + '_fan'] = blocks[name + '_fan'].state(waterlogged=True)
    materials.update(wet)
    return frozenset((*wet.values(), materials['water'], materials['lava']))


class Beds:
    """All generators in one interpreter share the same small byte strings."""
    __slots__ = ('short', 'tall', 'kelp', 'reefs')

    def __init__(self, codes):
        self.short = bytes((codes['seagrass'],))
        self.tall = bytes((codes['tall_seagrass_lower'], codes['tall_seagrass_upper']))
        stem = bytes((codes['kelp_plant'],))
        self.kelp = tuple(tuple(stem * n + bytes((codes[f'kelp_{age}'],))
                                for age in range(20, 24)) for n in range(10))
        reefs = []
        for color in _COLORS:
            name = color + '_coral'
            rock = bytes((codes[name + '_block'],))
            tips = (b'', bytes((codes[name],)), bytes((codes[name + '_fan'],)),
                    *(bytes((codes[f'sea_pickle_{n}'],)) for n in range(1, 5)))
            reefs.append(tuple(tuple(rock * height + tip for tip in tips) for height in range(4)))
        self.reefs = tuple(reefs)

    def reef(self, mix, x, z, depth, density):
        """Stepped coral ridges along broken contours of the shared field."""
        roll = mix(x, z, 185)
        edge = abs(density - 512 + ((roll >> 8) & 127) - 64)
        if depth >= 3 and edge <= 112 and roll % 13:
            height = min(depth - 2, int(edge <= 78) + int(edge <= 46)
                         + int(edge <= 16 and roll & 1))
            # Skew the color patches so their edges don't align with chunks.
            patch = mix((x + (z >> 2)) >> 3, (z - (x >> 2)) >> 3, 186)
            color = (patch + int(edge <= 28)) % len(self.reefs)
            tip = 3 + ((roll >> 16) & 3) if roll % 17 == 0 else (roll >> 12) % 3
            return self.reefs[color][height][tip]
        if roll % 9 < 2:
            return self.tall if depth >= 3 and (roll >> 6) % 4 == 0 else self.short
        return b''

    def column(self, mix, x, z, depth, *, cold, river):
        """Return a bottom-up stack, leaving the surface water intact."""
        roll = mix(x, z, 185)
        if river:
            return self.short if roll % 7 == 0 else b''
        # Jittered centres in world space, offset from chunk boundaries.
        # The same rule works on either side of a seam, including negative x/z.
        u, v = x + 3, z - 5
        patch = mix(u >> 3, v >> 3, 186)
        dx = (u & 7) - (2 + (patch & 3))
        dz = (v & 7) - (2 + ((patch >> 2) & 3))
        radius2 = dx*dx + dz*dz + ((roll >> 8) & 3)
        if depth >= 3 and radius2 <= 10 and (cold or patch & 16):
            if roll % 5 < (3 if cold else 2):
                height = min(depth - 1, 2 + (roll >> 12) % 9)
                return self.kelp[height - 1][(roll >> 24) & 3]
        if roll % 11 < (4 if radius2 <= 14 else 1):
            if depth >= 3 and (roll >> 6) % 4 == 0:
                return self.tall
            return self.short
        return b''
