"""Native statistic ID resolution and optional gameplay commit hooks."""
from functools import lru_cache
import json
from pathlib import Path


MAX_STATISTIC = (1 << 31) - 1
VALUE_BITS = 16  # All four associated 26.1 registries fit in 16 bits.
VALUE_MASK = (1 << VALUE_BITS) - 1


class StatisticsData:
    __slots__ = ('types', 'limits', 'custom', 'entities', 'fish', 'request', 'rows')

    def __init__(self):
        raw = json.loads((Path(__file__).parent / 'data/statistics.json').read_bytes())
        self.types = {name: index for index, name in enumerate(raw['types'])}
        self.limits = tuple(raw['limits'])
        self.custom = {name: index for index, name in enumerate(raw['custom'])}
        self.entities = {name: index for index, name in enumerate(raw['entities'])}
        self.fish = frozenset(raw['fish_ids'])
        self.request = raw['request']
        self.rows = sum(self.limits)

    def valid_ids(self, category, value):
        return (type(category) is int and 0 <= category < len(self.limits)
                and type(value) is int and 0 <= value < self.limits[category])

    def key(self, category, value):
        if isinstance(category, str):
            category = self.types.get(category.removeprefix('minecraft:'))
        if type(category) is not int or not 0 <= category < len(self.limits):
            raise ValueError('unknown statistic category')
        if isinstance(value, str):
            name = value.removeprefix('minecraft:')
            if category == self.types['custom']:
                value = self.custom.get(name)
            elif category in (self.types['killed'], self.types['killed_by']):
                value = self.entities.get(name)
            elif category == self.types['mined']:
                from .interaction_data import interaction_data
                blocks = interaction_data()
                block = blocks.by_name.get(name)
                value = blocks.state_blocks[block.default] if block is not None else None
            else:
                from .game_data import game_data
                value = game_data().item_id(name)
        if not self.valid_ids(category, value):
            raise ValueError('unknown statistic value')
        return (category << VALUE_BITS) | value


@lru_cache(maxsize=1)
def statistics_data():
    return StatisticsData()


def award_stat(player, category, value, amount=1):
    service = getattr(player.connection.server, '_statistics_service', None)
    if service is not None:
        service.add(player, category, value, amount)


def award_drops(player, stacks):
    service = getattr(player.connection.server, '_statistics_service', None)
    if service is not None:
        for stack in stacks:
            service.add(player, 'dropped', stack.item_id, stack.count)
            service.add(player, 'custom', 'drop')


def note_sleep(player, sleeping):
    service = getattr(player.connection.server, '_statistics_service', None)
    if service is not None:
        service._sleep(player, sleeping)
