import hashlib
import json
from pathlib import Path
import struct
import unittest

from mcserver import BlockInteractEvent, CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.game_data import game_data
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, encode_varint
from mcserver.protocol.packets.gameplay import UseItemOn, write_position
from mcserver.world.redstone import redstone_data
from test_interactions import parse_changes
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/redstone_dust_native.json').read_bytes())
CENTER = (0, 64, 0)


async def settle(test, module, limit=1500):
    for _ in range(limit):
        if not await module.tick():
            test.assertIsNone(module.queue.error)
            test.assertFalse(module.wires.pending)
            return
    test.fail('wire circuit did not settle within the test budget')


class DustReferenceTests(unittest.TestCase):
    def test_native_geometry_traits_and_wire_item(self):
        data = redstone_data()
        dust = data.dust
        self.assertEqual(NATIVE['range'], [dust.low, dust.high])
        self.assertEqual(NATIVE['basis'], [dust.dot, dust.cross])
        self.assertEqual(hashlib.sha256(dust.codes).hexdigest(), NATIVE['codes_sha256'])
        traits = struct.pack('<29873H', *(dust.traits(state) for state in range(29873)))
        self.assertEqual(hashlib.sha256(traits).hexdigest(), NATIVE['traits_sha256'])
        basic = game_data()
        self.assertEqual(dust.item, basic.item_id('redstone'))
        self.assertEqual(basic.block_for_item(dust.item), dust.dot)
        for state in range(dust.low, dust.high + 1):
            self.assertEqual(dust.power(state), dust.block.properties(state)['power'])
            self.assertEqual(basic.item_for_state(state), dust.item)

    def test_all_native_neighbor_shapes_inputs_and_six_outputs(self):
        data = redstone_data()
        dust = data.dust
        floor = data.blocks.by_name['stone'].default
        for name, cells, shape, strength, emitted in NATIVE['samples']:
            with self.subTest(case=name):
                values = {(x, y, z): state for x, y, z, state in cells}

                def read(pos):
                    return values.get(pos, floor if pos[1] == 63 else 0)

                state = read(CENTER)
                self.assertEqual(dust.shape(read, CENTER, state), shape)
                external = data.best_signal(read, CENTER, wires=False)
                self.assertEqual(dust.target(read, CENTER, external), strength)
                self.assertEqual(dust.emitted(shape), (tuple(emitted), tuple(emitted)))


class DustWorldTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('wire', PlatformGenerator(radius=64))
        self.data = redstone_data()
        self.dust = self.data.dust
        self.power = self.data.blocks.by_name['redstone_block'].default

    async def asyncTearDown(self):
        await self.server.shutdown()

    def install(self, **options):
        self.module = RedstoneModule(auto_tick=False, **options)
        return self.server.install(self.module)

    async def test_native_circuits_across_chunk_boundaries_and_source_removal(self):
        self.install()
        for layout, phases in NATIVE['circuits']:
            world = self.server.create_instance(layout, PlatformGenerator(radius=64))
            for index, (edits, wires, taps) in enumerate(phases):
                with self.subTest(layout=layout, phase=index):
                    world.set_blocks((x,y,z,state,False) for x,y,z,state in edits)
                    await settle(self, self.module)
                    for x, y, z, expected in wires:
                        self.assertEqual(world.get_block(x,y,z), expected, (x,y,z))
                    for x, y, z, expected in taps:
                        actual = self.data.best_signal(lambda pos: world.get_block(*pos), (x,y,z))
                        self.assertEqual(actual, expected, (x,y,z))
        self.assertIsNone(self.module.queue.worker)

    async def test_weighted_plate_provides_analog_power_and_conductor_cannot_feed_wire_back(self):
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        clock = Clock()
        items = ItemEntitiesModule(inventory, auto_tick=False, physics=False, clock=clock)
        self.server.install(items)
        self.install(items=items, clock=clock)
        plate = self.data.blocks.by_name['light_weighted_pressure_plate'].default
        self.world.set_block(0,64,0,plate)
        for x in range(1,9):
            self.world.set_block(x,64,0,self.dust.cross)
        await settle(self, self.module)
        drops = [await items.spawn(self.world, inventory.item('stone'), (.5,64.,.5)) for _ in range(5)]
        await settle(self, self.module)
        self.assertEqual([self.dust.power(self.world.get_block(x,64,0)) for x in range(1,9)],
                         [5,4,3,2,1,0,0,0])
        for drop in drops:
            await items.remove(drop)
        clock.advance(.51)
        await settle(self, self.module)
        self.assertTrue(all(self.dust.power(self.world.get_block(x,64,0)) == 0 for x in range(1,9)))

    async def test_generated_wire_adoption_chunk_reset_and_world_removal(self):
        dust = self.dust

        class Track(PlatformGenerator):
            def get_block(self, x, y, z, encoder):
                return dust.cross if y == 64 and z == 0 and 13 <= x <= 20 else super().get_block(x,y,z,encoder)

            def generate(self, cx, cz, encoder):
                chunk = super().generate(cx, cz, encoder)
                if cz == 0 and cx in (0, 1):
                    for x in range(max(13,cx*16), min(20,cx*16+15)+1):
                        chunk.set_block(x&15,64,0,dust.cross)
                return chunk

        self.install()
        wire_world = self.server.create_instance('generated', Track(64))
        wire_world.set_block(12,64,0,self.power)
        await settle(self, self.module)
        self.assertEqual(dust.power(wire_world.get_block(20,64,0)), 8)
        wire_world.reset_blocks(0, 0)
        await settle(self, self.module)
        self.assertEqual(dust.power(wire_world.get_block(16,64,0)), 0)
        wire_world.set_block(12,64,0,self.power)
        self.server.remove_instance(wire_world)
        await settle(self, self.module)
        self.assertFalse(any(key[0] is wire_world for key in self.module.wires.members))

    async def test_full_timer_queue_still_drains_one_bounded_wire_batch(self):
        handle = self.install(max_wire_sections=1, max_pending=1)
        timer = self.module.queue.reserve((self.world, (0,90,0), 1))
        try:
            self.world.set_block(0,64,0,self.power)
            for x in range(1,16):
                self.world.set_block(x,64,0,self.dust.cross)
            await settle(self, self.module)
            self.assertEqual(self.dust.power(self.world.get_block(15,64,0)), 1)
            self.assertEqual(len(self.module.wires.members), 1)
            self.world.set_block(0,64,0,0)
            await settle(self, self.module)
            self.assertEqual(self.dust.power(self.world.get_block(1,64,0)), 0)
        finally:
            timer.abort()
        await handle.aclose()
        self.assertFalse(self.module.queue.slots or self.module.wires.members)

    async def test_support_loss_retries_a_full_drop_pool_once(self):
        clock = Clock()
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        items = ItemEntitiesModule(inventory, max_items=1, physics=False, auto_tick=False)
        self.server.install(items)
        self.install(items=items, clock=clock)
        occupied = await items.spawn(self.world, inventory.item('stone'), (10.,64.,10.))
        self.world.set_block(*CENTER, self.dust.cross)
        await settle(self, self.module)
        self.world.set_block(0,63,0,0)
        await self.module.tick()
        self.assertIn('MemoryError', self.module.queue.error)
        self.assertTrue(self.dust.contains(self.world.get_block(*CENTER)))
        await items.remove(occupied)
        self.module.queue.resume()
        # A failed deadline is retained briefly before the explicit retry.
        clock.advance(.06)
        await settle(self, self.module)
        self.assertEqual(self.world.get_block(*CENTER), 0)
        dropped, = items._items.values()
        self.assertEqual((dropped.stack.item_id, dropped.stack.count), (self.dust.item, 1))
        self.assertFalse(self.module.wires.members)

    async def test_atomic_move_releases_old_section_before_adopting_new_wire(self):
        self.install(max_wire_sections=1)
        self.world.set_block(*CENTER, self.dust.cross)
        await settle(self, self.module)
        self.world.set_blocks(((16, 64, 0, self.dust.cross, False),
                               (0, 64, 0, 0, False), (17, 64, 0, self.power, False)))
        await settle(self, self.module)
        self.assertEqual(self.dust.power(self.world.get_block(16, 64, 0)), 15)
        self.assertEqual(len(self.module.wires.members), 1)
        self.assertFalse(self.module.wires.reshape)


class DustTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world = self.server.create_instance('dust', PlatformGenerator(radius=32), game_mode=0)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        items = ItemEntitiesModule(self.inventory, auto_tick=False, physics=False, clock=self.clock)
        self.server.install(items)
        self.server.install(SurvivalModule(self.inventory, items, auto_tick=False, clock=self.clock))
        self.server.install(CreativeModule(inventory=self.inventory))
        self.module = RedstoneModule(items=items, auto_tick=False, clock=self.clock, max_wire_sections=1)
        self.server.install(self.module)
        self.data = self.module.data
        self.dust = self.data.dust
        self.server.events.on(PlayerLoginEvent, lambda e: setattr(e,'game_mode', 1 if e.player.username=='Builder' else 0))

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier)
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]
        self.clients, self.sequence = [], 0

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()

    async def login(self, name):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client, next(player for player in self.world.players if player.username == name)

    async def use(self, client, pos, face=1):
        self.sequence += 1
        start = len(client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer,pos)
        writer.write_varint(face).write_float(.5).write_float(1.).write_float(.5)
        writer.write_bool(False).write_bool(False).write_varint(self.sequence)
        await client.send(UseItemOn.ID, writer.getvalue())
        await client.until('acknowledge_player_digging', lambda b: PacketReader(b).read_varint()==self.sequence, start)
        return parse_changes(client.packets[start:])

    async def test_survival_placement_veto_count_line_and_viewer_updates(self):
        owner, player = await self.login('Miner')
        viewer, _ = await self.login('Viewer')
        await self.inventory.set_item(player,36,self.inventory.item('redstone',3))
        await owner.barrier()
        self.world.set_block(0,64,1,self.data.blocks.by_name['redstone_block'].default)
        lamp = (4,64,1)
        self.world.set_block(*lamp,self.data.lamp_off)
        remove = self.server.events.on(BlockInteractEvent,lambda e:setattr(e,'cancelled',True))
        await self.use(owner,(1,63,1))
        remove()
        self.assertEqual(self.inventory.inventories[player].held.count,3)
        self.assertEqual(self.world.get_block(1,64,1),0)
        start = len(viewer.packets)
        for x in range(1,4):
            await self.use(owner,(x,63,1))
        await settle(self, self.module)
        await viewer.barrier()
        self.assertIsNone(self.inventory.inventories[player].held)
        changes = parse_changes(viewer.packets[start:])
        self.assertEqual([self.dust.power(changes[x,64,1]) for x in range(1,4)], [15,14,13])
        self.assertEqual(changes[lamp], self.data.lamp_on)

    async def test_creative_dot_cross_replicates_direction_and_lamp_delay(self):
        pos, lamp = (2,64,0), (3,64,0)
        self.world.set_block(2,63,0,self.data.blocks.by_name['redstone_block'].default)
        self.world.set_block(*lamp,self.data.lamp_off)
        client, player = await self.login('Builder')
        await self.inventory.set_item(player,36,self.inventory.item('redstone'))
        await client.barrier()
        await self.use(client,(2,63,0))
        await settle(self, self.module)
        cross = self.dust.with_power(self.dust.cross,15)
        dot = self.dust.with_power(self.dust.dot,15)
        self.assertEqual(self.world.get_block(*pos), cross)
        self.assertEqual(self.world.get_block(*lamp), self.data.lamp_on)
        await self.inventory.set_item(player,36,None)
        await client.barrier()
        self.assertEqual((await self.use(client,pos))[pos], dot)
        await settle(self, self.module)
        self.clock.advance(.21)
        await settle(self, self.module)
        self.assertEqual(self.world.get_block(*lamp), self.data.lamp_off)
        self.assertEqual((await self.use(client,pos))[pos], cross)
        await settle(self, self.module)
        self.assertEqual(self.world.get_block(*lamp), self.data.lamp_on)

    async def test_full_section_budget_rejects_survival_placement_before_consumption(self):
        self.world.set_block(16,64,0,self.dust.cross)
        await settle(self, self.module)
        client, player = await self.login('Miner')
        await self.inventory.set_item(player,36,self.inventory.item('redstone',2))
        await client.barrier()
        await self.use(client,(2,63,0))
        self.assertEqual(self.inventory.inventories[player].held.count,2)
        self.assertEqual(self.world.get_block(2,64,0),0)
        self.world.set_block(16,64,0,0)
        await self.use(client,(2,63,0))
        self.assertEqual(self.inventory.inventories[player].held.count,1)
        self.assertEqual(self.world.get_block(2,64,0),self.dust.cross)

    async def test_in_flight_chunk_receives_only_final_circuit_after_ack(self):
        source, lamp = (0, 64, 1), (4, 64, 1)
        wires = [(x, 64, 1) for x in range(1, 4)]
        power = self.data.blocks.by_name['redstone_block'].default
        self.world.set_blocks([(*source, power, False), (*lamp, self.data.lamp_off, False)]
                              + [(*pos, self.dust.cross, False) for pos in wires])
        await settle(self, self.module)
        self.assertEqual([self.dust.power(self.world.get_block(*pos)) for pos in wires], [15, 14, 13])
        self.assertEqual(self.world.get_block(*lamp), self.data.lamp_on)

        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure('Miner')
        position = PacketReader(await client.until('position'))
        await client.send(0, encode_varint(position.read_varint()))
        await client.until('chunk_batch_finished')
        player, = self.world.players
        self.assertFalse(player.has_chunk(0, 0))
        self.assertTrue(any(name == 'map_chunk' and body[:8] == bytes(8) for name, body in client.packets))
        start = len(client.packets)
        for state in (0, power, 0):
            self.world.set_block(*source, state)
            await settle(self, self.module)
        self.clock.advance(.21)
        await settle(self, self.module)
        await client.barrier()
        self.assertFalse(parse_changes(client.packets[start:]))

        await client.ack()
        await client.until('multi_block_change', start=start)
        await client.barrier()
        self.assertTrue(player.has_chunk(0, 0))
        changes = [parse_changes([packet]) for packet in client.packets[start:]]
        for pos in [*wires, lamp]:
            self.assertEqual([group[pos] for group in changes if pos in group], [self.world.get_block(*pos)])
        self.assertEqual([self.dust.power(self.world.get_block(*pos)) for pos in wires], [0, 0, 0])
        self.assertEqual(self.world.get_block(*lamp), self.data.lamp_off)
