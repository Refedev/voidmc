import asyncio
import json
from pathlib import Path
import unittest

from mcserver import (BlockInteractEvent, CommandEvent, PlatformGenerator, PlayerLoginEvent,
                      PlayerWorldChangedEvent, PlayerWorldResetEvent, Server, ServerConfig)
from mcserver.modules.creative import CreativeModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.nether_portals import NetherPortalModule, PORTAL_RULES
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.sleep import SleepModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import (ClientAbilities, UseItemOn, write_position)
from mcserver.protocol.packets.play import (ChatCommand, SetPlayerPositionAndRotation)
from mcserver.protocol.packets.vitals import ClientCommand, Respawn
from mcserver.world.nether_portal import PortalFrame, PortalGeometry
from test_visibility import RecordingClient, parse_spawn
from test_sleep import bed_states
from test_vitals import Clock, health, respawn


NETHER = {'dimension': 'minecraft:the_nether', 'biome': 'minecraft:nether_wastes'}
NATIVE = json.loads((Path(__file__).parent / 'data' / 'nether-portals-native.json').read_bytes())


def outline(world, geometry, frame):
    for pos in frame.outline():
        world.set_block(*pos, geometry.obsidian)


class PortalGeometryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('world')
        self.nether = self.server.create_instance('nether', **NETHER)
        self.geometry = PortalGeometry()

    async def asyncTearDown(self):
        await self.server.shutdown()

    async def test_minimum_maximum_axes_and_optional_corners(self):
        portals = NetherPortalModule(self.world, self.nether, auto_tick=False)
        self.server.install(portals)
        for frame in (PortalFrame((-1, 64, 0), 'x', 2, 3), PortalFrame((3, 52, -17), 'z', 21, 21)):
            outline(self.world, self.geometry, frame)
            self.assertEqual(await portals.activate(self.world, frame.cell(frame.width - 1, frame.height - 1)), frame)
            self.assertTrue(self.geometry.intact(self.world, frame))
            self.assertEqual(self.world.get_block(*frame.cell(-1, -1)), 0)
        self.assertEqual(len(portals.frames(self.world)), 2)

    async def test_missing_frame_and_obstructed_interior_are_rejected(self):
        frame = PortalFrame((0, 64, 0), 'x', 2, 3)
        outline(self.world, self.geometry, frame)
        self.world.set_block(*frame.cell(0, -1), 0)
        self.assertIsNone(self.geometry.ignition(self.world, frame.base))
        self.world.set_block(*frame.cell(0, -1), self.geometry.obsidian)
        self.world.set_block(*frame.cell(1, 2), 1)
        self.assertIsNone(self.geometry.ignition(self.world, frame.base))

    async def test_native_respawn_wire_portal_geometry_and_scale(self):
        world, nether = self.world, self.nether
        self.assertEqual([world.encoder.coordinate_scale / nether.encoder.coordinate_scale,
                          nether.encoder.coordinate_scale / world.encoder.coordinate_scale], NATIVE['scale'])
        self.assertEqual(list(self.geometry.states.values()), NATIVE['states'])
        packet = Respawn(nether.encoder.dimension_type_id, nether.level_name, 0, 0, True,
                         (world.level_name, (3, 64, 5)), portal_cooldown=10)
        writer = PacketWriter().write_varint(packet.ID)
        packet.write(writer)
        self.assertEqual(writer.getvalue().hex(), NATIVE['respawn'])
        cases = [('x',2,3),('z',21,21),('x',1,3),('x',2,2),('z',22,3),('z',2,22)]
        for (axis, width, height), valid in zip(cases, NATIVE['frames']):
            with self.subTest(axis=axis,width=width,height=height):
                frame = PortalFrame((-4,60,-17),axis,width,height)
                outline(world,self.geometry,frame)
                self.assertEqual(self.geometry.find(world,frame.base,axis) is not None,valid)
                world.reset_blocks()
    async def test_caps_preserve_unlit_cells_and_removing_frame_collapses_only_portal(self):
        portals = NetherPortalModule(self.world, self.nether, max_frames=1, auto_tick=False)
        self.server.install(portals)
        first = PortalFrame((0, 60, 0), 'x', 2, 3)
        second = PortalFrame((8, 60, 0), 'z', 2, 3)
        for frame in (first, second):
            outline(self.world, self.geometry, frame)
        self.assertEqual(await portals.activate(self.world, first.base), first)
        self.assertIsNone(await portals.activate(self.world, second.base))
        self.assertEqual(self.world.get_block(*second.base), 0)
        self.world.set_block(*first.cell(-1, 1), 0)
        self.world.set_block(*first.cell(0, 0), 1)
        await portals.tick()
        self.assertEqual(portals.frames(self.world), ())
        self.assertEqual(self.world.get_block(*first.base), 1)
        self.assertTrue(all(self.world.get_block(*p) == 0 for p in first.interior() if p != first.base))
        self.assertEqual(await portals.activate(self.world, second.base), second)
        self.world.reset_blocks()
        await portals.tick()
        self.assertEqual(portals.frames(self.world), ())

    async def test_removed_instance_releases_index_and_idle_worker(self):
        portals = NetherPortalModule(self.world, self.nether)
        self.server.install(portals)
        frame = PortalFrame((0, 60, 0), 'x', 2, 3)
        outline(self.nether, self.geometry, frame)
        await portals.activate(self.nether, frame.base)
        self.assertIsNone(portals._worker)
        self.server.remove_instance(self.nether)
        if portals._worker is not None:
            await portals._worker
        self.assertFalse(portals.frames(self.nether))
        self.assertFalse(portals._index)
        self.assertFalse(portals._dirty)
        self.assertIsNone(portals._worker)


class PortalNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        cfg = ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=8)
        self.server = Server(cfg)
        self.world = self.server.create_instance('world', PlatformGenerator(radius=32), game_mode=0)
        self.nether = self.server.create_instance('nether', **NETHER)
        self.arena = self.server.create_instance('arena', PlatformGenerator(radius=8))
        self.server.default_instance = self.world
        self.clock = Clock()
        self.vitals = VitalsModule(clock=self.clock)
        self.inventory = PlayerInventoryModule()
        items = ItemEntitiesModule(self.inventory, auto_tick=False, physics=False)
        creative = CreativeModule(inventory=self.inventory)
        survival = SurvivalModule(self.inventory, items, auto_tick=False)
        self.effects = StatusEffectsModule(self.vitals, auto_tick=False)
        self.visibility = PlayerVisibilityModule(equipment=self.inventory.equipment, health=self.vitals.status,
                                                 extra_packets=self.effects.packets)
        self.sleep = SleepModule(self.inventory, self.vitals, visibility=self.visibility, auto_tick=False)
        self.entities = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.portals = NetherPortalModule(self.world, self.nether, entities=self.entities,
                                          auto_tick=False, clock=self.clock)
        self.rules = GameRulesModule(extra_rules=PORTAL_RULES)
        for module in (self.vitals, self.inventory, items, creative, survival, self.effects,
                       self.visibility, self.sleep, self.entities, self.portals, self.rules):
            self.server.install(module)
        self.changed = []
        self.resets = []
        self.server.events.on(PlayerWorldChangedEvent, self.changed.append)
        self.server.events.on(PlayerWorldResetEvent, self.resets.append)

        def select(event):
            if event.player.username == 'NetherPeer':
                event.instance = self.nether
            if event.player.username.startswith('Creative'):
                event.game_mode = 1

        async def command(event):
            if event.command == 'switch':
                self.assertTrue(event.player.transfer(self.nether))
            else:
                await event.player.send_message('barrier')

        self.server.events.on(PlayerLoginEvent, select)
        self.server.events.on(CommandEvent, command)
        listener = await self.server.start()
        self.port = listener.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections)
        self.assertIsNone(self.portals._worker)

    async def client(self, name='Player', *, load=True, world=None):
        client = await RecordingClient.open(self.port)
        client.username = name
        self.clients.append(client)
        await client.configure(name)
        if load:
            await client.load(sections=(world or self.world).encoder.section_count)
            await client.barrier()
        return client

    def player(self, client):
        return next(p for world in self.server.instances.values() for p in world.players if p.username == client.username)

    async def next_batch(self, client):
        packets = 0
        while True:
            _, reader = await asyncio.wait_for(client.recv(), 3)
            name = client.packets[-1][0]
            if name == 'position':
                await client.send(0, PacketWriter().write_varint(reader.read_varint()).getvalue())
            elif name == 'map_chunk':
                packets += 1
            elif name == 'chunk_batch_finished':
                self.assertEqual(reader.read_varint(), packets)
                return

    async def read_transfer(self, client, world, start):
        packet = respawn(await client.until('respawn', start=start))
        await client.load(sections=world.encoder.section_count)
        await client.barrier()
        self.assertEqual((packet['dimension'], packet['dimension_type'], packet['copy']),
                         (world.level_name, world.encoder.dimension_type_id, 3))
        return packet

    async def move(self, client, point, yaw=0.):
        w = PacketWriter()
        for value in point:
            w.write_double(value)
        await client.send(SetPlayerPositionAndRotation.ID, w.write_float(yaw).write_float(0.).write_ubyte(1).getvalue())
        await client.barrier()

    async def light(self, world, frame):
        outline(world, self.portals.geometry, frame)
        self.assertEqual(await self.portals.activate(world, frame.base), frame)

    async def test_living_transfer_waits_for_target_chunk_ack_and_removes_old_body(self):
        await self.light(self.world, PortalFrame((8, 65, 0), 'x', 2, 3))
        await self.light(self.nether, PortalFrame((1, 65, 0), 'z', 2, 3))
        local = await self.client()
        remote = await self.client('NetherPeer', load=False)
        await self.next_batch(remote)
        pig = await self.entities.spawn(self.world, 'pig', (9., 65., .5), baby=True)
        await local.barrier()
        self.assertTrue(self.entities.visible_to(self.player(local), pig))
        start = len(local.packets)
        await self.portals.tick()
        self.assertIs(pig.instance, self.nether)
        await local.barrier()
        removes = [PacketReader(b) for n,b in local.packets[start:] if n=='entity_destroy']
        self.assertEqual([(r.read_varint(),r.read_varint()) for r in removes], [(1,pig.entity_id)])
        await remote.barrier()
        self.assertFalse(self.entities.visible_to(self.player(remote), pig))
        self.assertFalse(any(n=='spawn_entity' for n,_ in remote.packets))
        await remote.ack()
        spawn = parse_spawn(await remote.until('spawn_entity'))
        self.assertEqual((spawn['uuid'],spawn['id'],spawn['position']), (pig.uuid,pig.entity_id,pig.position))
        self.assertFalse(self.changed)
        self.assertFalse(self.resets)

    async def test_login_advertises_logical_world_keys_and_live_transfer_preserves_state(self):
        client = await self.client()
        player = self.player(client)
        login = PacketReader(await client.until('login'))
        self.assertEqual(login.read_int(), player.entity_id)
        self.assertFalse(login.read_bool())
        levels = {login.read_string() for _ in range(login.read_varint())}
        self.assertEqual(levels, {w.level_name for w in (self.world, self.nether, self.arena)})
        self.assertNotEqual(self.world.level_name, self.arena.level_name)
        await self.inventory.set_item(player, 38, self.inventory.item('diamond', 3))
        await self.vitals.damage(player, 3)
        await self.vitals.set_food(player, 11, 2.)
        await self.vitals.set_experience(player, .5, 7, 53)
        await self.effects.apply(player, 'night_vision')
        await client.barrier()
        start = len(client.packets)
        self.assertTrue(player.transfer(self.nether, position=(2.5, 70., 4.5), rotation=(32., -7.)))
        self.assertFalse(player.transfer(self.nether))
        await self.read_transfer(client, self.nether, start)
        self.assertEqual(player.position, (2.5, 70., 4.5))
        self.assertEqual(player.rotation, (32., -7.))
        self.assertNotIn(player, self.world.players)
        self.assertIn(player, self.nether.players)
        self.assertEqual(self.inventory.inventories[player].slots[38].count, 3)
        self.assertEqual(health(await client.until('update_health', start=start)), (17., 11, 2.))
        self.assertEqual(self.vitals.get(player).experience, 53)
        self.assertIsNotNone(self.effects.get(player, 'night_vision'))
        self.assertTrue(await client.until('entity_effect', start=start))
        self.assertIs(self.changed[-1].previous_instance, self.world)
        self.assertIs(self.changed[-1].instance, self.nether)
        self.assertTrue(self.resets[-1].preserve_data)

    async def test_packet_callback_drains_old_ack_before_world_change(self):
        client = await self.client(load=False)
        await self.next_batch(client)
        player = self.player(client)
        start = len(client.packets)
        await client.send(ChatCommand.ID, PacketWriter().write_string('switch').getvalue())
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(client.recv(), .05)
        self.assertIs(player.instance, self.world)
        self.assertFalse(player.can_interact)
        await client.ack()
        await self.read_transfer(client, self.nether, start)
        self.assertTrue(player.has_chunk(0, 0))

    async def test_removed_destination_recovers_source_chunk_stream(self):
        client = await self.client(load=False)
        await self.next_batch(client)
        player = self.player(client)
        self.assertTrue(player.transfer(self.nether))
        self.server.remove_instance(self.nether)
        await client.ack()
        chunks, _, _ = await client.load()
        await client.barrier()
        self.assertEqual(len(chunks), 25)
        self.assertIs(player.instance, self.world)
        self.assertTrue(player.has_chunk(0, 0))
        self.assertTrue(player.can_interact)
        self.assertFalse(self.changed)
        self.assertNotIn('respawn', {name for name, _ in client.packets})

    async def test_death_while_transfer_waits_for_ack_keeps_respawn_in_home(self):
        client = await self.client(load=False)
        await self.next_batch(client)
        player = self.player(client)
        self.assertTrue(player.transfer(self.nether))
        self.assertTrue(await self.vitals.damage(player, 1000., bypass_immunity=True))
        await client.until('death_combat_event')
        await client.send(ClientCommand.ID, b'\0')
        await client.ack()
        async with asyncio.timeout(3):
            while True:
                _, reader = await client.recv()
                kind = client.packets[-1][0]
                if kind == 'respawn':
                    data = respawn(reader.read_rest())
                    break
                if kind == 'chunk_batch_finished':
                    await client.ack()
        self.assertEqual(data['dimension'], self.world.level_name)
        await client.load()
        await client.barrier()
        self.assertFalse(self.changed)
        self.assertIs(player.instance,self.world)
        self.assertTrue(player.can_interact)
        self.assertEqual(self.vitals.get(player).health,20.)

    async def test_visibility_moves_profiles_and_creative_flight_to_destination(self):
        traveller = await self.client('CreativeTravel')
        source = await self.client('SourcePeer')
        target = await self.client('NetherPeer', world=self.nether)
        player = self.player(traveller)
        await traveller.send(ClientAbilities.ID, b'\x02')
        await traveller.barrier()
        await source.until('spawn_entity', lambda body: parse_spawn(body)['id'] == player.entity_id)
        source_start, target_start, traveller_start = map(lambda c: len(c.packets), (source, target, traveller))
        self.assertTrue(player.transfer(self.nether))
        await self.read_transfer(traveller, self.nether, traveller_start)
        await source.until('entity_destroy', start=source_start)
        profile = PacketReader(await source.until('player_remove', start=source_start))
        self.assertEqual((profile.read_varint(), profile.read_bytes(16)), (1, player.uuid.bytes))
        await target.until('spawn_entity', lambda body: parse_spawn(body)['id'] == player.entity_id, target_start)
        await traveller.until('spawn_entity', lambda body: parse_spawn(body)['id'] == self.player(target).entity_id,
                              traveller_start)
        abilities = PacketReader(await traveller.until('abilities', start=traveller_start))
        self.assertEqual(abilities.read_ubyte(), 15)

    async def test_same_dimension_transfer_and_death_return_to_home(self):
        client = await self.client()
        player = self.player(client)
        start = len(client.packets)
        self.assertTrue(player.transfer(self.arena, position=(3.5, 64., .5)))
        await self.read_transfer(client, self.arena, start)
        self.assertEqual(self.world.encoder.dimension_type_id, self.arena.encoder.dimension_type_id)
        self.assertTrue(await self.vitals.damage(player, 1000., bypass_immunity=True))
        await client.until('death_combat_event')
        start = len(client.packets)
        await client.send(ClientCommand.ID, b'\0')
        packet = await self.read_transfer(client, self.world, start)
        self.assertEqual(packet['death'], (self.arena.level_name, (3, 64, 0)))
        self.assertEqual(player.position, player.spawn)
        self.assertFalse(self.resets[-1].preserve_data)
        self.assertEqual(self.vitals.get(player).health, 20.)

    async def test_overworld_bed_resolves_when_respawning_from_nether(self):
        client = await self.client()
        player = self.player(client)
        foot, head = (2, 64, 0), (2, 64, 1)
        top, bottom = bed_states()
        self.world.set_block(*foot, bottom)
        self.world.set_block(*head, top)
        self.assertTrue(await self.sleep.use(player, foot))
        bed = self.sleep.rules.bed_at(self.world, head)
        safe = self.sleep.rules.stand_up(self.world, bed, player.rotation[0])
        self.assertIsNotNone(safe)
        start = len(client.packets)
        self.assertTrue(player.transfer(self.nether))
        await self.read_transfer(client, self.nether, start)
        self.assertTrue(await self.vitals.damage(player, 1000., bypass_immunity=True))
        await client.until('death_combat_event')
        start = len(client.packets)
        await client.send(ClientCommand.ID, b'\0')
        packet = await self.read_transfer(client, self.world, start)
        self.assertEqual(packet['death'][0], self.nether.level_name)
        self.assertEqual(player.position, safe)

    async def test_fire_charge_consumes_after_permission_and_frame_commit(self):
        client = await self.client()
        player = self.player(client)
        frame = PortalFrame((2, 65, 0), 'x', 2, 3)
        outline(self.world, self.portals.geometry, frame)
        await self.inventory.set_item(player, 36, self.inventory.item('fire_charge', 2))

        async def click(sequence):
            w = PacketWriter().write_varint(0)
            write_position(w, frame.cell(0, -1))
            w.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
            await client.send(UseItemOn.ID, w.write_bool(False).write_bool(False).write_varint(sequence).getvalue())
            await client.barrier()

        remove = self.server.events.on(BlockInteractEvent, lambda e: setattr(e, 'cancelled', True))
        await click(1)
        self.assertFalse(self.portals.frames(self.world))
        self.assertEqual(self.inventory.inventories[player].held.count, 2)
        remove()
        await click(2)
        self.assertEqual(self.portals.frames(self.world), (frame,))
        self.assertEqual(self.inventory.inventories[player].held.count, 1)
        await client.until('acknowledge_player_digging', lambda b: PacketReader(b).read_varint() == 2)

    async def test_survival_warmup_decay_links_scaled_exit_and_creates_travel_sound(self):
        client = await self.client()
        player = self.player(client)
        entry = PortalFrame((8, 65, 0), 'x', 2, 3)
        exit_frame = PortalFrame((1, 65, 0), 'z', 2, 3)
        await self.light(self.world, entry)
        await self.light(self.nether, exit_frame)
        start = len(client.packets)
        await self.move(client, (8.7, 65., .5), yaw=20.)
        for _ in range(3):
            await self.portals.tick()
        await self.move(client, (8.7, 65., 2.5))
        await self.portals.tick()
        self.assertNotIn(player, self.portals._charges)
        await self.move(client, (8.7, 65., .5), yaw=20.)
        for _ in range(NATIVE['charge'][1][0] - 1):
            await self.portals.tick()
        self.assertIs(player.instance, self.world)
        await self.portals.tick()
        self.assertEqual((await self.read_transfer(client, self.nether, start))['cooldown'], 10)
        self.assertAlmostEqual(player.position[2], .7)
        self.assertEqual(player.rotation, (110., 0.))
        await client.until('world_event', lambda b: PacketReader(b).read_int() == 1032, start=start)

    async def test_creative_builds_exit_and_cooldown_prevents_immediate_return(self):
        client = await self.client('CreativeTravel')
        player = self.player(client)
        entry = PortalFrame((3, 65, 0), 'x', 2, 3)
        await self.light(self.world, entry)
        start = len(client.packets)
        await self.move(client, (3.7, 65., .5))
        await self.portals.tick()
        await self.read_transfer(client, self.nether, start)
        built, = self.portals.frames(self.nether)
        self.assertEqual(built.base, (0, 65, 0))
        self.assertTrue(self.portals.geometry.intact(self.nether, built))
        self.clock.advance(2.)
        await self.portals.tick()
        self.assertIs(player.instance, self.nether)
        await self.move(client, (.7, 65., 2.5))
        self.clock.advance(.6)
        start = len(client.packets)
        await self.move(client, (.7, 65., .5))
        await self.portals.tick()
        await self.read_transfer(client, self.world, start)
        self.assertIs(player.instance, self.world)

    async def test_disabled_rule_can_be_enabled_for_occupant(self):
        client = await self.client('CreativeTravel')
        player = self.player(client)
        entry = PortalFrame((3, 65, 0), 'x', 2, 3)
        await self.light(self.world, entry)
        await self.rules.set(self.world, PORTAL_RULES[0], False)
        await self.move(client, (3.7, 65., .5))
        await self.portals.tick()
        self.assertIs(player.instance, self.world)
        self.assertFalse(self.portals.frames(self.nether))
        start = len(client.packets)
        await self.rules.set(self.world, PORTAL_RULES[0], True)
        await self.portals.tick()
        await self.read_transfer(client, self.nether, start)
