import asyncio
import hashlib
import json
from pathlib import Path
import struct
import unittest

from mcserver import BlockInteractEvent, CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.modules.arrows import ArrowsModule
from mcserver.modules.block_interaction import broadcast_changes
from mcserver.modules.block_rules import BlockInteractionRules
from mcserver.modules.creative import CreativeModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import UseItemOn, write_position
from mcserver.protocol.packets.play import SetPlayerPosition
from mcserver.world.redstone import redstone_data
from test_interactions import parse_changes
from test_visibility import RecordingClient
from test_vitals import Clock


class RedstoneDataTests(unittest.TestCase):
    def test_native_controls_and_packed_conductors(self):
        source = Path(__file__).parents[1] / 'mcserver' / 'data'
        raw = json.loads((source / 'redstone.json').read_bytes())
        data = redstone_data()
        self.assertEqual((raw['minecraft'], raw['protocol']), ('26.1', 775))
        self.assertEqual(len(data.controls), 31)
        receivers = {**raw['receivers'], 'minecraft:redstone_lamp': 'lamp', 'minecraft:hopper': 'hopper',
                     'minecraft:repeater': 'repeater', 'minecraft:comparator': 'comparator'}
        self.assertEqual(len(data.receivers), len(receivers))
        self.assertEqual(sum(len(control['states']) for control in raw['controls']), 420)
        self.assertEqual((data.lamp_off, data.lamp_on, data.lamp_delay), (9480, 9479, .2))
        self.assertEqual(len(data.conductors), 3735)
        self.assertEqual(hashlib.sha256(data.conductors).hexdigest(), raw['conductor_sha256'])
        self.assertEqual(hashlib.sha256(data.plate_support).hexdigest(), raw['plate_support_sha256'])
        self.assertTrue(data.conducting(data.blocks.by_name['stone'].default))
        self.assertFalse(data.conducting(data.blocks.by_name['glass'].default))
        for control in raw['controls']:
            name = control['name'].removeprefix('minecraft:')
            shared = data.control(data.blocks.by_name[name].default)
            for state, weak, direct, *_ in control['states']:
                self.assertIs(data.control(state), shared)
                self.assertEqual(data.emitted(state), (tuple(weak), tuple(direct)))
        for name, kind in receivers.items():
            block = data.blocks.by_name[name.removeprefix('minecraft:')]
            for state in range(block.minimum, block.maximum + 1):
                self.assertEqual(data.receiver(state), kind)
        for name, count, level in (
            ('light_weighted_pressure_plate', 2, 2), ('heavy_weighted_pressure_plate', 2, 1),
            ('heavy_weighted_pressure_plate', 11, 2), ('light_weighted_pressure_plate', 31, 15),
        ):
            block = data.blocks.by_name[name]
            control = data.control(block.default)
            self.assertEqual(data.plate_level(control, count), level)
            self.assertEqual(data.emitted(control.states[level])[0][0], level)


class RedstoneRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('redstone', PlatformGenerator(radius=32), game_mode=0)
        self.clock = Clock()
        self.data = redstone_data()

    async def asyncTearDown(self):
        await self.server.shutdown()

    def install(self, **options):
        self.redstone = RedstoneModule(clock=self.clock, auto_tick=False, **options)
        return self.server.install(self.redstone)

    def state(self, name, **properties):
        return self.data.blocks.by_name[name].state(**properties)

    def get(self, position):
        return self.world.get_block(*position)

    async def drain(self):
        for _ in range(100):
            if not await self.redstone.tick():
                self.assertIsNone(self.redstone.queue.error)
                return
        self.fail('redstone failed to settle')

    async def test_directional_conductor_and_delayed_lamp(self):
        self.install()
        lever, support, lamp, unpowered = (0, 64, 0), (0, 63, 0), (-1, 63, 0), (1, 65, 0)
        self.world.set_blocks((
            (*support, self.state('stone'), False),
            (*lamp, self.data.lamp_off, False),
            (0, 65, 0, self.state('stone'), False),
            (*unpowered, self.data.lamp_off, False),
            (*lever, self.state('lever', face='floor', powered=True), False),
        ))
        await self.drain()
        self.assertEqual(self.get(lamp), self.data.lamp_on)
        self.assertEqual(self.get(unpowered), self.data.lamp_off)
        # Losing the conducting support removes signal even with an unchanged source state.
        self.world.set_block(*support, self.state('glass'))
        await self.drain()
        self.clock.advance(.1)
        self.assertEqual(self.get(lamp), self.data.lamp_on)
        self.world.set_block(*support, self.state('stone'))
        await self.drain()
        self.clock.advance(.2)
        await self.drain()
        self.assertEqual(self.get(lamp), self.data.lamp_on)
        self.world.set_block(*lever, self.state('lever', face='floor', powered=False))
        await self.drain()
        self.clock.advance(.199)
        await self.drain()
        self.assertEqual(self.get(lamp), self.data.lamp_on)
        self.clock.advance(.002)
        await self.drain()
        self.assertEqual(self.get(lamp), self.data.lamp_off)

    async def test_door_pair_gate_and_waterlogged_trapdoor(self):
        self.install()
        door = ((1, 64, 0), (1, 65, 0))
        gate, trap, source = (-1, 64, 0), (0, 64, 1), (0, 64, 0)
        self.world.set_blocks((
            (*door[0], self.state('iron_door', half='lower', facing='north'), False),
            (*door[1], self.state('iron_door', half='upper', facing='north'), False),
            (*gate, self.state('oak_fence_gate', in_wall=True), False),
            (*trap, self.state('iron_trapdoor', waterlogged=True), True),
            (*source, self.state('redstone_block'), False),
        ))
        for powered in (True, False):
            await self.drain()
            for position in (*door, gate, trap):
                properties = self.data.blocks.properties(self.get(position))
                self.assertIs(properties['open'], powered)
                self.assertIs(properties['powered'], powered)
            self.assertTrue(self.data.blocks.properties(self.get(gate))['in_wall'])
            self.assertTrue(self.data.blocks.properties(self.get(trap))['waterlogged'])
            blocks = self.world._modified[(0, 0)]
            section, index = blocks._position(0, 64, 1)
            self.assertEqual(blocks._sections[section].value(index) & 1, 1)
            if powered:
                self.world.set_block(*source, 0)

    async def test_wooden_plate_items_weighted_plate_and_stone_mobs(self):
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        items = ItemEntitiesModule(inventory, physics=False, auto_tick=False)
        self.server.install(items)
        entities = LivingEntitiesModule()
        self.server.install(entities)
        handle = self.install(entities=entities, items=items)
        stone, wood, light = (2, 64, 0), (4, 64, 0), (6, 64, 0)
        for name, position in (
            ('stone_pressure_plate', stone), ('oak_pressure_plate', wood), ('light_weighted_pressure_plate', light),
        ):
            self.world.set_block(*position, self.state(name))
        await self.drain()
        await items.spawn(self.world, inventory.item('stone', 64), (2.5, 64., .5))
        drop = await items.spawn(self.world, inventory.item('stone', 64), (4.5, 64., .5))
        first = await items.spawn(self.world, inventory.item('stone', 64), (6.4, 64., .4))
        await items.spawn(self.world, inventory.item('stone', 8), (6.6, 64., .6))
        await self.drain()
        self.assertFalse(self.data.blocks.properties(self.get(stone))['powered'])
        self.assertTrue(self.data.blocks.properties(self.get(wood))['powered'])
        self.assertEqual(self.data.blocks.properties(self.get(light))['power'], 2)
        entities.create(self.world, 'pig', (2.5, 64., .5))
        await self.drain()
        self.assertTrue(self.data.blocks.properties(self.get(stone))['powered'])
        await items.remove(drop)
        await items.remove(first)
        self.clock.advance(.51)
        await self.drain()
        self.assertEqual(self.data.blocks.properties(self.get(light))['power'], 1)
        self.assertTrue(self.data.blocks.properties(self.get(wood))['powered'])
        self.clock.advance(.51)
        await self.drain()
        self.assertFalse(self.data.blocks.properties(self.get(wood))['powered'])
        await handle.aclose()
        self.assertFalse(hasattr(items, '_redstone_contact'))
        self.assertFalse(hasattr(entities, '_redstone_contact'))

    async def test_wooden_button_is_held_by_an_arrow(self):
        inventory = PlayerInventoryModule()
        vitals = VitalsModule(clock=self.clock)
        self.server.install(inventory)
        self.server.install(vitals)
        arrows = ArrowsModule(inventory, vitals, auto_tick=False)
        self.server.install(arrows)
        self.install(arrows=arrows)
        stone, wood = (2, 64, 0), (4, 64, 0)
        for name, position in (('stone_button', stone), ('oak_button', wood)):
            self.world.set_block(*position, self.state(name, face='floor', facing='north'))
        await self.drain()
        await arrows.spawn(self.world, (2.5, 64.015625, .5), (0., -.1, 0.))
        arrow = await arrows.spawn(self.world, (4.5, 64.015625, .5), (0., -.1, 0.))
        await self.drain()
        self.assertFalse(self.data.blocks.properties(self.get(stone))['powered'])
        self.assertTrue(self.data.blocks.properties(self.get(wood))['powered'])
        self.clock.advance(1.51)
        await self.drain()
        self.assertTrue(self.data.blocks.properties(self.get(wood))['powered'])
        await arrows.remove(arrow)
        self.clock.advance(1.51)
        await self.drain()
        self.assertFalse(self.data.blocks.properties(self.get(wood))['powered'])

    async def test_chunk_reset_updates_powered_neighbor_across_border(self):
        self.install()
        source, lamp = (15, 64, 0), (16, 64, 0)
        other = self.server.create_instance('other', PlatformGenerator(radius=32))
        other.set_block(*source, self.state('redstone_block'))
        other.set_block(*lamp, self.data.lamp_off)
        self.world.set_block(*source, self.state('redstone_block'))
        self.world.set_block(*lamp, self.data.lamp_off)
        await self.drain()
        self.assertEqual(self.get(lamp), self.data.lamp_on)
        self.world.reset_blocks(0, 0)
        await self.drain()
        self.clock.advance(.21)
        await self.drain()
        self.assertEqual(self.get(lamp), self.data.lamp_off)
        self.assertEqual(other.get_block(*lamp), self.data.lamp_on)

    async def test_plate_support_accepts_center_and_removes_plate_with_support(self):
        self.install()
        fence = self.state('oak_fence')
        plate = self.state('stone_pressure_plate')
        self.assertTrue(self.data.supports_plate(fence))
        self.assertFalse(self.data.supports_plate(0))
        self.assertFalse(self.data.supports_plate(self.state('oak_slab', type='bottom')))
        self.world.set_block(2, 64, 0, fence)
        self.world.set_block(2, 65, 0, plate)
        rules = BlockInteractionRules()
        plan = rules.break_block(self.world, (2, 64, 0))
        self.assertEqual(plan.changes, {(2, 64, 0): 0, (2, 65, 0): 0})

    async def test_default_service_is_idle_and_commit_listener_formats_remain_compatible(self):
        tasks_before = asyncio.all_tasks()
        redstone = RedstoneModule()
        handle = self.server.install(redstone)
        self.assertEqual(asyncio.all_tasks(), tasks_before)
        plain, old_states = [], []
        remove_plain = self.server.observe_block_commits(lambda _w, changes, reset: plain.append((changes, reset)))
        remove_old = self.server.observe_block_commits(
            lambda _w, changes, reset: old_states.append((changes, reset)), previous=True,
        )
        stone, glass = self.state('stone'), self.state('glass')
        self.world.set_block(2, 64, 0, stone)
        self.world.set_blocks(((2, 64, 0, glass, False), (3, 64, 0, stone, False)))
        self.world.reset_blocks(0, 0)
        self.assertEqual(plain, [
            (((2, 64, 0, stone),), None), (((2, 64, 0, glass), (3, 64, 0, stone)), None), (None, (0, 0)),
        ])
        self.assertEqual(old_states, [
            (((2, 64, 0, 0, stone),), None), (((2, 64, 0, stone, glass), (3, 64, 0, 0, stone)), None), (None, (0, 0)),
        ])
        self.assertIsNone(redstone.queue.worker)
        remove_old()
        remove_old()
        await handle.aclose()
        self.assertFalse(hasattr(self.server, '_block_history_observers'))
        self.assertFalse(hasattr(self.server, '_redstone'))
        remove_plain()


class RedstoneTcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        self.world = self.server.create_instance('wire', PlatformGenerator(radius=16), game_mode=1)
        self.server.default_instance = self.world
        self.server.install(CreativeModule())
        self.clock = Clock()
        self.redstone = RedstoneModule(auto_tick=False, clock=self.clock, max_pending=8)
        self.server.install(self.redstone)
        self.data = self.redstone.data
        self.button, self.lamp = (2, 64, 0), (3, 64, 0)
        self.off = self.data.blocks.by_name['stone_button'].state(face='floor', facing='west', powered=False)
        self.on = self.data.pressed(self.off, True)
        self.world.set_block(*self.button, self.off)
        self.world.set_block(*self.lamp, self.data.lamp_off)
        while await self.redstone.tick():
            pass

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier)
        server = await self.server.start()
        self.client = await RecordingClient.open(server.sockets[0].getsockname()[1])
        await self.client.configure('SwitchTest')
        await self.client.load()

    async def asyncTearDown(self):
        if hasattr(self, 'client'):
            await self.client.close()
        await self.server.shutdown()

    async def press(self, sequence):
        start = len(self.client.packets)
        writer = PacketWriter().write_varint(0)
        write_position(writer, self.button)
        writer.write_varint(1).write_float(.5).write_float(.125).write_float(.5)
        writer.write_bool(False).write_bool(False).write_varint(sequence)
        await self.client.send(UseItemOn.ID, writer.getvalue())
        await self.client.until('acknowledge_player_digging', lambda body: PacketReader(body).read_varint() == sequence, start)
        return parse_changes(self.client.packets[start:])

    async def test_button_veto_native_countdown_and_updates_over_tcp(self):
        unlisten = self.server.events.on(BlockInteractEvent, lambda event: setattr(event, 'cancelled', True))
        self.assertEqual((await self.press(1))[self.button], self.off)
        self.assertEqual(self.redstone.queue.slots, {})
        unlisten()
        self.assertEqual((await self.press(2))[self.button], self.on)
        start = len(self.client.packets)
        while await self.redstone.tick():
            pass
        await self.client.barrier()
        self.assertEqual(parse_changes(self.client.packets[start:])[self.lamp], self.data.lamp_on)
        self.clock.advance(.8)
        await self.press(3)
        self.clock.advance(.21)
        start = len(self.client.packets)
        while await self.redstone.tick():
            pass
        await self.client.barrier()
        self.assertEqual(parse_changes(self.client.packets[start:])[self.button], self.off)
        self.assertEqual(self.world.get_block(*self.lamp), self.data.lamp_on)
        self.clock.advance(.21)
        start = len(self.client.packets)
        while await self.redstone.tick():
            pass
        await self.client.barrier()
        self.assertEqual(parse_changes(self.client.packets[start:])[self.lamp], self.data.lamp_off)
        self.assertIsNone(self.redstone.queue.error)

    async def test_player_step_and_release_through_accepted_motion(self):
        pos = (2, 64, 1)
        plate = self.data.blocks.by_name['stone_pressure_plate']
        self.world.set_block(*pos, plate.default)
        while await self.redstone.tick():
            pass
        await self.client.send(SetPlayerPosition.ID, struct.pack('>dddB', 2.5, 64., 1.5, 1))
        await self.client.barrier()
        start = len(self.client.packets)
        while await self.redstone.tick():
            pass
        await self.client.barrier()
        self.assertEqual(parse_changes(self.client.packets[start:])[pos], plate.state(powered=True))
        await self.client.send(SetPlayerPosition.ID, struct.pack('>dddB', .5, 64., .5, 1))
        await self.client.barrier()
        self.clock.advance(1.01)
        start = len(self.client.packets)
        while await self.redstone.tick():
            pass
        await self.client.barrier()
        self.assertEqual(parse_changes(self.client.packets[start:])[pos], plate.default)

    async def test_saturated_timer_budget_rejects_press_without_partial_change(self):
        keys = [(self.world, (i, 70, 0), 0) for i in range(self.redstone.queue.capacity)]
        reservations = [self.redstone.queue.reserve(key) for key in keys]
        try:
            self.assertEqual((await self.press(1))[self.button], self.off)
            self.assertEqual(self.world.get_block(*self.lamp), self.data.lamp_off)
            self.assertEqual(self.redstone.capacity_hits, 1)
        finally:
            for reservation in reservations:
                reservation.abort()
        self.assertEqual((await self.press(2))[self.button], self.on)

    async def test_queued_viewer_update_reads_state_under_connection_lock(self):
        player, = self.world.players
        start = len(self.client.packets)
        async with player.connection._send_lock:
            pending = asyncio.create_task(broadcast_changes(self.world, {self.lamp: self.data.lamp_off}))
            for _ in range(10):
                await asyncio.sleep(0)
                if player.connection._send_lock._waiters:
                    break
            self.assertTrue(player.connection._send_lock._waiters)
            self.world.set_block(*self.lamp, self.data.lamp_on)
        await pending
        await self.client.barrier()
        self.assertEqual(parse_changes(self.client.packets[start:])[self.lamp], self.data.lamp_on)
