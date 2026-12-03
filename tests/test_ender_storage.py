"""Native 26.1 chest records and personal storage over real loopback TCP."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import (ChunkBlocks, CommandEvent, ContainerClickEvent, PlayerLoginEvent,
                      PlatformGenerator, Server, ServerConfig)
from mcserver.connection import Connection
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import BlockInteractionRules
from mcserver.modules.containers import ContainerModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.statistics import StatisticsModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol import nbt
from mcserver.protocol.buffer import PacketReader, PacketWriter, encode_varint
from mcserver.protocol.packets.block_events import BlockAction
from mcserver.protocol.packets.gameplay import (CloseContainer, ContainerClick, OpenScreen,
                                               PlayerDigging, UseItemOn, write_position)
from mcserver.protocol.packets.play import ChunkBatchReceived
from mcserver.protocol.packets.signs import BlockEntityData
from mcserver.world.chests import chest_entity_kinds, ender_chest_data
from test_containers import contents
from test_double_chests import lids
from test_visibility import RecordingClient
from test_vitals import Clock
from tools.fake_client import skip_network_nbt


NATIVE = json.loads((Path(__file__).parent / 'data/ender_chests_native.json').read_bytes())
CHEST = (2, 64, 0)
SECOND = (3, 64, 0)


def chunk_rows(body):
    reader = PacketReader(body)
    cx, cz = reader.read_int(), reader.read_int()
    for _ in range(reader.read_varint()):
        reader.read_varint()
        reader.read_bytes(reader.read_varint() * 8)
    reader.read_byte_array()
    rows = {}
    for _ in range(reader.read_varint()):
        packed, y, kind = reader.read_ubyte(), reader.read_short(), reader.read_varint()
        begin = reader.pos
        skip_network_nbt(reader)
        rows[(cx * 16 + (packed >> 4), y, cz * 16 + (packed & 15))] = kind, body[begin:reader.pos]
    return cx, cz, rows


class EnderNativeTests(unittest.TestCase):
    def test_native_lid_menu_and_empty_chunk_rows(self):
        data = ender_chest_data()
        for count, packed in zip(NATIVE['counts'], NATIVE['lids']):
            packet = BlockAction((15, 64, -1), data['lid_event'], count, data['ender_block_id'])
            self.assertEqual(Connection._encode_packet(packet).hex(), packed)
        title = nbt.translated_component(data['title'])
        self.assertEqual(Connection._encode_packet(OpenScreen(3, 2, title)).hex(), NATIVE['screen'])
        self.assertEqual(NATIVE['size'], 27)
        for name, row in NATIVE['rows'].items():
            state = interaction_data().by_name[name].default
            kind = chest_entity_kinds()[state]
            self.assertEqual(kind, row['type_id'])
            writer = PacketWriter()
            BlockEntityData((15, 64, -1), kind, b'\0').write_chunk_row(writer)
            self.assertEqual(writer.getvalue().hex(), row['row_hex'])

    def test_palettes_skip_nonmatching_terrain_and_read_wet_direct_and_single_states(self):
        world = Server().create_instance('native')
        encoder = world.encoder
        blocks = ChunkBlocks(encoder.min_y, encoder.height)
        trap = interaction_data().by_name['trapped_chest'].default
        chest = interaction_data().by_name['ender_chest'].state(waterlogged=True)
        blocks.fill_section(0, 1)
        blocks.fill_section(1, trap)
        for index in range(1, 263):
            blocks.set_block(index & 15, encoder.min_y + 32 + (index >> 8), (index >> 4) & 15, index)
        blocks.set_block(7, encoder.min_y + 35, 3, chest, fluid=True)
        blocks.set_block(15, encoder.min_y + 49, 15, chest, fluid=True)
        encoded = encoder.encode_chunk(blocks)
        rows = list(encoder.select_blocks(encoded, chest_entity_kinds()))
        self.assertEqual(len(rows), 4098)
        self.assertEqual(rows[0], (0, encoder.min_y + 16, 0, 2))
        self.assertEqual(rows[-2:], [(7, encoder.min_y + 35, 3, 3), (15, encoder.min_y + 49, 15, 3)])
        self.assertEqual(list(encoder.select_blocks(encoder.empty_data, chest_entity_kinds())), [])
        self.assertEqual(encoder.decode_chunk(encoded).get_block(7, encoder.min_y + 35, 3), chest)

    def test_placement_and_conductor_matrix(self):
        server = Server()
        world = server.create_instance('placement')
        rules = BlockInteractionRules()
        block = rules.data.by_name['ender_chest']
        angles = {'south': 0, 'west': 90, 'north': 180, 'east': -90}
        for look, face, target, expected in NATIVE['placement']:
            world.set_block(*CHEST, target, fluid=rules.data.block(target).name in ('water', 'lava'))
            plan = rules.place(world, CHEST, face, (.5, .5, .5), angles[look], 0, block.default)
            self.assertEqual(plan.changes, {CHEST: expected})
        for cover, blocked in NATIVE['obstructed']:
            world.set_block(CHEST[0], CHEST[1] + 1, CHEST[2], cover)
            self.assertEqual(ContainerModule._obstructed(world, CHEST), blocked)


class EnderTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=3))
        self.world = self.server.create_instance('lobby', PlatformGenerator(radius=48), game_mode=0)
        self.other = self.server.create_instance('nether_spawn', PlatformGenerator(radius=48),
                                                 dimension='minecraft:the_nether', game_mode=0)
        self.server.default_instance = self.world
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False, physics=False)
        self.server.install(self.items)
        self.clock = Clock()
        self.survival = SurvivalModule(self.inventory, self.items, auto_tick=False, clock=self.clock)
        self.server.install(self.survival)
        self.stats = StatisticsModule()
        self.server.install(self.stats)
        self.module = ContainerModule(self.inventory)
        self.handle = self.server.install(self.module)
        self.chest = self.module.data.by_name['ender_chest'].default
        self.chest_id = ender_chest_data()['ender_block_id']
        self.clients = []
        self.selected = {}
        self.sequence = 0
        self.world.set_block(*CHEST, self.chest)
        self.world.set_block(*SECOND, self.chest)
        self.other.set_block(*CHEST, self.chest)

        def login(event):
            if event.player.username in self.selected:
                event.instance = self.selected[event.player.username]

        self.server.events.on(PlayerLoginEvent, login)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.module._sessions or self.module._ender_spots or self.module._ender_profiles)
        self.assertEqual(self.module._ender_bytes, 0)
        self.assertFalse(self.server._tasks or self.server.connections)

    async def login(self, name, *, ack=True):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        selected = self.selected.get(name, self.world)
        if ack:
            await client.load(sections=selected.encoder.section_count)
            await client.barrier()
        else:
            reader = PacketReader(await client.until('position'))
            await client.send(0, encode_varint(reader.read_varint()))
            await client.until('chunk_batch_finished')
        player = next(player for player in selected.players if player.username == name)
        return client, player

    async def acked(self, client, packet, writer):
        self.sequence += 1
        start = len(client.packets)
        await client.send(packet.ID, writer.write_varint(self.sequence).getvalue())
        await client.until('acknowledge_player_digging', lambda body: PacketReader(body).read_varint() == self.sequence,
                           start)
        return start

    async def use(self, client, position=CHEST):
        writer = PacketWriter().write_varint(0)
        write_position(writer, position)
        writer.write_varint(2).write_float(.5).write_float(.5).write_float(.5).write_bool(False).write_bool(False)
        return await self.acked(client, UseItemOn, writer)

    async def menu(self, client, position=CHEST):
        start = await self.use(client, position)
        open_body = await client.until('open_window', start=start)
        reader = PacketReader(open_body)
        window = reader.read_varint()
        self.assertEqual(reader.read_varint(), 2)
        native = PacketReader(bytes.fromhex(NATIVE['screen']))
        for _ in range(3):
            native.read_varint()
        self.assertEqual(reader.read_rest(), native.read_rest())
        current = contents(await client.until('window_items', lambda body: PacketReader(body).read_varint() == window,
                                              start))
        self.assertEqual(len(current[2]), 63)
        return current

    async def quick_move(self, client, menu, slot):
        writer = PacketWriter().write_varint(menu[0]).write_varint(menu[1])
        writer.write_short(slot).write_byte(0).write_varint(1).write_varint(0).write_bool(False)
        await client.send(ContainerClick.ID, writer.getvalue())
        await client.barrier()

    async def close_menu(self, client, menu):
        await client.send(CloseContainer.ID, encode_varint(menu[0]))
        await client.barrier()

    async def mine(self, client, player, position):
        for status in (0, 2):
            writer = PacketWriter().write_varint(status)
            write_position(writer, position)
            await self.acked(client, PlayerDigging, writer.write_byte(1))
            if status == 0:
                self.clock.advance(self.survival.miners[player].duration + .05)
        await client.barrier()

    async def test_private_profiles_share_lid_and_survive_rejoin_to_another_dimension(self):
        alice, a = await self.login('Alice')
        bob, b = await self.login('Bob')
        kept = self.inventory.item('diamond', 3)
        await self.inventory.set_item(a, 36, kept)
        first = await self.menu(alice)
        second = await self.menu(bob)
        await alice.barrier()
        await bob.barrier()
        self.assertEqual(lids(alice)[-2:], [(CHEST, 1, 1, self.chest_id), (CHEST, 1, 2, self.chest_id)])
        self.assertEqual(self.stats.value(a, 'custom', NATIVE['statistic']), 1)
        self.assertEqual(self.stats.value(b, 'custom', NATIVE['statistic']), 1)
        self.assertFalse(await self.module.open(b, self.module._sessions[a].container))
        start = len(bob.packets)
        await self.quick_move(alice, first, 54)
        await bob.barrier()
        self.assertFalse(any(name == 'window_items' for name, _ in bob.packets[start:]))
        self.assertEqual(self.module.ender_items(a.uuid)[0], kept)
        self.assertEqual(self.module.ender_items(b.uuid), second[2][:27])
        await self.close_menu(bob, second)
        self.assertNotIn(b.uuid, self.module._ender_profiles)
        await alice.barrier()
        self.assertEqual(lids(alice)[-1], (CHEST, 1, 1, self.chest_id))
        await alice.close()
        async with asyncio.timeout(2):
            while a.connection.id in self.server.connections:
                await asyncio.sleep(.01)
        self.selected['Alice'] = self.other
        new, player = await self.login('Alice')
        restored = await self.menu(new)
        self.assertEqual(player.uuid, a.uuid)
        self.assertEqual(restored[2][:27], (kept,) + (None,) * 26)

    async def test_lit_chunk_has_no_items_and_late_ack_gets_current_open_count(self):
        self.server.install(LightingModule(self.world))
        alice, player = await self.login('Alice')
        await self.inventory.set_item(player, 36, self.inventory.item('diamond', 3))
        menu = await self.menu(alice)
        await self.quick_move(alice, menu, 54)
        late, _ = await self.login('Late', ack=False)
        self.assertFalse(lids(late))
        chunk = next(rows for name, payload in late.packets if name == 'map_chunk'
                     for cx, cz, rows in (chunk_rows(payload),) if (cx, cz) == (0, 0))
        self.assertEqual(chunk, {CHEST: (3, b'\0'), SECOND: (3, b'\0')})
        await late.send(ChunkBatchReceived.ID, PacketWriter().write_float(20.).getvalue())
        await late.until('block_action', lambda body: body[-2:] == encode_varint(self.chest_id))
        self.assertIn((CHEST, 1, 1, self.chest_id), lids(late))
        sounds = [body for name, body in alice.packets if name == 'sound_effect']
        self.assertTrue(any(b'minecraft:block.ender_chest.open' in sound for sound in sounds))

    async def test_profile_and_payload_budgets_release_empty_records_without_losing_items(self):
        self.module.max_ender_profiles = 1
        self.module.max_ender_bytes = 1
        a, player = await self.login('Alice')
        b, _ = await self.login('Bob')
        stack = self.inventory.item('stone', 4)
        await self.inventory.set_item(player, 36, stack)
        first = await self.menu(a)
        start = await self.use(b)
        self.assertFalse(any(name == 'open_window' for name, _ in b.packets[start:]))
        await self.quick_move(a, first, 54)
        self.assertFalse(any(self.module.ender_items(player.uuid)))
        self.assertEqual(self.module._ender_bytes, 0)
        self.assertEqual(self.inventory.inventories[player].held, stack)
        await self.close_menu(a, first)
        self.assertFalse(self.module._ender_profiles)
        await self.menu(b)

    async def test_replaced_anchor_rejects_an_inflight_click_and_closes_the_old_window(self):
        client, player = await self.login('Alice')
        stack = self.inventory.item('diamond', 3)
        await self.inventory.set_item(player, 36, stack)
        menu = await self.menu(client)

        async def replace(_):
            await asyncio.sleep(0)
            self.world.set_block(*CHEST, 0)
            self.world.set_block(*CHEST, self.chest)

        unsubscribe = self.server.events.on(ContainerClickEvent, replace)
        begin = len(client.packets)
        await self.quick_move(client, menu, 54)
        unsubscribe()
        await client.until('close_window', start=begin)
        self.assertNotIn(player, self.module._sessions)
        self.assertEqual(self.inventory.inventories[player].held, stack)
        self.assertFalse(any(self.module.ender_items(player.uuid)))
        self.assertFalse(self.module._lid_chunks)
        await self.menu(client)

    async def test_conductive_cover_blocks_open_and_walking_out_of_range_closes(self):
        cover = CHEST[0], CHEST[1] + 1, CHEST[2]
        self.world.set_block(*cover, self.module.data.by_name['stone'].default)
        client, player = await self.login('Alice')
        first = await self.use(client)
        self.assertFalse(any(name == 'open_window' for name, _ in client.packets[first:]))
        self.assertFalse(self.module._ender_profiles)
        self.world.set_block(*cover, self.module.data.by_name['glass'].default)
        await self.menu(client)
        await player.teleport(9.5, 64., .5)
        self.assertIn(player, self.module._sessions)
        await player.teleport(12., 64., .5)
        await client.until('close_window')
        self.assertNotIn(player, self.module._sessions)
        self.assertFalse(self.module._ender_profiles or self.module._lid_chunks)
        self.assertIsNone(self.module._ender_commit_watch)

    async def test_silk_pick_and_ordinary_pick_drop_the_block_loot_only(self):
        client, player = await self.login('Alice')
        miner, other = await self.login('Miner')
        kept = self.inventory.item('diamond', 4)
        await self.inventory.set_item(player, 36, kept)
        menu = await self.menu(client)
        await self.quick_move(client, menu, 54)
        await self.inventory.set_item(other, 36, self.inventory.item('diamond_pickaxe'))
        await self.mine(miner, other, CHEST)
        await client.until('close_window')
        self.assertEqual(tuple(e.stack for e in self.items.items), (self.inventory.item('obsidian', 8),))
        self.assertEqual(self.module.ender_items(player.uuid)[0], kept)
        second = await self.menu(client, SECOND)
        self.assertEqual(second[2][0], kept)
        await self.inventory.set_item(other, 36, self.inventory.item('diamond_pickaxe', enchantments={'silk_touch': 1}))
        await self.mine(miner, other, SECOND)
        self.assertEqual(self.items.items[-1].stack, self.inventory.item('ender_chest'))
        self.assertEqual(self.module.ender_items(player.uuid)[0], kept)
