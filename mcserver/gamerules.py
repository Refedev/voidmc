"""Shared 26.1 rule definitions and a cheap lookup for optional gameplay."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re


_INTEGER = re.compile(r'-?[0-9]+')


@dataclass(frozen=True, slots=True)
class GameRule:
    name: str
    default: bool | int
    limits: tuple[int, int] | None
    available: bool

    def validate(self, value):
        if self.limits is None:
            valid = type(value) is bool
        else:
            minimum, maximum = self.limits
            valid = type(value) is int and minimum <= value <= maximum
        if not valid:
            raise ValueError(f'invalid value for {self.name}')
        return value

    def parse(self, text):
        if self.limits is None:
            if text in ('true', "'true'", '"true"'):
                return True
            if text in ('false', "'false'", '"false"'):
                return False
        elif _INTEGER.fullmatch(text) is not None:
            return self.validate(int(text))
        raise ValueError(f'invalid text value for {self.name}')


@lru_cache(maxsize=1)
def game_rule_data():
    path = Path(__file__).parent / 'data' / 'game_rules.json'
    return json.loads(path.read_bytes())


def world_game_rule(world, name, default):
    """Resolve a rule override, otherwise keep the owning policy's defaults."""
    service = getattr(getattr(world, 'server', None), '_game_rules', None)
    return service._value(world, name, default) if service is not None else default
