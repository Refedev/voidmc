import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from mcserver import NaturalSpawnEvent
from mcserver.connection import Connection
from mcserver.game_data import game_data
from mcserver.modules.arrows import ArrowsModule
from mcserver.modules.entities import living_entity_types
from mcserver.modules.entity_commands import EntityCommandsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.skeletons import SkeletonModule, SkeletonLootModule
from mcserver.modules.spawning import ZombieSpawningModule
from mcserver.modules.zombies import ZombieModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.entities import EntityEquipment, EntityMetadata
from mcserver.protocol.packets.gameplay import ItemStack
from mcserver.protocol.packets.play import ChatCommand
from mcserver.world.skeleton import BowGoal, launch, skeleton_data
import test_entities as fixtures
from test_bows import Random
from test_visibility import RecordingClient, parse_equipment


NATIVE = json.loads((Path(__file__).parent / 'data/skeleton_native.json').read_bytes())


def pose(body):
    reader = PacketReader(body)
    entity_id, fields = reader.read_varint(), {}
    while (key := reader.read_ubyte()) != 255:
        serializer = reader.read_varint()
        fields[key] = {0: reader.read_byte, 3: reader.read_float, 8: reader.read_bool,
                       20: reader.read_varint}[serializer]()
    if reader.remaining():
        raise AssertionError('Unexpected skeleton metadata tail')
    return entity_id, fields


class NativeSkeletonTests(unittest.TestCase):
    def test_bow_goal_matches_every_native_tick(self):
        for case, (cooldown, expected) in enumerate(zip((40, 20, 20), NATIVE['traces'])):
            goal, shots = BowGoal(), 0
            for tick, row in enumerate(expected):
                distance = 25 if tick < 24 else 200 if tick < 27 else 81
                visible = case != 2 or tick < 10 or tick >= 78
                if goal.advance(tick, visible, distance, Random()):
                    goal.fired(cooldown)
                    shots += 1
                self.assertEqual([goal.draw_at is not None, shots, goal.strafe < 0,
                                  goal.seen, goal.strafe, goal.backwards], row, (case, tick))

    def test_launch_is_native_across_all_four_difficulties(self):
        for difficulty, x, y, z, damage in NATIVE['flight']:
            rng = Random()
            rng.random = iter(NATIVE['draws']).__next__
            velocity, actual = launch((3., -.27, -5.5), difficulty, rng)
            self.assertAlmostEqual(actual, damage, delta=1e-12)
            for value, native in zip(velocity, (x, y, z)):
                self.assertAlmostEqual(value, native, delta=1e-12)

    def test_wire_equipment_and_pose_from_native_packet_encoder(self):
        entity_id = 312
        fields = tuple((key, 0, value) for key, value in zip(NATIVE['keys'], (4, 1)))
        self.assertEqual(Connection._encode_packet(EntityMetadata(entity_id, fields)).hex(), NATIVE['metadata'])
        bow = ItemStack(game_data().item_id('bow'), 1)
        self.assertEqual(Connection._encode_packet(EntityEquipment(entity_id, ((0, bow),))).hex(), NATIVE['equipment'])

    def test_dimensions_sound_and_spawn_fixtures(self):
        data = skeleton_data()
        kind = living_entity_types()['skeleton']
        self.assertEqual((kind.width, kind.height), tuple(data['dimensions'][:2]))
        self.assertEqual(data['sound'], ['minecraft:entity.skeleton.shoot', 5, 16.])
        self.assertEqual(NATIVE['spawn_differences'], [])
        self.assertEqual(data['weights']['minecraft:plains'], 100)
        self.assertEqual(data['weights']['minecraft:snowy_plains'], 20)


class SkeletonTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.EntityNetworkTests.asyncTearDown
    client = fixtures.EntityNetworkTests.client

    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        await self.entities.remove(self.entity)
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        self.motion = LivingPhysicsModule(self.entities, auto_tick=False)
        self.server.install(self.motion)
        self.zombies = ZombieModule(self.motion, self.vitals, auto_tick=False)
        self.server.install(self.zombies)
        self.arrows = ArrowsModule(self.inventory, self.vitals, entities=self.entities,
                                   auto_tick=False, rng=Random())
        self.arrow_handle = self.server.install(self.arrows)
        self.skeletons = SkeletonModule(self.motion, self.vitals, self.arrows, auto_tick=False, rng=Random())
        self.skeleton_handle = self.server.install(self.skeletons)

    async def archer(self, position=(.5, 64., 7.5)):
        actor = self.entities.create(self.world, 'skeleton', position)
        self.skeletons.track(actor)
        await self.entities.refresh(instance=self.world)
        return actor

    async def advance(self, ticks, *, arrows=False, motion=False):
        for _ in range(ticks):
            await self.skeletons.tick()
            if motion:
                await self.motion.step()
            if arrows:
                await self.arrows.tick()
            self.clock.advance(.05)

    def poses(self, client, actor):
        mob_flags, hand_flags = skeleton_data()['keys']
        return [(fields[mob_flags], fields[hand_flags]) for identity, fields in (
            pose(body) for name, body in client.packets if name == 'entity_metadata')
            if identity == actor.entity_id and mob_flags in fields]

    async def test_wolf_interrupts_draw_and_archer_reacquires_after_retreat(self):
        from mcserver.modules.taming import TamingModule
        self.server.install(TamingModule(self.inventory, self.entities, auto_tick=False))
        actor = await self.archer()
        client = await self.client()
        await self.advance(10)
        brain = self.skeletons._brains[actor]
        self.assertIsNotNone(brain.goal.draw_at)
        wolf = self.entities.create(self.world, 'wolf', (-1.5, 64., 7.5))
        await self.advance(24)
        self.assertFalse(self.arrows.arrows)
        self.assertIsNone(brain.goal.draw_at)
        self.skeletons.drive(actor)
        self.assertGreater(actor.velocity[0], 0.)
        await client.barrier()
        self.assertEqual(self.poses(client, actor)[-1], (0, 0))
        await self.entities.move(wolf, (-8., 64., 7.5))
        await self.advance(20)
        self.assertFalse(self.arrows.arrows)
        await self.advance(1)
        self.assertEqual(len(self.arrows.arrows), 1)

    async def test_tcp_bow_equipment_draw_projectile_sound_and_hard_damage(self):
        actor = await self.archer()
        client = await self.client()
        player, = self.world.players
        self.vitals.difficulty = 3
        self.assertEqual(parse_equipment(await client.until('entity_equipment')),
                         (actor.entity_id, {0: (self.inventory.item('bow').item_id, 1)}))
        await self.advance(20)
        self.assertFalse(self.arrows.arrows)
        await client.barrier()
        self.assertEqual(self.poses(client, actor), [(0, 0), (4, 1)])
        await self.advance(1)
        arrow, = self.arrows.arrows
        self.assertEqual((arrow.owner_id, arrow.pickup, arrow.critical), (actor.entity_id, 'disallowed', False))
        self.assertEqual(self.arrows._spawn_packet(arrow, arrow.position, arrow.velocity).object_data, actor.entity_id)
        spawn = await client.until('spawn_entity', lambda body: PacketReader(body).read_varint() == arrow.entity_id)
        reader = PacketReader(spawn)
        reader.read_varint()
        reader.read_bytes(16)
        self.assertEqual(reader.read_varint(), self.arrows._data['entity_type'])
        sound = await client.until('sound_effect', lambda body: b'minecraft:entity.skeleton.shoot' in body)
        reader = PacketReader(sound)
        self.assertEqual((reader.read_varint(), reader.read_string(), reader.read_bool(), reader.read_varint()),
                         (0, 'minecraft:entity.skeleton.shoot', False, 5))
        await self.advance(8, arrows=True)
        reader = PacketReader(await client.until('damage_event'))
        self.assertEqual(tuple(reader.read_varint() for _ in range(4)), (
            player.entity_id, self.server.registries.index_of('minecraft:damage_type', 'minecraft:arrow'),
            actor.entity_id+1, arrow.entity_id+1))
        self.assertEqual(self.vitals.get(player).health, 14.)
        self.assertEqual(self.poses(client, actor)[-1], (4, 0))
        self.assertFalse(arrow.alive)

    async def test_wall_hides_target_and_cancels_draw_until_reacquired(self):
        actor = await self.archer()
        client = await self.client()
        self.world.set_block(0, 65, 4, 1)
        await self.advance(22)
        self.assertIsNone(self.skeletons._brains[actor].target)
        self.world.set_block(0, 65, 4, 0)
        await self.advance(10)
        self.world.set_block(0, 65, 4, 1)
        await self.advance(61)
        await client.barrier()
        self.assertFalse(self.arrows.arrows)
        self.assertEqual(self.poses(client, actor)[-2:], [(4, 1), (0, 0)])
        self.world.set_block(0, 65, 4, 0)
        await self.advance(21)
        self.assertEqual(len(self.arrows.arrows), 1)

    async def test_backpressure_and_cancelled_send_keep_one_committed_arrow(self):
        actor = await self.archer()
        await self.client()
        self.arrows.max_items = 1
        lease = self.arrows.reserve(self.world, (15., 70., 0.), (0., 0., 0.))
        try:
            await self.advance(21)
            self.assertFalse(self.arrows.arrows)
            self.assertIsNotNone(self.skeletons._brains[actor].goal.draw_at)
        finally:
            lease.abort()
        with patch.object(self.arrows, 'refresh', side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.skeletons.tick()
        self.assertEqual(len(self.arrows.arrows), 1)
        self.assertEqual(self.arrows._reserved, 0)
        self.assertIsNone(self.skeletons._brains[actor].goal.draw_at)
        await self.advance(20)
        self.assertEqual(len(self.arrows.arrows), 1)

    async def test_unacked_players_and_peaceful_never_start_worker(self):
        actor = await self.archer()
        self.skeletons.auto_tick = True
        self.assertIsNone(self.skeletons._worker)
        self.vitals.difficulty = 0
        client = await self.client()
        self.assertIsNone(self.skeletons._worker)
        player, = self.world.players
        self.vitals.difficulty = 2
        player._handler._confirmed_center = None
        self.skeletons.resume()
        self.assertIsNone(self.skeletons._worker)
        player._handler._confirmed_center = (0, 0)
        self.skeletons.resume()
        worker = self.skeletons._worker
        self.assertIsNotNone(worker)
        await client.close()
        await asyncio.wait_for(worker, 2.)
        self.assertIsNone(self.skeletons._worker)
        self.assertIsNone(self.skeletons._brains[actor].target)

    async def test_close_clears_pose_equipment_and_preserves_other_driver(self):
        actor = await self.archer()
        zombie = self.entities.create(self.world, 'zombie', (9., 64., 0.))
        self.zombies.track(zombie)
        client = await self.client()
        await self.advance(1)
        await self.arrow_handle.aclose()
        await client.barrier()
        self.assertEqual(self.poses(client, actor), [(0, 0), (4, 1), (0, 0)])
        equipment = [parse_equipment(body) for name, body in client.packets if name == 'entity_equipment']
        self.assertEqual(equipment[-1], (actor.entity_id, {0: None}))
        self.assertEqual(self.motion._drivers, {'zombie': self.zombies})
        self.assertIn(zombie, self.zombies._brains)
        self.assertFalse(self.skeletons._brains)

    async def test_late_join_gets_current_draw_pose_and_bow(self):
        actor = await self.archer()
        await self.client()
        await self.advance(1)
        late = await RecordingClient.open(self.port)
        self.clients.append(late)
        await late.configure('Beta')
        await late.load()
        await late.barrier()
        self.assertEqual(self.poses(late, actor), [(4, 1)])
        self.assertEqual(parse_equipment(await late.until('entity_equipment'))[0], actor.entity_id)

    async def test_credited_death_publishes_native_bones_arrows_and_experience(self):
        class Maximum(Random):
            def randrange(self, count):
                return count - 1

        items = ItemEntitiesModule(self.inventory, auto_tick=False)
        xp = ExperienceModule(self.vitals, auto_tick=False)
        self.server.install(items)
        self.server.install(xp)
        self.server.install(SkeletonLootModule(self.entities, items=items, experience=xp, rng=Maximum()))
        actor = await self.archer()
        client = await self.client()
        player, = self.world.players
        await self.entities.damage(actor, 20., attacker=player)
        await client.barrier()
        self.assertEqual({item.stack.item_id: item.stack.count for item in items.items},
                         {self.inventory.item(name).item_id: 2 for name in ('arrow', 'bone')})
        self.assertEqual(sum(orb.value for orb in xp.orbs), 5)
        self.assertFalse(self.skeletons._brains)

    async def test_strafe_and_head_rotation_use_the_shared_physics_and_view(self):
        actor = await self.archer((5.5, 64., 5.5))
        client = await self.client()
        start = actor.position
        await self.advance(27, motion=True)
        await client.barrier()
        self.assertNotEqual(actor.position, start)
        self.assertTrue(actor.on_ground)
        self.assertTrue(any(name == 'entity_head_rotation' for name, _ in client.packets))
        self.assertTrue(any(name == 'sync_entity_position' for name, _ in client.packets))

    async def test_spawn_command_tracks_and_equips_skeleton(self):
        self.server.install(EntityCommandsModule(self.entities))
        self.world.set_block(0, 63, 3, 0)
        client = await self.client()
        await client.send(ChatCommand.ID, PacketWriter().write_string('spawn skeleton').getvalue())
        await client.barrier()
        actor, = self.skeletons._brains
        self.assertEqual(actor.kind.name, 'skeleton')
        self.assertEqual(actor.position, (.5, 64., 2.5))
        self.assertTrue(self.motion.tracked(actor))
        self.assertEqual(parse_equipment(await client.until('entity_equipment'))[0], actor.entity_id)

    async def test_natural_spawn_uses_regular_skeleton_weight_and_rules(self):
        from test_spawning import Lottery

        class SkeletonLottery(Lottery):
            def randrange(self, total):
                return 31 if total == 32 else zombie_weight

        lightning = LightingModule(self.world)
        self.server.install(lightning)
        spawner = ZombieSpawningModule(self.zombies, lightning, self.world, skeletons=self.skeletons,
                                        auto_tick=False, random_source=SkeletonLottery())
        self.server.install(spawner)
        zombie_weight = spawner.data.biomes['minecraft:plains'][0]
        client = await self.client()
        player, = self.world.players
        self.world.time_of_day = 6000
        self.assertIsNone(await spawner.try_spawn(player, (30, 64, 0)))
        self.world.time_of_day = 18000
        seen = []
        self.server.events.on(NaturalSpawnEvent, lambda event: seen.append(event.kind))
        actor = await spawner.try_spawn(player, (30, 64, 0))
        self.assertIsNotNone(actor)
        self.assertEqual(seen, ['skeleton'])
        self.assertIn(actor, self.skeletons._brains)
        self.assertEqual(parse_equipment(await client.until('entity_equipment'))[0], actor.entity_id)
        self.assertEqual(spawner._pending, 0)
