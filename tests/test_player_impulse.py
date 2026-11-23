import asyncio
import random
import unittest
from unittest.mock import patch
from mcserver import PlayerDamageEvent
from mcserver.game_data import game_data
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.play import SetPlayerRotation,SetPlayerPosition
from mcserver.protocol.vectors import read_lp_vec3
from mcserver.world.knockback import knockback,knockback_data
import test_shields as fixtures

ZERO=(0.,0.,0.)

def velocities(client,start,identity):
    result=[]
    for name,body in client.packets[start:]:
        if name=='entity_velocity':
            r=PacketReader(body);entity=r.read_varint();value=read_lp_vec3(r)
            if r.remaining():raise AssertionError('trailing impulse bytes')
            if entity==identity:result.append(value)
    return result

class Randoms:
    def __init__(self,*values):self.values=iter(values)
    def random(self):return next(self.values)

class KnockbackTests(unittest.TestCase):
    def test_native_formula_halves_horizontal_velocity_and_preserves_airborne_y(self):
        self.assertEqual(knockback((.2,.3,.4),(-2.,0.),.5,True,0.,None),(.6,.4,.2))
        self.assertEqual(knockback((.2,.3,.4),(-2.,0.),.5,False,.5,None),(.35,.3,.2))
        original=(.2,.3,.4)
        self.assertIs(knockback(original,(0.,0.),.5,True,1.,None),original)

    def test_native_zero_direction_threshold_and_degenerate_rng_are_bounded(self):
        rng=Randoms(.9,.1,.7,.2)
        value=knockback(ZERO,(.001,0.),.5,True,0.,rng)
        length=(.008**2+.005**2)**.5
        self.assertAlmostEqual(value[0],-.008/length*.5)
        self.assertAlmostEqual(value[2],-.005/length*.5)
        class Degenerate:
            def random(self):return .5
        with self.assertRaises(ValueError):knockback(ZERO,(0.,0.),.5,True,0.,Degenerate())

    def test_pinned_resistance_slots_and_damage_tags(self):
        data=knockback_data();items=game_data()
        self.assertEqual((data['version'],data['protocol']),('26.1',775))
        self.assertEqual(data['damage_strength'],0.4000000059604645)
        self.assertEqual(data['resistance'],[0.,0.,1.])
        for name,mask in (('helmet',32),('chestplate',16),('leggings',8),('boots',4)):
            self.assertEqual(data['gear'][items.item_id('netherite_'+name)],((mask,.10000000149011612),))
        self.assertIn('minecraft:fall',data['no_knockback'])
        self.assertNotIn('minecraft:mob_attack',data['no_knockback'])

class ImpulseTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.ShieldTCPTests.asyncSetUp(self)
        self.motion=PlayerMotionModule(self.vitals,equipment=self.inventory.equipment,rng=random.Random(42))
        self.motion_handle=self.server.install(self.motion)
        self.combat.knockback=.4
    async def asyncTearDown(self):
        await fixtures.ShieldTCPTests.asyncTearDown(self)
        self.assertFalse(self.motion._states)
    client=fixtures.ShieldTCPTests.client
    player=fixtures.ShieldTCPTests.player
    item=fixtures.ShieldTCPTests.item
    hit=fixtures.ShieldTCPTests.hit
    pair=fixtures.ShieldTCPTests.pair
    use=fixtures.ShieldTCPTests.use
    release=fixtures.ShieldTCPTests.release

    async def test_blocked_hit_impulses_defender_only_and_uses_native_immunity_order(self):
        a,b,p,q=await self.pair();await self.use(b);self.clock.advance(.25)
        start,other=len(a.packets),len(b.packets)
        self.assertFalse(await self.combat.attack(p,q));await a.barrier();await b.barrier()
        self.assertTrue(q.on_ground)
        self.assertAlmostEqual(self.motion.velocity(q)[0],.65)
        self.assertEqual(self.motion.velocity(q)[1:],(.4,0.))
        self.assertEqual(self.motion.velocity(p),ZERO)
        self.assertEqual(self.vitals.get(q).health,20)
        self.assertEqual(self.vitals.get(q).last_damage,0)
        deadline=self.vitals.get(q).immune_until
        self.assertAlmostEqual(deadline,self.clock()+.5)
        self.assertEqual(len(velocities(a,start,q.entity_id)),1)
        self.assertAlmostEqual(velocities(a,start,q.entity_id)[0][0],.65,delta=1e-4)
        # Native needsSync broadcasts the fully blocked vector to trackers;
        # it does not set hurtMarked/send the velocity to the owner.
        self.assertEqual(velocities(b,other,q.entity_id),[])
        self.assertFalse(await self.combat.attack(p,q))
        self.assertAlmostEqual(self.motion.velocity(q)[0],.825)
        self.assertEqual(self.vitals.get(q).immune_until,deadline)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)

    async def test_existing_hurt_window_keeps_last_damage_and_only_block_collision_impulse(self):
        a,b,p,q=await self.pair()
        self.assertTrue(await self.vitals.damage(q,3,damage_type='minecraft:mob_attack',attacker=p))
        self.assertAlmostEqual(self.motion.velocity(q)[0],0.4000000059604645)
        deadline=self.vitals.get(q).immune_until
        await self.use(b);self.clock.advance(.25)
        self.assertFalse(await self.combat.attack(p,q))
        self.assertAlmostEqual(self.motion.velocity(q)[0],.7000000029802322)
        self.assertEqual(self.vitals.get(q).last_damage,3)
        self.assertEqual(self.vitals.get(q).immune_until,deadline)

    async def test_native_gear_resistance_only_counts_equipped_slots_and_full_resistance_keeps_vector(self):
        a,b,p,q=await self.pair()
        await self.inventory.set_item(q,36,self.item('netherite_boots'))
        self.assertEqual(self.motion.resistance(q),0)
        for slot,name in ((5,'helmet'),(6,'chestplate'),(7,'leggings'),(8,'boots')):
            await self.inventory.set_item(q,slot,self.item('netherite_'+name))
        factor=1-4*.10000000149011612
        await self.use(b);self.clock.advance(.25)
        self.assertFalse(await self.combat.attack(p,q))
        self.assertAlmostEqual(self.motion.velocity(q)[0],.65*factor)
        self.motion._knockback_resistance=lambda player:1.
        await self.motion.set_velocity(q,(.2,.1,.3));await a.barrier();before=len(a.packets)
        self.assertFalse(await self.combat.attack(p,q));await a.barrier()
        self.assertEqual(self.motion.velocity(q),(.2,.1,.3))
        self.assertEqual(velocities(a,before,q.entity_id),[])

    async def test_normal_pvp_sends_one_vector_only_to_owner_then_restores_server_snapshot(self):
        a,b,p,q=await self.pair()
        await self.motion.set_velocity(q,(.2,.3,.4));await a.barrier();await b.barrier()
        start,other=len(a.packets),len(b.packets)
        self.assertTrue(await self.combat.attack(p,q));await a.barrier();await b.barrier()
        self.assertEqual(self.motion.velocity(q),(.2,.3,.4))
        self.assertEqual(velocities(a,start,q.entity_id),[])
        values=velocities(b,other,q.entity_id)
        self.assertEqual(len(values),1)
        for value,expected in zip(values[0],(.5,.4,.2)):self.assertAlmostEqual(value,expected,delta=1e-4)

    async def test_zombie_damage_publishes_owner_knockback_from_live_source(self):
        a=await self.client();p=self.player(a)
        await a.send(SetPlayerRotation.ID,PacketWriter().write_float(270).write_float(0).write_ubyte(1).getvalue())
        await a.barrier()
        from mcserver.modules.living_physics import LivingPhysicsModule
        from mcserver.modules.zombies import ZombieModule
        motion=LivingPhysicsModule(self.entities,auto_tick=False);self.server.install(motion)
        zombies=ZombieModule(motion,self.vitals,auto_tick=False);self.server.install(zombies)
        entity=await self.entities.spawn(self.world,'zombie',(1.5,64.,.5));zombies.track(entity)
        start=len(a.packets)
        self.assertTrue(await zombies.attack(entity,p));await a.barrier()
        self.assertEqual(self.vitals.get(p).health,17)
        self.assertAlmostEqual(self.motion.velocity(p)[0],-0.4000000059604645)
        self.assertEqual(len(velocities(a,start,p.entity_id)),1)

    async def test_veto_no_knockback_tag_and_stronger_immune_hit_do_not_add_impulse(self):
        a,b,p,q=await self.pair()
        remove=self.server.events.on(PlayerDamageEvent,lambda event:setattr(event,'cancelled',True))
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.motion.velocity(q),ZERO)
        self.assertTrue(await self.vitals.damage(q,1,damage_type='minecraft:fall',attacker=p))
        self.assertEqual(self.motion.velocity(q),ZERO)
        self.clock.advance(.5)
        self.assertTrue(await self.vitals.damage(q,2,damage_type='minecraft:mob_attack',attacker=p))
        before=self.motion.velocity(q)
        self.assertTrue(await self.vitals.damage(q,3,damage_type='minecraft:mob_attack',attacker=p))
        self.assertEqual(self.motion.velocity(q),before)

    async def test_committed_knockback_survives_cancelled_health_publication(self):
        a,b,p,q=await self.pair();start=len(b.packets)
        async def cancelled(*args):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',cancelled):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(p,q)
        await b.barrier()
        self.assertEqual(self.vitals.get(q).health,14)
        self.assertEqual(self.motion.velocity(q),ZERO)
        self.assertEqual(len(velocities(b,start,q.entity_id)),1)
        self.assertFalse(self.vitals.get(q).busy)

    async def test_late_velocity_override_is_published_and_not_replaced_by_pvp_restore(self):
        a,b,p,q=await self.pair()
        original=self.vitals._health;replacement=(.1,.2,.3)
        async def replace(player,state):
            await self.motion.set_velocity(player,replacement)
            await original(player,state)
        with patch.object(self.vitals,'_health',replace):self.assertTrue(await self.combat.attack(p,q))
        await a.barrier();await b.barrier()
        self.assertEqual(self.motion.velocity(q),replacement)
        for actual,expected in zip(velocities(a,0,q.entity_id)[-1],replacement):self.assertAlmostEqual(actual,expected,delta=1e-4)

    async def test_viewer_lock_rechecks_guard_and_drops_old_impulse_after_new_commit(self):
        a,b,p,q=await self.pair();await a.barrier();start=len(a.packets)
        old_ready,new_ready=asyncio.Event(),asyncio.Event()
        lock=self.visibility._players[p].lock
        original=self.visibility._effect_viewer
        async def mark(viewer,actor,packets,health,guard=None):
            if viewer is p and actor is q and packets and type(packets[0]).__name__=='EntityVelocity':
                (old_ready if packets[0].velocity==(.5,0.,0.) else new_ready).set()
            await original(viewer,actor,packets,health,guard)
        await lock.acquire()
        tasks=[]
        try:
            with patch.object(self.visibility,'_effect_viewer',mark):
                tasks.append(asyncio.create_task(self.motion.set_velocity(q,(.5,0.,0.))))
                await asyncio.wait_for(old_ready.wait(),1)
                tasks.append(asyncio.create_task(self.motion.set_velocity(q,(.8,0.,0.))))
                await asyncio.wait_for(new_ready.wait(),1)
                lock.release()
                await asyncio.gather(*tasks)
        finally:
            if lock.locked():lock.release()
            if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        await a.barrier();values=velocities(a,start,q.entity_id)
        self.assertEqual(len(values),1);self.assertAlmostEqual(values[0][0],.8,delta=1e-4)

    async def test_teleport_discards_old_impulse_and_reset_vector_without_extra_tasks(self):
        a,b,p,q=await self.pair();start=len(b.packets)
        original=self.vitals._health
        async def teleport(player,state):
            await player.teleport(3.5,64.,.5)
            await original(player,state)
        with patch.object(self.vitals,'_health',teleport):self.assertTrue(await self.combat.attack(p,q))
        await b.barrier();self.assertEqual(self.motion.velocity(q),ZERO)
        self.assertEqual(velocities(b,start,q.entity_id),[])
        tasks={t for t in asyncio.all_tasks() if not t.done()}
        await asyncio.sleep(.04)
        self.assertEqual({t for t in asyncio.all_tasks() if not t.done()},tasks)

    async def test_invalid_velocity_and_stale_prepared_gear_or_ground_are_rejected(self):
        a,b,p,q=await self.pair()
        for value in ((0.,float('nan'),0.),(5.,0.,0.),(0.,0.)):
            with self.assertRaises(ValueError):await self.motion.set_velocity(q,value)
        plan=self.motion.prepare_impulse(q,(((-1.,0.),.4),))
        await self.inventory.set_item(q,8,self.item('netherite_boots'))
        self.assertFalse(plan.commit());self.assertEqual(self.motion.velocity(q),ZERO)
        plan=self.motion.prepare_impulse(q,(((-1.,0.),.4),))
        await b.send(SetPlayerPosition.ID,PacketWriter().write_double(2.5).write_double(65.).write_double(.5).write_ubyte(0).getvalue())
        await b.barrier();self.assertFalse(q.on_ground);self.assertFalse(plan.commit())
        with self.assertRaises(ValueError):self.motion.prepare_impulse(q,(((float('nan'),0.),.4),))

    async def test_target_becoming_creative_or_owner_removed_during_hook_aborts_old_hit(self):
        a,b,p,q=await self.pair()
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(q,'game_mode',1))
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,20);self.assertEqual(self.motion.velocity(q),ZERO)
        q.game_mode=0;self.clock.advance(1)
        remove=self.server.events.on(PlayerDamageEvent,lambda e:self.motion_handle.aclose())
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,20)
        self.assertFalse(self.motion._active)

    async def test_unacked_viewer_receives_no_velocity_and_parent_removal_clears_vectors(self):
        a,b,p,q=await self.pair()
        c=await self.client('Pending',load=False)
        self.assertTrue(await self.motion.set_velocity(q,(.3,.2,.1)))
        await a.barrier();await b.barrier();await c.barrier()
        self.assertFalse(self.player(c).has_chunk(0,0))
        self.assertEqual(velocities(c,0,q.entity_id),[])
        await self.handle.aclose()
        self.assertFalse(self.motion._active);self.assertFalse(self.motion._states)
