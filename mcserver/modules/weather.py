"""Optional instance weather with one bounded scheduler for pending work."""
import asyncio
from dataclasses import dataclass
from itertools import batched
import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (GameRulesChangedEvent, PlayerJoinEvent, PlayerLeaveEvent,
                      PlayerWorldResetEvent, WeatherChangedEvent)
from ..gamerules import world_game_rule
from ..protocol.packets.play import (GAME_EVENT_RAIN_LEVEL_CHANGE, GAME_EVENT_START_RAINING,
    GAME_EVENT_STOP_RAINING, GAME_EVENT_THUNDER_LEVEL_CHANGE, GameEvent)
from ..world.weather import (CLEAR_WEATHER, RAIN_RANGES, THUNDER_RANGES, TICKS_PER_SECOND,
                             WeatherRamp, WeatherSnapshot, transition)


_MODES = {'clear': (0., 0.), 'rain': (1., 0.), 'thunder': (1., 1.)}
_MAX_DURATION = (1 << 31) - 1


def _level(channel, tick):
    return channel.at(tick) if isinstance(channel, WeatherRamp) else channel


def _target(channel):
    return channel.target if isinstance(channel, WeatherRamp) else channel


def _levels(snapshot):
    return (GameEvent(GAME_EVENT_RAIN_LEVEL_CHANGE, snapshot.rain),
            GameEvent(GAME_EVENT_THUNDER_LEVEL_CHANGE, snapshot.thunder))


def _snapshot_packets(snapshot):
    toggle = GAME_EVENT_START_RAINING if snapshot.raining else GAME_EVENT_STOP_RAINING
    return (GameEvent(toggle, 0.), *_levels(snapshot))


@dataclass(slots=True)
class _Weather:
    rain: float | WeatherRamp = 0.
    thunder: float | WeatherRamp = 0.
    cycle: bool = False
    expires: int | None = None
    rain_at: int | None = None
    thunder_at: int | None = None
    paused: int | None = None
    sent: WeatherSnapshot = CLEAR_WEATHER
    serial: int = 0

    def snapshot(self, tick):
        return WeatherSnapshot(_level(self.rain, tick), _level(self.thunder, tick))

    def update_targets(self, rain, thunder, tick, immediate=False):
        self.rain = rain if immediate else transition(_level(self.rain, tick), rain, tick)
        self.thunder = thunder if immediate else transition(_level(self.thunder, tick), thunder, tick)


