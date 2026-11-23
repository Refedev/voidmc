"""Opt-in scheduled support checks for sugar cane."""
import asyncio
from dataclasses import dataclass
import time

from ..deadlines import DeadlineQueue
from ..events import BlocksChangedEvent
from ..protocol.packets.gameplay import ItemStack
from .block_rules import BlockInteractionRules, FACES, _Context, offset, relative


@dataclass(slots=True, eq=False)
class _Check:
    instance: object
    position: tuple[int, int, int]


class _Checks:
    __slots__ = ('module', 'reservations')

    def __init__(self, module, reservations):
        self.module = module
        self.reservations = reservations

    def commit(self):
        module = self.module
        deadline = module.queue.clock() + .05
        for check, reservation in self.reservations:
            module._checks[check.instance, check.position] = check
            reservation.commit(deadline)

    def abort(self):
        for _, reservation in self.reservations:
            reservation.abort()


def prepare_cane_checks(instance, changes):
    module = getattr(instance.server, '_sugar_cane_support', None)
    return module._prepare(instance, changes) if module is not None and changes else None


class SugarCaneSupportModule:
    """Recheck sugar cane one tick after a neighboring block update."""

    def __init__(self, items=None, *, max_pending=1024, auto_tick=True, clock=time.monotonic):
        self.items = items
        self.queue = DeadlineQueue(self._check, capacity=max_pending, fanout=8, auto=auto_tick, clock=clock)
        self._checks = {}
        self._context = None

    def setup(self, context):
        server = context.server
        if self._context is not None or getattr(server, '_sugar_cane_support', None) is not None:
            raise ValueError('sugar cane support is already installed')
        if self.items is not None:
            parent = getattr(self.items, '_context', None)
            if parent is None or parent._closed or parent.server is not server or not self.items._active:
                raise ValueError('install the matching item service first')
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        self._context = context
        self.rules = BlockInteractionRules()
        self.cane = self.rules.data.by_name['sugar_cane']
        self.item_id = self.rules.basic.item_id('sugar_cane')
        server._sugar_cane_support = self
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.add_async_cleanup(self.close)

    def _remove_instance(self, instance):
        for key, check in tuple(self._checks.items()):
            if check.instance is instance:
                self.queue.discard(check)
                self._checks.pop(key)

    def _is_cane(self, state):
        return self.cane.minimum <= state <= self.cane.maximum

    def _prepare(self, instance, changes):
        # No awaits between reserving, committing the block transaction, and
        # enqueueing. The overlay reflects all final edits in the transaction.
        ctx = _Context(instance)

        def read(position):
            if position in changes:
                return changes[position]
            return instance.get_block(*position) if ctx.inside(position) else 0

        candidates = set()
        for changed in changes:
            for direction in FACES:
                position = offset(changed, direction)
                if ((instance, position) not in self._checks and position not in candidates
                    and self._is_cane(read(position)) and not self.rules.cane_supported(read, position)):
                    candidates.add(position)
        if not candidates:
            return None
        reservations = []
        try:
            if self.queue.auto:
                asyncio.get_running_loop()
            for position in sorted(candidates):
                check = _Check(instance, position)
                reservations.append((check, self.queue.reserve(check)))
            return _Checks(self, reservations)
        except BaseException:
            for _, reservation in reservations:
                reservation.abort()
            raise

    def wake(self, instance, position):
        """Report one committed block change from a custom world policy."""
        if self._context is None or self._context._closed:
            raise RuntimeError('sugar cane support is not installed')
        if self._context.server.instances.get(instance.name) is not instance:
            raise ValueError('instance does not belong to this server')
        position = tuple(position)
        state = instance.get_block(*position)
        effect = self._prepare(instance, {position: state})
        if effect is not None:
            try:
                effect.commit()
            finally:
                effect.abort()

    async def tick(self):
        return await self.queue.step()

    async def _check(self, check):
        instance, position = check.instance, check.position
        key = instance, position
        if self._checks.get(key) is not check:
            return
        ctx = _Context(instance)
        if not self._is_cane(ctx.read(position)) or self.rules.cane_supported(ctx.read, position):
            self._checks.pop(key)
            return
        ctx.put(position, 0)
        above = relative(position, 'up')
        continue_above = self._is_cane(ctx.read(above)) and (instance, above) not in self._checks
        drop = None
        try:
            if self.items is not None:
                spec = ItemStack(self.item_id), tuple(v + .5 for v in position), (0., .1, 0.)
                drop = self.items.reserve(instance, (spec,))
                drop.prepare()
            x, y, z = position
            if not instance.set_blocks(((x, y, z, 0, False),), expected=ctx.expected):
                self.queue.set(check, self.queue.clock() + .05)
                return
            if drop is not None:
                drop.commit()
            self._checks.pop(key)
            if continue_above:
                # Retain the slot while the next section of the stalk waits.
                check.position = above
                self._checks[instance, above] = check
                self.queue.set(check, self.queue.clock() + .05)
            try:
                events = instance.server.events
                if events.has(BlocksChangedEvent):
                    await events.emit(BlocksChangedEvent(instance, ((position, ctx.expected[position], 0),)))
            finally:
                try:
                    from .block_interaction import broadcast_changes
                    await broadcast_changes(instance, ctx.changes, previous=ctx.expected)
                finally:
                    if drop is not None:
                        await drop.publish()
        finally:
            if drop is not None:
                drop.abort()

    async def close(self):
        server = self._context.server
        if getattr(server, '_sugar_cane_support', None) is self:
            del server._sugar_cane_support
        self._checks.clear()
        await self.queue.close()
