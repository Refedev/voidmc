"""Validate float ramps against Java 26.1 and weather delivery over TCP."""
import asyncio
import json
from pathlib import Path
import struct
import unittest

from mcserver import (CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig,
                      WeatherChangedEvent)
from mcserver.connection import Connection
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.weather import WeatherModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.play import (GAME_EVENT_RAIN_LEVEL_CHANGE, GAME_EVENT_START_RAINING,
    GAME_EVENT_STOP_RAINING, GAME_EVENT_THUNDER_LEVEL_CHANGE, GameEvent)
from mcserver.world.weather import CLEAR_WEATHER, RAIN_RANGES, THUNDER_RANGES, WeatherSnapshot, transition
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/weather_native.json').read_bytes())
RAIN, THUNDER = GAME_EVENT_RAIN_LEVEL_CHANGE, GAME_EVENT_THUNDER_LEVEL_CHANGE
START, STOP = GAME_EVENT_START_RAINING, GAME_EVENT_STOP_RAINING


def tick(clock, elapsed):
    clock.now = 1000. + elapsed / 20. + 1e-7


def float_bits(value):
    return struct.unpack('>I', struct.pack('>f', value))[0]


def float_at(word):
    return struct.unpack('>f', struct.pack('>I', word))[0]


def rows(client, start=0):
    results = []
    for name, body in client.packets[start:]:
        if name == 'game_state_change':
            reader = PacketReader(body)
            event, value = reader.read_ubyte(), reader.read_float()
            if event in (START, STOP, RAIN, THUNDER):
                results.append((event, value))
    return results


class NativeWeatherTests(unittest.TestCase):
    def test_codecs_and_native_wetness_thresholds(self):
        for name, packet in (('start', GameEvent(START, 0.)), ('stop', GameEvent(STOP, 0.)),
                             ('rain', GameEvent(RAIN, .25)), ('thunder', GameEvent(THUNDER, .75))):
            self.assertEqual(Connection._encode_packet(packet).hex(), NATIVE['commands'][name])
        expected = NATIVE['ranges']
        self.assertEqual(RAIN_RANGES, (tuple(expected['RAIN_DELAY']), tuple(expected['RAIN_DURATION'])))
        self.assertEqual(THUNDER_RANGES, (tuple(expected['THUNDER_DELAY']), tuple(expected['THUNDER_DURATION'])))
        for name, initial, target in (('up', 0., 1.), ('down', 1., 0.), ('dry_thunder', 0., 1.)):
            ramp = transition(initial, target, 0)
            for index, (rain, thunder, wet, storm, _) in enumerate(NATIVE[name]):
                with self.subTest(name=name, tick=index):
                    self.assertEqual(float_bits(ramp.at(index)), thunder)
                    if name != 'dry_thunder':
                        self.assertEqual(float_bits(ramp.at(index)), rain)
                    else:
                        self.assertEqual(rain, 0)
                    snapshot = WeatherSnapshot(float_at(rain), float_at(thunder))
                    self.assertEqual((snapshot.raining, snapshot.thundering), (wet, storm))
        self.assertIs(transition(0., 1., 0).values, transition(0., 1., 10).values)


class WeatherPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('main')
        self.other = self.server.create_instance('other')
        self.clock = Clock()
        self.rules = GameRulesModule()
        self.server.install(self.rules)

    async def asyncTearDown(self):
        await self.server.shutdown()

    async def test_no_idle_worker_and_instance_validation(self):
        weather = WeatherModule(clock=self.clock, max_instances=1)
        handle = self.server.install(weather)
        tasks = asyncio.all_tasks()
        await weather.set_weather(self.world, 'rain', immediate=True)
        self.assertEqual(weather.snapshot(self.world), WeatherSnapshot(1., 0.))
        self.assertIsNone(weather.queue.worker)
        self.assertEqual(asyncio.all_tasks(), tasks)
        with self.assertRaises(MemoryError):
            await weather.set_weather(self.other, 'thunder')
        with self.assertRaises(ValueError):
            await weather.set_weather(self.world, 'rain', duration_ticks=True)
        for name in ('the_nether', 'the_end', 'overworld_caves'):
            underground = self.server.create_instance(name, dimension=f'minecraft:{name}')
            self.assertFalse(weather.supports(underground))
            with self.assertRaises(ValueError):
                await weather.set_weather(underground, 'rain')
        self.server.remove_instance(self.world)
        await weather.set_weather(self.other, 'thunder', immediate=True)
        await weather.set_weather(self.other, 'clear')
        self.assertIsNotNone(weather.queue.worker)
        tick(self.clock, 102)
        weather.queue.wake.set()
        async with asyncio.timeout(1):
            while weather.queue.worker is not None:
                await asyncio.sleep(.005)
        self.assertEqual(weather.snapshot(self.other), CLEAR_WEATHER)
        await handle.aclose()
        self.assertFalse(weather._worlds)
        self.assertFalse(hasattr(self.server, '_weather'))

    async def test_independent_natural_rain_and_thunder_deadlines(self):
        class Lowest:
            @staticmethod
            def randint(low, high):
                return low

        weather = WeatherModule(auto=False, clock=self.clock, random_source=Lowest())
        self.server.install(weather)
        await weather.set_weather(self.world, cycle=True)
        tick(self.clock, 12_000)
        self.assertEqual(await weather.step(), 0)
        tick(self.clock, 12_001)
        self.assertEqual(await weather.step(), 1)
        snapshot = weather.snapshot(self.world)
        self.assertEqual((float_bits(snapshot.rain), float_bits(snapshot.thunder)), tuple(NATIVE['up'][1][:2]))
        tick(self.clock, 12_101)
        self.assertEqual(await weather.step(), 1)
        self.assertTrue(weather.snapshot(self.world).thundering)
        tick(self.clock, 15_602)
        self.assertEqual(await weather.step(), 1)
        snapshot = weather.snapshot(self.world)
        self.assertEqual(snapshot.rain, 1.)
        self.assertEqual(float_bits(snapshot.thunder), NATIVE['down'][1][1])
        self.assertIsNone(weather.queue.worker)

    async def test_rule_pauses_timers_and_allows_manual_clear_with_a_fade(self):
        weather = WeatherModule(auto=False, clock=self.clock)
        self.server.install(weather)
        await weather.set_weather(self.world, 'rain', duration_ticks=40, immediate=True)
        tick(self.clock, 10)
        await self.rules.set(self.world, 'advance_weather', False)
        tick(self.clock, 80)
        self.assertEqual(await weather.step(), 0)
        self.assertTrue(weather.snapshot(self.world).raining)
        await weather.after_sleep(self.world)
        self.assertTrue(weather.snapshot(self.world).raining)
        await self.rules.set(self.world, 'advance_weather', True)
        tick(self.clock, 109)
        self.assertEqual(await weather.step(), 0)
        tick(self.clock, 110)
        self.assertEqual(await weather.step(), 1)
        self.assertEqual(float_bits(weather.snapshot(self.world).rain), NATIVE['down'][1][0])
        tick(self.clock, 211)
        self.assertEqual(await weather.step(), 1)
        self.assertEqual(weather.snapshot(self.world), CLEAR_WEATHER)
        self.assertFalse(weather._worlds or weather.queue.pending)

    async def test_sleep_reset_preserves_cycle_option(self):
        weather = WeatherModule(auto=False, clock=self.clock)
        self.server.install(weather)
        await weather.set_weather(self.world, 'thunder', immediate=True, cycle=True)
        await weather.after_sleep(self.world)
        tick(self.clock, 102)
        await weather.step()
        self.assertEqual(weather.snapshot(self.world), CLEAR_WEATHER)
        self.assertTrue(weather._worlds[self.world].cycle)
        self.assertIn(self.world, weather.queue.pending)


class WeatherTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        cfg = ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4)
        self.server = Server(cfg)
        self.world = self.server.create_instance('wet', PlatformGenerator(radius=32))
        self.other = self.server.create_instance('dry', PlatformGenerator(radius=32))
        self.server.default_instance = self.world
        self.clock = Clock()
        self.weather = WeatherModule(auto=False, clock=self.clock)
        self.handle = self.server.install(self.weather)
        self.clients = []
        self.events = []
        self.server.events.on(WeatherChangedEvent, self.events.append)

        def route(event):
            if event.player.username == 'Dry':
                event.instance = self.other

        self.server.events.on(PlayerLoginEvent, route)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections or self.server._tasks)
        self.assertFalse(self.weather.queue.pending)

    async def login(self, name):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        world = self.other if name == 'Dry' else self.world
        return client, next(player for player in world.players if player.username == name)

    async def test_live_ramp_late_join_respawn_and_world_isolation(self):
        first, player = await self.login('First')
        dry, _ = await self.login('Dry')
        self.assertFalse(rows(first) or rows(dry))
        await self.weather.set_weather(self.world, 'thunder')
        for elapsed in (1, 20, 21, 98):
            previous = len(first.packets)
            tick(self.clock, elapsed)
            self.assertEqual(await self.weather.step(), 1)
            await first.barrier()
            native = NATIVE['up'][elapsed]
            self.assertEqual(rows(first, previous)[-2:], [(RAIN, float_at(native[0])), (THUNDER, float_at(native[1]))])
            if elapsed == 20:
                self.assertEqual(rows(first, previous)[0], (START, 0.))
        late, _ = await self.login('Late')
        expected = [(START, 0.), (RAIN, float_at(NATIVE['up'][98][0])),
                    (THUNDER, float_at(NATIVE['up'][98][1]))]
        self.assertEqual(rows(late), expected)
        previous = len(first.packets)
        await player._handler.reload_world(player.position, player.rotation)
        await first.until('respawn', start=previous)
        await first.load()
        await first.barrier()
        self.assertEqual(rows(first, previous), expected)
        await dry.barrier()
        self.assertFalse(rows(dry))
        self.assertEqual([(event.raining, event.thundering) for event in self.events], [(True, False), (True, True)])

    async def test_concurrent_updates_use_current_state_and_uninstall_resets(self):
        client, player = await self.login('Racer')
        start = len(client.packets)
        async with player.connection._send_lock:
            rain = asyncio.create_task(self.weather.set_weather(self.world, 'rain', immediate=True))
            await asyncio.sleep(0)
            thunder = asyncio.create_task(self.weather.set_weather(self.world, 'thunder', immediate=True))
            await asyncio.sleep(0)
        await asyncio.gather(rain, thunder)
        await client.barrier()
        changes = rows(client, start)
        self.assertTrue(changes)
        self.assertEqual(dict(changes)[RAIN], 1.)
        self.assertEqual(dict(changes)[THUNDER], 1.)
        self.assertIn((START, 0.), changes)
        await self.handle.aclose()
        await client.barrier()
        self.assertEqual(rows(client)[-3:], [(STOP, 0.), (RAIN, 0.), (THUNDER, 0.)])

    async def test_dry_transition_finishes_and_releases_the_instance_record(self):
        await self.weather.set_weather(self.world, 'rain', immediate=True)
        client, _ = await self.login('Drying')
        await self.weather.set_weather(self.world, 'clear')
        previous = len(client.packets)
        for elapsed in (80, 81, 102):
            tick(self.clock, elapsed)
            await self.weather.step()
        await client.barrier()
        self.assertIn((STOP, 0.), rows(client, previous))
        self.assertEqual(dict(rows(client, previous))[RAIN], 0.)
        self.assertFalse(self.weather._worlds)