class WeatherModule:
    """Manage rain and storms on selected worlds. Automatic cycles are opt-in."""

    def __init__(self, *, max_instances=64, auto=True, clock=time.monotonic, random_source=None):
        if type(max_instances) is not int or not 1 <= max_instances <= 1024:
            raise ValueError('max_instances must be 1..1024')
        self.max_instances, self.auto, self.clock = max_instances, auto, clock
        self.random = random if random_source is None else random_source
        self.server = None
        self.queue = None
        self._active = False
        self._worlds = {}

    def setup(self, context):
        server = context.server
        if self.server is not None or hasattr(server, '_weather'):
            raise ValueError('install one weather module per server')
        self.server, self._active = server, True
        self._context = context
        server._weather = self
        # A removed instance can still have a publication finishing in the current batch.
        self.queue = DeadlineQueue(self._step_world, capacity=self.max_instances + 16, auto=self.auto, clock=self.clock)
        context.add_cleanup(self._release)
        context.add_cleanup(server.observe_instance_removals(self._remove))
        context.add_async_cleanup(self.close)
        context.on(PlayerJoinEvent, self._on_sync)
        context.on(PlayerWorldResetEvent, self._on_sync)
        context.on(PlayerLeaveEvent, self._on_leave)
        context.on(GameRulesChangedEvent, self._on_rules)

    def _release(self):
        del self.server._weather
        self._worlds.clear()
        self.server = None
        self._context = None
        self._active = False

    def _remove(self, world):
        self._worlds.pop(world, None)
        if world in self.queue.pending:
            self.queue.discard(world)
        if not self._worlds:
            self._worlds.clear()

    def _tick(self):
        return math.floor(self.clock() * TICKS_PER_SECOND)

    def supports(self, world):
        """Return whether the dimension permits weather, as in Java 26.1."""
        if not self._active or self.server.instances.get(world.name) is not world:
            return False
        encoder = world.encoder
        if not encoder.has_skylight or encoder.dimension == 'minecraft:the_end':
            return False
        dimension = self.server.registries.entry('minecraft:dimension_type', encoder.dimension)['value']
        return not dimension['has_ceiling']['value']

    def snapshot(self, world):
        """Read the two current wire levels and effective weather flags."""
        state = self._worlds.get(world) if self._active else None
        return CLEAR_WEATHER if state is None else state.snapshot(self._tick())

    def _timer(self, tick, target, ranges):
        # Native timers draw a new duration on the tick after a toggle.
        return tick + 1 + self.random.randint(*ranges[int(target)])

    def _start_cycle(self, state, tick):
        state.thunder_at = self._timer(tick, _target(state.thunder), THUNDER_RANGES)
        state.rain_at = self._timer(tick, _target(state.rain), RAIN_RANGES)

    def _apply_rule(self, world, state, tick):
        advancing = world_game_rule(world, 'advance_weather', True)
        if not advancing:
            if state.paused is None:
                state.paused = tick
        elif state.paused is not None:
            elapsed = tick - state.paused
            state.paused = None
            if state.expires is not None:
                state.expires += elapsed
            if state.rain_at is not None:
                state.rain_at += elapsed
            if state.thunder_at is not None:
                state.thunder_at += elapsed

    async def set_weather(self, world, mode='clear', *, cycle=False, duration_ticks=None, immediate=False):
        """Set a target, optionally hold it for a duration before clearing."""
        if not self.supports(world):
            raise ValueError('weather requires a current sky-lit instance without a ceiling')
        if type(mode) is not str or mode not in _MODES:
            raise ValueError('weather mode must be clear, rain or thunder')
        if type(cycle) is not bool or type(immediate) is not bool:
            raise ValueError('cycle and immediate must be boolean')
        if duration_ticks is not None and (type(duration_ticks) is not int or not 1 <= duration_ticks <= _MAX_DURATION):
            raise ValueError('duration_ticks must be 1..2147483647 or None')
        tick = self._tick()
        state = self._worlds.get(world)
        if state is None:
            if mode == 'clear' and not cycle and duration_ticks is None:
                return
            if len(self._worlds) >= self.max_instances:
                raise MemoryError('weather instance limit reached')
            state = self._worlds[world] = _Weather()
        self._apply_rule(world, state, tick)
        timer_tick = state.paused if state.paused is not None else tick
        state.update_targets(*_MODES[mode], tick, immediate)
        state.cycle = cycle
        state.rain_at = state.thunder_at = state.expires = None
        if duration_ticks is not None:
            state.expires = timer_tick + duration_ticks
        elif cycle:
            self._start_cycle(state, timer_tick)
        await self._commit(world, state, tick)

    async def after_sleep(self, world):
        """Clear wet weather after a successful sleep skip if the rule allows it."""
        state = self._worlds.get(world) if self._active else None
        if state is not None and self.snapshot(world).raining and world_game_rule(world, 'advance_weather', True):
            await self.set_weather(world, cycle=state.cycle)

    def _on_rules(self, event):
        state = self._worlds.get(event.instance)
        if self._active and state is not None and 'advance_weather' in event.names:
            tick = self._tick()
            self._apply_rule(event.instance, state, tick)
            self._arm(event.instance, state, tick)

    def _on_leave(self, event):
        world = event.player.instance
        if self._active and (state := self._worlds.get(world)) is not None:
            self._arm(world, state, self._tick())

    async def _on_sync(self, event):
        world = event.player.instance
        if self._active and (state := self._worlds.get(world)) is not None:
            self._arm(world, state, self._tick())
            await self._send(event.player, world)

    def _arm(self, world, state, tick):
        ends = tuple(ch.end for ch in (state.rain, state.thunder) if isinstance(ch, WeatherRamp))
        deadlines = [min(tick + 1, max(ends)) if world.players else max(ends)] if ends else []
        if state.paused is None:
            deadlines.extend(at for at in (state.expires, state.rain_at, state.thunder_at) if at is not None)
        if deadlines:
            due = math.nextafter(min(deadlines) / TICKS_PER_SECOND, math.inf)
            self.queue.set(world, due)
        elif world in self.queue.pending:
            self.queue.discard(world)

    async def _step_world(self, world):
        state = self._worlds.get(world)
        if state is None or not self._active:
            return
        tick = self._tick()
        if state.paused is None:
            if state.expires is not None and tick >= state.expires:
                state.expires = None
                state.update_targets(0., 0., tick - 1)
                if state.cycle:
                    self._start_cycle(state, tick)
            if state.thunder_at is not None and tick >= state.thunder_at:
                target = 1. - _target(state.thunder)
                state.thunder = transition(_level(state.thunder, tick - 1), target, tick - 1)
                state.thunder_at = self._timer(tick, target, THUNDER_RANGES)
            if state.rain_at is not None and tick >= state.rain_at:
                target = 1. - _target(state.rain)
                state.rain = transition(_level(state.rain, tick - 1), target, tick - 1)
                state.rain_at = self._timer(tick, target, RAIN_RANGES)
        await self._commit(world, state, tick)

    async def _commit(self, world, state, tick):
        if isinstance(state.rain, WeatherRamp) and state.rain.end <= tick:
            state.rain = state.rain.target
        if isinstance(state.thunder, WeatherRamp) and state.thunder.end <= tick:
            state.thunder = state.thunder.target
        self._arm(world, state, tick)
        try:
            await self._publish(world, state, tick)
        finally:
            if (self._worlds.get(world) is state and state.rain == state.thunder == 0.
                    and not state.cycle and state.expires is None):
                self._remove(world)

    async def _publish(self, world, state, tick):
        current, before = state.snapshot(tick), state.sent
        if current == before:
            return
        state.sent = current
        state.serial += 1
        serial = state.serial
        if current.raining != before.raining:
            packets = _snapshot_packets(current)
        else:
            packets = tuple(packet for packet, a, b in zip(_levels(current), (current.rain, current.thunder),
                                                           (before.rain, before.thunder)) if a != b)
        try:
            if (current.raining, current.thundering) != (before.raining, before.thundering):
                await self._notify(world, current)
        finally:
            await self._broadcast(world, state, serial, packets)

    async def _notify(self, world, weather):
        events = self.server.events
        if events.has(WeatherChangedEvent):
            await events.emit(WeatherChangedEvent(world, weather.raining, weather.thundering))

    async def _send(self, player, world, state=None, serial=None, packets=()):
        server, connection = self.server, player.connection
        if server is None or connection.server is not server:
            return

        def latest():
            if self.server is not server or not connection.play_joined or player.instance is not world:
                return ()
            if self._active and state is not None and self._worlds.get(world) is state and state.serial == serial:
                return packets
            return _snapshot_packets(self.snapshot(world))

        try:
            async with asyncio.timeout(.25):
                await connection._send_current_packets(latest)
        except (OSError, TimeoutError):
            await connection.close()

    async def _broadcast(self, world, state=None, serial=None, packets=()):
        for group in batched(tuple(world.players), 16):
            await asyncio.gather(*(self._send(player, world, state, serial, packets) for player in group))

    async def step(self):
        """Run due weather work with an application-owned clock."""
        return await self.queue.step() if self._active else 0

    async def close(self):
        self._active = False
        await self.queue.close()
        if not self.server._closing:
            for world, state in tuple(self._worlds.items()):
                await self._broadcast(world)
                if state.sent.raining or state.sent.thundering:
                    await self._notify(world, CLEAR_WEATHER)
