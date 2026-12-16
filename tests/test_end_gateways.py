import json
import math
from pathlib import Path
import unittest

from mcserver import CommandEvent, EndGenerator, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.end_gateways import EndGatewayModule, GATEWAY_BLOCK, GATEWAY_ENTITY, gateway_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.throwables import ENDER_PEARL_TYPE, ThrowablesModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.block_events import BlockAction
from mcserver.protocol.packets.gameplay import ItemStack, LevelEvent
from mcserver.protocol.packets.play import SetPlayerPositionAndRotation
from mcserver.protocol.packets.protocol_extra import EntityTeleport, ServerboundVehicleMove, SetPassengers
from mcserver.world.end_gateway import frame, gateway_ring
from test_end_portals import native_packet
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent/'data/end_gateway_native.json').read_bytes())
A, B = (3, 75, 5), (10, 75, 6)


class NativeGateways(unittest.TestCase):
    def test_java_layout_and_order(self):
        blocks = interaction_data().by_name
        self.assertEqual(list(map(list, frame((0,0,0), blocks['end_gateway'].default,
                                             blocks['bedrock'].default))), NATIVE['cells'])
        for seed, order in NATIVE['rings'].items():
            self.assertEqual(list(map(list, gateway_ring(int(seed)))), order)

    def test_java_packets(self):
        pos = -1, 75, 16
        self.assertEqual((GATEWAY_BLOCK, GATEWAY_ENTITY, ENDER_PEARL_TYPE),
                         (NATIVE['block'], NATIVE['type'], NATIVE['pearl']))
        for key, packet in {'new':gateway_data(pos, 0, None),
                            'paired':gateway_data(pos, 215, (1010,74,-55)),
                            'cooldown':BlockAction(pos, 1, 0, GATEWAY_BLOCK),
                            'driver':EntityTeleport(321,-12.5,64.,88.5,flags=0x1f8),
                            'passenger':EntityTeleport(321,-12.5,64.,88.5,90.,12.,False,.25,0.,-.75),
                            'create':LevelEvent(3000, pos, 0)}.items():
            self.assertEqual(native_packet(packet), NATIVE[key])


