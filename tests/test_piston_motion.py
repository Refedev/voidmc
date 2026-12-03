"""Compare moving piston geometry and actor updates with Java 26.1."""
from itertools import product
import json
from pathlib import Path
import unittest

from mcserver import CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.modules.block_rules import NAMES
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, encode_varint
from mcserver.protocol.packets.play import ConfirmTeleportation, SynchronizePlayerPosition
from mcserver.world.piston_motion import clear_retracting_base, collision_shapes, overlaps, sweep, travel_axis
from mcserver.world.pistons import piston_data
from test_dust import settle
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/piston-motion-native.json').read_bytes())
CELL = (0, 64, 0)


def body(point):
    x, y, z = point
    return x - .3, y, z - .3, x + .3, y + 1.8, z + .3


class PistonMotionNativeTests(unittest.TestCase):
    def test_native_shape_union_and_displacement_each_step(self):
        data = piston_data()
        self.assertEqual(data.push_limit, NATIVE['limit'])
        for case in NATIVE['runs']:
            facing, state, source, extends = (case[k] for k in ('facing', 'state', 'source', 'extend'))
            with self.subTest(facing=facing, state=state, source=source, extends=extends):
                base = data.bases[data.blocks.by_name['piston'].state(facing=NAMES[facing], extended=not extends)]
                axis, sign = travel_axis(facing if extends else facing ^ 1)
                point, velocity = list(case['position']), [.2, .3, -.1]
                for tick, (expected, speed, shape) in enumerate(case['samples']):
                    progress = tick / data.motion_ticks
                    actual = tuple(collision_shapes(data, base, state, CELL, source, extends, progress))
                    local = tuple(tuple(value + CELL[i % 3] for i, value in enumerate(box)) for box in shape)
                    self.assert_same_volume(local, actual)
                    if tick < data.motion_ticks:
                        distance = 1. / data.motion_ticks
                        region = sweep(data, base, state, CELL, source, extends, progress, distance)
                        contact = region.displacement(body(point), axis, sign, distance, data.push_offset)
                        if region.slime and overlaps(region.slime, body(point)):
                            velocity[axis] = sign
                        if contact:
                            point[axis] += sign * contact
                            if region.retracting_base is not None:
                                retreat = clear_retracting_base(region.retracting_base, body(point), axis, sign,
                                                               distance, data.push_offset)
                                point[axis] -= sign * retreat
                        if region.carries(body(point), point, case['grounded'], supported=case['supported']):
                            point[axis] += sign * distance
                    for a, b in zip(point, expected):
                        self.assertAlmostEqual(a, b)
                    self.assertEqual(velocity, speed)

    def assert_same_volume(self, native, python):
        partitions = []
        for axis in range(3):
            nodes = sorted({box[index] for box in native + python for index in (axis, axis + 3)})
            partitions.append(tuple((a + b) / 2 for a, b in zip(nodes, nodes[1:])))
        for point in product(*partitions):
            self.assertEqual(self.contains(native, point), self.contains(python, point))
        self.assertEqual(bool(native), bool(python))

    @staticmethod
    def contains(boxes, point):
        return any(all(box[axis] <= point[axis] <= box[axis + 3] for axis in range(3)) for box in boxes)

    def test_player_correction_preserves_native_velocity_bits(self):
        action = SynchronizePlayerPosition(37, 1.51, 64., .5, yaw=32., pitch=-7., flags=0xe0)
        self.assertEqual(Connection._encode_packet(action).hex(), NATIVE['player'])


class PistonMotionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('test', PlatformGenerator(radius=32, y=62))
        self.server.default_instance = self.world
        self.clock = Clock()
        vitals = VitalsModule(clock=self.clock)
        self.players = PlayerMotionModule(vitals)
        self.entities = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.living = LivingPhysicsModule(self.entities, auto_tick=False, clock=self.clock)
        self.redstone = RedstoneModule(entities=self.entities, auto_tick=False, clock=self.clock)
        for service in (vitals, self.players, self.entities, self.living, self.redstone):
            self.server.install(service)
        self.data = piston_data()
        self.addAsyncCleanup(self.server.shutdown)

    def put(self, pos, name, **properties):
        value = self.data.blocks.by_name[name].state(**properties)
        self.world.set_block(*pos, value)
        return value

    def piston(self, z, cargo='stone'):
        self.put((1, 64, z), 'piston', facing='east')
        self.put((2, 64, z), cargo)

    def power(self, z):
        self.put((0, 64, z), 'redstone_block')

    async def at(self, ticks):
        self.clock.now = self.redstone._tick_origin + ticks / 20
        await settle(self, self.redstone)

    async def listen(self):
        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier)
        socket = await self.server.start()
        self.port = socket.sockets[0].getsockname()[1]

    async def join(self, name):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client, next(p for p in self.world.players if p.username == name)

    async def test_player_two_steps_and_spectator_and_client_velocity(self):
        self.piston(0, 'slime_block')

        def spawn(event):
            event.spawn = (3.31, 64., .5)
            event.game_mode = 3 if event.player.username == 'Spectator' else 0

        self.server.events.on(PlayerLoginEvent, spawn)
        await self.listen()
        rider, player = await self.join('Rider')
        spectator, observer = await self.join('Spectator')
        epoch = player.movement_epoch
        self.assertTrue(await self.players.set_velocity(player, (.2, .1, 0.)))
        start = len(rider.packets)
        self.power(0)
        await self.at(0)
        solver = self.players._solvers['standing']
        self.assertFalse(solver.clear(self.world, solver.body((2.5, 64., .5)), {}))
        for tick, x in ((1, 3.81), (2, 4.31)):
            await self.at(tick)
            packet = PacketReader(await rider.until('position', start=start))
            identity = packet.read_varint()
            self.assertAlmostEqual(packet.read_double(), x, places=6)
            self.assertEqual(tuple(packet.read_double() for _ in range(5)), (64., .5, 0., 0., 0.))
            self.assertEqual((packet.read_float(), packet.read_float(), packet.read_int()), (0., 0., 0xe0))
            await rider.send(ConfirmTeleportation.ID, encode_varint(identity))
            start = len(rider.packets)
        await self.at(3)
        await spectator.barrier()
        self.assertEqual((player.movement_epoch, self.players.velocity(player)), (epoch, (.2, .1, 0.)))
        self.assertAlmostEqual(player.position[0], 4.31, places=6)
        self.assertEqual(observer.position, (3.31, 64., .5))
        self.assertFalse(self.redstone.pistons.entities.deltas or self.redstone.queue.pending)

    async def test_honey_carries_and_slime_launches_only_tracked_same_world_bodies(self):
        self.piston(0, 'honey_block')
        self.piston(4, 'slime_block')
        pig = self.entities.create(self.world, 'pig', (2.96, 64.9375, .5))
        cow = self.entities.create(self.world, 'cow', (3.47, 64., 4.5))
        other = self.server.create_instance('other')
        distant = self.entities.create(other, 'cow', (3.47, 64., 4.5))
        static = self.entities.create(self.world, 'cow', cow.position)
        for actor in (pig, cow, distant):
            self.living.track(actor)
        self.power(0)
        self.power(4)
        await self.at(0)
        await self.at(1)
        self.assertEqual(pig.position, (3.46, 64.9375, .5))
        self.assertEqual(cow.velocity, (1., 0., 0.))
        await self.at(3)
        self.assertEqual(pig.position, (3.96, 64.9375, .5))
        self.assertGreater(cow.position[0], 4.4)
        self.assertEqual(distant.position, static.position)
        self.assertEqual(distant.position, (3.47, 64., 4.5))

    async def test_collision_clips_wall_and_shared_axis_cap(self):
        for z in range(3):
            self.piston(z)
            self.power(z)
        self.put((4, 64, 2), 'obsidian')
        straddling = self.entities.create(self.world, 'pig', (2.8, 64., 1.))
        wall = self.entities.create(self.world, 'pig', (3.48, 64., 2.5))
        self.living.track(straddling)
        self.living.track(wall)
        await self.at(0)
        await self.at(1)
        self.assertAlmostEqual(straddling.position[0], 3.31)
        self.assertAlmostEqual(wall.position[0], 4. - wall.width / 2)
        await self.at(3)
        self.assertAlmostEqual(wall.position[0], 4. - wall.width / 2)
