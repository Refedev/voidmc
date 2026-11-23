"""Opt-in, bounded in-memory player statistics without scheduled work."""
from collections import OrderedDict

from ..events import (
    EntityDeathEvent, PacketReceiveEvent, PlayerConsumedEvent, PlayerDeathEvent,
    PlayerJoinEvent, PlayerLeaveEvent, PlayerRespawnedEvent,
)
from ..player import Player
from ..protocol.packets.statistics import Statistics
from ..protocol.packets.vitals import ClientCommand
from ..protocol.state import State
from ..statistics import MAX_STATISTIC, VALUE_BITS, VALUE_MASK, statistics_data


class _Session:
    __slots__ = ('player', 'counts', 'dirty', 'tick', 'alive', 'sleeping')

    def __init__(self, player, counts, tick, alive, sleeping):
        self.player, self.counts = player, counts
        self.dirty = set(counts)
        self.tick, self.alive, self.sleeping = tick, alive, sleeping


class StatisticsModule:
    """Serve native per-player counters and retain a bounded offline LRU."""

    def __init__(self, *, max_profiles=256, max_entries=512, vitals=None, clock=None):
        if type(max_profiles) is not int or not 1 <= max_profiles <= 4096:
            raise ValueError('max_profiles must be 1..4096')
        self.data = statistics_data()
        if type(max_entries) is not int or not 1 <= max_entries <= self.data.rows:
            raise ValueError(f'max_entries must be 1..{self.data.rows}')
        self.max_profiles, self.max_entries = max_profiles, max_entries
        self.vitals, self.clock = vitals, clock
        self.server = None
        self._active = {}
        self._offline = OrderedDict()

    def setup(self, context):
        if self.server is not None or getattr(context.server, '_statistics_service', None) is not None:
            raise ValueError('only one statistics module may be installed')
        if self.vitals is not None and self.vitals.server is not context.server:
            raise ValueError('install the matching vitals module first')
        self._time_keys = tuple(self.data.key('custom', name) for name in (
            'play_time', 'total_world_time', 'time_since_death', 'time_since_rest',
        ))
        self.server = context.server
        self.server._statistics_service = self
        context.add_cleanup(self._clear)
        for event, callback in (
            (PlayerJoinEvent, self._on_join), (PlayerLeaveEvent, self._on_leave),
            (PlayerDeathEvent, self._on_death), (EntityDeathEvent, self._on_entity_death),
            (PlayerRespawnedEvent, self._on_respawn), (PlayerConsumedEvent, self._on_consumed),
        ):
            context.on(event, callback, priority=-90)
        context.on(PacketReceiveEvent, self._on_packet)
        for connection in self.server.connections.values():
            if connection.play_joined and not connection.closing:
                self._attach(connection.play.player)

    def _clear(self):
        del self.server._statistics_service
        self.server = None
        self._active.clear()
        self._offline.clear()

    def _now(self):
        return self.server.game_time if self.clock is None else self.clock()

    def _session(self, player):
        session = self._active.get(player.uuid)
        return session if session is not None and session.player is player else None

    def _attach(self, player):
        connection = player.connection
        if connection.server is not self.server or not connection.play_joined or connection.closing:
            return None
        if player.uuid in self._active or len(self._active) >= self.max_profiles:
            return self._session(player)
        counts = self._offline.pop(player.uuid, None)
        if counts is None:
            if len(self._offline) + len(self._active) >= self.max_profiles:
                self._offline.popitem(last=False)
            counts = {}
        sleep = getattr(self.server, '_sleep_service', None)
        # A player may already be sleeping or dead when the module is installed.
        sleeping = sleep is not None and sleep.sleeping_at(player) is not None
        alive = self.vitals is None or not self.vitals.status(player)[1]
        session = _Session(player, counts, self._now(), alive, sleeping)
        self._active[player.uuid] = session
        return session

    def _set(self, session, key, total):
        old = session.counts.get(key)
        if old == total:
            return True
        if old is None and len(session.counts) >= self.max_entries:
            return False
        session.counts[key] = total
        session.dirty.add(key)
        return True

    def _add(self, session, key, amount):
        return self._set(session, key, min(MAX_STATISTIC, session.counts.get(key, 0) + amount))

    def _settle(self, session):
        now = self._now()
        elapsed = now - session.tick
        if elapsed <= 0:
            return
        session.tick = now
        play, world, lifetime, rest = self._time_keys
        self._add(session, play, elapsed)
        self._add(session, world, elapsed)
        if session.alive:
            self._add(session, lifetime, elapsed)
        if not session.sleeping:
            self._add(session, rest, elapsed)

    def add(self, player, category, value, amount=1):
        """Increment a native counter. Return whether its session and entry fit."""
        if type(amount) is not int or amount < 1:
            raise ValueError('statistic increment must be a positive integer')
        key = self.data.key(category, value)
        session = self._session(player)
        return session is not None and self._add(session, key, amount)

    def value(self, player, category, value):
        """Return the current count for a tracked player, settling elapsed ticks."""
        key = self.data.key(category, value)
        session = self._session(player)
        if session is None:
            return 0
        self._settle(session)
        return session.counts.get(key, 0)

    def reset(self, player, category, value):
        """Reset a native counter and mark the resulting zero for delivery."""
        key = self.data.key(category, value)
        session = self._session(player)
        if session is None:
            return False
        self._settle(session)
        return self._set(session, key, 0)

    def _on_join(self, event):
        self._attach(event.player)

    def _on_leave(self, event):
        player = event.player
        session = self._session(player)
        if session is None:
            return
        self._settle(session)
        self._add(session, self.data.key('custom', 'leave_game'), 1)
        del self._active[player.uuid]
        self._offline[player.uuid] = session.counts

    def _on_death(self, event):
        player, attacker = event.player, event.attacker
        session = self._session(player)
        if session is not None:
            self._settle(session)
            session.alive = False
            self._set(session, self._time_keys[2], 0)
            self._set(session, self._time_keys[3], 0)
            self._add(session, self.data.key('custom', 'deaths'), 1)
            if isinstance(attacker, Player):
                self._add(session, self.data.key('killed_by', 'player'), 1)
            elif attacker is not None:
                from .entities import LivingEntity
                if isinstance(attacker, LivingEntity):
                    self._add(session, self.data.key('killed_by', attacker.kind.id), 1)
        if isinstance(attacker, Player) and attacker is not player:
            self.add(attacker, 'custom', 'player_kills')
            self.add(attacker, 'killed', 'player')

    def _on_entity_death(self, event):
        if isinstance(event.attacker, Player):
            self.add(event.attacker, 'custom', 'mob_kills')
            self.add(event.attacker, 'killed', event.entity.kind.id)

    def _on_respawn(self, event):
        session = self._session(event.player)
        if session is not None:
            self._settle(session)
            session.alive = True

    def _on_consumed(self, event):
        self.add(event.player, 'used', event.item.item_id)

    def _sleep(self, player, sleeping):
        session = self._session(player)
        if session is None or session.sleeping == sleeping:
            return
        self._settle(session)
        session.sleeping = sleeping
        if sleeping:
            self._set(session, self._time_keys[3], 0)
            self._add(session, self.data.key('custom', 'sleep_in_bed'), 1)

    async def _on_packet(self, event):
        connection, packet = event.connection, event.packet
        if (event.cancelled or connection.state is not State.PLAY or not connection.play_joined
                or connection.closing or not isinstance(packet, ClientCommand) or packet.action != self.data.request):
            return
        event.cancelled = True
        player = connection.play.player
        session = self._attach(player)
        sent = ()

        def current():
            nonlocal sent
            if self.server is not connection.server or self._session(player) is not session or not connection.play_joined:
                return None
            if session is None:
                return Statistics(())
            self._settle(session)
            sent = tuple((key, session.counts[key]) for key in sorted(session.dirty))
            return Statistics(tuple((key >> VALUE_BITS, key & VALUE_MASK, total) for key, total in sent))

        await connection._send_current(current)
        if session is not None and self._session(player) is session:
            for key, total in sent:
                if session.counts[key] == total:
                    session.dirty.discard(key)
            if sent and not session.dirty:
                session.dirty.clear()
