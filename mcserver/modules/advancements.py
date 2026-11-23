"""Optional, application-defined advancement trees and sparse player progress."""
import asyncio
from collections import OrderedDict
from itertools import islice
import time

from ..events import AdvancementCompletedEvent, PacketReceiveEvent, PlayerJoinEvent, PlayerLeaveEvent
from ..protocol.packets.advancements import (
    MAX_ADVANCEMENTS, MAX_CRITERIA, MAX_TREE_BYTES,
    Advancement, SeenAdvancements, SelectAdvancementTab, UpdateAdvancements,
)
from ..protocol.state import State


_EMPTY = {}
_RESET = UpdateAdvancements(reset=True, show_toasts=False)


class _Session:
    __slots__ = ('player', 'progress', 'count', 'dirty', 'complete', 'revision', 'ready', 'tab', 'sent_tab')

    def __init__(self, player, progress):
        self.player, self.progress = player, progress
        self.count = sum(map(len, progress.values()))
        self.dirty, self.complete = {}, set()
        self.revision, self.ready = 0, False
        self.tab = self.sent_tab = None

    def changed(self, identifier):
        self.revision += 1
        self.dirty[identifier] = self.revision

    def delivered(self, identifier, revision):
        if self.dirty.get(identifier) == revision:
            del self.dirty[identifier]
            if not self.dirty:
                self.dirty.clear()


def _done(entry, progress):
    return bool(entry.requirements) and all(any(name in progress for name in group) for group in entry.requirements)


def _row(entry, progress):
    return entry.id, tuple((name, progress.get(name)) for name in entry.criteria)


