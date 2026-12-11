"""Native double-chest state selection and canonical right-then-left slots."""
from functools import lru_cache
import json
from pathlib import Path


_OXIDATION = ('copper_chest', 'exposed_copper_chest', 'weathered_copper_chest', 'oxidized_copper_chest')


@lru_cache(maxsize=1)
def chest_data():
    return json.loads((Path(__file__).parents[1] / 'data/chests.json').read_bytes())


@lru_cache(maxsize=1)
def ender_chest_data():
    return json.loads((Path(__file__).parents[1] / 'data/ender_chests.json').read_bytes())


@lru_cache(maxsize=1)
def chest_entity_kinds():
    from ..interaction_data import interaction_data
    blocks = interaction_data().by_name
    return {
        state: kind
        for name, kind in ender_chest_data()['chest_entity_types'].items()
        for state in range(blocks[name].minimum, blocks[name].maximum + 1)
    }


def is_chest(name):
    return name in ('chest', 'trapped_chest') or _copper(name)


def is_shulker_box(name):
    if not isinstance(name, str):
        return False
    name = name.removeprefix('minecraft:')
    return name == 'shulker_box' or name.endswith('_shulker_box')


@lru_cache(maxsize=1)
def shulker_block_ids():
    from ..interaction_data import interaction_data
    return {
        name: index
        for index, name in enumerate(interaction_data().by_name)
        if is_shulker_box(name)
    }


def same_storage(first, second):
    return first == second or (_copper(first) and _copper(second))


def _copper(name):
    return isinstance(name, str) and name.endswith('copper_chest')


def _other_side(side):
    return 'left' if side == 'right' else 'right'


def layout(read, position, data, state):
    """Return the physical positions in menu slot order or None for an incomplete pair."""
    from ..modules.block_rules import LEFT, OPPOSITE, relative

    block = data.block(state)
    parts = block.properties(state)
    side = parts['type']
    if side == 'single':
        return (position,)
    facing = parts['facing']
    direction = LEFT[facing] if side == 'right' else OPPOSITE[LEFT[facing]]
    second = relative(position, direction)
    state = read(second)
    neighbor = data.block(state)
    if not same_storage(block.name, neighbor.name):
        return None
    props = neighbor.properties(state)
    if props['type'] != _other_side(side) or props['facing'] != facing:
        return None
    return (position, second) if side == 'right' else (second, position)


def _least_oxidized(first, second, data):
    # Copper pairs take the less oxidized material and are waxed only if both are.
    one, two = (name.removeprefix('waxed_') for name in (first.name, second.name))
    kind = min((one, two), key=_OXIDATION.index)
    prefix = 'waxed_' if first.name.startswith('waxed_') and second.name.startswith('waxed_') else ''
    return data.by_name[prefix + kind]


def placement(read, position, data, state, facing, face, *, wet=False, sneaking=False):
    """Choose a state and the optional adjacent chest edit for one item placement."""
    from ..modules.block_rules import LEFT, NAMES, OPPOSITE, relative

    block = data.block(state)
    if sneaking:
        directions = (OPPOSITE[NAMES[face]],) if face >= 2 else ()
    else:
        directions = OPPOSITE[LEFT[facing]], LEFT[facing]
    for direction in directions:
        partner = relative(position, direction)
        neighbor_state = read(partner)
        neighbor = data.block(neighbor_state)
        if not same_storage(block.name, neighbor.name):
            continue
        neighbor_props = neighbor.properties(neighbor_state)
        if neighbor_props['type'] != 'single':
            continue
        other_facing = neighbor_props['facing']
        if sneaking:
            if direction not in (LEFT[other_facing], OPPOSITE[LEFT[other_facing]]):
                continue
        elif other_facing != facing:
            continue
        side = 'right' if direction == LEFT[other_facing] else 'left'
        material = _least_oxidized(block, neighbor, data) if block is not neighbor else block
        own = material.state(facing=other_facing, type=side, waterlogged=wet)
        neighbor_props['type'] = _other_side(side)
        return own, (partner, material.state(**neighbor_props))
    return block.state(state, facing=facing, type='single', waterlogged=wet), None
