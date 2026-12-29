import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mcserver import BlocksChangedEvent,EntityDamageEvent,PlayerViewEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.log import get_logger
from mcserver.world.living_physics import LivingPhysics
from mcserver.world.item_physics import ItemPhysics, _SHAPE_MIN, _SHAPE_MAX
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.entities import EntityPositionSync
from mcserver.protocol.packets.vitals import Attack
import test_entities as fixtures


class World:
    encoder=SimpleNamespace(min_y=-64,height=384)
    def __init__(self,blocks=()):self.blocks=dict(blocks);self.reads=0
    def get_block(self,x,y,z):self.reads+=1;return self.blocks.get((x,y,z),0)


class LivingPhysicsTests(unittest.TestCase):
    def test_static_sweep_limits_cover_all_packed_collision_shapes(self):
        data = interaction_data()
        boxes = data.shape_boxes
        for axis in range(3):
            self.assertGreaterEqual(min(boxes[axis::6]), _SHAPE_MIN[axis])
            self.assertLessEqual(max(boxes[axis+3::6]), _SHAPE_MAX[axis])
        shapes = {shape: state for state, shape in enumerate(data.state_shapes)}
        for state in shapes.values():
            if data.full_cube(state):
                self.assertEqual(tuple(data.boxes(state)), ((0., 0., 0., 1., 1., 1.),))

    def test_small_sweep_reads_local_cells_and_hits_fence_above_its_block(self):
        solver = ItemPhysics()
        fence = interaction_data().by_name['oak_fence'].default
        world = World([((0, 63, 0), fence)])
        p, _, grounded, _ = solver.clip(world, (.5, 64.6, .5), (0., -.2, 0.), {})
        self.assertEqual(p, (.5, 64.5, .5))
        self.assertTrue(grounded)
        self.assertLessEqual(world.reads, 3)

    def test_air_moves_before_gravity_and_matches_float32_drag(self):
        solver=LivingPhysics(.6,1.95);w=World()
        p,v,g,r=solver.move(w,(.5,70.,.5),(0.,0.,0.),{})
        self.assertEqual(p,(.5,70.,.5));self.assertAlmostEqual(v[1],-.08*.9800000190734863)
        p2,v2,*_=solver.move(w,p,v,{})
        self.assertAlmostEqual(p2[1],70+v[1]);self.assertLess(v2[1],v[1]);self.assertFalse(g or r)

    def test_swept_wall_and_ceiling_do_not_tunnel(self):
        w=World([((1,y,0),1) for y in range(64,67)])
        p,v,*_=LivingPhysics(.6,1.95).move(w,(.5,64.,.5),(3.,0.,0.),{})
        self.assertAlmostEqual(p[0],.7);self.assertEqual(v[0],0.)
        p,v,*_=LivingPhysics(.6,1.95).move(World([((0,67,0),1)]),(.5,64.,.5),(0.,3.,0.),{})
        self.assertAlmostEqual(p[1],65.05);self.assertLess(v[1],0.)

    def test_negative_slab_landing_uses_real_half_height(self):
        slab=interaction_data().by_name['oak_slab'].state(type='bottom',waterlogged=False)
        p,v,g,r=LivingPhysics(.6,1.95).move(World([((-1,63,-1),slab)]),(-.5,64.,-.5),(0.,-1.,0.),{})
        self.assertEqual(p,(-.5,63.5,-.5));self.assertTrue(g and r);self.assertEqual(v,(0.,0.,0.))

    def test_cell_budget_stops_before_reading_world(self):
        w=World();p=(.5,64.,.5)
        self.assertEqual(LivingPhysics(4,8,max_cells=1).move(w,p,(4.,-4.,4.),{}),(p,(0.,0.,0.),False,True))
        self.assertEqual(w.reads,0)

    def test_knockback_native_horizontal_halving_and_ground_cap(self):
        result=LivingPhysics.knockback((.2,.2,-.4),(3.,4.),.4,True,.25)
        for a,b in zip(result,(.28,.4,.04)):self.assertAlmostEqual(a,b)
        self.assertEqual(LivingPhysics.knockback((0.,-.3,0.),(1.,0.),.4,False),( .4,-.3,0.))


class MotionStoreTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.EntityStoreTests.asyncSetUp
    asyncTearDown=fixtures.EntityStoreTests.asyncTearDown
    player=fixtures.EntityStoreTests.player
    create=fixtures.EntityStoreTests.create

    def install_motion(self,**kwargs):
        self.motion=LivingPhysicsModule(self.module,auto_tick=False,**kwargs)
        self.motion_handle=self.server.install(self.motion);return self.motion

    async def settle(self,entity):
        for _ in range(90):
            await self.motion.step()
            if not self.motion._queue:break
        self.assertTrue(entity.on_ground);self.assertFalse(self.motion._queue)

    async def test_opt_in_budget_sleep_and_untracked_entities(self):
        motion=self.install_motion(max_entities=1);fixed=self.create();fall=self.create((4.5,68.,.5))
        before=set(asyncio.all_tasks());motion.track(fall)
        with self.assertRaises(MemoryError):motion.track(fixed)
        self.assertFalse(motion.track(fall));await self.settle(fall)
        self.assertEqual(fall.position,(4.5,64.,.5));self.assertEqual(fixed.position,(2.5,64.,.5))
        self.assertEqual(before,set(asyncio.all_tasks()));self.assertIsNone(motion._worker)

    async def test_support_edit_wakes_sleeping_body_and_raw_edit_needs_wake(self):
        motion=self.install_motion();entity=self.create((2.5,65.,.5));self.world.set_block(2,64,0,1)
        motion.track(entity);await self.settle(entity);self.assertEqual(entity.position[1],65.)
        self.world.set_block(2,64,0,0);await motion.step();self.assertEqual(entity.position[1],65.)
        await self.server.events.emit(BlocksChangedEvent(self.world,(((2,64,0),1,0),)))
        await self.settle(entity);self.assertEqual(entity.position[1],64.)

    async def test_fair_step_budget_and_forget_release_queue_entries(self):
        motion=self.install_motion(max_steps=1);a=self.create((2.,70.,0.));b=self.create((4.,70.,0.))
        motion.track(a);motion.track(b);await motion.step()
        self.assertLess(a.velocity[1],0);self.assertEqual(b.velocity,(0.,0.,0.))
        await motion.step();self.assertLess(b.velocity[1],0)
        await self.module.remove(a);self.assertFalse(motion.tracked(a));self.assertNotIn(a,motion._queue)

    async def test_external_teleport_resets_velocity_and_ground(self):
        motion=self.install_motion();entity=self.create();motion.track(entity);await self.settle(entity)
        self.assertTrue(motion.knockback(entity,(1.,0.)));self.assertGreater(entity.velocity[1],0.)
        await self.module.move(entity,(5.,70.,0.));self.assertEqual(entity.velocity,(0.,0.,0.))
        self.assertFalse(entity.on_ground);await motion.step();self.assertLess(entity.velocity[1],0.)

    async def test_cancelled_network_publish_keeps_committed_motion(self):
        motion=self.install_motion();entity=self.create((2.,70.,0.));motion.track(entity)
        async def cancel(**kw):raise asyncio.CancelledError()
        with patch.object(self.module,'refresh',cancel):
            with self.assertRaises(asyncio.CancelledError):await motion.step()
        self.assertLess(entity.velocity[1],0.);self.assertIn(entity,motion._queue)
        self.assertFalse(motion._stepping);await motion.step();self.assertLess(entity.position[1],70.)

    async def test_death_and_parent_uninstall_remove_motion_state(self):
        motion=self.install_motion();entity=self.create();motion.track(entity)
        await self.module.damage(entity,100);self.assertFalse(motion.tracked(entity));self.assertFalse(motion._queue)
        other=self.create();motion.track(other);await self.handle.aclose()
        self.assertFalse(motion._active);self.assertIsNone(self.module._motion);self.assertFalse(motion._bodies)

    async def test_auto_worker_stops_at_rest_and_can_restart(self):
        motion=self.install_motion();motion.auto_tick=True;motion.interval=.01
        entity=self.create();motion.track(entity);worker=motion._worker
        await asyncio.wait_for(worker,1.);self.assertIsNone(motion._worker);self.assertTrue(entity.on_ground)
        motion.knockback(entity,(1.,0.));worker=motion._worker;self.assertIsNotNone(worker)
        await self.motion_handle.aclose();self.assertIsNone(motion._worker);self.assertFalse(motion._queue)

    async def test_error_and_foreign_cancellation_keep_queue_for_resume(self):
        motion=self.install_motion();entity=self.create();motion.track(entity);motion.auto_tick=True
        original=motion.step
        async def fail():raise ValueError('repair me')
        with patch.object(motion,'step',fail),self.assertLogs(get_logger('living_physics'),level='ERROR'):
            motion.resume();await motion._worker
        self.assertIn('repair me',motion.worker_error);self.assertTrue(motion._queue)
        motion.resume();worker=motion._worker;await asyncio.sleep(0);worker.cancel()
        await asyncio.gather(worker,return_exceptions=True);self.assertIn('CancelledError',motion.worker_error)
        motion.auto_tick=False;motion.resume();await original();self.assertIsNone(motion.worker_error)

    async def test_reentrant_close_during_worker_publication_does_not_deadlock(self):
        motion=self.install_motion();entity=self.create();player=await self.player()
        await self.module.refresh();original=fixtures.Connection.send
        async def send(connection,packet):
            if isinstance(packet,EntityPositionSync):await self.motion_handle.aclose()
            else:await original(connection,packet)
        motion.track(entity);motion.auto_tick=True
        with patch.object(fixtures.Connection,'send',send):
            motion.resume();await asyncio.wait_for(motion._worker,1.)
        self.assertFalse(motion._active);self.assertFalse(motion._queue);self.assertIsNone(motion._worker)
        self.assertTrue(player.connection.closing)

    async def test_invalid_inputs_and_duplicate_provider_are_rejected(self):
        motion=self.install_motion();entity=self.create();motion.track(entity)
        for value in ((float('nan'),0,0),(5,0,0),(1,2)):
            with self.assertRaises(ValueError):motion.velocity(entity,value)
        with self.assertRaises(ValueError):self.server.install(LivingPhysicsModule(self.module))
        self.assertIs(self.module._motion,motion)

    async def test_world_failure_keeps_current_body_for_retry(self):
        motion=self.install_motion();entity=self.create();motion.track(entity)
        with patch.object(type(self.world),'get_block',side_effect=ValueError('source offline')):
            with self.assertRaises(ValueError):await motion.step()
        self.assertIn(entity,motion._queue);self.assertTrue(motion._bodies[entity].queued)
        await self.settle(entity);self.assertEqual(entity.position[1],64.)

    async def test_cancel_before_first_worker_instruction_can_resume(self):
        motion=self.install_motion();entity=self.create();motion.auto_tick=True;motion.track(entity)
        worker=motion._worker;worker.cancel();await asyncio.gather(worker,return_exceptions=True)
        self.assertIsNone(motion._worker);self.assertTrue(motion._queue)
        self.assertIn('CancelledError',motion.worker_error)
        motion.resume();await asyncio.wait_for(motion._worker,1.);self.assertTrue(entity.on_ground)

    async def test_preloop_construction_starts_when_first_player_joins(self):
        motion=self.install_motion();entity=self.create();motion.auto_tick=True
        with patch('asyncio.get_running_loop',side_effect=RuntimeError('construction')):motion.track(entity)
        self.assertIsNone(motion._worker)
        await self.player();worker=motion._worker
        if worker is not None:await asyncio.wait_for(worker,1.)
        self.assertTrue(entity.on_ground);self.assertIsNone(motion._worker)


