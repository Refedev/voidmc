"""Native air metadata and eye contact with the shared 26.1 fluid table."""
from functools import lru_cache
import json
from pathlib import Path

from .fire import fluid_height


REFILL, DRAIN, HOLD = range(3)


@lru_cache(maxsize=1)
def breathing_data():
    data = json.loads((Path(__file__).parents[1] / 'data/breathing.json').read_bytes())
    if (data['minecraft'], data['protocol']) != ('26.1', 775):
        raise ValueError('breathing rules do not match the protocol')
    data['potions'] = {int(identity): tuple(effect) for identity, effect in data['potions'].items()}
    return data


def head_water_surface(world, x, y, z, fluids, bubbles):
    """Absolute water height in the eye cell, or None when it allows air."""
    encoder = world.encoder
    top = encoder.min_y + encoder.height
    if not encoder.min_y <= y < top:
        return None
    state = world.get_block(x, y, z)
    amount = fluids[state]
    if not 0 < amount <= 8 or state in bubbles:
        return None
    above = fluids[world.get_block(x, y + 1, z)] if y + 1 < top else 0
    return y + fluid_height(amount, above)


def air_phase(submerged, effects, invulnerable):
    if not submerged or effects & 3:
        return REFILL
    if effects & 4:
        return HOLD
    return REFILL if invulnerable else DRAIN


def decrease_air(air, oxygen_bonus, draw):
    if oxygen_bonus > 0 and draw() >= 1 / (1 + oxygen_bonus):
        return air
    return air - 1
