"""Native 26.1 frame packets, bounded placement and comparator input."""
import hashlib
import json
from pathlib import Path
import unittest
from uuid import UUID

from mcserver import CommandEvent, PlatformGenerator, PlayerEntityInteractEvent, PlayerLoginEvent, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.modules.creative import CreativeModule
from mcserver.modules.item_frames import ItemFrame, ItemFrameModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, encode_varint
from mcserver.protocol.packets.gameplay import (EntityInteract, ItemStack, PickEntity, UseItemOn, read_untrusted_slot,
                                               write_position)
from mcserver.protocol.packets.vitals import Attack
from mcserver.protocol.vectors import write_lp_vec3
from test_dust import settle
from test_visibility import NAMES, RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/item-frames-native.json').read_bytes())
FRAME_UUID = UUID('01234567-89ab-cdef-0123-456789abcdef')
WALL, CELL, COMPARATOR = (2,64,0), (3,64,0), (1,64,0)


class NativeFrameTests(unittest.TestCase):
    def test_native_spawns_bounds_metadata_rotation_and_support(self):
        server = Server()
        inventory = PlayerInventoryModule()
        server.install(inventory)
        frames = ItemFrameModule(inventory)
        server.install(frames)
        metadata = json.loads((Path(__file__).parents[1] / 'mcserver/data/item_frames.json').read_bytes())
        self.assertEqual(hashlib.sha256(frames.data.support).hexdigest(), metadata['support_sha256'])
        self.assertEqual(len(frames.data.support), (metadata['state_count'] + 3) // 4)
        cell = (-5,64,7)
        for glowing,face,box,mapped,packet in NATIVE['frames']:
            with self.subTest(glowing=glowing, face=face):
                frame = ItemFrame(91,None,cell,face,glowing,frames.data.centers[face],None,0)
                frame.uuid = FRAME_UUID
                self.assertEqual(frame.box, tuple(box))
                self.assertEqual(frames.data.box(cell, face, True), tuple(mapped))
                self.assertEqual(Connection._encode_packet(frames._spawn_packet(frame, None, None)).hex(), packet)
        frame.facing = 5
        for item,rotation,signal,packet in NATIVE['rotations']:
            stack = ItemStack(item) if item else None
            self.assertEqual(frames.data.analog(stack, rotation), signal)
            self.assertEqual(Connection._encode_packet(frames._metadata(frame, (stack, rotation))).hex(), packet)
        support = frames.data.blocks.by_name
        self.assertTrue(frames.data.supported(support['repeater'].default, 5))
        self.assertFalse(frames.data.supported(support['repeater'].default, 1))
        self.assertFalse(frames.data.supported(support['air'].default, 1))

    def test_synchronous_preparation_stages_checks_until_event_loop(self):
        server = Server()
        world = server.create_instance('lobby')
        inventory = PlayerInventoryModule()
        server.install(inventory)
        frames = ItemFrameModule(inventory)
        server.install(frames)
        world.set_block(*WALL, 1)
        frame = frames.create(world, WALL, 5)
        world.set_block(*WALL, 0)
        self.assertIn(frame, frames.queue.pending)
        self.assertIsNone(frames.queue.worker)


class FrameTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('frames', PlatformGenerator(radius=24), game_mode=0)
        self.other = self.server.create_instance('elsewhere', PlatformGenerator(radius=24), game_mode=1)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.items = ItemEntitiesModule(self.inventory, max_items=2, physics=False, auto_tick=False, clock=self.clock)
        self.frames = ItemFrameModule(self.inventory, max_frames=2, auto_tick=False, clock=self.clock)
        self.redstone = RedstoneModule(auto_tick=False, clock=self.clock)
        for service in (self.inventory, self.items, CreativeModule(inventory=self.inventory),
                        SurvivalModule(self.inventory, self.items, auto_tick=False), self.frames, self.redstone):
            self.server.install(service)
        self.addAsyncCleanup(self.server.shutdown)
        self.blocks = self.frames.data.blocks.by_name
        self.put(WALL, 'stone')
        self.put(COMPARATOR, 'comparator', facing='east')

    def put(self, pos, name, world=None, **properties):
        (self.world if world is None else world).set_block(*pos, self.blocks[name].state(**properties))

    async def listen(self):
        def choose(event):
            if event.player.username == 'Elsewhere':
                event.instance, event.game_mode = self.other, 1
            elif event.player.username == 'Creative':
                event.game_mode = 1

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(PlayerLoginEvent, choose)
        self.server.events.on(CommandEvent, barrier)
        socket = await self.server.start()
        self.port = socket.sockets[0].getsockname()[1]

    async def join(self, name):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client, next(player for world in self.server.instances.values() for player in world.players
                            if player.username == name)

    async def place(self, client, support=WALL, face=5, sequence=1):
        packet = PacketWriter().write_varint(0)
        write_position(packet, support)
        packet.write_varint(face).write_float(.5).write_float(.5).write_float(.5)
        start = len(client.packets)
        await client.send(UseItemOn.ID, packet.write_bool(False).write_bool(False).write_varint(sequence).getvalue())
        await client.until('acknowledge_player_digging', lambda body: PacketReader(body).read_varint() == sequence, start)

    async def use(self, client, frame, hand=0):
        writer = PacketWriter().write_varint(frame.entity_id).write_varint(hand)
        write_lp_vec3(writer, (0., 0., 0.))
        await client.send(EntityInteract.ID, writer.write_bool(False).getvalue())
        await client.barrier()

    async def atk(self, client, frame):
        await client.send(Attack.ID, encode_varint(frame.entity_id))
        await client.barrier()

    async def advance(self, seconds=.1):
        self.clock.now += seconds
        await settle(self, self.redstone)

    def analog(self):
        return self.redstone.diodes.output(self.world, COMPARATOR)

    def is_frame(self, body, frame):
        return PacketReader(body).read_varint() == frame.entity_id

    async def test_survival_glow_placement_offhand_rotation_comparator_and_drops(self):
        await self.listen()
        client, player = await self.join('Builder')
        inv = self.inventory.inventories[player]
        await self.inventory.set_item(player, 36, self.inventory.item('glow_item_frame', 2))
        await self.place(client)
        frame, = self.frames.frames
        self.assertEqual((frame.cell, frame.facing, frame.glowing), (CELL, 5, True))
        self.assertEqual(inv.slots[36].count, 1)
        self.assertEqual(self.world.get_block(*CELL), 0)
        spawn = PacketReader(await client.until('spawn_entity', lambda body: self.is_frame(body, frame)))
        self.assertEqual(spawn.read_varint(), frame.entity_id)
        spawn.read_uuid()
        self.assertEqual(spawn.read_varint(), self.frames.data.types[True][0])
        self.assertEqual(tuple(spawn.read_double() for _ in range(3)), CELL)
        await self.advance()
        self.assertEqual(self.analog(), 0)
        stack = self.inventory.item('diamond_pickaxe', damage=63)
        await self.inventory.set_item(player, 45, stack)
        await self.use(client, frame, hand=1)
        self.assertEqual(frame.item, stack)
        self.assertIsNone(inv.slots[45])
        await self.advance()
        self.assertEqual(self.analog(), 1)
        for turn in range(1, 9):
            await self.use(client, frame)
            await self.advance()
            self.assertEqual((frame.rotation, self.analog()), (turn % 8, turn % 8 + 1))
        await self.atk(client, frame)
        await self.advance()
        self.assertTrue(frame.alive)
        self.assertIsNone(frame.item)
        self.assertEqual(self.analog(), 0)
        self.assertEqual([entity.stack for entity in self.items.items], [stack])
        start = len(client.packets)
        await self.atk(client, frame)
        self.assertFalse(frame.alive)
        self.assertFalse(self.frames.frames)
        self.assertTrue(any(name == 'entity_destroy' and encode_varint(frame.entity_id) in body
                            for name, body in client.packets[start:]))
        self.assertEqual([entity.stack for entity in self.items.items], [stack, self.inventory.item('glow_item_frame')])

    async def test_spawn_is_chunk_acked_and_world_scoped_with_latest_item(self):
        frame = self.frames.create(self.world, WALL, 5, item=self.inventory.item('emerald'), rotation=6)
        await self.listen()
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure('Late')
        while True:
            packet_id, packet = await client.recv()
            name = NAMES[packet_id]
            if name == 'position':
                await client.send(0, encode_varint(packet.read_varint()))
            if name == 'chunk_batch_finished':
                break
        self.assertFalse(any(name == 'spawn_entity' and self.is_frame(body, frame) for name, body in client.packets))
        await self.frames.set_item(frame, self.inventory.item('diamond'), rotation=7)
        await client.ack()
        await client.until('spawn_entity', lambda body: self.is_frame(body, frame))
        meta = PacketReader(await client.until('entity_metadata', lambda body: self.is_frame(body, frame)))
        self.assertEqual(meta.read_varint(), frame.entity_id)
        self.assertEqual((meta.read_ubyte(), meta.read_varint(), meta.read_varint()), (8,12,5))
        self.assertEqual((meta.read_ubyte(), meta.read_varint()), (9,7))
        self.assertEqual(read_untrusted_slot(meta), frame.item)
        self.assertEqual((meta.read_ubyte(), meta.read_varint(), meta.read_varint()), (10,1,7))
        remote,_ = await self.join('Elsewhere')
        self.assertFalse(any(name == 'spawn_entity' and self.is_frame(body, frame) for name, body in remote.packets))
        await self.atk(remote, frame)
        await self.use(remote, frame)
        self.assertEqual(frame.rotation, 7)
        self.assertEqual(frame.item, self.inventory.item('diamond'))

    async def test_creative_pick_cancelled_use_and_duplicate_placement(self):
        await self.listen()
        client, player = await self.join('Creative')
        inv = self.inventory.inventories[player]
        plain = self.inventory.item('item_frame')
        await self.inventory.set_item(player, 36, plain)
        await self.place(client)
        await self.place(client, sequence=2)
        frame, = self.frames.frames
        self.assertEqual(inv.slots[36], plain)
        emerald = self.inventory.item('emerald')
        await self.inventory.set_item(player, 45, emerald)
        remove = self.server.events.on(PlayerEntityInteractEvent, lambda event: setattr(event, 'cancelled', True))
        await self.use(client, frame, hand=1)
        self.assertIsNone(frame.item)
        self.assertEqual(inv.slots[45], emerald)
        remove()
        await self.use(client, frame, hand=1)
        self.assertEqual(frame.item, emerald)
        self.assertEqual(inv.slots[45], emerald)
        await client.send(PickEntity.ID, PacketWriter().write_varint(frame.entity_id).write_bool(False).getvalue())
        await client.barrier()
        self.assertEqual(inv.held, emerald)
        await self.atk(client, frame)
        await self.atk(client, frame)
        self.assertFalse(frame.alive)
        self.assertFalse(self.items.items)

    async def test_support_loss_reserves_both_drops_and_retries_when_capacity_returns(self):
        frame = self.frames.create(self.world, WALL, 5, item=self.inventory.item('diamond'))
        for x in (8.,9.):
            await self.items.spawn(self.world, self.inventory.item('stick'), (x,64.,0.))
        self.put(WALL, 'air')
        self.assertEqual(await self.frames.tick(), 1)
        self.assertTrue(frame.alive)
        self.assertIn(frame, self.frames.queue.pending)
        for entity in self.items.items:
            self.items._retire(entity)
        self.clock.now += .3
        self.assertEqual(await self.frames.tick(), 1)
        self.assertFalse(frame.alive)
        self.assertFalse(self.frames.queue.pending)
        self.assertEqual([entity.stack for entity in self.items.items],
                         [self.inventory.item('item_frame'), self.inventory.item('diamond')])

    async def test_one_drop_slot_releases_contents_after_the_frame(self):
        self.items.max_items = 1
        frame = self.frames.create(self.world, WALL, 5, item=self.inventory.item('diamond'))
        self.put(WALL, 'air')
        self.assertEqual(await self.frames.tick(), 1)
        self.assertFalse(frame.alive)
        shell, = self.items.items
        self.assertEqual(shell.stack, self.inventory.item('item_frame'))
        self.assertIn(frame, self.frames.queue.pending)
        self.items._retire(shell)
        self.clock.now += .3
        self.assertEqual(await self.frames.tick(), 1)
        self.assertFalse(self.frames.queue.pending or self.frames._falling_drops)
        gem, = self.items.items
        self.assertEqual(gem.stack, self.inventory.item('diamond'))

    async def test_replace_during_interaction_preserves_the_old_hand(self):
        frame = self.frames.create(self.world, WALL, 5)
        await self.listen()
        client, player = await self.join('Builder')
        inventory = self.inventory.inventories[player]
        emerald = self.inventory.item('emerald')
        diamond = self.inventory.item('diamond')
        await self.inventory.set_item(player, 36, emerald)

        async def replace(event):
            await self.frames.set_item(event.entity, diamond, rotation=4)

        self.server.events.on(PlayerEntityInteractEvent, replace)
        await self.use(client, frame)
        self.assertEqual(frame.payload, (diamond, 4))
        self.assertEqual(inventory.held, emerald)

    async def test_comparator_direction_and_normal_signal_precedence(self):
        self.put((4,64,0), 'stone')
        wrong = self.frames.create(self.world, (4,64,0), 4, item=self.inventory.item('diamond'), rotation=7)
        await self.advance()
        self.assertEqual(self.analog(), 0)
        right = self.frames.create(self.world, WALL, 5, item=self.inventory.item('diamond'), rotation=6)
        await self.advance()
        self.assertEqual(self.analog(), 7)
        self.put(CELL, 'cake', bites=4)
        await self.advance()
        self.assertEqual(self.analog(), 7)
        self.put(CELL, 'cake', bites=0)
        await self.advance()
        self.assertEqual(self.analog(), 14)
        self.put(WALL, 'redstone_block')
        await self.advance()
        self.assertEqual(self.analog(), 15)
        self.assertTrue(right.alive and wrong.alive)
