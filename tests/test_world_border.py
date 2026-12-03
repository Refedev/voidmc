"""Native border codecs, bounded scheduling and player-facing TCP behavior."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import (BlockInteractEvent, CommandEvent, PlatformGenerator, PlayerDamageEvent,
                      PlayerJoinEvent, PlayerLoginEvent, PlayerPositionEvent, Server, ServerConfig)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.interaction_data import interaction_data
from mcserver.modules.creative import CreativeModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.world_border import WorldBorderModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, encode_varint
from mcserver.protocol.packets.gameplay import PlayerDigging, write_position
from mcserver.protocol.packets.play import SetPlayerPosition
from mcserver.protocol.packets.world_border import (InitializeWorldBorder, LerpWorldBorderSize,
    SetWorldBorderCenter, SetWorldBorderSize, SetWorldBorderWarningDelay, SetWorldBorderWarningDistance)
from mcserver.protocol.state import State
from mcserver.world.border import (BorderState, MAX_BORDER_COORDINATE, PLAYER_HALF_WIDTH,
                                   WorldBorderSettings, contains_block)
from test_framework import Writer
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/world_border_native.json').read_bytes())


def wire(packet):
    writer = PacketWriter().write_varint(packet.ID)
    packet.write(writer)
    return writer.getvalue().hex()


def init_packet(settings, size, remaining=0):
    return InitializeWorldBorder(settings.center, size, settings.diameter, remaining, MAX_BORDER_COORDINATE,
                                 settings.warning_blocks, settings.warning_ticks)


def state(body):
    reader = PacketReader(body)
    values = ([reader.read_double() for _ in range(4)] + [reader.read_varlong()] +
              [reader.read_varint() for _ in range(3)])
    if reader.remaining():
        raise AssertionError('unexpected data at end of border initialization')
    return values


def set_tick(clock, tick):
    clock.now = 1000. + tick / 20. + 1e-7


class BorderNativeTests(unittest.TestCase):
    def test_defaults_packets_and_native_geometry(self):
        standard = WorldBorderSettings()
        self.assertEqual([standard.diameter, MAX_BORDER_COORDINATE, standard.warning_blocks,
                          standard.warning_ticks, standard.damage_buffer, standard.damage_per_block],
                         NATIVE['defaults'])
        settings = WorldBorderSettings((3.25, -4.5), 20.5, 7, 370)
        packets = {
            'default': init_packet(standard, standard.diameter),
            'static': init_packet(settings, settings.diameter),
            'center': SetWorldBorderCenter(settings.center),
            'size': SetWorldBorderSize(settings.diameter),
            'warning_delay': SetWorldBorderWarningDelay(settings.warning_ticks),
            'warning_reach': SetWorldBorderWarningDistance(settings.warning_blocks),
            'lerp': LerpWorldBorderSize(20.5, 4.5, 140),
            'long_lerp': LerpWorldBorderSize(4.5, 30, 4294967300),
        }
        for name, packet in packets.items():
            with self.subTest(name=name):
                self.assertEqual(wire(packet), NATIVE['frames'][name])
        border = BorderState(settings, 20.5, 0, 0)
        self.assertEqual(list(border.bounds_at(0)), NATIVE['bounds'])
        self.assertEqual(PLAYER_HALF_WIDTH, NATIVE['half_width'])
        for x, z, expected in NATIVE['blocks']:
            self.assertEqual(contains_block(border.bounds_at(0), (x, 64, z)), expected)
        edge = WorldBorderSettings((29999982.0, -29999980.0), 20.5)
        self.assertEqual(list(BorderState(edge, 20.5, 0, 0).bounds_at(0)), NATIVE['clamped_bounds'])

    def test_native_tick_frames_and_previous_extent(self):
        settings = WorldBorderSettings((3.25, -4.5), 4.5, 7, 370)
        border = BorderState(settings, 20.5, 1000, 140)
        for tick, diameter, target, remaining, bounds in NATIVE['samples']:
            with self.subTest(tick=tick):
                self.assertEqual(border.size_at(tick + 1000), diameter)
                self.assertEqual(border.remaining_ticks(tick + 1000), remaining)
                self.assertEqual(border.settings.diameter, target)
                self.assertEqual(list(border.bounds_at(tick + 1000)), bounds)
                self.assertEqual(wire(init_packet(settings, diameter, remaining)), NATIVE['frames'][f'tick_{tick}'])
        self.assertEqual(border.size_at(990), 20.5)
        self.assertEqual(border.size_at(1145), 4.5)

    def test_settings_limits(self):
        for changes in ({'center': (True, 0)}, {'center': (0, float('nan'))},
                        {'center': (30_000_000, 0)}, {'diameter': 0.99}, {'diameter': float('inf')},
                        {'warning_blocks': True}, {'warning_ticks': 1 << 31},
                        {'damage_buffer': -1}, {'damage_per_block': 10 ** 350}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                WorldBorderSettings(**changes)


class BorderPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('one', game_mode=0)
        self.other = self.server.create_instance('two', game_mode=0)
        self.clock = Clock()
        self.connections = []

    async def asyncTearDown(self):
        for connection in self.connections:
            await connection.play.on_close()
            await connection.close()
        await self.server.shutdown()

    async def player(self, name, x, mode=0):
        connection = Connection(self.server, asyncio.StreamReader(), Writer())
        connection.set_state(State.PLAY)
        connection.username, connection.uuid = name, offline_uuid(name)
        connection.entity_id = self.server.next_entity_id()
        play = connection.play
        play.instance, play.joined = self.world, True
        play.x, play.y, play.z = x, 64., 0.
        player = play.player
        player.game_mode = mode
        self.world.players.add(player)
        self.connections.append(connection)
        await self.server.events.emit(PlayerJoinEvent(player))
        return player

    async def test_sparse_configuration_atomicity_and_cleanup(self):
        border = WorldBorderModule(clock=self.clock, max_instances=1)
        handle = self.server.install(border)
        tasks = asyncio.all_tasks()
        self.assertEqual(border.settings(self.other), WorldBorderSettings())
        await border.configure(self.world, diameter=20)
        with self.assertRaises(ValueError):
            await border.configure(self.world, center=(10., 0.), warning_ticks=-1)
        with self.assertRaises(ValueError):
            await border.configure(self.world, duration_ticks=10)
        with self.assertRaises(MemoryError):
            await border.configure(self.other, diameter=30)
        self.assertEqual(border.bounds(self.world), (-10., 10., -10., 10.))
        self.assertIsNone(border._damage)
        self.assertEqual(asyncio.all_tasks(), tasks)
        self.server.remove_instance(self.world)
        await border.configure(self.other, diameter=30)
        await handle.aclose()
        self.assertFalse(border._borders)

    async def test_stationary_shrink_arms_only_the_exposure_deadline(self):
        vitals = VitalsModule(clock=self.clock)
        self.server.install(vitals)
        border = WorldBorderModule(vitals, auto=False, clock=self.clock)
        self.server.install(border)
        await border.configure(self.world, diameter=20., damage_buffer=2, damage_per_block=1.)
        inside = await self.player('Inside', 0.)
        victim = await self.player('Victim', 9.)
        await self.player('Creative', 9., 1)
        self.assertFalse(border._damage.pending)
        await border.configure(self.world, diameter=4., duration_ticks=20)
        self.assertEqual(list(border._damage.pending), [victim])
        self.assertIsNone(border._damage.worker)
        set_tick(self.clock, 8)
        self.assertEqual(await border.step(), 0)
        set_tick(self.clock, 9)
        self.assertEqual(await border.step(), 1)
        self.assertEqual(vitals.get(victim).health, 19.)
        set_tick(self.clock, 20)
        self.assertEqual(await border.step(), 1)
        self.assertEqual(vitals.get(victim).health, 14.)
        await border.clear(self.world)
        self.assertFalse(border._damage.pending)
        self.assertEqual(vitals.get(inside).health, 20.)

    async def test_damage_await_rechecks_border_and_player(self):
        vitals = VitalsModule(clock=self.clock)
        self.server.install(vitals)
        border = WorldBorderModule(vitals, auto=False, clock=self.clock)
        self.server.install(border)
        await border.configure(self.world, diameter=4, damage_buffer=0)
        player = await self.player('Outside', 8)
        requested, resume = asyncio.Event(), asyncio.Event()

        async def delayed(event):
            self.assertEqual(event.damage_type, 'minecraft:outside_border')
            requested.set()
            await resume.wait()

        self.server.events.on(PlayerDamageEvent, delayed)
        set_tick(self.clock, 1)
        work = asyncio.create_task(border.step())
        await asyncio.wait_for(requested.wait(), 1)
        try:
            await border.configure(self.world, diameter=20)
        finally:
            resume.set()
        self.assertEqual(await work, 1)
        self.assertEqual(vitals.get(player).health, 20.)
        self.assertFalse(border._damage.pending)

    async def test_block_commit_checks_geometry_again_after_yield(self):
        border = WorldBorderModule(clock=self.clock)
        self.server.install(border)
        player = await self.player('Builder', 0.)
        await border.configure(self.world, diameter=12)
        outer = (5, 64, 0)
        event = BlockInteractEvent(player, (0, 64, 0), 'place', ((outer, 0, 1),))
        await self.server.events.emit(event)
        self.assertFalse(event.cancelled)
        self.assertEqual(len(event.effects), 1)
        self.assertTrue(event.effects[0].valid())
        await border.configure(self.world, diameter=4)
        self.assertFalse(event.effects[0].valid())
        denied = BlockInteractEvent(player, event.position, event.action, event.changes)
        await self.server.events.emit(denied)
        self.assertTrue(denied.cancelled)
        self.assertFalse(denied.effects)


class BorderTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('border', PlatformGenerator(radius=32), game_mode=1)
        self.other = self.server.create_instance('other', PlatformGenerator(radius=32), game_mode=1)
        self.server.default_instance = self.world
        inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(inventory)
        self.server.install(CreativeModule(inventory=inventory))
        self.clock = Clock()
        self.border = WorldBorderModule(clock=self.clock)
        self.handle = self.server.install(self.border)
        self.clients = []
        self.positions = []
        self.server.events.on(PlayerLoginEvent, self.select_world)
        self.server.events.on(PlayerPositionEvent, self.positions.append)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]

    def select_world(self, event):
        if event.player.username == 'Other':
            event.instance = self.other
        if event.player.username == 'Ghost':
            event.game_mode = 3

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections or self.server._tasks)

    async def login(self, name):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        player = next(p for world in (self.world, self.other) for p in world.players if p.username == name)
        return client, player

    async def test_live_packets_late_join_respawn_and_teardown(self):
        await self.border.configure(self.world, center=(3.25, -4.5), diameter=20.5)
        client, player = await self.login('First')
        outside, _ = await self.login('Other')
        initial = state(await client.until('initialize_world_border'))
        self.assertEqual(initial, [3.25, -4.5, 20.5, 20.5, 0, MAX_BORDER_COORDINATE, 5, 300])
        self.assertNotIn('initialize_world_border', {name for name, _ in outside.packets})
        for field, value, packet in (('center', (0.5, 0.5), SetWorldBorderCenter),
                                     ('diameter', 32., SetWorldBorderSize),
                                     ('warning_ticks', 370, SetWorldBorderWarningDelay),
                                     ('warning_blocks', 7, SetWorldBorderWarningDistance)):
            previous = len(client.packets)
            await self.border.configure(self.world, **{field: value})
            body = await client.until(packet.NAME, start=previous)
            self.assertEqual(body.hex(), wire(packet(value))[2:])
        previous = len(client.packets)
        await self.border.configure(self.world, diameter=8, duration_ticks=140)
        lerp = await client.until(LerpWorldBorderSize.NAME, start=previous)
        self.assertEqual(lerp.hex(), wire(LerpWorldBorderSize(32., 8., 140))[2:])
        set_tick(self.clock, 70)
        late, _ = await self.login('Late')
        expected = [.5, .5, 20., 8., 70, MAX_BORDER_COORDINATE, 7, 370]
        self.assertEqual(state(await late.until('initialize_world_border')), expected)
        previous = len(client.packets)
        await player._handler.reload_world(player.position, player.rotation)
        await client.until('respawn', start=previous)
        respawn_border = await client.until('initialize_world_border', start=previous)
        self.assertEqual(state(respawn_border), expected)
        await client.load()
        await self.handle.aclose()
        reset = await client.until('initialize_world_border', predicate=lambda body: state(body)[4] == 0,
                                   start=previous)
        self.assertEqual(reset.hex(), NATIVE['frames']['default'][2:])
        await outside.barrier()
        self.assertFalse(any('border' in name for name, _ in outside.packets))

    async def test_fractional_wall_preserves_client_motion_and_spectators(self):
        await self.border.configure(self.world, center=(3.25, -4.5), diameter=20.5)
        client, player = await self.login('Builder')
        ghost, spectator = await self.login('Ghost')
        await player.teleport(13.0, 64., -4.5)
        sync = await client.until('position', lambda body: len(body) >= 25 and
                                  PacketReader(body).read_varint() > 1)
        await client.send(0, encode_varint(PacketReader(sync).read_varint()))
        await client.barrier()
        self.positions.clear()
        epoch = player.movement_epoch
        w = PacketWriter().write_double(15.).write_double(63.75).write_double(-4.).write_ubyte(0)
        previous = len(client.packets)
        await client.send(SetPlayerPosition.ID, w.getvalue())
        corrected = PacketReader(await client.until('position', start=previous))
        await client.send(0, encode_varint(corrected.read_varint()))
        await client.barrier()
        self.assertEqual(tuple(corrected.read_double() for _ in range(3)),
                         (NATIVE['collision_x'], 63.75, -4.))
        self.assertEqual(player.movement_epoch, epoch)
        self.assertFalse(self.positions[-1].teleported)
        await ghost.send(SetPlayerPosition.ID, w.getvalue())
        await ghost.barrier()
        self.assertEqual(spectator.position, (15., 63.75, -4.))

    async def test_block_digging_on_both_sides_acknowledges_one_sequence(self):
        await self.border.configure(self.world, center=(.5, .5), diameter=4.)
        stone = interaction_data().by_name['stone'].state()
        internal, external = (1, 64, 0), (3, 64, 0)
        self.world.set_block(*internal, stone)
        self.world.set_block(*external, stone)
        client, _ = await self.login('Builder')
        start = len(client.packets)
        for sequence, pos in enumerate((external, internal), 21):
            writer = PacketWriter().write_varint(0)
            write_position(writer, pos)
            writer.write_byte(1).write_varint(sequence)
            await client.send(PlayerDigging.ID, writer.getvalue())
            await client.until('acknowledge_player_digging',
                               lambda body: PacketReader(body).read_varint() == sequence, start)
        await client.barrier()
        acks = [PacketReader(body).read_varint() for name, body in client.packets[start:]
                if name == 'acknowledge_player_digging']
        self.assertEqual(acks, [21, 22])
        self.assertEqual(self.world.get_block(*internal), 0)
        self.assertEqual(self.world.get_block(*external), stone)
