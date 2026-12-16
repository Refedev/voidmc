"""Optional, bounded instance rules and permission-checked native editing."""
import asyncio

from ..events import GameRulesChangedEvent, PacketReceiveEvent, PlayerJoinEvent, PlayerLeaveEvent, PlayerRespawnedEvent
from ..gamerules import GameRule, game_rule_data
from ..player import Player
from ..protocol.packets.gamerules import GameRuleValues, SetGameRule
from ..protocol.packets.vitals import ClientCommand, EntityStatus
from ..protocol.state import State


IMPLEMENTED = (
    'advance_time', 'advance_weather', 'drowning_damage', 'fall_damage', 'fire_damage', 'freeze_damage',
    'fire_spread_radius_around_player',
    'keep_inventory', 'lava_source_conversion', 'locator_bar', 'max_snow_accumulation_height', 'mob_drops', 'mob_griefing',
    'natural_health_regeneration', 'players_sleeping_percentage', 'pvp', 'random_tick_speed', 'spawn_mobs',
    'spawn_monsters', 'water_source_conversion',
)
_EMPTY = {}


class _InstanceBudgetError(MemoryError):
    pass


class GameRulesModule:
    """Store typed world overrides and expose the rules the application owns."""

    def __init__(self, *, defaults=None, extra_rules=(), authorize=None, max_instances=64, max_editors=32):
        if type(max_instances) is not int or not 1 <= max_instances <= 1024:
            raise ValueError('max_instances must be 1..1024')
        if type(max_editors) is not int or not 1 <= max_editors <= 1024:
            raise ValueError('max_editors must be 1..1024')
        if authorize is not None and not callable(authorize):
            raise ValueError('authorize must be a synchronous permission predicate')
        data = game_rule_data()
        catalog = {
            name: GameRule(name, default, tuple(limits) if limits else None, usable)
            for name, default, limits, usable in data['rules']
        }
        names = set(IMPLEMENTED)
        for name in extra_rules:
            names.add(self._rule(catalog, name).name)
        self._rules = {name: catalog[name] for name in sorted(names)}
        self._defaults = self._normalize((defaults or _EMPTY).items())
        if 'advance_time' in self._defaults:
            raise ValueError('set advance_time on its instance with await update or set')
        self._request = data['request']
        self._permissions = tuple(data['permissions'])
        self._damage_rules = data['damage_rules']
        self.authorize = authorize
        self.max_instances, self.max_editors = max_instances, max_editors
        self.server = None
        self._active = False
        self._worlds, self._rates, self._editors = {}, {}, set()

    @staticmethod
    def _rule(catalog, name):
        if not isinstance(name, str):
            raise ValueError('game rule name must be a string')
        namespace, separator, key = name.partition(':')
        rule = catalog.get(key if separator else namespace) if not separator or namespace in ('minecraft', '') else None
        if rule is None or not rule.available:
            raise ValueError(f'game rule is unavailable: {name}')
        return rule

    def _normalize(self, rows, *, wire=False):
        values = {}
        for name, value in rows:
            rule = self._rule(self._rules, name)
            if rule.name in values:
                raise ValueError(f'duplicate game rule: {name}')
            values[rule.name] = rule.parse(value) if wire else rule.validate(value)
        return values

    def setup(self, context):
        if self.server is not None or hasattr(context.server, '_game_rules'):
            raise ValueError('only one game rules module may be installed')
        self.server, self._active = context.server, True
        self.server._game_rules = self
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.server.observe_instance_removals(self._remove))
        if self.authorize is not None:
            context.on(PacketReceiveEvent, self._packet)
            for event_type in (PlayerJoinEvent, PlayerRespawnedEvent):
                context.on(event_type, self._refresh, priority=60)
            context.on(PlayerLeaveEvent, lambda event: self._editors.discard(event.player))

    def _remove(self, world):
        self._worlds.pop(world, None)
        self._rates.pop(world, None)
        if not self._worlds:
            self._worlds.clear()
        if not self._rates:
            self._rates.clear()

    def _clear(self):
        del self.server._game_rules
        self._worlds.clear()
        self._rates.clear()
        self._editors.clear()
        self.server = None
        self._active = False

    def _owned(self, world):
        return self._active and self.server.instances.get(world.name) is world

    def _value(self, world, name, default):
        if not self._active:
            return default
        rule = self._rules.get(name)
        baseline = default if rule is None or name == 'advance_time' else rule.default
        return self._worlds.get(world, _EMPTY).get(name, self._defaults.get(name, baseline))

    def _get(self, world, rule):
        if rule.name == 'advance_time':
            return bool(world.time_rate)
        return self._value(world, rule.name, rule.default)

    def get(self, world, name):
        """Read the current value of an exposed rule in an owned instance."""
        if not self._owned(world):
            raise ValueError('instance does not belong to this game rules module')
        return self._get(world, self._rule(self._rules, name))

    def allows_player_damage(self, world, damage_type, attacker):
        rule = self._damage_rules.get(damage_type)
        return ((rule is None or self._value(world, rule, True))
                and (not isinstance(attacker, Player) or self._value(world, 'pvp', True)))

    def snapshot(self, world):
        if not self._owned(world):
            raise ValueError('instance does not belong to this game rules module')
        return tuple((f'minecraft:{rule.name}', str(self._get(world, rule)).lower()) for rule in self._rules.values())

    async def set(self, world, name, value):
        """Update a typed rule and return whether it changed."""
        return await self.update(world, {name: value})

    async def update(self, world, values):
        """Validate and commit a whole mapping before any callback or write."""
        return await self._commit(world, self._normalize(values.items()))

    async def _notify(self, world, names):
        events = self.server.events
        if names and events.has(GameRulesChangedEvent):
            await events.emit(GameRulesChangedEvent(world, tuple(names)))

    async def _commit(self, world, values):
        if not self._owned(world):
            raise ValueError('instance does not belong to this game rules module')
        previous = self._worlds.get(world, _EMPTY)
        changes = tuple(name for name, value in values.items()
                        if previous.get(name, self._defaults.get(name, self._rules[name].default)) != value)
        before_rate = world.time_rate
        rate = before_rate
        clock_value = values.get('advance_time')
        if clock_value is not None:
            if clock_value:
                rate = before_rate or self._rates.get(world, 1.)
            else:
                rate = 0.
        if not changes and rate == before_rate:
            return False
        after = previous.copy()
        for name in changes:
            value = values[name]
            if value == self._defaults.get(name, self._rules[name].default):
                after.pop(name, None)
            else:
                after[name] = value
        if after and world not in self._worlds and len(self._worlds) >= self.max_instances:
            raise _InstanceBudgetError('game rule instance budget reached')
        revision = None
        if rate != before_rate:
            world.time_rate = rate
            revision = world._time_revision
            if before_rate:
                self._rates[world] = before_rate
            if 'advance_time' not in changes:
                changes += ('advance_time',)
        if clock_value:
            self._rates.pop(world, None)
            if not self._rates:
                self._rates.clear()
        if after:
            self._worlds[world] = after
        else:
            self._remove(world)
        try:
            await self._notify(world, changes)
        finally:
            if revision is not None:
                await world._publish_time(revision)
        return True

    def _connected(self, player):
        connection = player.connection
        return (connection.server is self.server and connection.state is State.PLAY
                and connection.play_joined and not connection.closing and player.instance is not None)

    def _permitted(self, player):
        return (self._active and self.authorize is not None and self._connected(player)
                and self._owned(player.instance) and self.authorize(player) is True)

    async def _send(self, player, packet):
        connection = player.connection
        try:
            async with asyncio.timeout(.25):
                await connection._send_current(packet)
        except (OSError, TimeoutError):
            await connection.close()

    async def refresh_editor_access(self, player):
        """Refresh the native menu after changing an application's permission."""
        def current():
            if not self._connected(player):
                return None
            granted = player in self._editors
            allowed = self._permitted(player) and (granted or len(self._editors) < self.max_editors)
            if not granted and not allowed:
                return None
            if allowed:
                self._editors.add(player)
            else:
                self._editors.discard(player)
            return EntityStatus(player.entity_id, self._permissions[allowed])

        if self._connected(player):
            await self._send(player, current)

    async def _refresh(self, event):
        await self.refresh_editor_access(event.player)

    async def _packet(self, event):
        packet = event.packet
        request = isinstance(packet, ClientCommand) and packet.action == self._request
        if event.cancelled or not (request or isinstance(packet, SetGameRule)):
            return
        connection = event.connection
        if connection.state is not State.PLAY or not connection.play_joined or connection.closing:
            return
        event.cancelled = True
        player = connection.play.player
        if player not in self._editors or not self._permitted(player):
            if player in self._editors:
                await self.refresh_editor_access(player)
            return
        world = player.instance
        if request:
            await self._send(player, lambda: GameRuleValues(self.snapshot(world))
                             if player.instance is world and self._permitted(player) else None)
            return
        try:
            values = self._normalize(packet.rows, wire=True)
        except ValueError:
            return
        try:
            await self._commit(world, values)
        except _InstanceBudgetError:
            return

    async def close(self):
        self._active = False
        if self.server._closing:
            return
        try:
            for world in tuple(self.server.instances.values()):
                names = self._worlds.get(world, _EMPTY)
                await self._notify(world, self._defaults.keys() | names.keys())
        finally:
            editors = tuple(self._editors)
            for start in range(0, len(editors), 16):
                await asyncio.gather(*(self.refresh_editor_access(player) for player in editors[start:start+16]))