def sync(body):
    r=PacketReader(body);identity=r.read_varint()
    position=tuple(r.read_double() for _ in range(3));velocity=tuple(r.read_double() for _ in range(3))
    rotation=(r.read_float(),r.read_float());ground=r.read_bool()
    if r.remaining():raise AssertionError('motion packet tail')
    return identity,position,velocity,rotation,ground


class MotionTCPTests(unittest.IsolatedAsyncioTestCase):
    client=fixtures.EntityNetworkTests.client
    asyncTearDown=fixtures.EntityNetworkTests.asyncTearDown
    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        self.entity._max_health=self.entity._health=20.
        self.motion=LivingPhysicsModule(self.entities,auto_tick=False)
        self.motion_handle=self.server.install(self.motion);self.motion.track(self.entity)

    async def test_tcp_native_melee_knockback_motion_and_land(self):
        client=await self.client();await self.motion.step();await self.motion.step();await client.barrier()
        self.assertTrue(self.entity.on_ground)
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertEqual(self.entity.health,19.);self.assertAlmostEqual(self.entity.velocity[0],.4)
        self.assertAlmostEqual(self.entity.velocity[1],.4)
        rows=[sync(body) for name,body in client.packets if name=='sync_entity_position']
        self.assertEqual(rows[-1][2],self.entity.velocity)
        start=len(client.packets)
        for _ in range(65):await self.motion.step()
        await client.barrier();self.assertGreater(self.entity.position[0],2.5)
        self.assertEqual(self.entity.position[1],64.);self.assertTrue(self.entity.on_ground)
        rows=[sync(body) for name,body in client.packets[start:] if name=='sync_entity_position']
        self.assertEqual(rows[-1][1],self.entity.position);self.assertTrue(rows[-1][4])
        self.assertFalse(any(name=='entity_metadata' for name,_ in client.packets[start:]))

    async def test_tcp_cancelled_damage_does_not_apply_knockback(self):
        client=await self.client();await self.motion.step();await self.motion.step()
        self.server.events.on(EntityDamageEvent,lambda event:setattr(event,'cancelled',True))
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertEqual(self.entity.health,20.);self.assertEqual(self.entity.velocity,(0.,0.,0.))

    async def test_tcp_ack_visibility_controls_motion_publication(self):
        client=await self.client();player=next(iter(self.world.players));handler=player._handler
        handler._confirmed_center=None;await self.entities.refresh();await client.barrier();start=len(client.packets)
        self.motion.velocity(self.entity,(.1,.2,0));await self.motion.step();await client.barrier()
        self.assertFalse(any(name=='sync_entity_position' for name,_ in client.packets[start:]))
        handler._confirmed_center=(0,0);handler._confirmed_radius=2
        await self.server.events.emit(PlayerViewEvent(player));await client.barrier()
        spawns=[body for name,body in client.packets[start:] if name=='spawn_entity']
        r=PacketReader(spawns[-1]);self.assertEqual(r.read_varint(),self.entity.entity_id)
        r.read_uuid();r.read_varint()
        self.assertEqual(tuple(r.read_double() for _ in range(3)),self.entity.position)

    async def test_tcp_cancelled_damage_publication_keeps_impulse_commit(self):
        client=await self.client();player=next(iter(self.world.players))
        await self.motion.step();await self.motion.step()
        async def cancel(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.entities,'_publish',cancel):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(player,self.entity)
        self.assertEqual(self.entity.health,19.);self.assertGreater(self.entity.velocity[0],0.)
        await self.entities.refresh();await client.barrier()
        rows=[sync(body) for name,body in client.packets if name=='sync_entity_position']
        self.assertEqual(rows[-1][2],self.entity.velocity)
