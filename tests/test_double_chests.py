"""Compare Java 26.1 chest packets and placements, then exercise the actual menu path."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import CommandEvent, ContainerClickEvent, PlayerLoginEvent, PlatformGenerator, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import FACES, OPPOSITE, offset
from mcserver.modules.containers import ContainerModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, encode_varint
from mcserver.protocol.packets.block_events import BlockAction
from mcserver.protocol.packets.gameplay import (CloseContainer, ContainerClick, ItemStack, PlayerDigging,
                                               UseItemOn, read_position, write_position)
from mcserver.world.chests import chest_data, layout, placement, same_storage
from mcserver.world.redstone import redstone_data
from test_containers import contents
from test_dust import settle
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/double_chests_native.json').read_bytes())
LEFT_HALF = (15, 64, 1)
RIGHT_HALF = (16, 64, 1)


class ChestReferenceTests(unittest.TestCase):
    def test_native_placement_material_state_and_neighbor_updates(self):
        data = interaction_data()
        pos = (15, 64, -1)
        native = NATIVE['blocks']
        self.assertEqual(set(native), {block.name for block in data.blocks if block.name in ('chest', 'trapped_chest')
                                      or block.name.endswith('copper_chest')})
        for name, row in native.items():
            self.assertEqual(chest_data()['blocks'][name], {key: row[key] for key in ('id', 'sounds')})
            self.assertEqual([other for other in native if same_storage(name, other)], row['connects'])
        for name, looking, face, sneak, target, direction, neighbor, expected, changed in NATIVE['placements']:
            with self.subTest(name=name, looking=looking, face=face, sneak=sneak, neighbor=neighbor):
                other = offset(pos, FACES[direction])
                initial = {other: neighbor, pos: target}
                new, pair = placement(lambda p: initial.get(p, 0), pos, data, data.by_name[name].default,
                                      OPPOSITE[looking], face, wet=target != 0, sneaking=sneak)
                self.assertEqual(new, expected)
                if pair is None:
                    self.assertEqual(changed, neighbor)
                    self.assertEqual(layout(lambda p: initial.get(p, 0), pos, data, new), (pos,))
                else:
                    self.assertEqual(pair, (other, changed))
                    cells = {pos: new, other: changed}
                    ordered = layout(cells.__getitem__, pos, data, new)
                    self.assertEqual(ordered, layout(cells.__getitem__, other, data, changed))
                    self.assertEqual(data.properties(cells[ordered[0]])['type'], NATIVE['leading_type'])

    def test_native_lid_packets_use_unsigned_action_bytes_and_block_registry_id(self):
        pos = tuple(NATIVE['position'])
        self.assertEqual(BlockAction.ID, NATIVE['packet_id'])
        for name, readers, payload, frame in NATIVE['frames']:
            packet = BlockAction(pos, NATIVE['block_event'], readers, NATIVE['blocks'][name]['id'])
            writer = PacketWriter()
            packet.write(writer)
            self.assertEqual(writer.getvalue().hex(), payload)
            self.assertEqual(Connection._encode_packet(packet).hex(), frame)

    def test_native_trapped_signal_saturates_and_only_directly_powers_support(self):
        data = redstone_data()
        for readers, weak, strong in NATIVE['trapped_levels']:
            self.assertEqual(data.trapped_output(readers), (tuple(weak), tuple(strong)))


def lids(client, start=0):
    changes = []
    for name, body in client.packets[start:]:
        if name == 'block_action':
            reader = PacketReader(body)
            changes.append((read_position(reader), reader.read_ubyte(), reader.read_ubyte(), reader.read_varint()))
            if reader.remaining():
                raise AssertionError('block_action trailing bytes')
    return changes


class DoubleChestTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=3))
        self.world = self.server.create_instance('chests', PlatformGenerator(radius=64), spawn=(14.5, 64., .5), game_mode=0)
        self.server.default_instance = self.world
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False, physics=False)
        self.server.install(self.items)
        self.server.install(SurvivalModule(self.inventory, self.items, auto_tick=False))
        self.server.install(CreativeModule(inventory=self.inventory))
        self.module = ContainerModule(self.inventory)
        self.handle = self.server.install(self.module)
        self.data = self.module.data
        self.clients = []
        self.seq = 0
        self.server.events.on(PlayerLoginEvent, self._login)

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier)
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]

    def _login(self, event):
        if event.player.username == 'Breaker':
            event.game_mode = 1

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.module._sessions or self.module._lid_chunks or self.server._tasks)
        self.assertFalse(hasattr(self.server, '_chest_containers'))

    async def join(self, name, *, ack=True):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        if ack:
            await client.load()
            await client.barrier()
        else:
            reader = PacketReader(await client.until('position'))
            await client.send(0, encode_varint(reader.read_varint()))
            await client.until('chunk_batch_finished')
        return client, next(player for player in self.world.players if player.username == name)

    def seed_pair(self, name='chest'):
        block = self.data.by_name[name]
        self.world.set_blocks(((*LEFT_HALF, block.state(type='left'), False),
                               (*RIGHT_HALF, block.state(type='right'), False)))

    async def use(self, client, where, face=1):
        self.seq += 1
        start = len(client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, where)
        writer.write_varint(face).write_float(.5).write_float(.5).write_float(.5)
        writer.write_bool(False).write_bool(False).write_varint(self.seq)
        await client.send(UseItemOn.ID, writer.getvalue())
        await client.until('acknowledge_player_digging',
                           lambda raw: PacketReader(raw).read_varint() == self.seq, start)
        return start

    async def menu(self, client, where, rows=6):
        start = await self.use(client, where)
        reader = PacketReader(await client.until('open_window', start=start))
        window, kind = reader.read_varint(), reader.read_varint()
        self.assertEqual(kind, rows - 1)
        title = reader.read_rest()
        if rows == 6:
            self.assertIn(b'container.chestDouble', title)
        return await self.content(client, start, window)

    @staticmethod
    async def content(client, start, window):
        return contents(await client.until('window_items',
                                            lambda raw: PacketReader(raw).read_varint() == window, start))

    @staticmethod
    async def close_menu(client, window):
        await client.send(CloseContainer.ID, PacketWriter().write_varint(window).getvalue())
        await client.barrier()

    @staticmethod
    async def click(client, window, state, slot):
        writer = PacketWriter().write_varint(window).write_varint(state)
        writer.write_short(slot).write_byte(0).write_varint(0).write_varint(0).write_bool(False)
        await client.send(ContainerClick.ID, writer.getvalue())

    async def break_at(self, client, position):
        self.seq += 1
        start = len(client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, position)
        writer.write_byte(1).write_varint(self.seq)
        await client.send(PlayerDigging.ID, writer.getvalue())
        await client.until('acknowledge_player_digging',
                           lambda raw: PacketReader(raw).read_varint() == self.seq, start)

    async def test_place_from_survival_both_chunks_same_slots_and_close_only_broken_half(self):
        actor, player = await self.join('Builder')
        guest, other = await self.join('Viewer')
        breaker, _ = await self.join('Breaker')
        chest = self.inventory.item('chest')
        await self.inventory.set_item(player, 36, chest)
        await self.use(actor, (15, 63, 1))
        single, single_state, *_ = await self.menu(actor, LEFT_HALF, rows=3)
        left = self.module._sessions[player].container
        await self.module.set_item(left, 0, self.inventory.item('stone', 7))
        await self.inventory.set_item(other, 36, chest)
        start = len(actor.packets)
        await self.use(guest, (16, 63, 1))
        self.assertEqual(PacketReader(await actor.until('close_window', start=start)).read_varint(), single)
        await self.click(actor, single, single_state, 0)
        await actor.barrier()
        self.assertIsNone(self.inventory.inventories[player].cursor)
        self.assertIsNone(self.inventory.inventories[player].held)
        self.assertIsNone(self.inventory.inventories[other].held)
        self.assertEqual(self.data.properties(self.world.get_block(*LEFT_HALF))['type'], 'left')
        self.assertEqual(self.data.properties(self.world.get_block(*RIGHT_HALF))['type'], 'right')
        win, _, slots, _ = await self.menu(actor, LEFT_HALF)
        twin, _, twin_slots, _ = await self.menu(guest, RIGHT_HALF)
        pair = self.module._sessions[player].container
        self.assertIs(pair, self.module._sessions[other].container)
        self.assertIs(pair.parts[1], left)
        self.assertEqual(len(slots), 90)
        self.assertEqual(slots[:54], twin_slots[:54])
        self.assertEqual(slots[27], self.inventory.item('stone', 7))
        start = len(guest.packets)
        item = self.inventory.item('grass_block', 2)
        await self.module.set_item(pair, 0, item)
        self.assertEqual((await self.content(guest, start, twin))[2][0], item)
        self.items.max_items = 0
        await self.break_at(breaker, RIGHT_HALF)
        self.assertEqual(self.world.get_block(*RIGHT_HALF), self.data.by_name['chest'].state(type='right'))
        self.assertEqual(pair.get_item(0), item)
        self.assertEqual(self.items.reserved_count, 0)
        self.items.max_items = 8
        start, guest_start = len(actor.packets), len(guest.packets)
        await self.break_at(breaker, RIGHT_HALF)
        self.assertEqual(PacketReader(await actor.until('close_window', start=start)).read_varint(), win)
        self.assertEqual(PacketReader(await guest.until('close_window', start=guest_start)).read_varint(), twin)
        self.assertEqual(self.world.get_block(*RIGHT_HALF), 0)
        self.assertEqual(self.data.properties(self.world.get_block(*LEFT_HALF))['type'], 'single')
        self.assertEqual(left.get_item(0), self.inventory.item('stone', 7))
        self.assertEqual([drop.stack for drop in self.items.items], [item])
        opened, _, after, _ = await self.menu(actor, LEFT_HALF, rows=3)
        self.assertNotEqual(opened, win)
        self.assertEqual(after[0], self.inventory.item('stone', 7))

    async def test_lid_counts_and_late_ack_for_both_halves(self):
        self.seed_pair()
        a, _ = await self.join('Reader')
        b, _ = await self.join('Companion')
        first = len(a.packets)
        win, *_ = await self.menu(a, LEFT_HALF)
        self.assertEqual({row[:3] for row in lids(a, first)}, {(LEFT_HALF, 1, 1), (RIGHT_HALF, 1, 1)})
        late, player = await self.join('LateReader', ack=False)
        self.assertFalse(lids(late))
        self.assertFalse(player.has_chunk(0, 0))
        other, *_ = await self.menu(b, RIGHT_HALF)
        await late.ack()
        await late.load(count=22)
        await late.barrier()
        self.assertEqual({(pos, count) for pos, action, count, kind in lids(late)}, {(LEFT_HALF, 2), (RIGHT_HALF, 2)})
        start = len(late.packets)
        await self.close_menu(a, win)
        await self.close_menu(b, other)
        await a.barrier()
        await late.barrier()
        rows = lids(late, start)
        for pos in (LEFT_HALF, RIGHT_HALF):
            self.assertEqual([count for here, _, count, _ in rows if here == pos], [1, 0])
        for packet in (b'minecraft:block.chest.open', b'minecraft:block.chest.close'):
            self.assertTrue(any(packet in body for name, body in a.packets if name == 'sound_effect'))
        self.assertFalse(self.module._lid_chunks)

    async def test_pair_obstruction_and_budget_leave_no_partial_records(self):
        self.seed_pair('copper_chest')
        client, player = await self.join('Reader')
        x, _, z = RIGHT_HALF
        self.world.set_block(x, 65, z, self.data.by_name['stone'].default)
        start = await self.use(client, LEFT_HALF)
        self.assertFalse(any(name == 'open_window' for name, _ in client.packets[start:]))
        self.assertFalse(self.module._blocks)
        self.world.set_block(x, 65, z, self.data.by_name['glass'].default)
        self.module.max_containers = 1
        start = await self.use(client, LEFT_HALF)
        self.assertFalse(any(name == 'open_window' for name, _ in client.packets[start:]))
        self.assertFalse(self.module._blocks)
        self.module.max_containers = 2
        await self.menu(client, RIGHT_HALF)
        self.assertEqual(len(self.module._blocks), 2)
        self.assertEqual(self.module._sessions[player].container.rows, 6)

    async def test_other_half_api_edit_invalidates_awaited_double_click_plan(self):
        self.seed_pair()
        client, player = await self.join('Reader')
        window, state, *_ = await self.menu(client, RIGHT_HALF)
        menu = self.module._sessions[player].container
        first, second = menu.parts
        await self.module.set_item(first, 0, ItemStack(1, 3))
        await client.barrier()
        state = contents(next(raw for name, raw in reversed(client.packets) if name == 'window_items'))[1]
        ready, release = asyncio.Event(), asyncio.Event()

        async def delay(event):
            ready.set()
            await release.wait()

        self.server.events.on(ContainerClickEvent, delay)
        await self.click(client, window, state, 0)
        await asyncio.wait_for(ready.wait(), 2)
        try:
            await self.module.set_item(second, 0, ItemStack(2, 4))
        finally:
            release.set()
        await client.barrier()
        self.assertEqual(first.get_item(0), ItemStack(1, 3))
        self.assertEqual(second.get_item(0), ItemStack(2, 4))
        self.assertIsNone(self.inventory.inventories[player].cursor)

    async def test_real_click_moves_stack_between_physical_halves_and_syncs_peer(self):
        self.seed_pair()
        owner, player = await self.join('Owner')
        peer, observer = await self.join('Observer')
        window, _, _, _ = await self.menu(owner, RIGHT_HALF)
        other_window, _, _, _ = await self.menu(peer, LEFT_HALF)
        first, second = self.module._sessions[player].container.parts
        item = self.inventory.item('stone', 5)
        fresh = len(owner.packets)
        await self.module.set_item(second, 2, item)
        _, state, slots, _ = await self.content(owner, fresh, window)
        self.assertEqual(slots[29], item)
        await peer.barrier()
        own, other = len(owner.packets), len(peer.packets)
        await self.click(owner, window, state, 29)
        _, state, slots, cursor = await self.content(owner, own, window)
        self.assertIsNone(slots[29])
        self.assertEqual(cursor, item)
        self.assertIsNone((await self.content(peer, other, other_window))[2][29])
        own, other = len(owner.packets), len(peer.packets)
        await self.click(owner, window, state, 4)
        self.assertIsNone((await self.content(owner, own, window))[3])
        self.assertEqual((await self.content(peer, other, other_window))[2][4], item)
        self.assertEqual((first.get_item(4), second.get_item(2)), (item, None))
        self.assertIsNone(self.inventory.inventories[observer].cursor)

    async def test_open_trapped_pair_drives_analog_wire_power_and_lamp(self):
        self.seed_pair('trapped_chest')
        clock = Clock()
        redstone = RedstoneModule(auto_tick=False, clock=clock)
        self.server.install(redstone)
        first, second, lamp = (17, 64, 1), (18, 64, 1), (19, 64, 1)
        for position in (first, second):
            self.world.set_block(*position, redstone.data.dust.cross)
        self.world.set_block(*lamp, redstone.data.lamp_off)
        await settle(self, redstone)
        a, _ = await self.join('Reader')
        b, _ = await self.join('SecondReader')

        def levels():
            return tuple(redstone.data.dust.power(self.world.get_block(*pos)) for pos in (first, second))

        window, *_ = await self.menu(a, LEFT_HALF)
        await settle(self, redstone)
        self.assertEqual(levels(), (1, 0))
        other, *_ = await self.menu(b, RIGHT_HALF)
        await settle(self, redstone)
        self.assertEqual(levels(), (2, 1))
        self.assertEqual(self.world.get_block(*lamp), redstone.data.lamp_on)
        await self.close_menu(b, other)
        await self.close_menu(a, window)
        await settle(self, redstone)
        clock.advance(.21)
        await settle(self, redstone)
        self.assertEqual(levels(), (0, 0))
        self.assertEqual(self.world.get_block(*lamp), redstone.data.lamp_off)