class AdvancementsModule:
    """Share an ordered tree and retain bounded, in-memory completion records."""

    def __init__(self, definitions, *, max_profiles=256, max_criteria=1024, clock=None):
        if type(max_profiles) is not int or not 1 <= max_profiles <= 4096:
            raise ValueError('max_profiles must be 1..4096')
        if type(max_criteria) is not int or not 1 <= max_criteria <= MAX_ADVANCEMENTS * MAX_CRITERIA:
            raise ValueError('invalid player criterion budget')
        if clock is not None and not callable(clock):
            raise ValueError('clock must be callable')
        definitions = tuple(islice(definitions, MAX_ADVANCEMENTS + 1))
        if len(definitions) > MAX_ADVANCEMENTS:
            raise ValueError('too many advancement definitions')
        self._entries, self._tabs = {}, set()
        size = 0
        for entry in definitions:
            if not isinstance(entry, Advancement) or entry.id in self._entries:
                raise ValueError('invalid or duplicate advancement definition')
            if entry.parent is not None and entry.parent not in self._entries:
                raise ValueError('the parent advancement must precede its children')
            self._entries[entry.id] = entry
            if entry.parent is None and entry.display is not None:
                self._tabs.add(entry.id)
            size += len(entry.payload)
        if size > MAX_TREE_BYTES:
            raise ValueError('advancement tree exceeds the shared byte budget')
        self._initial = UpdateAdvancements(reset=True, added=definitions, show_toasts=False)
        self.max_profiles, self.max_criteria, self.clock = max_profiles, max_criteria, clock
        self.server = None
        self._active = False
        self._sessions, self._offline = {}, OrderedDict()

    def setup(self, context):
        if self.server is not None or getattr(context.server, '_advancements_service', None) is not None:
            raise ValueError('only one advancements module may be installed')
        self.server, self._active = context.server, True
        self.server._advancements_service = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.on(PlayerJoinEvent, self._on_join, priority=-60)
        context.on(PlayerLeaveEvent, self._on_leave, priority=-60)
        context.on(PacketReceiveEvent, self._on_packet)

    def _clear(self):
        del self.server._advancements_service
        self.server, self._active = None, False
        self._sessions.clear()
        self._offline.clear()

    def _session(self, player):
        session = self._sessions.get(player.uuid)
        return session if session is not None and session.player is player else None

    def _attach(self, player):
        connection = player.connection
        if (not self._active or connection.server is not self.server or connection.state is not State.PLAY
                or not connection.play_joined or connection.closing):
            return None
        if player.uuid in self._sessions or len(self._sessions) >= self.max_profiles:
            return self._session(player)
        progress = self._offline.pop(player.uuid, None)
        if progress is None:
            if len(self._offline) + len(self._sessions) >= self.max_profiles:
                self._offline.popitem(last=False)
            progress = {}
        session = self._sessions[player.uuid] = _Session(player, progress)
        return session

    def _current(self, session):
        player = session.player
        connection = player.connection
        return (self._active and self._session(player) is session and connection.state is State.PLAY
                and connection.play_joined and not connection.closing)

    async def _write(self, session, factory):
        connection = session.player.connection
        try:
            await connection._send_current(factory)
        except (ConnectionError, TimeoutError):
            await connection.close()
            return False
        return self._current(session)

    async def _initial_view(self, session):
        completed = revisions = None

        def packet():
            nonlocal completed, revisions
            if not self._current(session) or session.ready:
                return None
            revisions = tuple(session.dirty.items())
            completed = {identifier for identifier, progress in session.progress.items()
                         if _done(self._entries[identifier], progress)}
            if not session.progress:
                return self._initial
            progress = tuple(_row(self._entries[identifier], timestamps)
                             for identifier, timestamps in session.progress.items())
            return UpdateAdvancements(reset=True, added=self._initial.added, progress=progress, show_toasts=False)

        if await self._write(session, packet) and revisions is not None:
            session.ready = True
            session.complete = completed
            for identifier, revision in revisions:
                session.delivered(identifier, revision)

    async def _send_progress(self, session, entry):
        identifier = entry.id
        revision = None

        def packet():
            nonlocal revision
            if not self._current(session) or not session.ready:
                return None
            revision = session.dirty.get(identifier)
            if revision is None:
                return None
            progress = session.progress.get(identifier, _EMPTY)
            complete = _done(entry, progress)
            toast = (complete and identifier not in session.complete and entry.display is not None
                     and entry.display.show_toast)
            update = UpdateAdvancements(progress=(_row(entry, progress),), show_toasts=toast)
            # The connection queues the packet before awaiting drain. Remember
            # the transition in write order even if that drain is cancelled.
            if complete:
                session.complete.add(identifier)
            else:
                session.complete.discard(identifier)
            return update

        if await self._write(session, packet) and revision is not None:
            session.delivered(identifier, revision)

    async def _send_tab(self, session):
        sent = ()

        def packet():
            nonlocal sent
            if not self._current(session) or not session.ready or session.tab == session.sent_tab:
                return None
            sent = (session.tab,)
            return SelectAdvancementTab(session.tab)

        if await self._write(session, packet) and sent:
            session.sent_tab = sent[0]

    async def sync(self, player):
        """Send the initial view and retry pending changes for a live player."""
        session = self._attach(player)
        if session is None:
            return False
        if not session.ready:
            await self._initial_view(session)
        if not self._current(session) or not session.ready:
            return False
        for identifier in tuple(session.dirty):
            await self._send_progress(session, self._entries[identifier])
        if session.tab != session.sent_tab:
            await self._send_tab(session)
        return self._current(session)

    def _entry(self, identifier):
        entry = self._entries.get(identifier)
        if entry is None:
            raise ValueError('unknown advancement')
        return entry

    def progress(self, player, identifier):
        """Read a tuple of criterion names and optional epoch-millisecond timestamps."""
        entry = self._entry(identifier)
        session = self._session(player)
        record = session.progress.get(entry.id, _EMPTY) if session is not None else _EMPTY
        return _row(entry, record)[1]

    def is_complete(self, player, identifier):
        entry = self._entry(identifier)
        session = self._session(player)
        return session is not None and _done(entry, session.progress.get(entry.id, _EMPTY))

    async def grant(self, player, identifier, criterion):
        """Record one completed criterion and publish its latest native progress."""
        entry = self._entry(identifier)
        criterion = entry.criteria[entry.criteria.index(criterion)]
        session = self._attach(player)
        if session is None:
            return False
        previous = session.progress.get(entry.id, _EMPTY)
        if criterion in previous or session.count >= self.max_criteria:
            return False
        stamp = time.time_ns() // 1_000_000 if self.clock is None else self.clock()
        if type(stamp) is not int or not -(1 << 63) <= stamp < (1 << 63):
            raise ValueError('clock must return an epoch-millisecond integer')
        events = self.server.events
        listening = events.has(AdvancementCompletedEvent)
        was_complete = listening and _done(entry, previous)
        progress = previous if previous is not _EMPTY else {}
        progress[criterion] = stamp
        session.progress[entry.id] = progress
        session.count += 1
        session.changed(entry.id)
        if listening and not was_complete and _done(entry, progress):
            await events.emit(AdvancementCompletedEvent(player, entry, criterion))
        if self._current(session):
            await self.sync(player)
        return True

    async def revoke(self, player, identifier, criterion):
        """Remove one criterion and keep the other completed criteria."""
        entry = self._entry(identifier)
        if criterion not in entry.criteria:
            raise ValueError('unknown advancement criterion')
        session = self._session(player)
        if session is None or not self._current(session):
            return False
        progress = session.progress.get(entry.id, _EMPTY)
        if criterion not in progress:
            return False
        del progress[criterion]
        session.count -= 1
        if not progress:
            del session.progress[entry.id]
        session.changed(entry.id)
        await self.sync(player)
        return True

    async def select(self, player, identifier):
        """Select a root with a display, or clear the selection with None."""
        if identifier is not None:
            identifier = self._entry(identifier).id
            if identifier not in self._tabs:
                identifier = None
        session = self._attach(player)
        if session is None:
            return False
        session.tab = identifier
        return await self.sync(player)

    async def _on_join(self, event):
        await self.sync(event.player)

    def _on_leave(self, event):
        player = event.player
        session = self._session(player)
        if session is None:
            return
        del self._sessions[player.uuid]
        if session.progress:
            self._offline[player.uuid] = session.progress

    async def _on_packet(self, event):
        connection, packet = event.connection, event.packet
        if (event.cancelled or connection.state is not State.PLAY or not connection.play_joined
                or connection.closing or not isinstance(packet, SeenAdvancements)):
            return
        event.cancelled = True
        if packet.action == SeenAdvancements.OPENED and packet.tab in self._entries:
            await self.select(connection.play.player, packet.tab)

    async def close(self):
        self._active = False

        async def clear_view(session):
            connection = session.player.connection
            if connection.state is State.PLAY and connection.play_joined and not connection.closing:
                try:
                    async with asyncio.timeout(.25):
                        await connection._send_current(lambda: _RESET if connection.play_joined else None)
                except (ConnectionError, TimeoutError):
                    await connection.close()

        sessions = tuple(self._sessions.values())
        for start in range(0, len(sessions), 16):
            await asyncio.gather(*(clear_view(session) for session in sessions[start:start + 16]))
