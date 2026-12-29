import asyncio
import math
import unittest
from unittest.mock import patch
from mcserver import PlayerDamageEvent,EntityDamageEvent,BlocksChangedEvent,ItemPickupEvent
from mcserver.modules.shields import ShieldModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.protocol.buffer import PacketReader
from mcserver.world.arrow_physics import ArrowCollision,ArrowContext
from mcserver.world.experience import f32
import test_bows as bow_fixtures


class ArrowTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=bow_fixtures.BowTCPTests.asyncSetUp
    asyncTearDown=bow_fixtures.BowTCPTests.asyncTearDown
    client=bow_fixtures.BowTCPTests.client
    player=bow_fixtures.BowTCPTests.player
    item=bow_fixtures.BowTCPTests.item
    async def pair(self):
        a,b=await self.client(),await self.client('Beta')
        return a,b,self.player(a),self.player(b)
    async def advance(self,seconds=.05):self.clock.advance(seconds);return await self.arrows.tick()
    async def test_native_air_drag_gravity_and_cached_water_order(self):
        c=await self.client();p=self.player(c)
        arrow=await self.arrows.spawn(self.world,(5.,70.,5.),(1.,0.,0.),owner=p)
        await self.advance()
        self.assertEqual(arrow.position,(6.,70.,5.));self.assertEqual(arrow.velocity,(f32(.99),-.05,0.))
        arrow.water=True;before=arrow.position;velocity=arrow.velocity
        await self.advance()
        self.assertEqual(arrow.position,tuple(a+b for a,b in zip(before,velocity)))
        self.assertEqual(arrow.velocity,(velocity[0]*f32(.6),velocity[1]*f32(.6)-.05,0.))
        self.assertFalse(arrow.water)
    async def test_initial_underwater_uses_previous_fluid_flag(self):
        c=await self.client();water=self.arrows.collision.rules.data.by_name['water'].state(level=0)
        for x in range(5,9):
            for y in (69,70,71):self.world.set_block(x,y,5,water)
        arrow=await self.arrows.spawn(self.world,(5.5,70.,5.5),(1.,0.,0.))
        await self.advance();self.assertTrue(arrow.water);self.assertEqual(arrow.velocity[0],f32(.99))
        await self.advance();self.assertEqual(arrow.velocity[0],f32(.99)*f32(.6))
    async def test_waterlogged_light_brightness_does_not_become_fluid_level(self):
        await self.client();light=self.arrows.collision.rules.data.by_name['light'].state(level=7,waterlogged=True)
        self.world.set_block(5,70,5,light)
        arrow=await self.arrows.spawn(self.world,(5.5,70.8,5.5),(.1,0.,0.))
        await self.advance();self.assertTrue(arrow.water)
    async def test_tipped_arrow_color_and_potion_survive_embedding_and_pickup(self):
        c=await self.client();p=self.player(c)
        self.world.set_block(2,65,0,1)
        stack=self.inventory.item('tipped_arrow').with_potion('swiftness')
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,stack=stack,critical=True)
        await self.advance();await c.barrier()
        self.assertTrue(arrow.in_ground)
        colors=[]
        for name,body in c.packets:
            if name!='entity_metadata':continue
            reader=PacketReader(body)
            if reader.read_varint()!=arrow.entity_id:continue
            for _ in range(2):
                reader.read_ubyte();reader.read_varint();reader.read_ubyte()
            self.assertEqual((reader.read_ubyte(),reader.read_varint()),(11,1))
            colors.append(reader.read_varint())
            self.assertEqual(reader.read_rest(),b'\xff')
        self.assertEqual(colors,[0xff33ebff-2**32]*2)
        p._handler.x=1.;self.clock.advance(.35);await self.arrows.tick();await c.barrier()
        self.assertFalse(arrow.alive)
        self.assertIn(stack,self.inventory.inventories[p].slots)

    async def test_wall_embedding_native_offset_shake_pickup_and_packets(self):
        c=await self.client();p=self.player(c)
        self.world.set_block(2,65,0,1)
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,critical=True)
        await self.advance()
        self.assertTrue(arrow.in_ground);self.assertFalse(arrow.critical);self.assertEqual(arrow.velocity,(0.,0.,0.))
        self.assertAlmostEqual(arrow.x,2-.05000000074505806)
        self.assertFalse(await self.arrows.pickup(p,arrow))
        p._handler.x=1.;self.clock.advance(.35);await self.arrows.tick();await c.barrier()
        self.assertFalse(arrow.alive);self.assertFalse(self.arrows.arrows)
        self.assertTrue(any(s is not None and s.item_id==self.inventory.data.item_id('arrow') for s in self.inventory.inventories[p].slots))
        self.assertTrue(any(n=='collect' for n,_ in c.packets))
    async def test_block_change_releases_embedded_arrow_and_lifetime_expires(self):
        c=await self.client();self.world.set_block(6,70,5,1)
        arrow=await self.arrows.spawn(self.world,(5.5,70.,5.5),(1.,0.,0.))
        await self.advance();self.assertTrue(arrow.in_ground)
        old=self.world.get_block(6,70,5);self.world.set_block(6,70,5,0)
        await self.server.events.emit(BlocksChangedEvent(self.world,(((6,70,5),old,0),)))
        await self.advance();self.assertFalse(arrow.in_ground);self.assertLess(arrow.vy,0)
        self.world.set_block(10,70,5,1)
        other=await self.arrows.spawn(self.world,(9.5,70.,5.5),(1.,0.,0.))
        await self.advance();self.assertTrue(other.in_ground)
        self.clock.advance(60);await self.arrows.tick();self.assertFalse(other.alive)
    async def test_special_hits_find_installed_effect_policy(self):
        effects=StatusEffectsModule(self.vitals,auto_tick=False)
        self.server.install(effects)
        a,b,p,q=await self.pair()
        for stack,name,ticks in ((self.inventory.item('spectral_arrow'),'glowing',200),
                                 (self.inventory.item('tipped_arrow').with_potion('swiftness'),'speed',450)):
            arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,stack=stack)
            await self.advance();await b.barrier()
            self.assertFalse(arrow.alive)
            self.assertAlmostEqual(effects.get(q,name).expires-self.clock(),ticks/20)
            self.clock.advance(1.)

    async def test_full_effect_store_does_not_abort_spectral_hit(self):
        effects=StatusEffectsModule(self.vitals,auto_tick=False,max_effects=1)
        self.server.install(effects)
        a,b,p,q=await self.pair()
        await effects.apply(p,'speed')
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,
                                      stack=self.inventory.item('spectral_arrow'))
        await self.advance()
        self.assertFalse(arrow.alive)
        self.assertEqual(self.vitals.get(q).health,14.)
        self.assertEqual(effects.level(q,'glowing'),0)
        self.assertEqual(effects._prepared,0)

    async def test_harming_arrow_heals_undead_after_impact(self):
        c=await self.client();p=self.player(c)
        zombie=await self.entities.spawn(self.world,'zombie',(5.,64.,.5))
        stack=self.inventory.item('tipped_arrow').with_potion('harming')
        await self.arrows.spawn(self.world,(3.,65.,.5),(3.,0.,0.),owner=p,stack=stack)
        await self.advance()
        self.assertEqual(zombie.health,18.)

    async def test_player_hit_direct_cause_damage_and_punch(self):
        a,b,p,q=await self.pair();q._handler.on_ground=True
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,punch=2)
        start=len(b.packets);await self.advance();await b.barrier()
        self.assertEqual(self.vitals.get(q).health,14);self.assertFalse(arrow.alive)
        v=self.motion.velocity(q);self.assertAlmostEqual(v[0],1.6000000059604644);self.assertAlmostEqual(v[1],.5)
        body=next(body for name,body in b.packets[start:] if name=='damage_event');r=PacketReader(body)
        self.assertEqual(r.read_varint(),q.entity_id);r.read_varint()
        self.assertEqual((r.read_varint(),r.read_varint()),(p.entity_id+1,arrow.entity_id+1))
        self.assertTrue(any(n=='entity_velocity' for n,_ in b.packets[start:]))
    async def test_stronger_immune_hit_adds_punch_without_owner_velocity(self):
        a,b,p,q=await self.pair();q._handler.on_ground=True
        await self.vitals.damage(q,1);await b.barrier();start=len(b.packets)
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,punch=1)
        await self.advance();await b.barrier()
        self.assertFalse(arrow.alive);self.assertEqual(self.vitals.get(q).health,14)
        self.assertAlmostEqual(self.motion.velocity(q)[0],.6)
        self.assertFalse(any(n=='entity_velocity' for n,_ in b.packets[start:]))
    async def test_shield_bounces_and_syncs_only_trackers(self):
        a,b,p,q=await self.pair();q._handler.yaw=90.;q._handler.on_ground=True
        shield=ShieldModule(self.inventory,self.vitals,auto_tick=False);self.server.install(shield)
        await self.inventory.set_item(q,45,self.inventory.item('shield'));await shield.begin(q,1);self.clock.advance(.25)
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p,punch=2)
        await b.barrier();start=len(b.packets);await self.advance();await b.barrier()
        self.assertEqual(self.vitals.get(q).health,20);self.assertTrue(arrow.alive)
        self.assertAlmostEqual(arrow.vx,-.3*f32(.99));self.assertAlmostEqual(self.motion.velocity(q)[0],.4000000059604645)
        self.assertFalse(any(n=='entity_velocity' and PacketReader(x).read_varint()==q.entity_id for n,x in b.packets[start:]))
    async def test_wall_occludes_entity_and_age_margin_checks_shapes(self):
        a,b,p,q=await self.pair();self.world.set_block(1,65,0,1)
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p)
        await self.advance();self.assertTrue(arrow.in_ground);self.assertEqual(self.vitals.get(q).health,20)
        collision=self.arrows.collision;ctx=ArrowContext(self.world)
        box=(2.,65.,.8,3.,66.,1.4)
        self.assertIsNone(collision.actor(ctx,(.5,65.5,.5),(4.,65.5,.5),box,0,lambda *a:True))
        self.assertIsNone(collision.actor(ctx,(.5,65.5,.5),(4.,65.5,.5),box,f32(.3),lambda *a:True))
        self.world.set_block(1,65,0,0);ctx=ArrowContext(self.world)
        self.assertIsNotNone(collision.actor(ctx,(.5,65.5,.5),(4.,65.5,.5),box,f32(.3),lambda *a:True))
    async def test_stale_target_retries_without_bounce_age_or_gravity(self):
        a,b,p,q=await self.pair();arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p)
        async def moved(e):q._handler.z=5.
        remove=self.server.events.on(PlayerDamageEvent,moved)
        try:await self.advance()
        finally:remove()
        self.assertEqual(arrow.position,(.5,65.,.5));self.assertEqual(arrow.velocity,(3.,0.,0.));self.assertEqual(arrow.age,0)
        self.assertEqual(self.vitals.get(q).health,20);await self.advance();self.assertEqual(arrow.x,3.5)
    async def test_late_health_cancel_removes_committed_arrow(self):
        a,b,p,q=await self.pair();arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p)
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',fail):
            with self.assertRaises(asyncio.CancelledError):await self.advance()
        await a.barrier();await b.barrier()
        self.assertFalse(arrow.alive);self.assertEqual(self.vitals.get(q).health,14)
        self.assertTrue(any(n=='entity_destroy' for n,_ in b.packets));self.assertFalse(self.arrows._ticking)
    async def test_disconnected_owner_falls_back_to_arrow_cause(self):
        a,b,p,q=await self.pair();arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p)
        await p.connection.close();start=len(b.packets);await self.advance();await b.barrier()
        self.assertEqual(self.vitals.get(q).health,14)
        r=PacketReader(next(x for n,x in b.packets[start:] if n=='damage_event'));r.read_varint();r.read_varint()
        self.assertEqual((r.read_varint(),r.read_varint()),(arrow.entity_id+1,arrow.entity_id+1))
    async def test_living_hit_punch_uses_same_arrow_and_canonical_health(self):
        c=await self.client();p=self.player(c)
        physics=LivingPhysicsModule(self.entities,auto_tick=False);self.server.install(physics)
        zombie=await self.entities.spawn(self.world,'zombie',(5.,64.,.5));physics.track(zombie)
        arrow=await self.arrows.spawn(self.world,(3.,65.,.5),(3.,0.,0.),owner=p,punch=2)
        await self.advance();self.assertEqual(zombie.health,14);self.assertFalse(arrow.alive)
        self.assertAlmostEqual(zombie.velocity[0],1.6000000059604644);self.assertAlmostEqual(zombie.velocity[1],.1)
        physics.velocity(zombie,(4.,4.,0.));physics.push(zombie,(1.2,.1,0.))
        self.assertEqual(zombie.velocity,(5.2,4.1,0.))
        self.assertTrue(physics.knockback(zombie,(1.,0.)))
        self.assertEqual(zombie.velocity,(3.,4.1,0.))
    async def test_creative_only_pickup_removes_without_grant_and_veto_keeps_arrow(self):
        c=await self.client('CreativeA');p=self.player(c);self.world.set_block(2,65,0,1)
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),pickup='creative_only')
        await self.advance();p._handler.x=1.;self.clock.advance(.35)
        before=tuple(self.inventory.inventories[p].slots)
        remove=self.server.events.on(ItemPickupEvent,lambda e:setattr(e,'cancelled',True))
        try:self.assertFalse(await self.arrows.pickup(p,arrow))
        finally:remove()
        self.assertTrue(await self.arrows.pickup(p,arrow));self.assertEqual(tuple(self.inventory.inventories[p].slots),before)
    async def test_no_ack_audience_freezes_flight_and_close_clears_indices(self):
        arrow=await self.arrows.spawn(self.world,(.5,70.,.5),(1.,0.,0.))
        await self.advance();self.assertEqual(arrow.age,0);self.assertTrue(math.isinf(self.arrows._deadline()))
        await self.arrow_handle.aclose();self.assertFalse(self.arrows._items);self.assertFalse(self.arrows._cells)
        self.assertFalse(self.arrows._players);self.assertFalse(self.arrows._watchers)
    async def test_manual_step_budget_is_fair_and_bounded(self):
        await self.client();self.arrows.max_steps=1
        arrows=[await self.arrows.spawn(self.world,(5.+i,75.,5.),(.1,0.,0.)) for i in range(3)]
        self.assertEqual(await self.advance(),1);self.assertEqual(sum(a.age for a in arrows),1)
        await self.advance();await self.advance();self.assertTrue(all(a.age==1 for a in arrows))
    async def test_close_from_spawn_writer_does_not_deadlock_or_leave_worker(self):
        c=await self.client();p=self.player(c);original=p.connection.send
        from mcserver.protocol.packets.entities import SpawnEntity
        async def close_on_spawn(packet):
            if isinstance(packet,SpawnEntity) and packet.entity_type==6:await self.arrow_handle.aclose()
            else:await original(packet)
        with patch.object(type(p.connection),'send',lambda conn,packet:close_on_spawn(packet) if conn is p.connection else original(packet)):
            await asyncio.wait_for(self.arrows.spawn(self.world,(5.,70.,5.),(1.,0.,0.)),2)
        self.assertFalse(self.arrows._active);self.assertFalse(self.arrows._items);self.assertFalse(self.arrows._watchers)
    async def test_auto_worker_stops_without_audience_and_after_last_remove(self):
        self.arrows.auto_tick=True
        arrow=await self.arrows.spawn(self.world,(.5,70.,.5),(1.,0.,0.))
        self.assertIsNone(self.arrows._worker)
        c=await self.client();await asyncio.sleep(0)
        self.assertIsNotNone(self.arrows._worker)
        await self.arrows.remove(arrow);await asyncio.sleep(.01)
        self.assertIsNone(self.arrows._worker);self.assertIsNone(self.arrows._timer)
    async def test_slow_rejected_hit_drop_is_atomic_under_late_item_io_cancel(self):
        a,b,p,q=await self.pair();q.game_mode=1
        arrow=await self.arrows.spawn(self.world,(2.1998,65.,.5),(.001,0.,0.),owner=p)
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.items,'refresh',fail):
            with self.assertRaises(asyncio.CancelledError):await self.advance()
        self.assertFalse(arrow.alive);self.assertEqual(len(self.items.items),1)
        self.assertFalse(self.arrows._items);self.assertFalse(self.arrows._cells)
    async def test_posthumous_player_owner_still_credits_hit(self):
        a,b,p,q=await self.pair()
        arrow=await self.arrows.spawn(self.world,(.5,65.,.5),(3.,0.,0.),owner=p)
        await self.vitals.damage(p,1000,bypass_immunity=True)
        self.assertIs(self.arrows.owner(arrow),p)
        await self.advance();self.assertFalse(arrow.alive);self.assertEqual(self.vitals.get(q).health,14)
    async def test_orphaned_arrow_alone_does_not_create_player_xp_credit(self):
        from mcserver.modules.experience import ExperienceModule
        from mcserver.modules.zombie_loot import ZombieLootModule
        from test_bows import Random
        a,b,p,q=await self.pair();xp=ExperienceModule(self.vitals,clock=self.clock,auto_tick=False,physics=False)
        self.server.install(xp);self.server.install(ZombieLootModule(self.entities,experience=xp,auto_tick=False,rng=Random()))
        zombie=await self.entities.spawn(self.world,'zombie',(5.,64.,.5),max_health=1)
        arrow=await self.arrows.spawn(self.world,(3.,65.,.5),(3.,0.,0.),owner=p)
        await p.connection.close();await self.advance()
        self.assertTrue(zombie.dead);self.assertFalse(arrow.alive);self.assertFalse(xp.orbs)
