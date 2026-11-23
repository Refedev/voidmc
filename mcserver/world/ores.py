"""Player-mined ore loot. The caller checks harvest tier before rolling."""
from functools import lru_cache
import json
from pathlib import Path
from ..protocol.packets.gameplay import ItemStack


# Registered DropExperienceBlock providers from 26.1. RedStoneOreBlock
# constructs UniformInt.of(1, 5) in spawnAfterBreak; metals award zero.
_XP = {'coal_ore': (0,2), 'lapis_ore': (2,5), 'emerald_ore': (3,7),
       'diamond_ore': (3,7), 'redstone_ore': (1,5), 'nether_gold_ore': (0,1),
       'nether_quartz_ore': (2,5)}


def ore_experience(name, tool, silk_id, rng):
    limits = _XP.get(name.removeprefix('deepslate_'))
    if limits is None or (tool is not None and any(k == silk_id and n for k,n in tool.enchantments)):
        return 0
    return rng.randint(*limits)


@lru_cache(maxsize=1)
def ore_tables():
    return json.loads((Path(__file__).parents[1] / 'data/ore_loot.json').read_text(encoding='utf-8'))


def ore_loot(name, tool, data, silk_id, fortune_id, rng):
    levels = dict(tool.enchantments) if tool is not None else {}
    if levels.get(silk_id):
        return (ItemStack(data.item_id(name)),)
    drop, low, high, formula = ore_tables()[name]
    count = rng.randint(low, high) if low != high else low
    fortune = levels.get(fortune_id, 0)
    if fortune:
        if formula == 'ore_drops':
            count *= max(1, rng.randrange(fortune + 2))
        else:
            count += rng.randrange(fortune + 1)
    identity = data.item_id(drop)
    size = data.item_stacks[identity]
    return tuple(ItemStack(identity, min(size, count - start)) for start in range(0, count, size))
