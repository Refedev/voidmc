"""Sparse surface formations owned by aligned 32-block cells."""


# Each number is the height above its own column's ground.
_ROCK_FORMS = (
    ((0, 1, 1, 0), (1, 2, 3, 1), (1, 3, 2, 1), (0, 1, 0, 0)),
    ((0, 1, 1, 0, 0), (1, 2, 3, 2, 1), (0, 1, 2, 1, 0)),
)
_ROCKS = {
    'desert': ('sandstone', 'smooth_sandstone', None),
    'beach': ('andesite', 'diorite', None),
    'snowy_plains': ('andesite', 'diorite', 'snow'),
    'stony_peaks': ('stone', 'andesite', 'snow'),
    'savanna': ('granite', 'diorite', None),
    'swamp': ('cobblestone', 'mossy_cobblestone', 'moss_carpet'),
    'taiga': ('cobblestone', 'mossy_cobblestone', 'moss_carpet'),
}
_LOGS = {
    'plains': 'oak_log', 'forest': 'oak_log', 'birch_forest': 'birch_log',
    'taiga': 'spruce_log', 'snowy_plains': 'spruce_log', 'savanna': 'acacia_log',
}


class SurfaceDetail:
    __slots__ = ('x', 'z', 'ground', 'columns')

    def __init__(self, x, z, ground, columns):
        self.x, self.z, self.ground, self.columns = x, z, ground, columns

    def stack(self, generator, x, z, ground):
        sea_level = generator.sea_level
        if not sea_level < ground < sea_level + 30 or abs(ground - self.ground) > 2:
            return None
        stack = self.columns.get((x - self.x, z - self.z))
        if stack is None or generator._carved(x, ground, z, ground):
            return None
        # Leave two blocks for spawn() even with the highest supported sea level.
        limit = sea_level + 30 - ground
        return stack[:limit] if len(stack) > limit else stack


def _rotate(x, z, rotation):
    if rotation == 1:
        return -z, x
    if rotation == 2:
        return -x, -z
    if rotation == 3:
        return z, -x
    return x, z


def _rock_columns(codes, biome, roll, rotation):
    rock, accent, cap = _ROCKS.get(biome, ('andesite', 'mossy_cobblestone', 'moss_carpet'))
    body, accent = bytes((codes[rock],)), bytes((codes[accent],))
    stacks = (b'', body, body + accent, body * 2 + accent)
    caps = stacks if cap is None else tuple(stack + bytes((codes[cap],)) for stack in stacks)
    form = _ROCK_FORMS[(roll >> 20) & 1]
    columns = {}
    for z, row in enumerate(form, -1):
        for x, depth in enumerate(row, -2):
            if depth:
                cover = depth > 1 and (x + 2 * z + (roll >> 23)) % 3 != 0
                columns[_rotate(x, z, rotation)] = (caps if cover else stacks)[depth]
    return columns


def _log_columns(generator, x, z, ground, biome, name, roll, rotation):
    codes = generator._codes
    horizontal = bytes((codes[name + ('_z' if rotation & 1 else '_x')],))
    vertical = bytes((codes[name],))
    cap = bytes((codes['snow' if biome == 'snowy_plains' else 'moss_carpet'],))
    columns = {_rotate(u, 0, rotation): horizontal + cap if u == 0 else horizontal
               for u in range(-1, 3 + ((roll >> 20) & 1))}
    columns[_rotate(-3, 0, rotation)] = vertical * (1 + ((roll >> 21) & 1))
    for dx, dz in columns:
        wx, wz = x + dx, z + dz
        if (generator.height_at(wx, wz) != ground
                or generator._carved(wx, ground, wz, ground)):
            return None
    # Preserve the separate stump and keep upright trunks out of the fallen log.
    for tx, tz, _, _, (trunk, _), _ in generator._trees(x - 3, x + 3, z - 3, z + 3):
        if any((tx + dx - x, tz + dz - z) in columns for dx, dz in trunk):
            return None
    return columns


def plan(generator, cell_x, cell_z, biome_names):
    roll = generator._hash(cell_x, cell_z, 181)
    if (roll & 3) == 0:
        return None
    # A margin of four keeps the outline inside its cell, even after rotation.
    # The outline can still span all four chunks that share this cell.
    x = cell_x * 32 + 4 + ((roll >> 2) & 31) % 24
    z = cell_z * 32 + 4 + ((roll >> 7) & 31) % 24
    ground, kind = generator._column(x, z)
    if ground <= generator.sea_level or generator._carved(x, ground, z, ground):
        return None
    biome, rotation = biome_names[kind], (roll >> 12) & 3
    name = _LOGS.get(biome)
    columns = None
    if name is not None and ((roll >> 14) & 3) != 0:
        columns = _log_columns(generator, x, z, ground, biome, name, roll, rotation)
        if columns is None:
            columns = _log_columns(generator, x, z, ground, biome, name, roll, (rotation + 1) & 3)
    if columns is None:
        columns = _rock_columns(generator._codes, biome, roll, rotation)
    return SurfaceDetail(x, z, ground, columns)
