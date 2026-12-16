import json
import math
from pathlib import Path
import random
import struct
import unittest
from uuid import UUID

from mcserver import CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import BlockInteractionRules
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.fire import FireModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.lightning import LightningModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.weather import WeatherModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.entities import RemoveEntities, SpawnEntity
from mcserver.protocol.packets.gameplay import read_position
from mcserver.world.experience import f32
from mcserver.world.lightning import BoltLife, lightning_data, rod_data, storm_sample
from mcserver.world.weather_climate import adjusted_temperature, climate_data
from mcserver.world.redstone import NO_SIGNAL, redstone_data

from test_visibility import RecordingClient, parse_spawn
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/lightning_native.json').read_bytes())


class JavaRandom:
    def __init__(self, seed):
        self.state = seed ^ 0x5deece66d

    def _bits(self, count):
        self.state = (self.state * 0x5deece66d + 11) & ((1 << 48) - 1)
        return self.state >> (48 - count)

    def randrange(self, bound):
        while True:
            bits = self._bits(31)
            value = bits % bound
            if bits - value + bound - 1 < 1 << 31:
                return value

    def getrandbits(self, count):
        assert count == 64
        return (self._bits(32) << 32) | self._bits(32)


class StormRandom(random.Random):
    """Keep regular draws seeded and let a test pick the next Bernoulli index."""

    def __init__(self):
        super().__init__(26)
        self.draws = []

    def random(self):
        return self.draws.pop(0) if self.draws else .999999

    def propose(self, slot):
        self.draws.append(-math.expm1((slot + .5) * math.log1p(-1 / 100_000)))


