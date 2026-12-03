"""Java 26.1 reference, event-driven circuits and real TCP block interaction."""
import hashlib
import json
from pathlib import Path
import unittest

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.deadlines import DeadlineQueue
from mcserver.modules.containers import ContainerModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.hoppers import HopperModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.redstone_diodes import TRANSITION
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ItemStack, UseItemOn, write_position
from mcserver.world.redstone import redstone_data
from mcserver.world.redstone_diodes import comparison, container_signal, supports_diode
from test_dust import settle
from test_ender_storage import chunk_rows
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/diodes-native.json').read_bytes())
REPEATER = (1, 64, 0)
COMPARATOR = (3, 64, 0)


class DiodeReferenceTests(unittest.TestCase):
    def test_repeater_states_directions_delay_side_and_rigid_support(self):
        data = redstone_data()
        for state, delay, weak, strong in NATIVE['repeater_states']:
            self.assertEqual(data.diodes.states[state].delay, delay)
            self.assertEqual(data.emitted(state), (tuple(weak), tuple(strong)))
        main = data.diodes.states[data.blocks.by_name['repeater'].default]
        self.assertEqual(main.facing, 2)
        east = (2, 64, 0)
        for state, locked in NATIVE['lock_cases']:
            value = data.diode_side(lambda pos: state if pos == east else 0, REPEATER, main,
                                    comparator_out=lambda pos: 7)
            self.assertEqual(bool(value), locked)
        folder = Path(__file__).parents[1] / 'mcserver/data'
        meta = json.loads((folder / 'diode_analog.json').read_bytes())
        self.assertEqual(hashlib.sha256((folder / 'diode_support.bin').read_bytes()).hexdigest(), meta['rigid_sha256'])
        self.assertTrue(supports_diode(data.blocks.by_name['stone'].default))
        self.assertFalse(supports_diode(data.blocks.by_name['air'].default))

    def test_native_comparison_and_72_storage_signals(self):
        from mcserver.game_data import game_data

        for mode, rear, side, output, powered in NATIVE['compare_cases']:
            level = comparison(rear, side, mode == 'subtract')
            self.assertEqual(level, output)
            self.assertEqual(bool(level), powered)
        for size, items, strength in NATIVE['storage_cases']:
            slots = (ItemStack(item, count) for item, count in items)
            self.assertEqual(container_signal(slots, size, game_data().item_stacks), strength)


class DiodeDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_priorities_order_equal_deadlines_with_stable_ties(self):
        clock = Clock()
        observed = []

        async def record(value):
            observed.append(value)

        queue = DeadlineQueue(record, auto=False, clock=clock, fanout=1)
        self.addAsyncCleanup(queue.close)
        for value, priority in (('first', -1), ('normal', 0), ('high', -3), ('second', -1)):
            queue.set(value, clock.now, priority=priority)
        for _ in range(90):
            queue.set('replace', clock.now + 10, priority=-2)
        queue.discard('replace')
        while await queue.step():
            pass
        self.assertEqual(observed, ['high', 'first', 'second', 'normal'])


class DiodeCircuitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('circuit', PlatformGenerator(radius=64), game_mode=1)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.items = ItemEntitiesModule(self.inventory, physics=False, auto_tick=False, clock=self.clock)
        self.chests = ContainerModule(self.inventory)
        self.hoppers = HopperModule(self.inventory, auto_tick=False, clock=self.clock)
        self.processing = ProcessingModule(self.inventory, auto_tick=False, clock=self.clock)
        self.redstone = RedstoneModule(items=self.items, auto_tick=False, clock=self.clock)
        for module in (self.inventory, self.items, CreativeModule(inventory=self.inventory),
                       SurvivalModule(self.inventory, self.items, auto_tick=False), self.chests,
                       self.hoppers, self.processing):
            self.server.install(module)
        self.handle = self.server.install(self.redstone)
        self.data = self.redstone.data.blocks
        self.sequence = 0
        self.addAsyncCleanup(self.shutdown)

    async def shutdown(self):
        await self.server.shutdown()
        self.assertFalse(self.redstone.queue.pending or self.redstone.diodes.chunks or self.redstone.diodes.outputs)

    async def listen(self):
        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier)
        socket = await self.server.start()
        self.port = socket.sockets[0].getsockname()[1]

    async def join(self, name='Builder'):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client

    def put(self, position, name, **params):
        state = self.data.by_name[name].state(**params)
        self.world.set_block(*position, state)
        return state

    def properties(self, position):
        return self.data.properties(self.world.get_block(*position))

    async def at(self, tick):
        self.clock.now = self.redstone.diodes.origin + tick / 20
        await settle(self, self.redstone)

    def deadline(self, key):
        deadline, serial = self.redstone.queue.pending[key]
        return next((time, priority) for time, priority, order, target in self.redstone.queue.heap
                    if target == key and (time, order) == (deadline, serial))

    async def click(self, client, pos, face=1):
        self.sequence += 1
        start = len(client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, pos)
        writer.write_varint(face).write_float(.5).write_float(.5).write_float(.5)
        writer.write_bool(False).write_bool(False).write_varint(self.sequence)
        await client.send(UseItemOn.ID, writer.getvalue())
        await client.until('acknowledge_player_digging',
                           lambda body: PacketReader(body).read_varint() == self.sequence, start)
        return start

    async def test_short_pulse_survives_same_tick_input_loss_and_outputs_only_forward(self):
        rear, front, side = (1, 64, -1), (1, 64, 1), (2, 64, 0)
        self.put(REPEATER, 'repeater', facing='north')
        self.put(front, 'redstone_lamp')
        self.put(side, 'redstone_lamp')
        await self.at(0)
        self.put(rear, 'redstone_block')
        key = self.world, REPEATER, TRANSITION
        rise, powered, off, unpowered = NATIVE['short_pulse']
        delay, priority = rise[0]
        self.assertEqual(self.deadline(key), (self.clock.now + delay/20, priority))
        self.put(rear, 'air')
        await self.at(1)
        self.assertEqual(self.world.get_block(*REPEATER), unpowered)
        await self.at(2)
        self.assertEqual(self.world.get_block(*REPEATER), powered)
        delay, priority = off[0]
        due, rank = self.deadline(key)
        self.assertAlmostEqual(due, self.clock.now + delay/20)
        self.assertEqual(rank, priority)
        self.assertEqual(self.world.get_block(*front), self.redstone.data.lamp_on)
        self.assertEqual(self.world.get_block(*side), self.redstone.data.lamp_off)
        await self.at(4)
        self.assertEqual(self.world.get_block(*REPEATER), unpowered)
        await self.at(8.001)
        self.assertEqual(self.world.get_block(*front), self.redstone.data.lamp_off)
        self.assertFalse(self.redstone.queue.pending)

    async def test_locked_repeater_retains_output_then_retimes_on_unlock(self):
        side, side_input, rear = (2, 64, 0), (3, 64, 0), (1, 64, -1)
        self.put(REPEATER, 'repeater', facing='north', delay=4)
        self.put(side, 'repeater', facing='east')
        self.put(rear, 'redstone_block')
        await self.at(7)
        self.assertFalse(self.properties(REPEATER)['powered'])
        await self.at(8)
        self.assertTrue(self.properties(REPEATER)['powered'])
        self.put(side_input, 'redstone_block')
        await self.at(10)
        self.assertTrue(self.properties(REPEATER)['locked'])
        self.put(rear, 'air')
        await self.at(30)
        self.assertTrue(self.properties(REPEATER)['powered'])
        self.put(side_input, 'air')
        await self.at(32)
        self.assertFalse(self.properties(REPEATER)['locked'])
        await self.at(39)
        self.assertTrue(self.properties(REPEATER)['powered'])
        await self.at(40)
        self.assertFalse(self.properties(REPEATER)['powered'])

    async def test_repeater_priority_uses_nearby_diode_orientation(self):
        front, rear = (1, 64, 1), (1, 64, -1)
        self.put(REPEATER, 'repeater', facing='north')
        self.put(front, 'repeater', facing='east')
        self.put(rear, 'redstone_block')
        key = self.world, REPEATER, TRANSITION
        self.assertEqual(self.deadline(key)[1], -3)
        await self.at(2)
        self.assertTrue(self.properties(front)['locked'])
        self.assertFalse(self.properties(front)['powered'])

    async def test_comparator_publishes_analog_changes_without_changing_the_powered_state(self):
        hopper_pos, wire = (3, 64, -1), (3, 64, 1)
        self.put(hopper_pos, 'hopper')
        hopper = self.hoppers.create(self.world, hopper_pos)
        self.put(COMPARATOR, 'comparator', facing='north')
        self.put(wire, 'redstone_wire')
        await self.at(0)
        stack = self.inventory.item('iron_ingot', 1)
        await self.hoppers.set_item(hopper, 0, stack)
        await self.at(1)
        self.assertEqual(self.redstone.diodes.output(self.world, COMPARATOR), 0)
        await self.at(2)
        self.assertEqual(self.redstone.diodes.output(self.world, COMPARATOR), 1)
        self.assertEqual(self.redstone.data.dust.power(self.world.get_block(*wire)), 1)
        powered = self.world.get_block(*COMPARATOR)
        await self.hoppers.set_item(hopper, 0, stack.with_count(64))
        await self.at(4)
        self.assertEqual(self.redstone.diodes.output(self.world, COMPARATOR), 3)
        self.assertEqual(self.redstone.data.dust.power(self.world.get_block(*wire)), 3)
        self.assertEqual(self.world.get_block(*COMPARATOR), powered)
        await self.hoppers.set_item(hopper, 0, None)
        await self.at(6)
        self.assertEqual(self.redstone.data.dust.power(self.world.get_block(*wire)), 0)
        self.assertFalse(self.redstone.diodes.outputs or self.redstone.queue.pending)

    async def test_comparator_reads_other_double_chest_half_through_one_solid_block(self):
        left, right = (15, 64, 1), (16, 64, 1)
        position, solid = (15, 64, 3), (15, 64, 2)
        self.put(left, 'chest', type='left')
        self.put(right, 'chest', type='right')
        self.put(solid, 'stone')
        self.put(position, 'comparator', facing='north')
        positions = self.chests._chest_positions(self.world, left)
        self.assertEqual(set(positions), {left, right})
        storage = self.chests._anchored_menu(self.world, positions)
        await self.chests.set_item(storage, 27 * positions.index(right), self.inventory.item('iron_ingot', 8))
        await self.at(2)
        self.assertEqual(self.redstone.diodes.output(self.world, position), 1)
        self.put(solid, 'glass')
        await self.at(4)
        self.assertFalse(self.properties(position)['powered'])
        self.put(solid, 'stone')
        await self.at(6)
        self.assertTrue(self.properties(position)['powered'])

    async def test_furnace_input_and_static_analog_sources_update_the_comparator(self):
        rear = (3, 64, -1)
        self.put(rear, 'furnace')
        machine = self.processing._machine_at(self.world, rear, 'furnace', create=True)
        self.put(COMPARATOR, 'comparator', facing='north')
        await self.processing.set_item(machine, 0, self.inventory.item('raw_iron', 64))
        await self.at(2)
        self.assertEqual(self.redstone.diodes.output(self.world, COMPARATOR), 5)
        self.put(rear, 'cake', bites=2)
        await self.at(4)
        self.assertEqual(self.redstone.diodes.output(self.world, COMPARATOR), 10)
        self.put(rear, 'water_cauldron', level=2)
        await self.at(6)
        self.assertEqual(self.redstone.diodes.output(self.world, COMPARATOR), 2)

    async def test_comparator_output_controls_a_hopper_and_clears_on_source_removal(self):
        rear, front = (3, 64, -1), (3, 64, 1)
        self.put(rear, 'water_cauldron', level=1)
        self.put(front, 'hopper')
        self.put(COMPARATOR, 'comparator', facing='north')
        await self.at(1)
        self.assertFalse(self.properties(front)['enabled'])
        self.assertTrue(self.redstone.powered_at(self.world, front))
        self.put(COMPARATOR, 'air')
        await self.at(1)
        self.assertTrue(self.properties(front)['enabled'])
        self.assertFalse(self.redstone.diodes.outputs or self.redstone.diodes.chunks)

    async def test_raw_support_loss_drops_the_device_and_cancels_pending_turn_on(self):
        self.put(REPEATER, 'repeater')
        self.put((1, 64, -1), 'redstone_block')
        self.assertIn((self.world, REPEATER, TRANSITION), self.redstone.queue.pending)
        self.put((1, 63, 0), 'air')
        await self.at(0)
        self.assertEqual(self.world.get_block(*REPEATER), 0)
        self.assertEqual([item.stack for item in self.items.items], [self.inventory.item('repeater')])
        self.assertFalse(self.redstone.queue.pending)

    async def test_a_single_comparator_slot_can_move_inside_one_atomic_edit(self):
        self.redstone.queue.capacity = 1
        state = self.put(REPEATER, 'comparator')
        self.assertEqual(self.redstone.diodes.count, 1)
        # The insertion appears before the removal in the same world transaction.
        self.assertTrue(self.world.set_blocks(((*COMPARATOR, state, False), (*REPEATER, 0, False))))
        self.assertEqual(self.redstone.diodes.count, 1)
        self.assertIsNone(self.redstone.diodes.block_entity_at(self.world, REPEATER))
        self.assertIsNotNone(self.redstone.diodes.block_entity_at(self.world, COMPARATOR))

    async def test_tcp_repeater_placement_and_delay_right_click_cycle(self):
        await self.listen()
        client = await self.join()
        actor, = self.world.players
        await self.inventory.set_item(actor, 36, self.inventory.item('repeater'))
        await self.click(client, (1, 63, 0))
        self.assertEqual(self.properties(REPEATER)['facing'], 'north')
        self.assertEqual(self.properties(REPEATER)['delay'], 1)
        for delay in (2, 3, 4, 1):
            start = await self.click(client, REPEATER)
            self.assertEqual(self.properties(REPEATER)['delay'], delay)
            self.assertTrue(any(name == 'block_change' for name, _ in client.packets[start:]))
        self.assertFalse(self.redstone.queue.pending)

    async def test_tcp_compare_mode_and_late_chunk_entity(self):
        self.put((3, 64, -1), 'redstone_block')
        self.put((4, 64, 0), 'redstone_block')
        self.put(COMPARATOR, 'comparator', facing='north')
        await self.at(1)
        self.assertTrue(self.properties(COMPARATOR)['powered'])
        await self.listen()
        actor = await self.join('Builder')
        spectator = await self.join('Watcher')
        record = next(rows for name, body in spectator.packets if name == 'map_chunk'
                      for cx, cz, rows in (chunk_rows(body),) if (cx, cz) == (0, 0))
        self.assertEqual(record[COMPARATOR], (NATIVE['comparator_entity'], b'\0'))
        start = len(spectator.packets)
        await self.click(actor, COMPARATOR)
        await self.at(1)
        await spectator.barrier()
        self.assertEqual(self.properties(COMPARATOR)['mode'], 'subtract')
        self.assertFalse(self.properties(COMPARATOR)['powered'])
        self.assertTrue(any(NATIVE['comparator_sound'].encode() in body for _, body in spectator.packets[start:]))
        await self.click(actor, COMPARATOR)
        await self.at(1)
        self.assertTrue(self.properties(COMPARATOR)['powered'])
