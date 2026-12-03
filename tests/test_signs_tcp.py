"""Real TCP sign interactions and chunk block entity frames."""
import unittest

from mcserver import (BlockInteractEvent, BlockPlaceEvent, BlocksChangedEvent, CommandEvent,
                      PlayerLoginEvent, PlatformGenerator, Server, ServerConfig)
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_interaction import broadcast_changes
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.signs import SignsModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, encode_varint
from mcserver.protocol.packets.gameplay import UseItemOn, read_position, write_position
from mcserver.protocol.packets.play import SetPlayerPosition
from mcserver.protocol.packets.signs import UpdateSign
from mcserver.world.signs import EMPTY_LINES, EMPTY_SIGN, EMPTY_SIGN_TAG
from test_interactions import parse_changes
from test_visibility import RecordingClient
from test_worldgen_tcp import section_data
from tools.fake_client import parse_chunk, skip_network_nbt


SIGN = (2, 64, 1)


def tag_rows(body):
    read = PacketReader(body)
    cx, cz = read.read_int(), read.read_int()
    for _ in range(read.read_varint()):
        read.read_varint()
        read.read_bytes(read.read_varint() * 8)
    read.read_byte_array()
    rows = {}
    for _ in range(read.read_varint()):
        packed, y, kind = read.read_ubyte(), read.read_short(), read.read_varint()
        start = read.pos
        if skip_network_nbt(read) != 10:
            raise AssertionError('expected a sign compound')
        rows[cx * 16 + (packed >> 4), y, cz * 16 + (packed & 15)] = kind, body[start:read.pos]
    return rows


def updates(client, start=0):
    rows = []
    for name, body in client.packets[start:]:
        if name == 'tile_entity_data':
            r = PacketReader(body)
            rows.append((read_position(r), r.read_varint(), r.read_rest()))
    return rows


class SignsTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=3))
        self.world = self.server.create_instance('signs', PlatformGenerator(radius=96), game_mode=0)
        self.other = self.server.create_instance('other', PlatformGenerator(radius=96), game_mode=0)
        self.server.default_instance = self.world
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        items = ItemEntitiesModule(self.inventory, auto_tick=False, physics=False)
        self.server.install(items)
        self.server.install(SurvivalModule(self.inventory, items, auto_tick=False))
        self.server.install(CreativeModule(inventory=self.inventory))
        self.signs = SignsModule(self.inventory)
        self.handle = self.server.install(self.signs)
        self.blocks = interaction_data()

        def join(event):
            if event.player.username == 'Builder':
                event.game_mode = 1
            elif event.player.username == 'Separate':
                event.instance = self.other

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(PlayerLoginEvent, join)
        self.server.events.on(CommandEvent, barrier)
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]
        self.clients = []
        self.sequence = 0

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.signs._editors or self.signs._locks or self.signs._columns)
        self.assertFalse(self.server.connections or self.server._tasks)

    async def login(self, name, *, complete=True):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        if complete:
            await client.load()
            await client.barrier()
        else:
            pos = PacketReader(await client.until('position'))
            await client.send(0, encode_varint(pos.read_varint()))
            await client.until('chunk_batch_finished')
        return client, next(player for world in (self.world, self.other) for player in world.players
                            if player.username == name)

    def place_raw(self, pos=SIGN, *, block='oak_sign', world=None, **properties):
        block = self.blocks.by_name[block]
        world = self.world if world is None else world
        state = block.state(**properties)
        world.set_block(*pos, state)
        return state

    @staticmethod
    def first_chunk(client, key=(0, 0)):
        for name, body in client.packets:
            if name == 'map_chunk' and section_data(body)[0] == key:
                return body
        raise AssertionError('expected a chunk frame')

    async def use(self, client, pos, *, face=1, hand=0):
        self.sequence += 1
        start = len(client.packets)
        w = PacketWriter().write_varint(hand)
        write_position(w, pos)
        w.write_varint(face).write_float(.5).write_float(.5).write_float(.5)
        w.write_bool(False).write_bool(False).write_varint(self.sequence)
        await client.send(UseItemOn.ID, w.getvalue())
        await client.until('acknowledge_player_digging',
                           lambda body: PacketReader(body).read_varint() == self.sequence, start)
        return client.packets[start:]

    async def edit(self, client, pos, line, *, front=True):
        w = PacketWriter()
        UpdateSign(pos, front, (line, '', '', '')).write(w)
        await client.send(UpdateSign.ID, w.getvalue())
        await client.barrier()

    @staticmethod
    def openings(packets):
        result = []
        for index, (name, body) in enumerate(packets):
            if name == 'open_sign_entity':
                read = PacketReader(body)
                result.append((index, read_position(read), read.read_bool()))
                if read.remaining():
                    raise AssertionError('trailing open editor bytes')
        return result

    async def move(self, client, position):
        w = PacketWriter()
        for axis in position:
            w.write_double(axis)
        await client.send(SetPlayerPosition.ID, w.write_ubyte(1).getvalue())
        await client.barrier()

    async def test_survival_place_is_cancellable_and_opens_front_after_block_update(self):
        owner, player = await self.login('Owner')
        viewer, _ = await self.login('Viewer')
        await self.inventory.set_item(player, 36, self.inventory.item('oak_sign', 2))
        await owner.barrier()
        deny = self.server.events.on(BlockPlaceEvent, lambda event: setattr(event, 'cancelled', True))
        floor = SIGN[0], SIGN[1] - 1, SIGN[2]
        self.assertFalse(self.openings(await self.use(owner, floor)))
        self.assertEqual(self.inventory.inventories[player].held.count, 2)
        deny()
        packets = await self.use(owner, floor)
        (index, opened, front), = self.openings(packets)
        self.assertEqual((opened, front), (SIGN, True))
        self.assertEqual(parse_changes(packets[:index])[SIGN], self.world.get_block(*SIGN))
        self.assertEqual(self.inventory.inventories[player].held.count, 1)
        self.assertIs(self.signs.get(self.world, SIGN), EMPTY_SIGN)
        self.assertEqual(self.signs.sign_count, 0)
        start = len(viewer.packets)
        await self.edit(owner, SIGN, 'Hoş §cgiriş 🚀')
        await viewer.barrier()
        text = self.signs.get(self.world, SIGN)
        self.assertEqual(text.front.lines[0], 'Hoş giriş 🚀')
        self.assertEqual(updates(viewer, start), [(SIGN, 7, text.encode())])
        self.assertFalse(self.signs._locks)

    async def test_front_back_editor_locks_other_player_and_releases_after_moving_away(self):
        state = self.place_raw(rotation=0)
        owner, player = await self.login('Owner')
        guest, _ = await self.login('Guest')
        block = self.blocks.block(state)
        # A standing sign at rotation zero faces south.
        front_pos = (2.5, 64., 3.5)
        back_pos = (2.5, 64., .5)
        self.assertEqual(block.properties(state)['rotation'], 0)
        await self.move(owner, front_pos)
        self.assertEqual([side for _, _, side in self.openings(await self.use(owner, SIGN))], [True])
        await self.move(guest, back_pos)
        self.assertFalse(self.openings(await self.use(guest, SIGN)))
        await self.edit(guest, SIGN, 'Guest tamper', front=False)
        self.assertIs(self.signs.get(self.world, SIGN), EMPTY_SIGN)
        await self.move(owner, (15.5, 64., 1.5))
        self.assertGreater(player.position[0], 10)
        self.assertEqual([side for _, _, side in self.openings(await self.use(guest, SIGN))], [False])
        await self.edit(guest, SIGN, 'arka', front=False)
        await self.edit(owner, SIGN, 'Stale own editor')
        self.assertEqual(self.signs.get(self.world, SIGN).back.lines[0], 'arka')
        self.assertEqual(self.signs.get(self.world, SIGN).front.lines, EMPTY_LINES)

    async def test_ack_receives_current_text_once_and_respects_clear_updates(self):
        self.place_raw()
        await self.signs.set_text(self.world, SIGN, ('İlk', '', '', ''))
        reader, player = await self.login('Reader', complete=False)
        self.assertFalse(player.has_chunk(0, 0))
        initial = self.first_chunk(reader)
        self.assertEqual(tag_rows(initial)[SIGN][1], self.signs.get(self.world, SIGN).encode())
        self.assertTrue(parse_chunk(PacketReader(initial), 24)['nonair'])
        start = len(reader.packets)
        for line in ('İkinci', '', 'Son'):
            await self.signs.set_text(self.world, SIGN, (line, '', '', ''))
        await reader.barrier()
        self.assertEqual(updates(reader, start), [])
        await reader.ack()
        await reader.until('tile_entity_data', start=start)
        await reader.barrier()
        self.assertEqual(updates(reader, start), [(SIGN, 7, self.signs.get(self.world, SIGN).encode())])
        self.assertTrue(player.has_chunk(0, 0))
        start = len(reader.packets)
        await self.signs.set_text(self.world, SIGN, EMPTY_LINES)
        await reader.barrier()
        self.assertEqual(updates(reader, start), [(SIGN, 7, EMPTY_SIGN_TAG)])
        self.assertIsNone(player._handler._pending_block_updates)

    async def test_chunk_block_and_entity_updates_share_one_pending_slot(self):
        reader, player = await self.login('Reader', complete=False)
        self.server.cfg.pending_block_updates = 1
        start = len(reader.packets)
        state = self.place_raw()
        await broadcast_changes(self.world, {SIGN: state})
        await self.signs.set_text(self.world, SIGN, ('Aynı hücre', '', '', ''))
        self.assertEqual(tuple(player._handler._pending_block_updates), (SIGN,))
        await reader.ack()
        await reader.until('tile_entity_data', start=start)
        packets = reader.packets[start:]
        entity_index = next(i for i, (name, _) in enumerate(packets) if name == 'tile_entity_data')
        self.assertEqual(parse_changes(packets[:entity_index]), {SIGN: state})
        self.assertEqual(updates(reader, start), [(SIGN, 7, self.signs.get(self.world, SIGN).encode())])

    async def test_late_lit_chunk_includes_both_kinds_and_other_instance_stays_separate(self):
        self.server.install(LightingModule(self.world, work_ms=2.))
        other_pos = (4, 65, 3)
        self.place_raw()
        self.place_raw(other_pos, block='oak_wall_hanging_sign')
        self.place_raw(world=self.other)
        for pos, line in ((SIGN, 'Normal'), (other_pos, 'Asılı 🚀')):
            await self.signs.set_text(self.world, pos, (line, '', '', ''), front=False)
        client, _ = await self.login('Lit', complete=False)
        packet = self.first_chunk(client)
        self.assertEqual(tag_rows(packet), {
            SIGN: (7, self.signs.get(self.world, SIGN).encode()),
            other_pos: (8, self.signs.get(self.world, other_pos).encode()),
        })
        self.assertTrue(parse_chunk(PacketReader(packet), 24)['nonair'])
        separate, _ = await self.login('Separate', complete=False)
        self.assertFalse(tag_rows(self.first_chunk(separate)))

    async def test_offhand_style_wax_event_and_waxed_tampering(self):
        self.place_raw(rotation=0)
        await self.signs.set_text(self.world, SIGN, ('Boyanacak', '', '', ''))
        owner, player = await self.login('Owner')
        viewer, _ = await self.login('Viewer')
        await self.move(owner, (2.5, 64., 3.5))
        for tool, expected_color, glowing in (('cyan_dye', 'cyan', False), ('glow_ink_sac', 'cyan', True),
                                              ('ink_sac', 'cyan', False)):
            await self.inventory.set_item(player, 45, self.inventory.item(tool, 2))
            start = len(viewer.packets)
            self.assertFalse(self.openings(await self.use(owner, SIGN, hand=1)))
            text = self.signs.get(self.world, SIGN)
            self.assertEqual((text.front.color, text.front.glowing), (expected_color, glowing))
            self.assertEqual(self.inventory.inventories[player].slots[45].count, 1)
            await viewer.barrier()
            self.assertEqual(updates(viewer, start), [(SIGN, 7, text.encode())])
        await self.inventory.set_item(player, 36, self.inventory.item('honeycomb', 2))
        frames = await self.use(owner, SIGN)
        self.assertTrue(self.signs.get(self.world, SIGN).waxed)
        self.assertEqual(self.inventory.inventories[player].held.count, 1)
        self.assertIn(3003, [PacketReader(body).read_int() for name, body in frames if name == 'world_event'])
        self.assertFalse(self.openings(await self.use(owner, SIGN)))
        await self.edit(owner, SIGN, 'Cannot edit')
        self.assertEqual(self.signs.get(self.world, SIGN).front.lines[0], 'Boyanacak')
        self.assertEqual(self.inventory.inventories[player].held.count, 1)

    async def test_replacement_cancels_pending_style_and_rejects_older_edit(self):
        state = self.place_raw()
        client, player = await self.login('Owner')
        self.assertTrue(self.openings(await self.use(client, SIGN)))
        self.world.set_block(*SIGN, 0)
        self.world.set_block(*SIGN, state)
        await self.edit(client, SIGN, 'Old')
        self.assertIs(self.signs.get(self.world, SIGN), EMPTY_SIGN)
        await self.inventory.set_item(player, 36, self.inventory.item('honeycomb', 2))

        async def replace(event):
            if event.action == 'interact' and event.position == SIGN:
                self.world.set_block(*SIGN, 0)
                self.world.set_block(*SIGN, state)

        self.server.events.on(BlockInteractEvent, replace, priority=-10)
        self.assertFalse(self.openings(await self.use(client, SIGN)))
        self.assertEqual(self.inventory.inventories[player].held.count, 2)
        self.assertIs(self.signs.get(self.world, SIGN), EMPTY_SIGN)

    async def test_application_text_set_from_block_commit_event_is_sent_after_sign_block(self):
        owner, player = await self.login('Owner')
        viewer, _ = await self.login('Viewer')
        message = ('Filled on placement', '', '', '')

        async def set_label(event):
            for pos, _, state in event.changes:
                if pos == SIGN and self.signs.is_sign_state(state):
                    await self.signs.set_text(event.instance, pos, message)

        self.server.events.on(BlocksChangedEvent, set_label)
        await self.inventory.set_item(player, 36, self.inventory.item('oak_sign'))
        start = len(viewer.packets)
        await self.use(owner, (SIGN[0], SIGN[1] - 1, SIGN[2]))
        await viewer.barrier()
        frames = viewer.packets[start:]
        index = next(i for i, packet in enumerate(frames) if SIGN in parse_changes([packet]))
        self.assertEqual(self.signs.get(self.world, SIGN).front.lines, message)
        self.assertEqual(updates(viewer, start + index + 1), [(SIGN, 7, self.signs.get(self.world, SIGN).encode())])
