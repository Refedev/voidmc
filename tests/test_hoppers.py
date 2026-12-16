"""Java 26.1 hopper reference and live protocol/item-transfer boundaries."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import CommandEvent, ContainerClickEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.containers import ContainerModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.hoppers import (BLOCK_ENTITY_ID, EMPTY_SLOTS, ITEM_HEIGHT, ITEM_RADIUS, MENU_ID,
                                      MOVE_TICKS, SUCTION_BOTTOM, HopperModule)
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol import nbt
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import (CloseContainer, ContainerClick, OpenScreen,
                                               PlayerDigging, UseItemOn, write_position)
from test_containers import contents
from test_dust import settle
from test_ender_storage import chunk_rows
from test_items import metadata
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/hoppers-native.json').read_bytes())
NATIVE_TITLE = bytes.fromhex(NATIVE['open_screen'])[3:]
HOPPER = (1, 64, 0)
ABOVE = (1, 65, 0)
OUTPUT = (2, 64, 0)


class HopperReferenceTests(unittest.TestCase):
    def test_native_menu_properties_and_component_bytes(self):
        block = interaction_data().by_name['hopper']
        for direction, states in NATIVE['states'].items():
            self.assertEqual([block.state(facing=direction, enabled=value) for value in (True, False)], states)
        self.assertEqual((MENU_ID, BLOCK_ENTITY_ID, len(EMPTY_SLOTS), MOVE_TICKS),
                         tuple(NATIVE[key] for key in ('menu', 'block_entity', 'slots', 'move_ticks')))
        self.assertEqual([0, SUCTION_BOTTOM, 0, 1, 2, 1], NATIVE['suction'])
        self.assertEqual([ITEM_RADIUS * 2, ITEM_HEIGHT], NATIVE['item_size'])
        packet = OpenScreen(3, MENU_ID, nbt.translated_component('container.hopper'))
        writer = PacketWriter().write_varint(packet.ID)
        packet.write(writer)
        self.assertEqual(writer.getvalue().hex(), NATIVE['open_screen'])


class HopperTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('hoppers', PlatformGenerator(radius=64), game_mode=0)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.items = ItemEntitiesModule(self.inventory, physics=False, auto_tick=False, clock=self.clock)
        self.chests = ContainerModule(self.inventory)
        self.furnaces = ProcessingModule(self.inventory, auto_tick=False, clock=self.clock)
        self.hoppers = HopperModule(self.inventory, auto_tick=False, clock=self.clock)
        self.redstone = RedstoneModule(items=self.items, auto_tick=False, clock=self.clock)
        for module in (self.inventory, self.items, CreativeModule(inventory=self.inventory),
                       SurvivalModule(self.inventory, self.items, auto_tick=False), self.chests,
                       self.furnaces, self.redstone):
            self.server.install(module)
        self.data = interaction_data()
        self.sequence = 0

        def login(event):
            if event.player.username == 'Builder':
                event.game_mode = 1

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(PlayerLoginEvent, login)
        self.server.events.on(CommandEvent, barrier)
        socket = await self.server.start()
        self.port = socket.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self.shutdown)

    async def shutdown(self):
        await self.server.shutdown()
        self.assertFalse(self.server._tasks or self.hoppers.queue.pending or self.hoppers._chunks)
        self.assertFalse(hasattr(self.inventory, '_hopper_service'))

    def install(self):
        return self.server.install(self.hoppers)

    def block(self, name, position, **properties):
        state = self.data.by_name[name].state(**properties)
        self.world.set_block(*position, state)
        return state

    def chest(self, position, name='chest'):
        self.block(name, position)
        return self.chests._anchored_menu(self.world, (position,))

    def hopper(self, position, facing='down'):
        self.block('hopper', position, facing=facing)
        return self.hoppers.create(self.world, position)

    async def join(self, name='Tester', *, ack=True):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        if ack:
            await client.load()
            await client.barrier()
        else:
            position = PacketReader(await client.until('position'))
            await client.send(0, PacketWriter().write_varint(position.read_varint()).getvalue())
            await client.until('chunk_batch_finished')
        return client, next(p for p in self.world.players if p.username == name)

    async def at_tick(self, tick):
        self.clock.now = self.hoppers.origin + tick * .05
        for _ in range(20):
            if not await self.hoppers.tick():
                self.assertIsNone(self.hoppers.queue.error)
                return
        self.fail('hopper did not yield until a future deadline')

    async def use(self, client, pos, face=1):
        self.sequence += 1
        start = len(client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, pos)
        writer.write_varint(face).write_float(.5).write_float(.5).write_float(.5)
        writer.write_bool(False).write_bool(False).write_varint(self.sequence)
        await client.send(UseItemOn.ID, writer.getvalue())
        await client.until('acknowledge_player_digging', lambda b: PacketReader(b).read_varint() == self.sequence, start)
        return start

    async def menu(self, client, position=HOPPER):
        start = await self.use(client, position)
        reader = PacketReader(await client.until('open_window', start=start))
        window = reader.read_varint()
        self.assertEqual(reader.read_varint(), MENU_ID)
        self.assertEqual(reader.read_rest(), NATIVE_TITLE)
        result = await self.content(client, window, start)
        self.assertEqual(len(result[2]), 41)
        return result

    @staticmethod
    async def content(client, window, start):
        return contents(await client.until('window_items', lambda b: PacketReader(b).read_varint() == window, start))

    @staticmethod
    async def click(client, window, state, slot, mode=0):
        writer = PacketWriter().write_varint(window).write_varint(state).write_short(slot).write_byte(0)
        await client.send(ContainerClick.ID, writer.write_varint(mode).write_varint(0).write_bool(False).getvalue())

    async def test_live_simulation_distance_pauses_and_resumes_transfer(self):
        pos = (32, 64, 0)
        self.block('hopper', pos, facing='east')
        source = self.chest((32, 65, 0))
        coal = self.inventory.item('coal', 2)
        await self.chests.set_item(source, 0, coal)
        self.install()
        client, player = await self.join()
        self.assertTrue(player.has_chunk(2, 0))
        key = (self.world, *pos)
        self.assertIn(key, self.hoppers.queue.pending)
        await self.server.set_simulation_distance(1)
        self.assertNotIn(key, self.hoppers.queue.pending)
        await self.at_tick(10)
        self.assertEqual(source.get_item(0), coal)
        await self.server.set_simulation_distance(2)
        await self.at_tick(11)
        self.assertEqual(source.get_item(0), coal.with_count(1))
        self.assertTrue(player.has_chunk(2, 0))

    async def test_preexisting_hopper_is_dormant_until_ack_and_timing_is_eight_ticks(self):
        self.block('hopper', HOPPER, facing='east')
        source = self.chest(ABOVE)
        sink = self.chest(OUTPUT, 'barrel')
        coal = self.inventory.item('coal', 3)
        await self.chests.set_item(source, 0, coal)
        self.install()
        client, player = await self.join(ack=False)
        self.assertFalse(player.has_chunk(0, 0))
        await self.at_tick(10)
        self.assertEqual(source.get_item(0), coal)
        self.assertFalse(self.hoppers._blocks or self.hoppers.queue.pending)
        wire = next(rows for name, body in client.packets if name == 'map_chunk'
                    for cx, cz, rows in (chunk_rows(body),) if (cx, cz) == (0, 0))
        self.assertEqual(wire[HOPPER], (BLOCK_ENTITY_ID, b'\0'))
        await client.ack()
        await client.barrier()
        self.assertTrue(player.has_chunk(0, 0))
        await self.at_tick(11)
        hopper = self.hoppers.create(self.world, HOPPER)
        self.assertEqual(hopper.get_item(0), coal.with_count(1))
        self.assertEqual(source.get_item(0), coal.with_count(2))
        self.assertIsNone(sink.get_item(0))
        await self.at_tick(18)
        self.assertIsNone(sink.get_item(0))
        await self.at_tick(19)
        self.assertEqual(tuple(box.get_item(0).count for box in (source, hopper, sink)), (1, 1, 1))
        for tick in (27, 35, 43):
            await self.at_tick(tick)
        self.assertEqual((source.get_item(0), hopper.get_item(0), sink.get_item(0)), (None, None, coal))
        self.assertIs(hopper._slots, EMPTY_SLOTS)
        self.assertFalse(self.hoppers.queue.pending)

    async def test_menu_uses_five_slots_and_live_peer_shift_click(self):
        self.install()
        hopper = self.hopper(HOPPER)
        item = self.inventory.item('iron_ingot', 4)
        await self.hoppers.set_item(hopper, 0, item)
        actor, player = await self.join('Actor')
        peer, _ = await self.join('Peer')
        window, state, slots, _ = await self.menu(actor)
        other, _, slots_peer, _ = await self.menu(peer)
        self.assertEqual(slots[0], item)
        self.assertEqual(slots_peer[0], item)
        start = len(peer.packets)
        await self.click(actor, window, state, 0, mode=1)
        _, _, updated, cursor = await self.content(peer, other, start)
        self.assertIsNone(updated[0])
        self.assertIsNone(cursor)
        self.assertEqual(self.inventory.inventories[player].slots[44], item)
        await actor.send(CloseContainer.ID, PacketWriter().write_varint(window).getvalue())
        await actor.barrier()
        self.assertEqual(hopper.viewer_count, 1)

    async def test_redstone_lock_checks_live_power_before_the_scheduled_state_write(self):
        self.install()
        hopper = self.hopper(HOPPER, 'east')
        sink = self.chest(OUTPUT)
        await self.hoppers.set_item(hopper, 0, self.inventory.item('gold_ingot'))
        watcher, _ = await self.join()
        power = (1, 64, -1)
        self.block('redstone_block', power)
        await self.at_tick(1)
        self.assertIsNone(sink.get_item(0))
        start = len(watcher.packets)
        await settle(self, self.redstone)
        self.assertFalse(self.data.properties(self.world.get_block(*HOPPER))['enabled'])
        await watcher.until('block_change', start=start)
        await self.at_tick(20)
        self.assertFalse(self.hoppers.queue.pending)
        self.block('air', power)
        await settle(self, self.redstone)
        self.assertTrue(self.data.properties(self.world.get_block(*HOPPER))['enabled'])
        await self.at_tick(21)
        self.assertEqual(sink.get_item(0), self.inventory.item('gold_ingot'))

    async def test_empty_receiving_hopper_applies_native_chain_cooldown(self):
        self.install()
        first = self.hopper(HOPPER, 'east')
        second = self.hopper(OUTPUT, 'east')
        sink = self.chest((3, 64, 0))
        stack = self.inventory.item('iron_ingot', 3)
        await self.hoppers.set_item(first, 0, stack)
        await self.join()
        await self.at_tick(1)
        self.assertEqual(second.ready_tick - 1, NATIVE['received_cooldowns'][0])
        self.assertIsNone(sink.get_item(0))
        await self.at_tick(7)
        self.assertIsNone(sink.get_item(0))
        await self.at_tick(8)
        self.assertEqual(sink.get_item(0), stack.with_count(1))

    async def test_storage_capacity_refuses_transfer_until_the_target_can_be_bound(self):
        self.hoppers.max_containers = 1
        self.install()
        first = self.hopper(HOPPER, 'east')
        self.block('hopper', OUTPUT)
        stack = self.inventory.item('iron_ingot', 2)
        await self.hoppers.set_item(first, 0, stack)
        await self.join()
        await self.at_tick(1)
        self.assertEqual(first.get_item(0), stack)
        self.assertGreater(self.hoppers.capacity_hits, 0)
        self.assertFalse(self.hoppers.queue.pending)
        self.hoppers.max_containers = 2
        second = self.hoppers.create(self.world, OUTPUT)
        await self.hoppers.set_item(second, 1, stack)
        await self.at_tick(2)
        self.assertEqual([slot.count for slot in second.items[:2]], NATIVE['first_empty_before_match'])
        self.assertEqual(first.get_item(0), stack.with_count(1))

    async def test_loose_item_partial_suction_replicates_remainder_and_occupancy(self):
        self.install()
        hopper = self.hopper(HOPPER)
        self.block('glass', ABOVE)
        iron = self.inventory.item('iron_ingot', 64)
        for slot in range(5):
            await self.hoppers.set_item(hopper, slot, iron if slot < 4 else iron.with_count(63))
        watcher, _ = await self.join()
        window, _, _, _ = await self.menu(watcher)
        item = await self.items.spawn(self.world, iron.with_count(5), (1.5, 65.3, .5), pickup_delay=60)
        self.assertIsNotNone(item)
        await watcher.barrier()
        await self.at_tick(1)
        self.assertEqual(item.stack.count, 5)
        self.block('air', ABOVE)
        start = len(watcher.packets)
        await self.at_tick(2)
        self.assertEqual(item.stack.count, 4)
        _, _, slots, _ = await self.content(watcher, window, start)
        self.assertEqual(slots[:5], (iron,) * 5)
        await watcher.barrier()
        self.assertTrue(any(name == 'entity_metadata' and metadata(body)[0] == item.entity_id
                            for name, body in watcher.packets[start:]))
        await self.hoppers.set_item(hopper, 0, None)
        await self.at_tick(3)
        self.assertFalse(item.alive)
        self.assertEqual(hopper.get_item(0), iron.with_count(4))
        self.assertEqual(hopper.ready_tick, 3 + MOVE_TICKS)

    async def test_items_already_in_the_tray_can_be_collected_below_a_solid_block(self):
        self.install()
        hopper = self.hopper(HOPPER)
        self.block('stone', ABOVE)
        await self.join()
        stack = self.inventory.item('diamond_pickaxe', damage=7)
        item = await self.items.spawn(self.world, stack, (1.5, 64.75, .5), pickup_delay=60)
        await self.at_tick(1)
        self.assertFalse(item.alive)
        self.assertEqual(hopper.get_item(0), stack)

    async def test_furnace_side_top_bottom_cooking_and_retained_experience(self):
        self.install()
        self.block('furnace', ABOVE)
        furnace = self.furnaces._machine_at(self.world, ABOVE, 'furnace', create=True)
        input_hopper = self.hopper((1, 66, 0))
        fuel_hopper = self.hopper((0, 65, 0), 'east')
        output_hopper = self.hopper(HOPPER, 'east')
        sink = self.chest(OUTPUT)
        received = self.inventory.item('raw_iron')
        fuel = self.inventory.item('coal')
        await self.hoppers.set_item(input_hopper, 0, received)
        await self.hoppers.set_item(fuel_hopper, 0, self.inventory.item('cobblestone'))
        await self.hoppers.set_item(fuel_hopper, 1, fuel)
        await self.join()
        await self.at_tick(1)
        self.assertEqual(furnace.items, (received, fuel, None))
        self.assertEqual(fuel_hopper.get_item(0), self.inventory.item('cobblestone'))
        self.assertIsNone(output_hopper.get_item(0))
        await self.at_tick(201)
        await self.furnaces.advance(furnace)
        self.assertEqual(furnace.get_item(2), self.inventory.item('iron_ingot'))
        self.assertEqual(sum(furnace.used_recipes.values()), 1)
        await self.at_tick(202)
        self.assertEqual(output_hopper.get_item(0), self.inventory.item('iron_ingot'))
        self.assertIsNone(furnace.get_item(2))
        self.assertEqual(sum(furnace.used_recipes.values()), 1)
        await self.at_tick(210)
        self.assertEqual(sink.get_item(0), self.inventory.item('iron_ingot'))
        await self.furnaces.set_item(furnace, 1, self.inventory.item('water_bucket'))
        await self.at_tick(218)
        self.assertEqual(output_hopper.get_item(0), self.inventory.item('water_bucket'))

    async def test_double_chest_destination_across_a_chunk_boundary(self):
        self.install()
        hopper = self.hopper((14, 64, 0), 'east')
        left, right = (15, 64, 0), (16, 64, 0)
        self.block('chest', left, type='left')
        self.block('chest', right, type='right')
        positions = self.chests._chest_positions(self.world, left)
        self.assertEqual(set(positions), {left, right})
        chest = self.chests._anchored_menu(self.world, positions)
        for slot in range(27):
            await self.chests.set_item(chest, slot, self.inventory.item('cobblestone', 64))
        await self.hoppers.set_item(hopper, 0, self.inventory.item('coal'))
        # The Hopper watches actual player chunk confirmation, including x=14.
        await self.join()
        await self.at_tick(1)
        self.assertEqual(chest.get_item(27), self.inventory.item('coal'))
        self.assertIsNone(hopper.get_item(0))

    async def test_break_drops_contents_and_retires_the_viewed_storage(self):
        self.install()
        hopper = self.hopper(HOPPER)
        stack = self.inventory.item('iron_ingot', 5)
        await self.hoppers.set_item(hopper, 0, stack)
        observer, _ = await self.join('Observer')
        builder, _ = await self.join('Builder')
        window, _, _, _ = await self.menu(observer)
        start = len(observer.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, HOPPER)
        await builder.send(PlayerDigging.ID, writer.write_byte(1).write_varint(12).getvalue())
        await builder.until('acknowledge_player_digging', lambda b: PacketReader(b).read_varint() == 12)
        await observer.until('close_window', lambda b: PacketReader(b).read_varint() == window, start)
        self.assertEqual(self.world.get_block(*HOPPER), self.data.by_name['air'].default)
        self.assertTrue(hopper.retired)
        self.assertEqual([item.stack for item in self.items.items], [stack])
        self.assertFalse(self.hoppers._blocks or self.hoppers.queue.pending)

    async def test_raw_replace_during_click_retains_old_custody_and_refuses_stale_menu(self):
        self.install()
        old = self.hopper(HOPPER)
        item = self.inventory.item('gold_ingot', 5)
        await self.hoppers.set_item(old, 0, item)
        actor, player = await self.join()
        window, state, _, _ = await self.menu(actor)
        started, allowed = asyncio.Event(), asyncio.Event()

        async def pause(event):
            if event.container is old:
                started.set()
                await allowed.wait()

        self.addCleanup(self.server.events.on(ContainerClickEvent, pause))
        self.addCleanup(allowed.set)
        start = len(actor.packets)
        await self.click(actor, window, state, 0)
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.block('air', HOPPER)
            new = self.hopper(HOPPER)
        finally:
            allowed.set()
        await actor.until('close_window', lambda b: PacketReader(b).read_varint() == window, start)
        self.assertEqual((old.get_item(0), new.get_item(0)), (item, None))
        self.assertIsNone(self.inventory.inventories[player].cursor)

    async def test_module_removal_releases_index_deadlines_and_viewers(self):
        handle = self.install()
        self.hopper(HOPPER)
        player, _ = await self.join()
        window, _, _, _ = await self.menu(player)
        self.assertTrue(self.hoppers.queue.pending)
        start = len(player.packets)
        await handle.aclose()
        await player.until('close_window', lambda b: PacketReader(b).read_varint() == window, start)
        self.assertFalse(self.hoppers.queue.pending or self.hoppers._chunks or self.hoppers._containers)
        self.assertIsNone(self.hoppers.queue.worker)
