"""Native floor, wall and hanging sign placement policies."""
from array import array
from functools import lru_cache
import math
from pathlib import Path
import sys

from .experience import f32
from .native_math import trig_lookup


def is_sign(block):
    return block is not None and block.name.endswith('_sign')


def is_hanging_sign(block):
    return block is not None and block.name.endswith('_hanging_sign')


@lru_cache(maxsize=1)
def _support_table():
    raw = (Path(__file__).parents[1] / 'data' / 'sign_support.bin').read_bytes()
    directory_size = 2 * ((29873 + 31) // 32)
    directory = array('H')
    directory.frombytes(raw[:directory_size])
    if sys.byteorder != 'little':
        directory.byteswap()
    return directory, memoryview(raw)[directory_size:]


def support_flags(state):
    directory, pages = _support_table()
    return pages[(directory[state >> 5] << 5) + (state & 31)]


def supported(read, pos, data, state, *, placing=False):
    from ..modules.block_rules import DIRECTION, LEFT, OPPOSITE, relative

    block = data.block(state)
    if not is_hanging_sign(block):
        direction = OPPOSITE[block.properties(state)['facing']] if '_wall_' in block.name else 'down'
        return bool(support_flags(read(relative(pos, direction))) & 1)
    if '_wall_' not in block.name:
        return bool(support_flags(read(relative(pos, 'up'))) & 2)
    if not placing:
        # Vanilla checks lateral attachment at placement; canSurvive also permits floating wall hangers.
        return True
    facing = block.properties(state)['facing']
    left = LEFT[facing]
    for side in (left, OPPOSITE[left]):
        neighbor = read(relative(pos, side))
        other = data.block(neighbor)
        if other.name.endswith('_wall_hanging_sign'):
            if (other.properties(neighbor)['facing'] in ('north', 'south')) == (facing in ('north', 'south')):
                return True
        elif support_flags(neighbor) & (1 << (DIRECTION[OPPOSITE[side]] + 1)):
            return True
    return False


def _looking_directions(yaw, pitch):
    from ..modules.block_rules import OPPOSITE

    radians = f32(.017453292)
    pitch, yaw = f32(pitch * radians), f32(-yaw * radians)
    dy, horizontal_scale = trig_lookup(pitch), trig_lookup(pitch, True)
    dx, dz = trig_lookup(yaw), trig_lookup(yaw, True)
    horizontal = (('east' if dx > 0 else 'west', abs(dx)),
                  ('south' if dz > 0 else 'north', abs(dz)))
    (first, major), (last, minor) = horizontal if abs(dx) > abs(dz) else reversed(horizontal)
    vertical = 'up' if dy < 0 else 'down'
    if abs(dy) > f32(major * horizontal_scale):
        ordered = vertical, first, last
    elif f32(minor * horizontal_scale) > abs(dy):
        ordered = first, last, vertical
    else:
        ordered = first, vertical, last
    return (*ordered, *(OPPOSITE[side] for side in reversed(ordered)))


def plan_sign(read, pos, block, state, data, face, yaw, pitch, *, replace_clicked, wet, sneaking):
    from ..modules.block_rules import NAMES, OPPOSITE, horizontal, relative

    hanging = is_hanging_sign(block)
    clicked = NAMES[face]
    nearest = _looking_directions(yaw, pitch)
    if not replace_clicked:
        support = OPPOSITE[clicked]
        nearest = (support, *(side for side in nearest if side != support))
    suffix = '_hanging_sign' if hanging else '_sign'
    wood = block.name.removesuffix(suffix).removesuffix('_wall')
    wall = data.by_name[wood + '_wall' + suffix]
    wall_state = None
    clicked_axis = _axis(clicked)
    for direction in nearest:
        if direction in ('up', 'down') or (hanging and _axis(direction) == clicked_axis):
            continue
        candidate = wall.state(facing=OPPOSITE[direction], waterlogged=wet)
        if supported(read, pos, data, candidate, placing=True):
            wall_state = candidate
            break
    if block is wall:
        return wall_state
    attachment = 'up' if hanging else 'down'
    rotation = _rotation(yaw)
    for direction in nearest:
        if direction == attachment:
            if hanging:
                above = read(relative(pos, 'up'))
                support_block = data.block(above)
                attached = sneaking or not bool(support_flags(above) & 4)
                if not sneaking and is_hanging_sign(support_block):
                    props = support_block.properties(above)
                    along = props.get('facing')
                    support_rotation = props.get('rotation')
                    if along is None and support_rotation % 4 == 0:
                        along = ('south', 'west', 'north', 'east')[support_rotation // 4]
                    if along is not None and _axis(along) == _axis(horizontal(yaw)):
                        attached = False
                cardinal = ('north', 'east', 'south', 'west').index(horizontal(yaw)) * 4
                candidate = block.state(state, rotation=rotation if attached else cardinal,
                                        attached=attached, waterlogged=wet)
            else:
                candidate = block.state(state, rotation=rotation, waterlogged=wet)
            if supported(read, pos, data, candidate, placing=True):
                return candidate
        elif direction != OPPOSITE[attachment] and wall_state is not None:
            return wall_state
    return None


def _rotation(yaw):
    return math.floor(f32(f32(f32(yaw + 180.0) * f32(16.0 / 360.0)) + .5)) % 16


def _axis(direction):
    if direction in ('north', 'south'):
        return 'z'
    if direction in ('west', 'east'):
        return 'x'
    return 'y'


def should_chain(block, state, face, held_block):
    from ..modules.block_rules import NAMES

    if not is_hanging_sign(block) or not is_hanging_sign(held_block):
        return False
    if block.name.endswith('_wall_hanging_sign'):
        return _axis(NAMES[face]) != _axis(block.properties(state)['facing'])
    return face == 0


def sign_geometry(block, state):
    from ..modules.block_rules import DIRECTION, FACES

    props = block.properties(state)
    if 'rotation' in props:
        return .5, .5, (props['rotation'] + 8) % 16 * 22.5 - 180.
    facing = props['facing']
    yaw = {'south': 0., 'west': 90., 'north': 180., 'east': 270.}[facing]
    if is_hanging_sign(block):
        return .5, .5, yaw
    dx, _, dz = FACES[DIRECTION[facing]]
    return .5 - dx * .4375, .5 - dz * .4375, yaw


def is_front_text(block, state, pos, player_position):
    cx, cz, yaw = sign_geometry(block, state)
    x, z = player_position[0] - (pos[0] + cx), player_position[2] - (pos[2] + cz)
    facing = f32(f32(math.atan2(z, x) * 57.2957763671875) - 90.)
    return abs((yaw - facing + 180.) % 360. - 180.) <= 90.
