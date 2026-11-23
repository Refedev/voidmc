"""26.1 item exchanges with built-in cauldron states."""
from functools import lru_cache
import json
from pathlib import Path

from ..modules.block_rules import CauldronPlan, INTERACTION_CONSUMED, relative
from ..protocol.packets.gameplay import ItemStack


@lru_cache(maxsize=1)
def cauldron_exchanges():
    data = json.loads((Path(__file__).parents[1] / 'data/cauldrons.json').read_bytes())
    if (data['minecraft'], data['protocol']) != ('26.1', 775):
        raise ValueError('cauldron data does not match the protocol')
    potion_item = data['potion_item']
    sounds = tuple(tuple(sound) for sound in data['sounds'])
    products = {identity: ItemStack(identity) for identity in {entry[3] for entry in data['exchange']}}
    products[potion_item] = products[potion_item].with_potion('water')
    return potion_item, {
        (state, item): (result, products[product], sounds[sound], submerged)
        for state, item, result, product, sound, submerged in data['exchange']
    }


def cauldron_plan(rules, context, position, state, item):
    potion_item, exchanges = cauldron_exchanges()
    exchange = exchanges.get((state, item.item_id))
    if exchange is None or (item.item_id == potion_item and not item.is_potion('water')):
        return None
    result, product, sound, blocked_in_water = exchange
    if blocked_in_water:
        above = context.read(relative(position, 'up'))
        if rules.basic.fluid(above) and rules.data.block(above).name != 'lava':
            return INTERACTION_CONSUMED
    context.put(position, result)
    return rules.finish(CauldronPlan(context, 'cauldron', (position,), product=product, sound=sound))
