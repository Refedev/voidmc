import asyncio
import unittest

from mcserver import CommandEvent, EndGenerator, PlatformGenerator, Server, ServerConfig
from mcserver.events import EntityDamageEvent, ExplosionEvent, InventoryPacketEvent, PlayerDamageEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.arrows import ArrowsModule
from mcserver.modules.bosses import BossesModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.end_portals import EndPortalModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.explosions import ExplosionsModule
from mcserver.modules.fire import FireModule
from mcserver.modules.fire_physics import FirePhysicsModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ItemStack, UseItemOn
from mcserver.protocol.packets.hud import BossBar
from mcserver.protocol.packets.vitals import Attack
from mcserver.workers import generator_spec
from mcserver.world.block_ray import BlockRay
from test_visibility import RecordingClient


def make_end(server, name='end', caps=True):
    return server.create_instance(name, EndGenerator(42, bedrock_caps=caps),
                                  dimension='minecraft:the_end', biome='minecraft:the_end',
                                  spawn=(.5, 82., .5), game_mode=0)


class Encounters(unittest.IsolatedAsyncioTestCase):
    def setup_world(self, *, auto=True, slots=1024, crystals=256, store=64):
        s = self.server = Server(ServerConfig(host='127.0.0.1', port=0, worker_cores=1,
                                               view_distance=2, chunk_batch_size=8,
                                               block_store_chunks=store))
        self.addAsyncCleanup(s.shutdown)
        self.home = s.create_instance('home', PlatformGenerator())
        self.end = s.default_instance = make_end(s)
        self.inv = PlayerInventoryModule()
        self.living = LivingEntitiesModule(max_entities=slots, auto_tick=False)
        vitals = VitalsModule()
        self.xp = ExperienceModule(vitals, auto_tick=False, physics=False, max_orbs=2)
        self.portals = EndPortalModule(self.home, self.end)
        self.bosses = BossesModule(self.inv, self.living, vitals, experience=self.xp,
                                   auto_tick=auto, max_crystals=crystals)
        for mod in (self.inv, self.living, vitals, self.xp, self.portals, self.bosses):
            s.install(mod)

    async def connect(self):
        self.server.events.on(CommandEvent, lambda e: e.player.send_message('barrier'))
        listener = await self.server.start()
        client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure('Hunter')
        await client.load(sections=self.end.encoder.section_count)
        await client.barrier()
        return client, next(iter(self.end.players))

    async def test_no_idle_worker_or_modified_chunks_and_scoped_cleanup(self):
        self.setup_world()
        b, w = self.bosses, self.end
        pig = self.living.create(w, 'pig', (.5, 82., 3.5))
        b._ensure_end_fight(w)
        b._ensure_end_fight(w)
        dragon, = b._dragons
        wither = b.spawn_wither(self.home, (.5, 70., .5))
        self.assertFalse(await self.living.transfer(dragon, self.home, (.5, 82., .5)))
        self.assertEqual(len(b._crystals), 7)
        self.assertEqual(w.modified_chunk_count, 0)
        self.assertFalse(b._publications)
        self.assertIsNone(b._worker)
        await b.step()
        self.assertEqual(b._dragons[dragon].phase_ticks, 0)
        self.assertEqual(b._withers[wither].charge_ticks, 80)
        await b._context.aclose()
        self.assertEqual(tuple(self.living.entities), (pig,))
        self.assertFalse(b._crystal_cells)
        self.assertIsNone(b._unwatch_positions)

    async def test_capacity_and_duplicate_cells(self):
        self.setup_world(crystals=2)
        b, w = self.bosses, self.end
        b._ensure_end_fight(w)
        self.assertFalse(b._dragons or b._crystals)
        first = b.spawn_crystal(w, (-.2, 84., .5))
        self.assertIsNone(b.spawn_crystal(w, (-.5, 84., .2)))
        self.assertIsNotNone(b.spawn_crystal(self.home, (-.5, 84., .5)))
        self.assertIsNone(b.spawn_crystal(w, (.5, 84., .5)))
        await b.destroy_crystal(first)
        replacement = b.spawn_crystal(w, (-.5, 84., .5))
        await b.destroy_crystal(first)
        self.assertIs(b._crystal_cells[w, -1, 84, 0], replacement)

    def place_rim(self, world, y):
        return [self.bosses.spawn_crystal(world, (dx+.5, y+1., dz+.5), placed_by_player=True)
                for dx, dz in ((3, 0), (-3, 0), (0, 3), (0, -3))]

    async def test_wrong_dimension_and_full_entity_store_preserve_ritual(self):
        self.setup_world(slots=1)
        b, w = self.bosses, self.end
        self.place_rim(self.home, 60)
        self.assertFalse(await b._check_dragon_respawn(self.home))
        self.assertNotIn(self.home, b._exit_portals)
        self.assertEqual(self.home.modified_chunk_count, 0)
        b._ensure_end_fight(w)
        dragon, = b._dragons
        await self.living.damage(dragon, 300.)
        self.assertEqual(sum(o.value * o.count for o in self.xp.orbs), 12000)
        x, y, z = b._exit_portal_anchor(w)
        rim = self.place_rim(w, y)
        self.assertFalse(await b._check_dragon_respawn(w))
        self.assertTrue(self.portals._portals)
        await self.living.remove(dragon)
        portal = w.get_block(x, y, z)
        w.set_block(x, y, z, 0)
        self.assertFalse(await b._check_dragon_respawn(w))
        self.assertTrue(all(c.entity_id in b._crystals for c in rim))
        w.set_block(x, y, z, portal)
        w.set_block(x, y+4, z, 0)
        results = await asyncio.gather(b._check_dragon_respawn(w), b._check_dragon_respawn(w))
        self.assertEqual(sum(results), 1)
        self.assertFalse(self.portals._portals)
        self.assertEqual(len(b._crystal_cells), 11)
        second, = b._dragons
        for orb in self.xp.orbs:
            await self.xp.remove(orb)
        await self.living.damage(second, 300.)
        self.assertEqual(sum(o.value * o.count for o in self.xp.orbs), 500)
        self.assertEqual(w.get_block(x, y+4, z), 0)

    async def test_no_partial_fountain_or_consumed_golem_on_limits(self):
        self.setup_world(slots=0, store=3)
        b, w = self.bosses, self.end
        self.assertFalse(await b._build_exit_portal(w, active_portal=True, with_egg=True))
        self.assertEqual(w.modified_chunk_count, 0)
        blocks = b._interactions.by_name
        for y, name in enumerate(('snow_block', 'snow_block', 'carved_pumpkin'), 80):
            w.set_block(0, y, 0, blocks[name].default)
        self.assertFalse(b._try_build_golem(w, (0, 82, 0)))
        self.assertEqual(w.get_block(0, 82, 0), blocks['carved_pumpkin'].default)

    async def test_full_block_store_retries_portal_on_entry_without_second_reward(self):
        self.setup_world(store=4)
        b, w = self.bosses, self.end
        w.set_block(200, 95, 200, interaction_data().by_name['obsidian'].default)
        b._ensure_end_fight(w)
        dragon, = b._dragons
        await self.living.damage(dragon, 300.)
        self.assertTrue(b._pending_exits[w])
        self.assertEqual(w.modified_chunk_count, 1)
        self.assertFalse(self.portals._portals)
        original = self.xp.orbs
        w.reset_blocks(12, 12)
        await self.connect()
        self.assertFalse(b._pending_exits)
        self.assertTrue(self.portals._portals)
        self.assertEqual(self.xp.orbs, original)
        self.assertFalse(b._dragons)

    async def test_tcp_arena_exit_reentry_and_viewer_sleep(self):
        self.setup_world()
        client, player = await self.connect()
        b = self.bosses
        dragon, = b._dragons
        self.assertIn(player, b._dragons[dragon].viewers)
        self.assertIsNotNone(b._worker)
        for x in (180.5, .5):
            await player.teleport(x, 82., .5)
            await client.load(sections=self.end.encoder.section_count)
            await client.barrier()
            if x > 128:
                async with asyncio.timeout(2):
                    while b._worker is not None:
                        await asyncio.sleep(.01)
                self.assertFalse(b._dragons[dragon].viewers)
        self.assertIsNotNone(b._worker)
        self.assertEqual(list(b._dragons), [dragon])
        await b._context.aclose()
        await client.barrier()
        actions = [PacketReader(data[16:]).read_varint() for name, data in client.packets if name == 'boss_bar']
        self.assertEqual(actions, [BossBar.ACTION_ADD, BossBar.ACTION_REMOVE] * 2)

    async def test_tcp_health_changes_only_and_survival_crystal_cost(self):
        self.setup_world(auto=False)
        client, player = await self.connect()
        b = self.bosses
        dragon, = b._dragons
        await self.living.damage(dragon, 5.)
        for _ in range(5):
            await b.step()
        pos = (1, 81, 0)
        self.end.set_block(*pos, b._interactions.by_name['obsidian'].default)
        inv = self.inv.inventories[player]
        inv.slots[36] = ItemStack(b._end_crystal_item, 3)
        for seq in (1, 2):
            packet = UseItemOn(0, pos, 1, (.5, 1., .5), False, False, seq)
            event = await self.server.events.emit(InventoryPacketEvent(player, inv, packet))
            self.assertTrue(event.handled)
        self.assertEqual(inv.slots[36].count, 2)
        self.assertEqual(len(b._crystals), 8)
        await client.barrier()
        actions = [PacketReader(data[16:]).read_varint() for name, data in client.packets if name == 'boss_bar']
        self.assertEqual(actions, [BossBar.ACTION_ADD, BossBar.ACTION_UPDATE_HEALTH])

    async def test_tcp_wither_charge_and_external_removal_without_reward(self):
        self.setup_world(auto=False)
        client, player = await self.connect()
        b = self.bosses
        wither = b.spawn_wither(self.end, (5.5, 87., .5))
        state = b._withers[wither]
        await asyncio.gather(*b._publications)
        self.assertIn(player, state.viewers)
        self.assertTrue(b.arrow_immune(wither))
        state.charge_ticks = 1
        await b.step()
        self.assertFalse(b.arrow_immune(wither))
        await b.step()
        await self.living.remove(wither)
        await asyncio.gather(*b._publications)
        await client.barrier()
        self.assertFalse(b._withers or state.viewers or self.xp.orbs)
        actions = [PacketReader(data[16:]).read_varint() for name, data in client.packets
                   if name == 'boss_bar' and data[:16] == state.boss_bar_uuid.bytes]
        self.assertEqual(actions, [BossBar.ACTION_ADD, BossBar.ACTION_UPDATE_HEALTH, BossBar.ACTION_REMOVE])

    async def test_arrow_hits_first_crystal_but_not_through_solid_block(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.end
        arrows = ArrowsModule(self.inv, b.vitals, entities=self.living, auto_tick=False)
        self.server.install(arrows)
        client, player = await self.connect()
        far = b.spawn_crystal(w, (11., 83., 6.))
        near = b.spawn_crystal(w, (7., 83., 6.))
        start, velocity = (3., 84., 6.), (11., 0., 0.)
        w.set_block(4, 84, 6, interaction_data().by_name['obsidian'].default)
        blocked = await arrows.spawn(w, start, velocity, owner=player)
        await arrows._step(blocked)
        self.assertTrue(blocked.in_ground)
        self.assertIn(near.entity_id, b._crystals)
        w.set_block(4, 84, 6, 0)
        shot = await arrows.spawn(w, start, velocity, owner=player)
        await arrows._step(shot)
        self.assertFalse(shot.alive)
        self.assertNotIn(near.entity_id, b._crystals)
        self.assertIn(far.entity_id, b._crystals)
        dragon, = b._dragons
        self.assertEqual(dragon.health, 190.)
        await client.barrier()

    async def test_fireball_hits_across_chunk_edge_and_ignores_owner_and_other_world(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.end
        other = self.living.create(self.home, 'pig', (16., 83., .5))
        owner = self.living.create(w, 'pig', (15.8, 83., .5))
        target = self.living.create(w, 'pig', (16.1, 83., .5))
        await b.spawn_fireball(w, 'small_fireball', (15., 83., .5), (.9, 0., 0.), shooter=owner)
        await b.step()
        self.assertEqual((other.health, owner.health, target.health), (20., 20., 15.))
        self.assertFalse(b._fireballs)
        top = w.encoder.min_y + w.encoder.height - 1
        w.set_block(0, top, 0, interaction_data().by_name['obsidian'].default)
        await b.spawn_fireball(w, 'small_fireball', (.5, top-1., .5), (0., 1., 0.))
        await b.step()
        self.assertFalse(b._fireballs)

    async def test_fast_shots_choose_first_contact_and_do_not_tunnel(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.home
        blocks = interaction_data().by_name
        far = self.living.create(w, 'pig', (9.5, 83., .5))
        near = self.living.create(w, 'pig', (-.5, 83., .5))
        w.set_block(4, 83, 0, blocks['obsidian'].default)
        await b.spawn_fireball(w, 'small_fireball', (-3.5, 83.5, .5), (13., 0., 0.))
        await b.step()
        self.assertEqual((near.health, far.health), (15., 20.))
        await b.spawn_fireball(w, 'small_fireball', (1.5, 83.5, .5), (8., 0., 0.))
        await b.step()
        self.assertEqual(far.health, 20.)
        self.assertFalse(b._fireballs)
        w.set_block(4, 83, 0, blocks['short_grass'].default)
        w.set_block(5, 83, 0, blocks['water'].default, fluid=True)
        await b.spawn_fireball(w, 'small_fireball', (1.5, 83.5, .5), (11., 0., 0.))
        await b.step()
        self.assertEqual(far.health, 15.)

    async def test_fireball_shape_bounds_overhang_and_reverse_diagonal(self):
        self.setup_world(auto=False)
        w, data = self.home, interaction_data()
        boxes = data.shape_boxes
        for k in range(3):
            self.assertGreaterEqual(min(boxes[k::6]), -.25)
            self.assertLessEqual(max(boxes[k+3::6]), 1.5 if k == 1 else 1.25)
        w.set_block(-2, 80, -2, data.by_name['oak_fence'].default)
        hit = BlockRay.projectile_block(w, (7.5, 81.4, 7.5), (-20., 0., -20.))
        self.assertEqual(hit[1], (-2, 80, -2))
        self.assertIsNone(BlockRay.projectile_block(w, (7.5, 81.6, 7.5), (-20., 0., -20.)))
        w.set_block(1, 80, 1, data.by_name['obsidian'].default)
        self.assertIsNone(BlockRay.projectile_block(w, (2., 80.5, 1.5), (1., 0., 0.)))

    async def test_ignite_struck_face_only_and_obey_mob_griefing(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.home
        rules = GameRulesModule()
        self.server.install(rules)
        self.server.install(FirePhysicsModule(auto_tick=False))
        blaze = self.living.create(w, 'blaze', (.5, 83., .5))
        blocks = interaction_data().by_name
        w.set_block(3, 83, 0, blocks['obsidian'].default)
        w.set_block(2, 82, 0, blocks['netherrack'].default)
        for enabled in (False, True):
            await rules.set(w, 'mob_griefing', enabled)
            await b.spawn_fireball(w, 'small_fireball', (.5, 83.5, .5), (5., 0., 0.), shooter=blaze)
            await b.step()
            self.assertEqual(w.get_block(3, 84, 0), 0)
            state = interaction_data().block(w.get_block(2, 83, 0))
            self.assertEqual(state.name, 'fire' if enabled else 'air')

    async def test_mob_blast_source_and_contact_survive_block_policy(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.home
        self.server.install(GameRulesModule(defaults={'mob_griefing': False}))
        b.explosions = ExplosionsModule(b.vitals, entities=self.living)
        self.server.install(b.explosions)
        shots = []
        def cancel(event):
            shots.append((event.source, event.position, event.destroy_blocks))
            event.cancelled = True
        self.server.events.on(ExplosionEvent, cancel)
        ghast = self.living.create(w, 'ghast', (.5, 83., .5))
        w.set_block(3, 83, 0, interaction_data().by_name['obsidian'].default)
        await b.spawn_fireball(w, 'fireball', (.5, 83.5, .5), (5., 0., 0.), shooter=ghast)
        await b.step()
        self.assertEqual(shots, [(ghast, (3., 83.5, .5), False)])

    async def test_cancelled_damage_does_not_ignite_and_removed_shooter_still_hits(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.home
        b.fire = FireModule(b.vitals, entities=self.living, auto_tick=False)
        self.server.install(b.fire)
        blaze = self.living.create(w, 'blaze', (.5, 83., .5))
        pig = self.living.create(w, 'pig', (2.5, 83., .5))
        off = self.server.events.on(EntityDamageEvent, lambda event: setattr(event, 'cancelled', True))
        await b.spawn_fireball(w, 'small_fireball', (.5, 83.5, .5), (4., 0., 0.), shooter=blaze)
        await b.step()
        self.assertFalse(b.fire.is_burning(pig))
        self.assertEqual(pig.health, 20.)
        off()
        await b.spawn_fireball(w, 'small_fireball', (.5, 83.5, .5), (4., 0., 0.), shooter=blaze)
        await self.living.remove(blaze)
        await b.step()
        self.assertEqual(pig.health, 15.)
        self.assertTrue(b.fire.is_burning(pig))

    async def test_invalid_shots_do_not_leak_capacity_or_start_worker(self):
        self.setup_world()
        b = self.bosses
        for origin, speed in (((float('nan'), 64., .5), 0.), ((.5, 64., .5), float('inf')),
                              ((.5, 64., .5), 33.), ((.5, 64.), 1.)):
            with self.assertRaises(ValueError):
                await b.spawn_fireball(self.end, 'fireball', origin, (speed, 0., 0.))
        self.assertFalse(b._fireballs)
        self.assertIsNone(b._worker)

    async def test_tcp_fireball_enters_and_leaves_confirmed_view(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.end
        shot = await b.spawn_fireball(w, 'fireball', (48.5, 111., .5), (-1., 0., 0.))
        client, player = await self.connect()
        self.assertNotIn(player, shot.viewers)
        await b._step_fireballs()
        self.assertIn(player, shot.viewers)
        await b._step_fireballs()
        for x in (180.5, .5):
            await player.teleport(x, 82., .5)
            await client.load(sections=w.encoder.section_count)
            await client.barrier()
            self.assertEqual(player in shot.viewers, x < 128)
        shot.vx = 2.
        await b._step_fireballs()
        await client.barrier()
        self.assertNotIn(player, shot.viewers)
        seen = []
        for name, data in client.packets:
            if name not in ('spawn_entity', 'sync_entity_position', 'entity_destroy'):
                continue
            reader = PacketReader(data)
            if name == 'entity_destroy':
                if shot.entity_id in [reader.read_varint() for _ in range(reader.read_varint())]:
                    seen.append(name)
            elif reader.read_varint() == shot.entity_id:
                seen.append(name)
        self.assertEqual(seen, ['spawn_entity', 'sync_entity_position', 'entity_destroy',
                                'spawn_entity', 'entity_destroy'])

    async def test_tcp_solid_wall_prevents_reflection_and_crystal_attack(self):
        self.setup_world(auto=False)
        client, player = await self.connect()
        b, w = self.bosses, self.end
        shot = await b.spawn_fireball(w, 'fireball', (.5, 83.5, 3.5), (0., 0., -.5))
        crystal = b.spawn_crystal(w, (.5, 82.5, 4.5))
        await asyncio.gather(*b._publications)
        for blocked in (True, False):
            w.set_block(0, 83, 2, interaction_data().by_name['obsidian'].default if blocked else 0)
            for target in (shot, crystal):
                await client.send(Attack.ID, PacketWriter().write_varint(target.entity_id).getvalue())
            await client.barrier()
            self.assertEqual(crystal.entity_id in b._crystals, blocked)
            self.assertIs(shot.shooter, None if blocked else player)
        self.assertGreater(shot.vz, 0.)

    async def test_tcp_wither_skull_applies_effect_only_after_accepted_damage(self):
        self.setup_world(auto=False)
        b, w = self.bosses, self.end
        b.effects = StatusEffectsModule(b.vitals, auto_tick=False)
        self.server.install(b.effects)
        client, player = await self.connect()
        off = self.server.events.on(PlayerDamageEvent, lambda e: setattr(e, 'cancelled', True))
        for cancelled in (True, False):
            if not cancelled:
                off()
            await b.spawn_fireball(w, 'wither_skull', (.5, 83., 4.5), (0., 0., -6.))
            await b._step_fireballs()
            await client.barrier()
            self.assertEqual(b.vitals.get(player).health, 20. if cancelled else 12.)
            self.assertEqual(b.effects.level(player, 'wither'), 0 if cancelled else 2)
        packets = [PacketReader(data) for name, data in client.packets if name == 'entity_effect']
        self.assertEqual(len(packets), 1)
        self.assertEqual([packets[0].read_varint() for _ in range(4)],
                         [player.entity_id, b.effects.ids['wither'], 1, 200])

    async def test_worker_caps_match_direct_blocks_and_chunk_bytes(self):
        server = Server(ServerConfig(worker_cores=2, chunk_workers=1))
        self.addAsyncCleanup(server.shutdown)
        for mode, block in ((True, 'bedrock'), (False, 'end_rod')):
            w = make_end(server, block, mode)
            x, z, _, top = w.generator._spires[0]
            cx, cz = x//16, z//16
            raw = await server.workers.build_raw_chunks(generator_spec(w), [(cx, cz)])
            self.assertEqual(raw[0][2], w.chunk(cx, cz).section_data)
            self.assertEqual(w.get_block(x, top+1, z), interaction_data().by_name[block].default)
