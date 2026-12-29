"""End-to-end inventory, collision and optional-policy tests for thrown items."""
import asyncio
import unittest

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent, EffectApplyEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.fire import FireModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.statistics import StatisticsModule
from mcserver.modules.throwables import ThrowablesModule, _scaled_effects
from mcserver.modules.vitals import VitalsModule
from mcserver.potions import cloud_contents, potion_payload
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import UseItem
from test_visibility import RecordingClient


class ThrownItems(unittest.IsolatedAsyncioTestCase):
    def setup_world(self, *, limit=32, slots=128, xp_slots=0, auto=False):
        s = self.server = Server(ServerConfig(host='127.0.0.1', port=0, worker_cores=1,
                                               view_distance=2, chunk_batch_size=8))
        self.addAsyncCleanup(s.shutdown)
        self.world = s.default_instance = s.create_instance('home', PlatformGenerator(radius=16), game_mode=0)
        self.inv = PlayerInventoryModule(creative_starter=False)
        self.live = LivingEntitiesModule(max_entities=slots, auto_tick=False)
        self.vitals = VitalsModule()
        self.xp = ExperienceModule(self.vitals, auto_tick=False, physics=False, max_orbs=xp_slots)
        self.throws = ThrowablesModule(self.inv, self.vitals, entities=self.live, experience=self.xp,
                                       max_projectiles=limit, auto_tick=auto)
        for module in (self.inv, self.live, self.vitals, self.xp, self.throws):
            s.install(module)
        self.blocks = interaction_data().by_name
        self.seq = 0

    async def connect(self):
        self.server.events.on(CommandEvent, lambda e: e.player.send_message('barrier'))
        listener = await self.server.start()
        c = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(c.close)
        await c.configure('Scout')
        await c.load()
        await c.barrier()
        return c, next(iter(self.world.players))

    async def use(self, c, yaw=0., pitch=0.):
        self.seq += 1
        start = len(c.packets)
        data = PacketWriter().write_varint(0).write_varint(self.seq).write_float(yaw).write_float(pitch)
        await c.send(UseItem.ID, data.getvalue())
        await c.barrier()
        frames = c.packets[start:]
        self.assertEqual([PacketReader(body).read_varint() for name, body in frames
                          if name == 'acknowledge_player_digging'], [self.seq])
        return [name for name, body in frames]

    async def test_tcp_full_store_invalid_aim_and_cooldown_preserve_items(self):
        self.setup_world(limit=1)
        stats = StatisticsModule()
        self.server.install(stats)
        c, player = await self.connect()
        t, w = self.throws, self.world
        inv = self.inv.inventories[player]
        stack = inv.slots[36] = self.inv.item('ender_pearl', 3)
        await t.spawn_from(w, 'snowball', (2.5, 64.5, 2.5), (0., -1., 0.))
        refused = await self.use(c)
        self.assertNotIn('set_cooldown', refused)
        self.assertNotIn('window_items', refused)
        self.assertIn('set_player_inventory', refused)
        self.assertEqual(stats.value(player, 'used', 'ender_pearl'), 0)
        self.assertIs(inv.slots[36], stack)
        self.assertFalse(t._pearl_cooldowns)
        await t.step()
        self.assertFalse(t._projectiles)
        self.assertNotIn('set_cooldown', await self.use(c, pitch=95.))
        self.assertIs(inv.slots[36], stack)
        self.assertFalse(t._projectiles)
        self.assertIn('set_cooldown', await self.use(c, yaw=90.))
        shot, = t._projectiles.values()
        self.assertAlmostEqual(shot.vx, -1.5)
        self.assertAlmostEqual(shot.vz, 0.)
        self.assertEqual(inv.slots[36].count, 2)
        self.assertNotIn('set_cooldown', await self.use(c))
        self.assertEqual(inv.slots[36].count, 2)
        self.assertEqual(stats.value(player, 'used', 'ender_pearl'), 1)
        await c.close()
        async with asyncio.timeout(2.):
            while player in w.players:
                await asyncio.sleep(.01)
        self.assertFalse(t._pearl_cooldowns)
        self.assertIsNone(shot.thrower)
        self.assertFalse(shot.viewers)

    async def test_tcp_chunk_visibility_and_single_motion_update(self):
        self.setup_world()
        t = self.throws
        shot = await t.spawn_from(self.world, 'snowball', (48.5, 80., .5), (-1., 0., 0.))
        c, player = await self.connect()
        self.assertNotIn(player, shot.viewers)
        start = len(c.packets)
        await t.step()
        await t.step()
        await c.barrier()
        self.assertIn(player, shot.viewers)
        names = [n for n, _ in c.packets[start:]]
        self.assertEqual(names.count('spawn_entity'), 1)
        self.assertEqual(names.count('sync_entity_position'), 1)
        self.assertNotIn('entity_velocity', names)
        for x in (180.5, .5):
            await player.teleport(x, 64., .5)
            await c.load()
            await c.barrier()
            self.assertEqual(player in shot.viewers, x < 100)
        await self.vitals._context.aclose()
        self.assertFalse(t._active or t._projectiles or shot.viewers)

    async def test_thin_pane_and_nearest_body_across_negative_chunk_boundary(self):
        self.setup_world()
        t, w = self.throws, self.world
        w.set_block(1, 83, 0, self.blocks['glass_pane'].default)
        shot = await t.spawn_from(w, 'snowball', (.1, 83.5, .5), (3., 0., 0.))
        hit = t._find_hit(shot, 3.1, 83.5, .5)
        self.assertEqual(hit[:2], ('block', (1, 83, 0)))
        self.assertEqual(hit[2][0], 1.4375)
        await t.step()
        self.assertFalse(t._projectiles)
        far = self.live.create(w, 'blaze', (-4., 75., .5))
        near = self.live.create(w, 'blaze', (-.1, 75., .5))
        await t.spawn_from(w, 'snowball', (3., 75.5, .5), (-10., 0., 0.))
        await t.step()
        self.assertEqual((near.health, far.health), (17., 20.))

    async def test_tcp_pearl_lands_outside_wall_and_rejects_blocked_headroom(self):
        self.setup_world()
        c, player = await self.connect()
        t, w = self.throws, self.world
        w.set_block(4, 64, 0, self.blocks['obsidian'].default)
        w.set_block(3, 65, 0, self.blocks['obsidian'].default)
        for blocked in (True, False):
            if not blocked:
                w.set_block(3, 65, 0, 0)
            await t.spawn_from(w, 'ender_pearl', (1.5, 64.1, .5), (5., 0., 0.), thrower=player)
            await t.step()
            self.assertAlmostEqual(player.position[0], .5 if blocked else 3.7)
            self.assertEqual(self.vitals.get(player).health, 20. if blocked else 15.)
        await c.until('position', start=len(c.packets))

    async def test_egg_capacity_is_atomic_and_hatchlings_are_babies(self):
        self.setup_world(slots=4)
        t, w = self.throws, self.world
        t.rng.randrange = lambda n: 0
        pig = self.live.create(w, 'pig', (6., 64., 6.))
        for full in (True, False):
            if not full:
                await self.live.remove(pig)
            await t.spawn_from(w, 'egg', (.5, 67., .5), (0., -4., 0.))
            await t.step()
            if full:
                self.assertEqual(self.live.entities, (pig,))
        self.assertEqual(len(self.live.entities), 4)
        for chicken in self.live.entities:
            self.assertEqual((chicken.kind.name, chicken.baby, chicken.position[1]), ('chicken', True, 64.))

    async def test_xp_backpressure_does_not_stop_other_shots_or_worker(self):
        self.setup_world(auto=True)
        t, w = self.throws, self.world
        await t.spawn_from(w, 'experience_bottle', (.5, 65., .5), (0., -2., 0.))
        await t.spawn_from(w, 'egg', (1.5, 65., .5), (0., -2., 0.))
        await asyncio.wait_for(t._worker, 2.)
        self.assertFalse(self.xp.orbs or t._projectiles or t._worker)

    async def test_tcp_wind_and_snow_push_away_from_origin(self):
        self.setup_world()
        motion = PlayerMotionModule(self.vitals)
        mobs = LivingPhysicsModule(self.live, auto_tick=False)
        self.server.install(motion)
        self.server.install(mobs)
        c, player = await self.connect()
        t, w = self.throws, self.world
        pig = self.live.create(w, 'pig', (-2.5, 64., .5))
        mobs.track(pig)
        await t.spawn_from(w, 'wind_charge', (-.5, 65., .5), (0., -2., 0.))
        await t.step()
        self.assertGreater(motion.velocity(player)[0], 0.)
        self.assertLess(pig.velocity[0], 0.)
        await motion.set_velocity(player, (0., 0., 0.))
        await t.spawn_from(w, 'snowball', (.5, 65., -1.), (0., 0., 2.))
        await t.step()
        self.assertGreater(motion.velocity(player)[2], 0.)
        await c.barrier()

    async def test_tcp_wind_jump_is_vertical_and_wall_shields_nearby_mob(self):
        self.setup_world()
        motion = PlayerMotionModule(self.vitals)
        mobs = LivingPhysicsModule(self.live, auto_tick=False)
        self.server.install(motion)
        self.server.install(mobs)
        c, player = await self.connect()
        self.inv.inventories[player].slots[36] = self.inv.item('wind_charge', 2)
        pig = self.live.create(self.world, 'pig', (2.5, 64., .5))
        mobs.track(pig)
        self.world.set_block(1, 64, 0, self.blocks['obsidian'].default)
        await self.use(c, pitch=90.)
        await self.throws.step()
        await self.throws.step()
        vx, vy, vz = motion.velocity(player)
        self.assertAlmostEqual(vx, 0.)
        self.assertAlmostEqual(vz, 0.)
        self.assertGreater(vy, 0.)
        self.assertEqual(pig.velocity, (0., 0., 0.))

    async def test_tcp_splash_water_extinguishes_and_potions_find_installed_policy(self):
        self.setup_world()
        fire = FireModule(self.vitals, entities=self.live, auto_tick=False)
        effects = StatusEffectsModule(self.vitals, auto_tick=False)
        self.server.install(fire)
        self.server.install(effects)
        c, player = await self.connect()
        t, w = self.throws, self.world
        pig = self.live.create(w, 'pig', (3., 64., .5))
        blaze = self.live.create(w, 'blaze', (-1., 64., .5))
        await fire.ignite(player, 3.)
        await fire.ignite(pig, 3.)
        w.set_block(1, 64, 1, self.blocks['fire'].default)
        changes = []
        self.server.events.on(BlocksChangedEvent, lambda e: changes.extend(e.changes))
        for potion in ('water', 'swiftness'):
            await t.spawn_from(w, 'splash_potion', (1.5, 66., .5), (0., -3., 0.),
                               potion_payload=potion_payload(potion))
            await t.step()
        self.assertFalse(fire.is_burning(player) or fire.is_burning(pig))
        self.assertEqual(blaze.health, 19.)
        self.assertEqual(effects.level(player, 'speed'), 1)
        self.assertEqual(changes, [((1, 64, 1), self.blocks['fire'].default, 0)])
        await c.barrier()

    def test_splash_duration_cutoff_rounding_and_infinite(self):
        entries = tuple((0, 0, duration, 6) for duration in (0, 40, 41, -1))
        self.assertEqual(list(_scaled_effects(entries, .5)), [(0, 0, 21, 6), (0, 0, -1, 6)])

    async def test_splash_body_distance_height_and_undead_across_cells(self):
        self.setup_world()
        w = self.world
        near = self.live.create(w, 'pig', (1.25, 64., .5))
        far = self.live.create(w, 'pig', (-2.075, 64., .5))
        high = self.live.create(w, 'pig', (.5, 66.25, 1.5))
        husk = self.live.create(w, 'husk', (.5, 64., -1.925))
        await self.live.damage(husk, 8.)
        await self.throws.spawn_from(w, 'splash_potion', (.5, 65., .5), (0., -2., 0.),
                                     potion_payload=potion_payload('harming'))
        await self.throws.step()
        self.assertEqual((near.health, far.health, high.health, husk.health), (14., 17., 20., 14.))

    async def test_tcp_splash_scaled_damage_and_cancel(self):
        self.setup_world()
        effects = StatusEffectsModule(self.vitals, auto_tick=False)
        self.server.install(effects)
        c, player = await self.connect()
        x, y, z = player.position
        state = self.vitals.get(player)
        def cancel_heal(event):
            if event.effect == 'instant_health':
                event.cancelled = True
        self.server.events.on(EffectApplyEvent, cancel_heal)
        for potion in ('harming', 'healing', 'swiftness'):
            await self.throws.spawn_from(self.world, 'splash_potion', (x+2.425, y+1., z), (0., -2., 0.),
                                         potion_payload=potion_payload(potion))
            await self.throws.step()
            self.assertEqual(state.health, 17.)
        self.assertAlmostEqual(effects.get(player, 'speed').expires-self.vitals.clock(), 90., delta=.5)
        await c.barrier()

    def test_cloud_color_blending_custom_and_hidden(self):
        # Native PotionContents.getColor(), see tools/CheckPotionCloud.java.
        self.assertEqual(cloud_contents(potion_payload('turtle_master'))[1], 0xFF8D82E6)
        base = potion_payload('swiftness')
        custom = base[:-3] + bytes.fromhex('01 80123456 00 00')
        self.assertEqual(cloud_contents(custom)[1], 0xFF123456)
        hidden = bytes.fromhex('00 00 01 05 01 14 00 00 01 00 00')
        self.assertEqual(cloud_contents(hidden)[1], 0xFF385DC6)

    async def test_tcp_lingering_wait_radius_reapplication_and_cleanup(self):
        self.setup_world(limit=1)
        effects = StatusEffectsModule(self.vitals, auto_tick=False)
        self.server.install(effects)
        t, w = self.throws, self.world
        await t.spawn_from(w, 'lingering_potion', (1.5, 65., .5), (0., -2., 0.),
                           potion_payload=potion_payload('swiftness'))
        await t.step()
        cloud, = t._projectiles.values()
        self.assertIsNone(await t.spawn_from(w, 'egg', (0., 70., 0.), (0., 0., 0.)))
        c, player = await self.connect()
        self.assertIn(player, cloud.viewers)
        meta, = [PacketReader(data) for name, data in c.packets if name == 'entity_metadata'
                 and PacketReader(data).read_varint() == cloud.entity_id]
        self.assertEqual(meta.read_varint(), cloud.entity_id)
        self.assertEqual((meta.read_ubyte(), meta.read_varint(), meta.read_float()), (8, 3, 3.))
        self.assertEqual((meta.read_ubyte(), meta.read_varint(), meta.read_bool()), (9, 8, True))
        self.assertEqual(meta.read_rest(), bytes.fromhex('0a 10 15 ff33ebff ff'))
        start = len(c.packets)
        for _ in range(9):
            await t.step()
        self.assertEqual(effects.level(player, 'speed'), 0)
        await t.step()
        self.assertAlmostEqual(cloud.radius, 2.495, places=4)
        self.assertAlmostEqual(effects.get(player, 'speed').expires-self.vitals.clock(), 45., delta=1.)
        await effects.remove(player, 'speed')
        for _ in range(19):
            await t.step()
        self.assertEqual(effects.level(player, 'speed'), 0)
        await t.step()
        self.assertEqual(effects.level(player, 'speed'), 1)
        for _ in range(610):
            if not t._projectiles:
                break
            await t.step()
        await c.barrier()
        self.assertFalse(t._projectiles or cloud.viewers)
        updates = []
        for name, data in c.packets[start:]:
            reader = PacketReader(data)
            if name == 'entity_metadata' and reader.read_varint() == cloud.entity_id:
                self.assertEqual((reader.read_ubyte(), reader.read_varint()), (8, 3))
                reader.read_float()
                updates.append(reader.read_rest())
        self.assertGreater(len(updates), 1)
        self.assertEqual(updates[0], bytes.fromhex('09 08 00 ff'))
        self.assertEqual(set(updates[1:]), {b'\xff'})
        self.assertTrue(any(name == 'entity_destroy' for name, _ in c.packets))

    async def test_lingering_instant_effect_respects_height_and_undead(self):
        self.setup_world()
        t, w = self.throws, self.world
        pig = self.live.create(w, 'pig', (2.5, 64., .5))
        high = self.live.create(w, 'pig', (.5, 65., 1.5))
        zombie = self.live.create(w, 'zombie', (-.5, 64., .5))
        await self.live.damage(zombie, 8.)
        await t.spawn_from(w, 'lingering_potion', (.5, 65., .5), (0., -2., 0.),
                           potion_payload=potion_payload('harming'))
        await t.step()
        self.assertEqual(pig.health, 20.)
        for _ in range(10):
            await t.step()
        self.assertEqual((pig.health, high.health, zombie.health), (17., 20., 14.))
        await t._context.aclose()
        self.assertFalse(t._projectiles)

    async def test_nonfinite_and_unbounded_launch_are_rejected_before_registration(self):
        self.setup_world(auto=True)
        t, w = self.throws, self.world
        invalid = (PacketWriter().write_bool(False).write_bool(False).write_varint(1)
                   .write_varint(0).write_varint(0).write_varint(-2)
                   .write_bytes(bytes.fromhex('00 01 01 00 00')).getvalue())
        self.assertIsNone(await t.spawn_from(w, 'lingering_potion', (0., 70., 0.), (0., -1., 0.),
                                             potion_payload=invalid))
        for start, speed in ((float('nan'), 0.), (1., float('inf')), (1., 33.)):
            with self.assertRaises(ValueError):
                await t.spawn_from(w, 'egg', (start, 70., .5), (speed, 0., 0.))
        self.assertFalse(t._projectiles or t._worker)
