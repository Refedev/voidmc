import asyncio
import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

from mcserver import CommandEvent, PlatformGenerator, PlayerDamageEvent, PlayerLoginEvent, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.breathing import BreathingModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.food import FoodModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.entities import EntityMetadata
from mcserver.protocol.packets.gameplay import PlayerInput, UseItem
from mcserver.protocol.packets.vitals import ClientCommand, EntityStatus
from mcserver.world.breathing import DRAIN, HOLD, REFILL, air_phase, breathing_data, decrease_air, head_water_surface
from mcserver.world.fire import fluid_data, fluid_height
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/breathing_native.json').read_bytes())


def wire(packet):
    writer = PacketWriter()
    packet.write(writer)
    return writer.getvalue()


def air_values(client, player, start=0):
    result = []
    for name, body in client.packets[start:]:
        if name != 'entity_metadata':
            continue
        reader = PacketReader(body)
        if reader.read_varint() != player.entity_id or reader.read_ubyte() != 1:
            continue
        assert reader.read_varint() == 1
        result.append(reader.read_varint())
        assert reader.read_ubyte() == 255 and not reader.remaining()
    return result


def drown_status(client, player, start=0):
    body = struct.pack('>iB', player.entity_id, 67)
    return client.packets[start:].count(('entity_status', body))


class BreathingRuleTests(unittest.TestCase):
    def test_native_metadata_and_particle_bytes(self):
        key, kind = breathing_data()['metadata']
        self.assertEqual((key, kind, EntityMetadata.ID, EntityStatus.ID), (1, 1, 0x63, 0x22))
        self.assertEqual([wire(EntityMetadata(301, ((key, kind, air),))).hex() for air in (299, -19, 0, 300)],
                         NATIVE['air_hex'])
        self.assertEqual(wire(EntityStatus(301, 67)).hex(), NATIVE['status_hex'])

    def test_native_surface_cases_and_bubble_columns(self):
        cells = {}
        room = SimpleNamespace(encoder=SimpleNamespace(min_y=-64, height=384),
                               get_block=lambda x, y, z: cells.get((x, y, z), 0))
        fluids, bubbles = fluid_data(), breathing_data()['bubbles']
        for water, above, height in NATIVE['surface_cases']:
            cells[(0, 64, 0)], cells[(0, 65, 0)] = water, above
            self.assertEqual(head_water_surface(room, 0, 64, 0, fluids, bubbles), 64 + height)
        for bubble in bubbles:
            cells[(0, 64, 0)] = bubble
            self.assertIsNone(head_water_surface(room, 0, 64, 0, fluids, bubbles))
        self.assertIsNone(head_water_surface(room, 0, 320, 0, fluids, bubbles))

    def test_native_recovery_threshold_and_protection_masks(self):
        full, recovery, threshold, damage = breathing_data()['air']
        self.assertEqual((full, recovery, threshold, damage), (300, 4, -20, 2.))
        for before, after, hurts in NATIVE['recovery_cases']:
            self.assertEqual(min(full, before + recovery), after)
            self.assertEqual(before <= threshold, hurts)
        for mask, protects, refills in NATIVE['protection_cases']:
            self.assertEqual(air_phase(True, mask, False), (REFILL if refills else HOLD) if protects else DRAIN)
            self.assertEqual(air_phase(True, mask, True), REFILL if refills else HOLD)
            self.assertEqual(air_phase(False, mask, False), REFILL)

    def test_native_respiration_draw_boundaries(self):
        for bonus, value, expected, calls in NATIVE['drain_cases']:
            with self.subTest(bonus=bonus, draw=value):
                draws = []

                def draw():
                    draws.append(value)
                    return value

                self.assertEqual(decrease_air(196, bonus, draw), expected)
                self.assertEqual(len(draws), calls)


class BreathingTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=8))
        self.world = self.server.create_instance('water', PlatformGenerator(radius=32), game_mode=0)
        self.other = self.server.create_instance('other', PlatformGenerator(radius=8), game_mode=0)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.vitals = VitalsModule(clock=self.clock)
        self.effects = StatusEffectsModule(self.vitals, auto_tick=False)
        self.inventory = PlayerInventoryModule()
        self.food = FoodModule(self.inventory, self.vitals, effects=self.effects, auto_tick=False)
        self.visibility = PlayerVisibilityModule(health=self.vitals.status, equipment=self.inventory.equipment,
                                                 extra_packets=self.effects.packets)
        for module in (self.vitals, self.effects, self.inventory, self.food):
            self.server.install(module)
        self.visibility_handle = self.server.install(self.visibility)
        self.breath = BreathingModule(self.vitals, inventory=self.inventory, effects=self.effects,
                                     visibility=self.visibility, auto_tick=False)
        self.handle = self.server.install(self.breath)
        self.clients = []
        self.water = interaction_data().by_name['water']
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))

        def login(event):
            if event.player.username == 'Other':
                event.instance = self.other
            elif event.player.username == 'Witness':
                event.spawn = (2.5, 64., .5)
            elif event.player.username == 'Creative':
                event.game_mode = 1

        self.server.events.on(PlayerLoginEvent, login)
        self.listener = await self.server.start()
        self.port = self.listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.listener.is_serving() or self.server._tasks or self.breath.queue.worker)
        self.assertFalse(self.breath._players or self.breath._columns or self.breath.queue.slots)

    async def connect(self, name='Diver'):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        player = next(p for world in self.server.instances.values() for p in world.players if p.username == name)
        return client, player

    def fill(self, level=0, *, y=65, x=0):
        return self.world.set_block(x, y, 0, self.water.state(level=level), fluid=True)

    async def step(self, count=1):
        for _ in range(count):
            self.clock.advance(.05)
            await self.breath.tick()

    async def test_stationary_eyes_react_to_changed_cell_above_water(self):
        client, player = await self.connect()
        self.assertFalse(self.breath.queue.slots)
        self.fill(4)
        self.assertFalse(self.breath.queue.slots)
        self.fill(y=66)
        await self.step(6)
        await client.barrier()
        self.assertEqual(air_values(client, player), list(range(299, 293, -1)))
        self.world.set_block(0, 66, 0, 0)
        await self.step(2)
        await client.barrier()
        self.assertEqual(air_values(client, player)[-2:], [298, 300])
        self.assertFalse(self.breath.queue.slots)
        slab = interaction_data().by_name['oak_slab']
        self.world.set_block(0, 65, 0, slab.state(waterlogged=True), fluid=True)
        # The exact top of a waterlogged source is inclusive.
        feet = 65 + fluid_height(8, 0) - breathing_data()['eye_heights']['standing']
        await player.teleport(.5, feet, .5)
        await self.step()
        self.assertEqual(self.breath.air(player), 299)
        await player.teleport(.5, feet + 1e-6, .5)
        await self.step()
        self.assertEqual(self.breath.air(player), 300)

    async def test_crouch_crosses_shallow_water_without_position_packet(self):
        self.fill(4)
        client, player = await self.connect()
        self.assertFalse(self.breath.queue.slots)
        await client.send(PlayerInput.ID, b'\x20')
        await client.barrier()
        await self.step()
        await client.barrier()
        self.assertEqual(air_values(client, player), [299])
        await client.send(PlayerInput.ID, b'\0')
        await client.barrier()
        await self.step()
        await client.barrier()
        self.assertEqual(air_values(client, player), [299, 300])
        self.assertFalse(self.breath.queue.slots)

    async def test_full_countdown_native_damage_and_particles_reach_owner_and_viewer(self):
        self.fill()
        client, player = await self.connect()
        viewer, _ = await self.connect('Witness')
        await self.step(319)
        self.assertEqual((self.breath.air(player), self.vitals.get(player).health), (-19, 20.))
        await self.step()
        for session in (client, viewer):
            await session.barrier()
            self.assertEqual(air_values(session, player)[-2:], [-19, 0])
            self.assertEqual(drown_status(session, player), 1)
        kind = self.server.registries.index_of('minecraft:damage_type', 'minecraft:drown')
        damage = next(PacketReader(body) for name, body in client.packets if name == 'damage_event')
        self.assertEqual([damage.read_varint() for _ in range(4)], [player.entity_id, kind, 0, 0])
        self.assertEqual(self.vitals.get(player).health, 18.)
        await self.step(20)
        self.assertEqual(self.vitals.get(player).health, 16.)

    async def test_respiration_uses_head_slot_and_cached_enchantment(self):
        self.fill()
        _, player = await self.connect()
        draws = iter((.25, .249999))
        self.breath.draw = lambda: next(draws)
        helmet = self.inventory.item('iron_helmet', enchantments={'respiration': 3})
        await self.inventory.set_item(player, 5, helmet)
        await self.step()
        self.assertEqual(self.breath.air(player), 300)
        await self.step()
        self.assertEqual(self.breath.air(player), 299)
        await self.inventory.set_item(player, 5, None)
        await self.inventory.set_item(player, 36, helmet)
        await self.step()
        self.assertEqual(self.breath.air(player), 298)
        self.assertIsNone(self.breath.queue.error)

    async def test_both_potions_use_native_duration_and_return_empty_bottle(self):
        self.fill()
        client, player = await self.connect()
        await self.step(8)
        for seq, (potion, duration) in enumerate((('water_breathing', 3600), ('long_water_breathing', 9600)), 1):
            await self.inventory.set_item(player, 36, self.inventory.item('potion', potion=potion))
            payload = PacketWriter().write_varint(0).write_varint(seq).write_float(0.).write_float(0.)
            await client.send(UseItem.ID, payload.getvalue())
            await client.barrier()
            self.assertIn(player, self.food._uses)
            self.clock.now = self.food._uses[player].deadline
            self.assertEqual(await self.food.queue.step(), 1)
            await client.barrier()
            effect = self.effects.get(player, 'water_breathing')
            self.assertAlmostEqual((effect.expires - self.clock()) * 20, duration)
            self.assertEqual(effect.flags, 6)
            self.assertEqual(self.inventory.inventories[player].held, self.inventory.item('glass_bottle'))
            await self.step(2)
            self.assertEqual(self.breath.air(player), 300)
            await self.effects.remove(player, 'water_breathing')
            await self.step()
            self.assertEqual(self.breath.air(player), 299)
        self.assertTrue(any(name == 'entity_effect' for name, body in client.packets))

    async def test_nautilus_holds_air_and_conduit_refills_until_effect_expires(self):
        self.fill()
        _, player = await self.connect()
        await self.step(10)
        await self.effects.apply(player, 'breath_of_the_nautilus', duration=30)
        await self.step()
        self.assertEqual(self.breath.air(player), 290)
        self.assertFalse(self.breath.queue.slots)
        await self.effects.apply(player, 'conduit_power', duration=6)
        await self.step(2)
        self.assertEqual(self.breath.air(player), 298)
        self.clock.now = self.effects.get(player, 'conduit_power').expires
        await self.effects.queue.step()
        await self.step()
        self.assertEqual(self.breath.air(player), 298)
        self.assertFalse(self.breath.queue.slots)
        self.clock.now = self.effects.get(player, 'breath_of_the_nautilus').expires
        await self.effects.queue.step()
        await self.step()
        self.assertEqual(self.breath.air(player), 297)

    async def test_creative_and_bubble_columns_allow_recovery(self):
        self.fill()
        self.fill(x=2)
        _, creative = await self.connect('Creative')
        await self.step()
        self.assertEqual(self.breath.air(creative), 300)
        self.assertFalse(self.breath.queue.slots)
        creative.game_mode = 0
        self.breath.refresh(creative)
        await self.step(5)
        self.assertEqual(self.breath.air(creative), 295)
        self.world.set_block(0, 65, 0, NATIVE['bubbles'][0], fluid=True)
        await self.step(2)
        self.assertEqual(self.breath.air(creative), 300)
        self.assertFalse(self.breath.queue.slots)

    async def test_teleport_during_damage_hook_cancels_stale_health_change(self):
        self.fill()
        client, player = await self.connect()
        self.breath._players[player].air = -19

        async def move(event):
            if event.damage_type == 'minecraft:drown':
                await event.player.teleport(2.5, 64., .5)

        self.server.events.on(PlayerDamageEvent, move)
        await self.step()
        await client.barrier()
        self.assertEqual(self.vitals.get(player).health, 20.)
        self.assertEqual(player.position, (2.5, 64., .5))
        self.assertEqual(drown_status(client, player), 1)
        await self.step()
        self.assertEqual(self.breath.air(player), 4)

    async def test_water_removal_while_owner_write_waits_rejects_stale_drowning(self):
        self.fill()
        client, player = await self.connect()
        self.breath._players[player].air = -19
        async with player.connection._send_lock:
            task = asyncio.create_task(self.step())
            async with asyncio.timeout(1):
                while self.breath.air(player) != 0:
                    await asyncio.sleep(0)
            self.world.set_block(0, 65, 0, 0)
        await task
        await client.barrier()
        self.assertEqual(drown_status(client, player), 0)
        self.assertEqual(self.vitals.get(player).health, 20.)
        await self.step()
        self.assertEqual(self.breath.air(player), 4)

    async def test_death_and_respawn_release_watch_then_start_with_full_air(self):
        self.fill()
        client, player = await self.connect()
        await self.step(3)
        self.assertEqual(self.breath.air(player), 297)
        self.assertTrue(await self.vitals.damage(player, 1000., bypass_immunity=True))
        self.assertFalse(self.breath._players or self.breath.queue.slots or self.breath._columns)
        self.assertIsNone(self.breath._detach_blocks)
        self.world.set_block(0, 65, 0, 0)
        await client.send(ClientCommand.ID, b'\0')
        await client.until('respawn')
        await client.load()
        await client.barrier()
        self.assertEqual(self.breath.air(player), 300)
        self.assertTrue(player in self.breath._players)
        self.assertFalse(self.breath.queue.slots)

    async def test_late_view_and_module_close_publish_current_air_and_reset(self):
        self.fill()
        client, player = await self.connect()
        await self.step(5)
        viewer, watcher = await self.connect('Watcher')
        other, _ = await self.connect('Other')
        self.assertEqual(air_values(viewer, player), [295])
        self.assertEqual(air_values(other, player), [])
        self.assertEqual(self.breath._columns[self.world, 0, 0], {player, watcher})
        self.fill(y=66)
        await self.step()
        self.assertEqual((self.breath.air(player), self.breath.air(watcher)), (294, 299))
        await watcher.teleport(2.5, 64., .5)
        self.assertIs(self.breath._columns[self.world, 0, 0], player)
        await self.handle.aclose()
        await client.barrier()
        await viewer.barrier()
        self.assertEqual(air_values(client, player)[-1], 300)
        self.assertEqual(air_values(viewer, player)[-1], 300)
        self.assertFalse(hasattr(self.visibility, '_spawn_packet_sources'))
        self.assertFalse(hasattr(self.server, '_breathing_service'))

    async def test_owner_only_policy_and_capacity_bound_remain_usable(self):
        await self.handle.aclose()
        await self.visibility_handle.aclose()
        self.breath = BreathingModule(self.vitals, auto_tick=False, max_players=1)
        self.handle = self.server.install(self.breath)
        self.fill()
        client, player = await self.connect()
        _, extra = await self.connect('Witness')
        self.assertFalse(self.breath.refresh(extra))
        await self.step()
        await client.barrier()
        self.assertEqual(air_values(client, player), [299])
        self.assertEqual(len(self.breath._players), 1)