class Gateways(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=8))
        self.addAsyncCleanup(self.server.shutdown)
        self.clock = Clock()
        self.gates = EndGatewayModule(max_pairs=2, clock=self.clock)
        self.handle = self.server.install(self.gates)
        self.world = self.end('custom', PlatformGenerator(radius=80), (3.5, 75., 3.5))
        self.natural = self.end('natural', EndGenerator(42), (-95.5, 75., -2.5))

    def end(self, name, generator, spawn):
        return self.server.create_instance(name, generator, dimension='minecraft:the_end',
                   biome='minecraft:the_end', spawn=spawn, game_mode=1)

    async def client(self, world):
        self.server.default_instance = world
        async def barrier(event):
            await event.player.send_message('barrier')
        self.server.events.on(CommandEvent, barrier)
        port = (await self.server.start()).sockets[0].getsockname()[1]
        c = await RecordingClient.open(port)
        self.addAsyncCleanup(c.close)
        await c.configure('Alice')
        await c.load(sections=world.encoder.section_count)
        await c.barrier()
        player, = world.players
        return c, player

    async def move(self, c, pos):
        x, y, z = pos
        w = PacketWriter().write_double(x+.5).write_double(float(y)).write_double(z+.5)
        start = len(c.packets)
        await c.send(SetPlayerPositionAndRotation.ID, w.write_float(18.).write_float(12.).write_ubyte(0).getvalue())
        r = PacketReader(await c.until('position', start=start))
        tid = r.read_varint()
        point = tuple(r.read_double() for _ in range(3))
        self.assertEqual(tuple(r.read_double() for _ in range(3)), (0.,0.,0.))
        self.assertEqual((r.read_float(), r.read_float(), r.read_int(), r.remaining()), (18.,12.,0xe0,0))
        await c.send(0, PacketWriter().write_varint(tid).getvalue())
        return point

    async def test_blocked_atomic_capacity_and_reset(self):
        g, w = self.gates, self.world
        self.assertFalse(await g.open_pair(self.server.create_instance('normal'), A, B))
        w.set_block(11, 75, 6, 1)
        self.assertFalse(await g.open_pair(w, A, B))
        self.assertEqual(w.get_block(*A), 0)
        self.assertFalse(await g.open_pair(w, A, A))
        w.reset_blocks()
        self.assertTrue(await g.open_pair(w, A, B))
        self.assertEqual(g.nearest(w, 11, 6), B)
        self.assertTrue(await g.spawn_next(self.natural))
        self.assertIsNone(await g.spawn_next(self.natural))
        w.set_block(*B, 0)
        self.assertIsNone(g.nearest(w, 3, 5))
        self.assertIsNone(w._block_entity_at(A))
        another = await g.spawn_next(self.natural)
        self.assertEqual(another, tuple(NATIVE['rings']['42'][1]))
        self.natural.reset_blocks(another[0]//16, another[2]//16)
        self.assertFalse(g.ready(self.natural, another))
        await self.handle.aclose()
        self.assertIsNone(self.server.service('end_gateways'))
        self.assertFalse(g._columns)

    async def test_no_safe_floor_and_cooldown(self):
        g = self.gates
        w = self.end('void', None, (0., 64., 0.))
        self.assertTrue(await g.open_pair(w, A, B))
        w.set_block(10,77,6,0)
        self.assertIsNone(await g.destination(w, A, lambda: True))
        self.assertTrue(g.ready(w, A))
        w.set_block(10,77,6,g.bedrock)
        self.assertEqual(await g.destination(w, A, lambda: True), (10.5,78.,6.5))
        self.assertFalse(g.ready(w, A))
        self.assertTrue(g.ready(w, B))
        self.clock.advance(1.95)
        self.assertFalse(g.ready(w, A))
        self.clock.advance(.05)
        self.assertTrue(g.ready(w, A))

    async def test_reentrant_removal_during_first_link(self):
        w, g = self.natural, self.gates
        pos = await g.spawn_next(w)
        async def invalidate(event):
            self.assertIsNone(await g.destination(w, pos, lambda: True))
            w.set_block(*pos, 0)
        self.server.events.on(BlocksChangedEvent, invalidate)
        self.assertIsNone(await g.destination(w, pos, lambda: True))
        self.assertIsNone(g.nearest(w, 0, 0))

    async def test_dragon_exit_ritual_and_second_unlock(self):
        from mcserver.modules.bosses import BossesModule
        from mcserver.modules.end_portals import EndPortalModule
        w = self.natural
        lobby = self.server.create_instance('lobby')
        portals = EndPortalModule(lobby, w)
        inv, vitals = PlayerInventoryModule(), VitalsModule()
        entities = LivingEntitiesModule(auto_tick=False)
        bosses = BossesModule(inv, entities, vitals, auto_tick=False)
        for module in (inv, vitals, entities, portals, bosses):
            self.server.install(module)
        bosses._ensure_end_fight(w)
        initial = len(bosses._crystals)
        dragon, = bosses._dragons
        await entities.damage(dragon, 300)
        a, b = map(tuple, NATIVE['rings']['42'][:2])
        self.assertTrue(self.gates.ready(w, a))
        self.assertFalse(self.gates.ready(w, b))
        world, square = next(iter(portals._portals))
        self.assertIs(world, w)
        x, y, z = square.center
        for dx, dz in ((3,0),(-3,0),(0,3),(0,-3)):
            bosses.spawn_crystal(w, (x+dx+.5, y+1., z+dz+.5), placed_by_player=True)
        self.assertTrue(await bosses._check_dragon_respawn(w))
        self.assertFalse(portals._portals)
        self.assertEqual(len(bosses._crystals), initial)
        second, = bosses._dragons
        await entities.damage(second, 300)
        self.assertTrue(self.gates.ready(w, b))
        self.assertIn((w, square), portals._portals)

    async def test_full_seed_instance_removal_and_protected_site(self):
        w = self.end('negative', EndGenerator(-12345), (0., 75., 0.))
        a, b = map(tuple, NATIVE['rings']['-12345'][:2])
        w.set_block(*a, 1)
        self.assertEqual(await self.gates.spawn_next(w), b)
        self.assertEqual(w.get_block(*a), 1)
        self.server.remove_instance(w)
        self.assertIsNone(self.gates.nearest(w, 0, 0))
        self.assertFalse(self.gates._columns)

    async def test_shrinking_world_border_blocks_exit_until_reopened(self):
        from mcserver.modules.world_border import WorldBorderModule
        border = WorldBorderModule(clock=self.clock, auto=False)
        self.server.install(border)
        g, w = self.gates, self.world
        self.assertTrue(await g.open_pair(w, A, B))
        await border.configure(w, diameter=16)
        self.assertIsNone(await g.destination(w, A, lambda: True))
        self.assertTrue(g.ready(w, A))
        await border.configure(w, diameter=48)
        self.assertIsNotNone(await g.destination(w, A, lambda: True))

    async def test_store_limit_cannot_leave_half_a_pair(self):
        self.server.cfg.block_store_chunks = 1
        self.assertFalse(await self.gates.open_pair(self.world, A, (20,75,6)))
        self.assertEqual(self.world.modified_chunk_count, 0)
        self.assertFalse(self.gates._columns)

    async def test_locate_uses_only_active_positions(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from mcserver.modules.commands import CommandModule
        ctx = SimpleNamespace(server=self.server, args=['end_gateway'], error=AsyncMock(), reply=AsyncMock(),
                              player=SimpleNamespace(instance=self.world, position=(11.,75.,6.)))
        await CommandModule._cmd_locate(None, ctx)
        ctx.error.assert_awaited_once()
        ctx.reply.assert_not_awaited()
        self.assertTrue(await self.gates.open_pair(self.world, A, B))
        await CommandModule._cmd_locate(None, ctx)
        self.assertIn('[10, 75, 6]', ctx.reply.await_args.args[0])

    def actors(self):
        inv, vitals = PlayerInventoryModule(creative_starter=False), VitalsModule(clock=self.clock)
        living = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        motion = LivingPhysicsModule(living, auto_tick=False, clock=self.clock, work_ms=40.)
        items = ItemEntitiesModule(inv, clock=self.clock, auto_tick=False, work_ms=40.)
        xp = ExperienceModule(vitals, clock=self.clock, auto_tick=False, work_ms=40.)
        for module in (inv, vitals, living, motion, items, xp):
            self.server.install(module)
        return living, motion, items, xp

    async def test_living_physics_crosses_and_keeps_velocity_and_rotation(self):
        living, motion, _, _ = self.actors()
        w = self.world
        self.assertTrue(await self.gates.open_pair(w, A, (68,75,6)))
        mob = await living.spawn(w, 'chicken', (3.5,75.,4.5), rotation=(54.,23.))
        initial = living._cell(mob)
        motion.track(mob)
        motion.velocity(mob, (0.,0.,.8))
        await motion.step()
        self.assertGreater(mob.position[0], 60.)
        self.assertEqual(mob.position[1], 64.)
        self.assertEqual(mob.rotation, (54.,23.))
        self.assertGreater(mob.velocity[2], 0.)
        self.assertNotIn(initial, living._cells)
        self.assertIn(mob.entity_id, living._cells[living._cell(mob)])
        self.assertEqual(len(motion._queue), 1)
        await motion.step()
        self.assertTrue(mob.alive)
        self.assertFalse(self.gates._pending)

    async def test_entity_contact_bounding_box_and_independent_delay(self):
        living, _, _, _ = self.actors()
        w = self.world
        a, b = (16,75,5), (38,75,5)
        self.assertTrue(await self.gates.open_pair(w, a, b))
        mob = await living.spawn(w, 'pig', (15.4,75.,5.5))
        self.assertEqual(mob.position[0], 15.4)
        # The center is still in the previous chunk when the flank touches the gate.
        await living.move(mob, (15.9,75.,5.5))
        self.assertGreater(mob.position[0], 30.)
        self.assertTrue(self.gates.ready(w,b))
        await living.move(mob, (38.5,75.,5.5))
        self.assertEqual(mob.position, (38.5,75.,5.5))
        await living.move(mob, (40.,75.,5.5))
        self.clock.advance(15.)
        await living.move(mob, (38.5,75.,5.5))
        self.assertLess(mob.position[0], 23.)
        await living.remove(mob)
        self.assertNotIn(mob.entity_id, self.gates._cooldowns)

    async def test_ineligible_and_contending_contacts_do_not_duplicate_travel(self):
        living, _, _, _ = self.actors()
        w, gates = self.world, self.gates
        self.assertTrue(await gates.open_pair(w, A, B))
        for kind in ('ender_dragon','wither'):
            mob = await living.spawn(w, kind, (3.5,75.,5.5))
            self.assertEqual(mob.position, (3.5,75.,5.5))
            self.assertTrue(gates.ready(w,A))
        first, second = (living.create(w, 'pig', (3.5,75.,5.5)) for _ in range(2))
        await living.refresh()
        self.assertEqual((first.position[1], second.position[1]), (64.,75.))
        self.assertFalse(gates._pending)
        self.clock.advance(2.)
        await living.move(second, (3.6,75.,5.5))
        self.assertEqual(second.position[1], 64.)

    async def test_large_entity_cannot_fit_under_ceiling_but_item_can(self):
        living, _, items, _ = self.actors()
        w = self.end('empty', None, (0., 64., 0.))
        self.assertTrue(await self.gates.open_pair(w, A, B))
        w.set_block(10,79,6,self.gates.bedrock)
        tall = await living.spawn(w, 'enderman', (3.5,75.,5.5))
        self.assertEqual(tall.position, (3.5,75.,5.5))
        self.assertTrue(self.gates.ready(w,A))
        drop = await items.spawn(w, ItemStack(1, 3), (3.5,75.,5.5))
        self.assertEqual(drop.position, (10.5,78.,6.5))
        self.assertEqual(drop.stack.count, 3)

    async def test_drop_and_orb_move_during_physics_before_merging(self):
        _, _, items, xp = self.actors()
        w = self.world
        self.assertTrue(await self.gates.open_pair(w, A, (68,75,6)))
        start = 3.5,75.4,4.65
        item = await items.spawn(w, ItemStack(1, 4), start, (0.,0.,.6), pickup_delay=4)
        old_key, ready, expires = item.key, item.ready_at, item.expires_at
        self.clock.advance(.2)
        await items.tick()
        self.assertGreater(item.x, 60.)
        self.assertGreater(item.vz, 0.)
        self.assertEqual((item.stack.count, item.ready_at, item.expires_at), (4, ready, expires))
        self.assertNotIn(old_key, items._cells)
        self.assertIn(item.entity_id, items._cells[item.key])
        self.clock.advance(2.)
        orb, = await xp.award(w, 7, start, velocity=(0.,0.,.6))
        old_key = orb.key
        self.clock.advance(.05)
        await xp.tick()
        self.assertGreater(orb.x, 60.)
        self.assertEqual(orb.value*orb.count, 7)
        self.assertGreater(orb.vz, 0.)
        self.assertIsNone(orb.following)
        self.assertNotIn(old_key, xp._cells)
        self.assertIn(orb.entity_id, xp._cells[orb.key])

    async def test_removed_during_link_never_reappears_and_unload_drops_pending(self):
        living, _, _, _ = self.actors()
        w = self.natural
        a = await self.gates.spawn_next(w)
        mob = living.create(w, 'pig', (a[0]+.5, 75., a[2]+.5))
        async def remove(event):
            await living.remove(mob)
        self.server.events.on(BlocksChangedEvent, remove)
        await living.refresh()
        self.assertFalse(mob.alive)
        self.assertFalse(self.gates._cooldowns)
        self.assertFalse(living._cells)
        another = living.create(w, 'pig', (a[0]+.5, 75., a[2]+.5))
        self.assertTrue(self.gates._pending)
        await self.handle.aclose()
        await living.refresh()
        self.assertFalse(self.gates._pending)
        self.assertFalse(hasattr(self.server, '_gateway_contacts'))
        self.assertEqual(another.position[1], 75.)

    async def test_tcp_entity_removed_at_source_then_seen_after_destination_ack(self):
        living, _, _, _ = self.actors()
        w = self.world
        self.assertTrue(await self.gates.open_pair(w, A, (100,75,6)))
        mob = living.create(w,'pig',(3.5,75.,4.))
        c, player = await self.client(w)
        self.assertTrue(living.visible_to(player, mob))
        start = len(c.packets)
        await living.move(mob, (3.5,75.,5.5))
        await c.barrier()
        self.assertFalse(living.visible_to(player, mob))
        removed = PacketReader(await c.until('entity_destroy', start=start))
        self.assertEqual((removed.read_varint(),removed.read_varint()), (1,mob.entity_id))
        self.assertFalse(any(n=='spawn_entity' for n,_ in c.packets[start:]))
        start = len(c.packets)
        await player.teleport(*mob.position)
        await c.load(sections=w.encoder.section_count)
        await c.barrier()
        self.assertTrue(living.visible_to(player,mob))
        spawns = [body for n,body in c.packets[start:] if n=='spawn_entity']
        self.assertEqual(len(spawns), 1)
        msg = PacketReader(spawns[0])
        self.assertEqual(msg.read_varint(), mob.entity_id)
        self.assertEqual(msg.read_bytes(16), mob.uuid.bytes)
        self.assertEqual(msg.read_varint(), mob.kind.id)
        self.assertEqual(tuple(msg.read_double() for _ in range(3)), mob.position)

    async def test_crowded_gate_has_bounded_fallback_and_cannot_starve_neighbors(self):
        living, _, _, _ = self.actors()
        w, g = self.world, self.gates
        other = (24,75,6)
        self.assertTrue(await g.open_pair(w,A,B))
        self.assertTrue(await g.open_pair(w,other,(40,75,6)))
        crowd = [living.create(w, 'pig', (3.5,75.,5.5)) for _ in range(100)]
        single = living.create(w, 'chicken', (24.5,75.,6.5))
        self.assertEqual(len(g._pending), 3)
        living._retire(crowd[0])
        await living.refresh()
        self.assertEqual(crowd[1].position[1], 64.)
        self.assertEqual(single.position[1], 64.)
        self.assertTrue(all(mob.position[1]==75. for mob in crowd[2:]))
        self.assertFalse(g._pending)
        self.assertTrue(all(gate.waiting == 0 for gate in g._gates.values()))
        self.clock.advance(2.)
        pending = living.create(w, 'pig', (3.5,75.,5.5))
        self.assertIn(pending.entity_id,g._pending)
        w.set_block(*B,0)
        self.assertFalse(g._pending)
        await living.refresh()
        self.assertEqual(pending.position[1],75.)

    async def test_pending_entities_clear_on_server_module_close(self):
        living, _, items, xp = self.actors()
        g, w = self.gates, self.world
        self.assertTrue(await g.open_pair(w, A, B))
        living.create(w, 'pig', (3.5,75.,5.5))
        with items.reserve(w, ((ItemStack(1), (3.5,75.,5.5), (0.,0.,0.)),)) as batch:
            batch.commit()
        with xp.reserve(w, (7,), (10.5,75.,6.5)) as batch:
            batch.commit()
        self.assertEqual(len(g._pending), 3)
        for owner in (living, items, xp):
            await owner.close()
        self.assertFalse(g._pending)
        self.assertFalse(g._cooldowns)

    async def test_tcp_camel_moves_both_riders_and_reattaches_after_chunk_ack(self):
        from mcserver.modules.vehicles import VehiclesModule
        living, _, items, _ = self.actors()
        vehicles = VehiclesModule(items.inventory, entities=living, auto_tick=False)
        self.server.install(vehicles)
        w = self.world
        self.assertTrue(await self.gates.open_pair(w, A, (100,75,6)))
        camel = living.create(w, 'camel', (3.5,75.,3.5))
        driver, first = await self.client(w)
        passenger = await RecordingClient.open(driver.w.get_extra_info('peername')[1])
        self.addAsyncCleanup(passenger.close)
        await passenger.configure('Bob')
        await passenger.load(sections=w.encoder.section_count)
        await passenger.barrier()
        second = next(p for p in w.players if p is not first)
        for rider in (first, second):
            self.assertTrue(await vehicles.mount_living(rider, camel))
        await driver.barrier()
        await passenger.barrier()
        starts = len(driver.packets), len(passenger.packets)
        movement = PacketWriter().write_double(3.5).write_double(75.).write_double(5.5)
        await driver.send(ServerboundVehicleMove.ID, movement.write_float(90.).write_float(12.).write_bool(False).getvalue())
        for client, rider, start in zip((driver,passenger), (first,second), starts):
            await client.load(sections=w.encoder.section_count)
            await client.barrier()
            self.assertEqual(rider.position, camel.position)
            self.assertGreater(camel.position[0], 90.)
            self.assertEqual(vehicles._riders[rider], ('living',camel))
            self.assertTrue(living.visible_to(rider, camel))
            packet = (EntityTeleport(camel.entity_id,*camel.position,flags=0x1f8) if rider is first
                      else EntityTeleport(camel.entity_id,*camel.position,90.,12.))
            self.assertEqual(await client.until('entity_teleport',start=start),
                             bytes.fromhex(native_packet(packet))[1:])
            attachment = SetPassengers(camel.entity_id,(first.entity_id,second.entity_id))
            self.assertEqual(await client.until('set_passengers',start=start),
                             bytes.fromhex(native_packet(attachment))[1:])
        self.assertEqual(self.gates._cooldowns[camel.entity_id], self.clock()+.5)

    async def test_tcp_live_packets_and_movement(self):
        w = self.world
        c, player = await self.client(w)
        start = len(c.packets)
        self.assertTrue(await self.gates.open_pair(w, A, B))
        await c.barrier()
        for pos, dest in ((A,B),(B,A)):
            for name, packet in (('tile_entity_data', gateway_data(pos, 0, dest)),
                                 ('world_event', LevelEvent(3000, pos, 0))):
                self.assertIn((name, bytes.fromhex(native_packet(packet))[1:]), c.packets[start:])
        point = await self.move(c, A)
        await c.barrier()
        self.assertEqual(player.position, point)
        self.assertEqual(point[1], 64.)
        self.assertIn(('block_action', bytes.fromhex(native_packet(BlockAction(A,1,0,GATEWAY_BLOCK)))[1:]),
                      c.packets[start:])
        self.assertNotIn('respawn', [n for n,_ in c.packets[start:]])

    async def test_tcp_late_join_first_trip_and_return(self):
        w, g = self.natural, self.gates
        a = await g.spawn_next(w)
        self.assertEqual(a, (-96,75,-1))
        self.assertEqual(len(g._gates), 1)
        self.clock.advance(10.75)
        c, player = await self.client(w)
        tag = gateway_data(a, 215, None).tag
        self.assertEqual(sum(tag in body for name,body in c.packets if name=='map_chunk'), 1)
        point = await self.move(c, a)
        await c.load(sections=w.encoder.section_count)
        await c.barrier()
        self.assertEqual(player.position, point)
        self.assertGreater(math.hypot(point[0],point[2]), 900.)
        self.assertNotEqual(w.get_block(math.floor(point[0]), int(point[1])-1, math.floor(point[2])), 0)
        b = g.nearest(w, point[0], point[2])
        self.assertEqual(w._block_entity_at(b), gateway_data(b, 0, a))
        self.assertEqual(w._block_entity_at(a), gateway_data(a, 215, b))
        back = await self.move(c, b)
        await c.load(sections=w.encoder.section_count)
        await c.barrier()
        self.assertEqual(player.position, back)
        self.assertLess(math.hypot(back[0]-a[0],back[2]-a[2]), 9.)
        self.assertEqual(len(g._gates), 2)

    async def test_tcp_pearl_crosses_before_owner(self):
        inv, vitals = PlayerInventoryModule(creative_starter=False), VitalsModule()
        throws = ThrowablesModule(inv, vitals, auto_tick=False)
        for module in (inv, vitals, throws):
            self.server.install(module)
        w = self.world
        self.assertTrue(await self.gates.open_pair(w, A, B))
        c, player = await self.client(w)
        before = player.position
        pearl = await throws.spawn_from(w, 'ender_pearl', (3.5,75.5,4.5), (0.,0.,1.5),
                                        thrower=player, thrower_id=player.entity_id)
        await throws.step()
        self.assertEqual(player.position, before)
        self.assertEqual((pearl.y, pearl.vx, pearl.vy, pearl.vz), (64.,0.,0.,0.))
        start = len(c.packets)
        await throws.step()
        await throws.step()
        await c.until('position', start=start)
        self.assertEqual(player.position, (pearl.x,64.,pearl.z))
        self.assertFalse(throws._projectiles)
