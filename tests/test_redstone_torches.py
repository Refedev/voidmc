"""Native torch states, circuit timers and TCP burnout/placement behavior."""
import hashlib
import json
from pathlib import Path
import unittest

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.redstone_torches import TRANSITION
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import LevelEvent, UseItemOn, read_position, write_position
from mcserver.world.light_data import light_data
from mcserver.world.redstone import redstone_data
from test_dust import settle
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/redstone-torches-native.json').read_bytes())
TORCH = (3, 64, -2)
FLOOR = (3, 63, -2)
WALL = (2, 64, -2)


class NativeTorchTests(unittest.TestCase):
    def test_native_signals_emission_timing_and_packet(self):
        redstone = redstone_data()
        torches = redstone.torches
        self.assertEqual((torches.window, torches.maximum, torches.restart),
                         tuple(NATIVE[name] for name in ('window', 'maximum', 'restart')))
        native_support = ('down', 'up', 'north', 'south', 'west', 'east')
        light = light_data()
        for state, support, lit, weak, strong, emission, toggled in NATIVE['states']:
            variant = torches.states[state]
            self.assertEqual((variant.support, variant.lit, variant.toggled), (native_support.index(support), lit, toggled))
            self.assertEqual(redstone.emitted(state), (tuple(weak), tuple(strong)))
            self.assertEqual(light.properties[state] >> 4, emission)
            self.assertTrue(redstone.is_device(state))
        event, packet = NATIVE['burnout']
        writer = PacketWriter().write_varint(LevelEvent.ID)
        LevelEvent(torches.burnout_event, TORCH, 0).write(writer)
        self.assertEqual(torches.burnout_event, event)
        self.assertEqual(writer.getvalue().hex(), packet)

    def test_all_native_support_masks_survive_packing(self):
        data = redstone_data()
        metadata = json.loads((Path(__file__).parents[1] / 'mcserver/data/redstone_torches.json').read_bytes())
        values = bytes(data.torches.support_mask(state) for state in range(len(data.blocks.state_blocks)))
        self.assertEqual(hashlib.sha256(values).hexdigest(), metadata['native_sha256'])
        self.assertTrue(data.torches.supported_by(data.blocks.by_name['oak_fence'].default, 0))
        self.assertFalse(data.torches.supported_by(data.blocks.by_name['oak_fence'].default, 4))


class TorchCircuitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('torch', PlatformGenerator(radius=64), game_mode=1)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.items = ItemEntitiesModule(self.inventory, physics=False, auto_tick=False, clock=self.clock)
        self.redstone = RedstoneModule(items=self.items, auto_tick=False, clock=self.clock)
        for module in (self.inventory, self.items, CreativeModule(inventory=self.inventory),
                       SurvivalModule(self.inventory, self.items, auto_tick=False), self.redstone):
            self.server.install(module)
        self.data = self.redstone.data.blocks
        self.addAsyncCleanup(self.shutdown)

    async def shutdown(self):
        await self.server.shutdown()
        self.assertFalse(self.redstone.queue.pending or self.redstone.torches.recent)

    def put(self, pos, name, **properties):
        self.world.set_block(*pos, self.data.by_name[name].state(**properties))

    def lit(self, pos=TORCH):
        return self.data.properties(self.world.get_block(*pos))['lit']

    async def at(self, tick):
        self.clock.now = self.redstone._tick_origin + tick / 20
        await settle(self, self.redstone)

    async def listen(self):
        async def command(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, command)
        socket = await self.server.start()
        self.port = socket.sockets[0].getsockname()[1]

    async def join(self, name='Builder'):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client

    async def use(self, client, where, face, sequence):
        start = len(client.packets)
        packet = PacketWriter().write_varint(0)
        write_position(packet, where)
        packet.write_varint(face).write_float(.5).write_float(.5).write_float(.5)
        await client.send(UseItemOn.ID, packet.write_bool(False).write_bool(False).write_varint(sequence).getvalue())
        await client.until('acknowledge_player_digging', lambda body: PacketReader(body).read_varint() == sequence, start)

    async def test_floor_torch_powers_through_the_block_above_and_filters_short_edges(self):
        above, lamp = (3, 65, -2), (3, 66, -2)
        self.put(above, 'stone')
        self.put(lamp, 'redstone_lamp')
        self.put(TORCH, 'redstone_torch')
        await self.at(0)
        self.assertEqual(self.world.get_block(*lamp), self.redstone.data.lamp_on)
        self.put(FLOOR, 'redstone_block')
        self.put(FLOOR, 'stone')
        await self.at(2)
        self.assertTrue(self.lit())
        self.assertFalse(self.redstone.torches.recent)
        self.put(FLOOR, 'redstone_block')
        await self.at(3)
        self.assertTrue(self.lit())
        await self.at(4)
        self.assertFalse(self.lit())
        self.assertEqual(self.redstone.torches.recent[self.world, TORCH], (4,))
        await self.at(8.001)
        self.assertEqual(self.world.get_block(*lamp), self.redstone.data.lamp_off)

    async def test_wall_torch_samples_its_attachment_across_a_chunk_boundary(self):
        torch, support = (16, 64, 0), (15, 64, 0)
        direct_source = (15, 64, -1)
        self.put(support, 'stone')
        self.put(torch, 'redstone_wall_torch', facing='east')
        self.put((16, 63, 0), 'redstone_block')
        await self.at(2)
        self.assertTrue(self.lit(torch))
        self.put(direct_source, 'lever', face='wall', facing='north', powered=True)
        await self.at(4)
        self.assertFalse(self.lit(torch))
        self.put(direct_source, 'lever', face='wall', facing='north', powered=False)
        await self.at(6)
        self.assertTrue(self.lit(torch))
        self.put(support, 'air')
        await self.at(6)
        self.assertEqual(self.world.get_block(*torch), 0)
        self.assertEqual([item.stack for item in self.items.items], [self.inventory.item('redstone_torch')])

    async def trace(self, native, support, origin):
        states, schedule, events = native
        edges = [tick for tick, lit in states if not lit]
        for tick in edges:
            await self.at(origin + tick - 2)
            self.put(support, 'redstone_block')
            await self.at(origin + tick - 1)
            self.assertTrue(self.lit())
            await self.at(origin + tick)
            self.assertFalse(self.lit())
            self.put(support, 'stone')
            if tick != edges[-1]:
                await self.at(origin + tick + 2)
                self.assertTrue(self.lit())
        due, _ = self.redstone.queue.pending[self.world, TORCH, TRANSITION]
        delay = self.redstone.data.torches.restart if events else schedule[-1]
        self.assertAlmostEqual(due, self.redstone._tick_origin + (origin + edges[-1] + delay) / 20)
        await self.at(origin + edges[-1] + delay - 1)
        self.assertFalse(self.lit())
        await self.at(origin + edges[-1] + delay)
        self.assertTrue(self.lit())

    async def test_burnout_window_includes_the_sixtieth_tick_but_expires_after_it(self):
        first = self.world
        for index, name in enumerate(('inclusive', 'expired')):
            with self.subTest(case=name):
                self.world = self.server.create_instance(name, PlatformGenerator(radius=64))
                self.put(WALL, 'stone')
                self.put(TORCH, 'redstone_wall_torch', facing='east')
                await self.trace(NATIVE[name], WALL, index * 300)
                self.server.remove_instance(self.world)
                self.assertFalse(any(world is self.world for world, _ in self.redstone.torches.recent))
        self.world = first

    async def test_burnout_effect_reaches_tcp_viewers_once_and_relights(self):
        self.put(TORCH, 'redstone_torch')
        await self.listen()
        viewer = await self.join('Viewer')
        start = len(viewer.packets)
        await self.trace(NATIVE['fast'], FLOOR, 0)
        await viewer.barrier()
        payloads = [body for name, body in viewer.packets[start:] if name == 'world_event']
        self.assertEqual(len(payloads), 1)
        marker = PacketReader(payloads[0])
        self.assertEqual((marker.read_int(), read_position(marker), marker.read_int(), marker.read_bool()),
                         (NATIVE['burnout'][0], TORCH, 0, False))
        self.assertFalse(self.redstone.torches.recent or self.redstone.queue.pending)

    async def test_tcp_places_on_a_fence_top_and_wall_using_one_item_type(self):
        fence, stone = (1, 64, 0), (2, 64, 1)
        standing, wall = (1, 65, 0), (3, 64, 1)
        self.put(fence, 'oak_fence')
        self.put(stone, 'stone')
        await self.listen()
        actor = await self.join()
        player, = self.world.players
        await self.inventory.set_item(player, 36, self.inventory.item('redstone_torch'))
        await self.use(actor, fence, 1, 1)
        stand = self.world.get_block(*standing)
        self.assertEqual(self.data.block(stand).name, 'redstone_torch')
        await self.use(actor, stone, 5, 2)
        hanging = self.world.get_block(*wall)
        self.assertEqual(self.data.block(hanging).name, 'redstone_wall_torch')
        self.assertEqual(self.data.properties(hanging)['facing'], 'east')
        self.put(stone, 'redstone_block')
        self.put(fence, 'air')
        await self.at(2)
        await actor.barrier()
        self.assertFalse(self.lit(wall))
        self.assertEqual(self.world.get_block(*standing), 0)
