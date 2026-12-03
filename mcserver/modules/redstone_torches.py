"""Redstone torch updates use the circuit queue and bounded toggle history."""
from collections import OrderedDict
from functools import partial

from .block_interaction import broadcast_block_event
from .block_rules import FACES, offset


TRANSITION, SUPPORT = 6, 7


class TorchCircuits:
    def __init__(self, owner):
        self.owner = owner
        self.recent = OrderedDict()

    def _powered(self, read, world, support_pos, state, face):
        owner = self.owner
        return bool(owner.data.signal_at(read, support_pos, state, face,
                                         chest_count=owner._chest_counts(world),
                                         comparator_out=owner.diodes.reader(world)))

    def check(self, world, position, torch):
        owner = self.owner
        support = offset(position, FACES[torch.support])
        state = owner._read(world, support)
        if not owner.data.torches.supported_by(state, torch.support):
            return owner._schedule((world, position, SUPPORT))
        key = world, position, TRANSITION
        if key in owner.queue.pending:
            return True
        powered = self._powered(partial(owner._read, world), world, support, state, torch.support)
        if torch.lit == powered:
            return owner._schedule_ticks(key, owner.data.torches.delay)
        return True

    def edited(self, world, position, before, after):
        if before is not None and (after is None or (before.support == 0) != (after.support == 0)):
            for task in (TRANSITION, SUPPORT):
                self.owner.queue.discard((world, position, task))
        if after is not None and (before is None or before.support != after.support):
            self.check(world, position, after)

    def support_changed(self, world, position, old, new):
        owner = self.owner
        data = owner.data.torches
        before, after = data.support_mask(old), data.support_mask(new)
        faces = before ^ after
        if owner.data.conducting(old) != owner.data.conducting(new):
            faces |= before | after
        if not faces:
            return
        for face in range(1, 6):
            if faces & (1 << face):
                candidate = offset(position, FACES[face])
                torch = data.states.get(owner._read(world, candidate))
                if torch is not None and torch.support == (face ^ 1):
                    self.check(world, candidate, torch)

    def _recent_at(self, key, now, window):
        cutoff = now - window
        # Dictionary order follows the most recent shutdown of each torch.
        while self.recent and next(iter(self.recent.values()))[-1] < cutoff:
            self.recent.popitem(last=False)
        history = self.recent.get(key, ())
        if history and history[0] < cutoff:
            history = tuple(tick for tick in history if tick >= cutoff)
        return history

    def _record(self, key, history, now, maximum):
        self.recent.pop(key, None)
        if len(self.recent) >= self.owner.queue.capacity:
            self.recent.popitem(last=False)
            self.owner.capacity_hits += 1
        updated = (*history[-(maximum - 1):], now)
        self.recent[key] = updated
        return len(updated) >= maximum

    async def run(self, context, position, torch, task):
        owner, world = self.owner, context.instance
        data = owner.data.torches
        support = offset(position, FACES[torch.support])
        state = context.read(support)
        key = world, position, TRANSITION
        if not data.supported_by(state, torch.support):
            owner.queue.discard(key)
            await owner._break_unsupported(context, position, 'redstone_torch')
            return
        if task != TRANSITION:
            self.check(world, position, torch)
            return

        now = owner._now_tick()
        history = self._recent_at((world, position), now, data.window)
        powered = self._powered(context.read, world, support, state, torch.support)
        if torch.lit != powered or (not torch.lit and len(history) >= data.maximum):
            return

        burned = False

        def record_shutdown():
            nonlocal burned
            if owner._live(world) and owner._read(world, position) == torch.toggled:
                burned = self._record((world, position), history, now, data.maximum)
                if burned:
                    owner.queue.discard(key)
                    owner._schedule_ticks(key, data.restart)

        context.put(position, torch.toggled)
        await owner._commit(context, on_commit=record_shutdown if torch.lit else None)
        if burned and owner._live(world):
            await broadcast_block_event(world, position, data.burnout_event)

    def reset(self, world, chunk):
        for key in tuple(self.recent):
            level, (x, _, z) = key
            if level is world and (chunk is None or (x // 16, z // 16) == chunk):
                self.recent.pop(key)
