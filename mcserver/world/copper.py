"""Cached Java 26.1 copper oxidation and waxing state lookup tables."""
from __future__ import annotations

from functools import lru_cache

from ..interaction_data import interaction_data
from .lightning import lightning_data


_NO_STATE = 65535


class _CopperTables:
    __slots__ = ("prev_map", "next_map", "wax_map", "unwax_map", "stage_map", "oxidizable_states")

    def __init__(self):
        ld = lightning_data()
        idata = interaction_data()
        values = ld._copper
        count = ld._count

        prev_map: dict[int, int] = {}
        next_map: dict[int, int] = {}
        for i in range(count):
            state = values[i]
            prev_state = values[2 * count + i]
            if prev_state != _NO_STATE:
                prev_map[state] = prev_state
                next_map[prev_state] = state

        stage_map: dict[int, int] = {}
        for i in range(count):
            state = values[i]
            stage = 0
            cur = state
            while cur in prev_map and stage < 3:
                cur = prev_map[cur]
                stage += 1
            stage_map[state] = stage

        wax_map: dict[int, int] = {}
        unwax_map: dict[int, int] = {}
        by_name = idata.by_name
        for name, waxed_bt in by_name.items():
            if not name.startswith("waxed_"):
                continue
            clean_bt = by_name.get(name.removeprefix("waxed_"))
            if clean_bt is None:
                continue
            span = waxed_bt.maximum - waxed_bt.minimum + 1
            if clean_bt.maximum - clean_bt.minimum + 1 != span:
                continue
            for off in range(span):
                w = waxed_bt.minimum + off
                c = clean_bt.minimum + off
                wax_map[c] = w
                unwax_map[w] = c

        self.prev_map = prev_map
        self.next_map = next_map
        self.wax_map = wax_map
        self.unwax_map = unwax_map
        self.stage_map = stage_map
        self.oxidizable_states = frozenset(next_map.keys())


@lru_cache(maxsize=1)
def _tables() -> _CopperTables:
    return _CopperTables()


def prev_oxidation(state: int) -> int | None:
    """Return previous (cleaner) oxidation state for an unwaxed copper block, or None."""
    return _tables().prev_map.get(state)


def next_oxidation(state: int) -> int | None:
    """Return next oxidation state for an unwaxed copper block, or None."""
    return _tables().next_map.get(state)


def wax_state(state: int) -> int | None:
    """Return waxed equivalent state, or None if already waxed or not copper."""
    return _tables().wax_map.get(state)


def unwax_state(state: int) -> int | None:
    """Return unwaxed equivalent state, or None if not waxed copper."""
    return _tables().unwax_map.get(state)


def oxidation_stage(state: int) -> int | None:
    """Return oxidation stage 0..3 (unaffected..oxidized) for unwaxed copper, or None."""
    return _tables().stage_map.get(state)


def is_oxidizable(state: int) -> bool:
    """True when the block state can naturally oxidize further."""
    return state in _tables().oxidizable_states