class LightningNativeTests(unittest.TestCase):
    def test_actual_spawn_and_removal_packets(self):
        spawn = SpawnEntity(312, UUID('9db1cdb2-481e-4533-9d92-86d915d1701c'), lightning_data().entity,
                            -2.5, 66., 17.5, 0, 0)
        self.assertEqual(Connection._encode_packet(spawn).hex(), NATIVE['spawn'])
        self.assertEqual(Connection._encode_packet(RemoveEntities((312,))).hex(), NATIVE['remove'])
        self.assertEqual(lightning_data().tracking_blocks, 256)

    def test_native_life_flash_and_hit_bands(self):
        for count, seed, visual, rows in NATIVE['lifecycle']:
            life, rng = BoltLife(count), JavaRandom(seed)
            for index, (ticks, flashes, removed, boxes) in enumerate(rows):
                with self.subTest(count=count, seed=seed, visual=visual, index=index):
                    relight, gone = life.advance(rng)
                    self.assertEqual((life.life, life.flashes, gone), (ticks, flashes, removed))
                    self.assertEqual(relight, ticks == 1 and index > 0)
                    if not visual and ticks >= 0:
                        self.assertEqual(boxes, [[-5.5, 63., 14.5, .5, 75., 20.5]])

    def test_exact_altitude_and_frozen_biome_temperature(self):
        data = climate_data()
        for base, frozen, x, y, z, sea, bits, kind in NATIVE['precipitation']:
            with self.subTest(temperature=base, frozen=frozen, position=(x, y, z)):
                value = adjusted_temperature(data.noise, base, frozen, (x, y, z), sea)
                self.assertEqual(struct.unpack('>i', struct.pack('>f', value))[0], bits)
                self.assertEqual('RAIN' if value >= f32(.15) else 'SNOW', kind)

    def test_all_powered_rod_directions_and_waterlogged_pairs(self):
        data = redstone_data()
        rods = rod_data()
        self.assertEqual((len(rods.states), rods.radius, rods.ticks, rods.event), (192, 128, 8, 3002))
        for state, (off, on, axis, direct) in rods.states.items():
            block = data.blocks.block(state)
            self.assertEqual(block.state(state, powered=False), off)
            self.assertEqual(block.state(state, powered=True), on)
            self.assertEqual(data.emitted(state), NO_SIGNAL if state == off else (
                (15,) * 6, tuple(15 if side == direct else 0 for side in range(6))))
            self.assertIn(axis, (0, 1, 2))
            self.assertTrue(data.is_device(state))

    def test_geometric_skipping_preserves_multiple_chances_per_tick(self):
        self.assertEqual(storm_sample(25, 1, 9, 0.), (25, 1))
        self.assertEqual(storm_sample(25, 9, 9, 0.), (26, 0))
        rng = StormRandom()
        for offset in (2, 8, 9):
            rng.propose(1000)
            self.assertEqual(storm_sample(25, offset, 81, rng.random()),
                             (25 + (offset + 1000) // 81, (offset + 1000) % 81))


class LightningRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.server = Server()
        self.world = self.server.create_instance('ground', PlatformGenerator(radius=32))
        self.weather = WeatherModule(auto=False, clock=self.clock)
        self.rules = GameRulesModule()
        self.server.install(self.weather)
        self.server.install(self.rules)
        self.lightning = LightningModule(weather=self.weather, auto=False, clock=self.clock,
                                         random_source=random.Random(26), max_bolts=2, max_rods=2)
        self.handle = self.server.install(self.lightning)
        self.blocks = interaction_data().by_name

    async def asyncTearDown(self):
        await self.server.shutdown()
        self.assertFalse(self.lightning.queue.slots or self.lightning._seen or self.lightning._pulses)

    async def step(self, ticks=1):
        for _ in range(ticks):
            self.clock.advance(.051)
            await self.lightning.step()
        self.assertIsNone(self.lightning.queue.error)

    async def test_empty_storm_has_no_job_and_removal_releases_bolt_budget(self):
        await self.weather.set_weather(self.world, 'thunder', immediate=True)
        self.assertFalse(self.lightning.queue.pending)
        self.assertIsNone(self.lightning.queue.worker)
        first = await self.lightning.strike(self.world, (.5, 64., .5), visual_only=True)
        second = await self.lightning.strike(self.world, (.5, 64., .5), visual_only=True)
        self.assertNotEqual(first, second)
        with self.assertRaises(MemoryError):
            await self.lightning.strike(self.world, (.5, 64., .5))
        self.server.remove_instance(self.world)
        self.assertFalse(self.lightning._bolts or self.lightning.queue.pending)
        with self.assertRaises(ValueError):
            await self.lightning.strike(self.world, (.5, 64., .5))

    async def test_normal_and_soul_ignition_use_fire_radius_and_placement(self):
        world = self.world
        world.set_block(0, 63, 0, self.blocks['soul_soil'].default)
        await self.lightning.strike(world, (.5, 64., .5))
        await self.step()
        self.assertEqual(world.get_block(0, 64, 0), 0)
        await self.rules.set(world, 'fire_spread_radius_around_player', -1)
        await self.lightning.strike(world, (.5, 64., .5))
        await self.step()
        self.assertEqual(world.get_block(0, 64, 0), self.blocks['soul_fire'].default)
        await self.step(40)
        world.set_block(8, 63, 8, self.blocks['stone'].default)
        await self.lightning.strike(world, (8.5, 64., 8.5))
        await self.step()
        self.assertEqual(world.get_block(8, 64, 8), self.blocks['fire'].default)

    async def test_visual_copper_cleaning_and_wet_rod_replacement(self):
        world = self.world
        rod, fresh = (self.blocks[name] for name in ('oxidized_lightning_rod', 'lightning_rod'))
        world.set_block(0, 64, 0, rod.state(facing='east', powered=False, waterlogged=True), fluid=True)
        await self.lightning.strike(world, (.5, 65., .5), visual_only=True)
        await self.step()
        self.assertEqual(world.get_block(0, 64, 0), fresh.state(facing='east', powered=True, waterlogged=True))
        world.set_block(0, 64, 0, self.blocks['diamond_block'].default)
        self.assertFalse(self.lightning._pulses)
        await self.step(40)
        self.assertEqual(world.get_block(0, 64, 0), self.blocks['diamond_block'].default)
        waxed = self.blocks['waxed_oxidized_copper'].default
        world.set_block(2, 63, 2, waxed)
        await self.lightning.strike(world, (2.5, 64., 2.5), visual_only=True)
        await self.step()
        self.assertEqual(world.get_block(2, 63, 2), waxed)
        self.assertEqual(world.get_block(2, 64, 2), 0)

    async def test_precipitation_and_exposed_nearest_rod(self):
        world = self.world
        earth, rod = self.blocks['stone'].default, self.blocks['lightning_rod'].default
        world.set_block(0, 63, 0, earth)
        world.set_block(0, 65, 0, earth)
        self.assertFalse(self.lightning._raining_at(world, (0, 64, 0)))
        self.assertTrue(self.lightning._raining_at(world, (0, 66, 0)))
        for biome in ('desert', 'snowy_plains'):
            world.set_biome(0, 66, 0, world.encoder.biome_ids['minecraft:' + biome])
            self.assertFalse(self.lightning._raining_at(world, (0, 66, 0)))
        world.set_block(1, 64, 0, rod)
        world.set_block(1, 65, 0, earth)
        world.set_block(4, 64, 0, rod)
        self.assertEqual(self.lightning._target(world, 0, 0), (4, 65, 0))
        world.set_block(1, 65, 0, 0)
        self.assertEqual(self.lightning._target(world, 0, 0), (1, 65, 0))

    async def test_normal_rod_placement_uses_clicked_face_and_source_water(self):
        world = self.world
        rod = self.blocks['waxed_lightning_rod']
        rules = BlockInteractionRules()
        world.set_block(0, 64, 0, self.blocks['water'].default, fluid=True)
        plan = rules.place(world, (0, 63, 0), 1, (.5, 1., .5), 180., 0., rod.default)
        self.assertEqual(plan.changes[(0, 64, 0)], rod.state(facing='up', powered=False, waterlogged=True))
        plan = rules.place(world, (0, 63, 0), 0, (.5, 0., .5), 180., 0., rod.default)
        self.assertEqual(plan.changes[(0, 62, 0)], rod.state(facing='down', powered=False, waterlogged=False))


class LightningTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock, self.random = Clock(), StormRandom()
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, simulation_distance=1))
        self.world = self.server.create_instance('local', PlatformGenerator(radius=32), game_mode=0)
        self.other = self.server.create_instance('elsewhere', PlatformGenerator(radius=32))
        self.server.default_instance = self.world
        self.vitals = VitalsModule(clock=self.clock)
        self.entities = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.fire = FireModule(self.vitals, entities=self.entities, auto_tick=False)
        self.weather = WeatherModule(auto=False, clock=self.clock)
        self.redstone = RedstoneModule(auto_tick=False, clock=self.clock)
        for module in (self.vitals, self.entities, self.fire, self.weather, self.redstone):
            self.server.install(module)
        self.lightning = LightningModule(weather=self.weather, vitals=self.vitals, entities=self.entities,
                                         fire=self.fire, auto=False, clock=self.clock, random_source=self.random)
        self.handle = self.server.install(self.lightning)
        self.clients = []

        def route(event):
            if event.player.username == 'Elsewhere':
                event.instance = self.other

        self.server.events.on(PlayerLoginEvent, route)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server._tasks or self.lightning.queue.slots)

    async def login(self, name):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        world = self.other if name == 'Elsewhere' else self.world
        return client, next(player for player in world.players if player.username == name)

    async def step(self, ticks=1):
        for _ in range(ticks):
            self.clock.advance(.051)
            await self.lightning.step()
        self.assertIsNone(self.lightning.queue.error)

    async def test_real_bolt_damage_fire_removal_late_join_and_isolation(self):
        viewer, player = await self.login('Struck')
        remote, _ = await self.login('Elsewhere')
        mob = self.entities.create(self.world, 'zombie', (3.7, 64., .5))
        away = self.entities.create(self.world, 'zombie', (4.2, 64., .5))
        identity = await self.lightning.strike(self.world, (.5, 64., .5))
        late, _ = await self.login('Late')
        expected = lambda body: PacketReader(body).read_varint() == identity
        for client in (viewer, late):
            bolt = parse_spawn(await client.until('spawn_entity', expected))
            self.assertEqual((bolt['type'], bolt['position']), (77, (.5, 64., .5)))
        await self.step()
        self.assertEqual((self.vitals.get(player).health, mob.health, away.health), (15., 15., 20.))
        self.assertEqual((self.fire.remaining_ticks(player), self.fire.remaining_ticks(mob)), (160, 160))
        payload = await viewer.until('damage_event', lambda body: PacketReader(body).read_varint() == player.entity_id)
        reader = PacketReader(payload)
        self.assertEqual(tuple(reader.read_varint() for _ in range(4)), (
            player.entity_id, self.server.registries.index_of('minecraft:damage_type', 'minecraft:lightning_bolt'), 0, 0))
        self.assertFalse(reader.read_bool() or reader.remaining())
        await self.step(40)
        for client in (viewer, late):
            await client.until('entity_destroy', lambda body: PacketReader(body).read_varint() == 1
                               and body == bytes((1, identity)))
        await remote.barrier()
        self.assertFalse(any(name == 'spawn_entity' and expected(body) for name, body in remote.packets))

    async def test_distance_change_replaces_pending_storm_slot(self):
        await self.login('Storm')
        await self.server.set_simulation_distance(2)
        self.random.propose(24)
        await self.weather.set_weather(self.world, 'thunder', immediate=True)
        self.assertEqual(self.lightning._storms[self.world].slot, 24)
        self.random.propose(4)
        await self.server.set_simulation_distance(1)
        self.assertEqual(self.lightning._area, 9)
        self.assertEqual(self.lightning._storms[self.world].slot, 4)
        await self.step()
        self.assertIsNone(self.lightning.queue.error)

    async def test_natural_storm_deduplicates_acknowledged_chunks_and_targets_rod(self):
        world, lightning = self.world, self.lightning
        rod_pos = (1, 64, 0)
        rod = interaction_data().by_name['lightning_rod']
        world.set_block(*rod_pos, rod.state(facing='up', powered=False, waterlogged=False))
        a, _ = await self.login('One')
        await self.login('Two')
        self.random.propose(lightning._area + lightning._area // 2)
        await self.weather.set_weather(world, 'thunder', immediate=True)
        self.assertEqual(lightning._storms[world].players, 2)
        await self.step()
        self.assertFalse(lightning._bolts)
        await self.weather.set_weather(world, 'clear', immediate=True)
        self.assertNotIn(world, lightning.queue.pending)
        self.random.propose(lightning._area // 2)
        await self.weather.set_weather(world, 'thunder', immediate=True)
        start = len(a.packets)
        await self.step()
        body = await a.until('spawn_entity', start=start)
        self.assertEqual(parse_spawn(body)['position'], (1.5, 65., .5))
        await self.step()
        pulse = await a.until('world_event', lambda body: PacketReader(body).read_int() == 3002, start)
        reader = PacketReader(pulse)
        self.assertEqual((reader.read_int(), read_position(reader), reader.read_int()), (3002, rod_pos, 1))

    async def test_visual_rod_pulse_powers_lamp_and_expires_at_eight_ticks(self):
        client, player = await self.login('Builder')
        world = self.world
        data = self.redstone.data
        rod = data.blocks.by_name['waxed_lightning_rod']
        pos, lamp = (1, 64, 0), (2, 64, 0)
        off = rod.state(facing='up', powered=False, waterlogged=False)
        on = rod.state(off, powered=True)
        world.set_block(*pos, off)
        world.set_block(*lamp, data.lamp_off)
        await self.lightning.strike(world, (1.5, 65., .5), visual_only=True)
        await self.step()
        await self.redstone.tick()
        self.assertEqual((world.get_block(*pos), world.get_block(*lamp)), (on, data.lamp_on))
        await self.step(7)
        self.assertEqual(world.get_block(*pos), on)
        await self.step()
        self.assertEqual(world.get_block(*pos), off)
        await self.redstone.tick()
        self.clock.advance(.21)
        await self.redstone.tick()
        self.assertEqual(world.get_block(*lamp), data.lamp_off)
        self.assertEqual(self.vitals.get(player).health, 20.)
        self.assertFalse(self.fire.is_burning(player))
        await self.handle.aclose()
        await client.barrier()
        self.assertFalse(self.lightning._seen or self.lightning.queue.pending)
