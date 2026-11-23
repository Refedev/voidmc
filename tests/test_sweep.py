import asyncio,json
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import PlayerSweepEvent,PlayerDamageEvent,PlayerLoginEvent,EntityDamageEvent
from mcserver.modules.zombie_loot import ZombieLootModule
from mcserver.modules.attack_context import attack_weapon
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.effects import SimpleParticle
from mcserver.protocol.packets.gameplay import SelectHotbar
from mcserver.world.sweep import sweep_ready,sweeping_ratio,sweep_base
from mcserver.world.melee import attack_charge
from test_player_impulse import velocities
import test_melee as fixtures

class SweepMathTests(unittest.TestCase):
    def test_actual_native_sweep_predicate_matrix(self):
        data=json.loads((Path(__file__).parent/'data/sweep_native.json').read_text())
        for mask,distance,expected in data['sweep']:
            self.assertEqual(sweep_ready(not mask&1,bool(mask&2),bool(mask&4),not mask&8,(distance,0.,0.),data['movement_speed'],True),expected,(mask,distance))
        self.assertFalse(sweep_ready(True,False,False,True,(0.,0.,0.),.1,False))
    def test_schema_independent_particle_bytes(self):
        data=json.loads((Path(__file__).parent/'data/sweep_native.json').read_text())
        p=SimpleParticle(data['particle'],(1.,2.,3.),(0.,0.,1.));w=PacketWriter();p.write(w)
        self.assertEqual(w.getvalue().hex(),data['wire_particle'])
        with self.assertRaises(ValueError):SimpleParticle(1,(0.,0.,0.))
    def test_native_fraction_ratio_and_base_order(self):
        self.assertEqual([sweeping_ratio(v) for v in (0,1,3)],[0.,.5,.75]);self.assertEqual(sweep_base(6.,3),5.5)

class LootRandom:
    def random(self):return .99
    def randrange(self,n):return n-1

class SweepTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.MeleeTCPTests.asyncSetUp
    asyncTearDown=fixtures.MeleeTCPTests.asyncTearDown
    client=fixtures.MeleeTCPTests.client
    player=fixtures.MeleeTCPTests.player
    item=fixtures.MeleeTCPTests.item
    async def pair(self,**ench):
        a,b,p,q=await fixtures.MeleeTCPTests.pair(self,**ench)
        self.clock.advance(1);p._handler.on_ground=True
        return a,b,p,q
    async def mob(self,position=(2.5,64.,1.),health=20):return await self.entities.spawn(self.world,'zombie',position,max_health=health)
    async def test_sword_hits_primary_then_secondary_once_and_wears_once(self):
        a,b,p,q=await self.pair();mob=await self.mob()
        self.assertTrue(await self.combat.attack(p,q));await a.barrier()
        self.assertEqual(self.vitals.get(q).health,14);self.assertEqual(mob.health,19)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
        self.assertAlmostEqual(self.meta.exhaustion(p),.1)
        self.assertTrue(any(n=='world_particles' for n,_ in a.packets))
    async def test_sweeping_edge_and_sharpness_apply_per_secondary(self):
        a,b,p,q=await self.pair(sweeping_edge=3,sharpness=2);mob=await self.mob()
        await self.combat.attack(p,q)
        self.assertEqual(self.vitals.get(q).health,12.5);self.assertEqual(mob.health,13)
    async def test_sweep_geometry_has_strict_three_block_limit_and_no_wall_ray(self):
        a,b,p,q=await self.pair();behind=await self.mob((2.3,64.,1.5));far=await self.mob((3.5,64.,.5));high=await self.mob((1.5,66.1,.5))
        self.world.set_block(1,65,1,1)
        self.assertFalse(self.combat._reachable(p,behind))
        await self.combat.attack(p,q)
        self.assertEqual(behind.health,19);self.assertEqual(far.health,20);self.assertEqual(high.health,20)
    async def test_moving_too_fast_or_airborne_suppresses_sweep(self):
        a,b,p,q=await self.pair();mob=await self.mob();self.motion._states[p].known=(.3,0.,0.)
        await self.combat.attack(p,q);self.assertEqual(mob.health,20)
        self.clock.advance(1);await self.vitals.heal(q,20);self.motion._states[p].known=(0.,0.,0.);p._handler.on_ground=False
        await self.combat.attack(p,q);self.assertEqual(mob.health,20)
    async def test_sweep_hook_veto_preserves_primary(self):
        a,b,p,q=await self.pair();mob=await self.mob()
        remove=self.server.events.on(PlayerSweepEvent,lambda e:setattr(e,'cancelled',True))
        try:self.assertTrue(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,14);self.assertEqual(mob.health,20)
    async def test_committed_sweep_retains_original_weapon_after_hand_change(self):
        a,b,p,q=await self.pair(sweeping_edge=3,sharpness=2);mob=await self.mob()
        async def change(event):await self.inventory.set_item(p,36,self.item('iron_axe'))
        remove=self.server.events.on(PlayerSweepEvent,change)
        try:self.assertTrue(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,12.5);self.assertEqual(mob.health,13)
        self.assertEqual(self.inventory.inventories[p].held,self.item('iron_axe'))
        self.assertAlmostEqual(self.meta.exhaustion(p),.1)
    async def test_teleport_during_sweep_hook_preserves_primary_and_stops_secondary(self):
        a,b,p,q=await self.pair();mob=await self.mob()
        async def teleport(event):await p.teleport(12.,64.,.5)
        remove=self.server.events.on(PlayerSweepEvent,teleport)
        try:self.assertTrue(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,14);self.assertEqual(mob.health,20)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
    async def test_allied_callback_and_individual_damage_veto(self):
        a,b,p,q=await self.pair();mob=await self.mob();self.combat.allied=lambda a,b:True
        await self.combat.attack(p,q);self.assertEqual(mob.health,20)
        self.combat.allied=None;self.clock.advance(1);await self.vitals.heal(q,20)
        remove=self.server.events.on(EntityDamageEvent,lambda e:setattr(e,'cancelled',True))
        try:await self.combat.attack(p,q)
        finally:remove()
        self.assertEqual(mob.health,20)
    async def test_late_primary_health_cancel_does_not_drop_or_duplicate_sweep(self):
        a,b,p,q=await self.pair();mob=await self.mob()
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',fail):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(p,q)
        self.assertEqual(self.vitals.get(q).health,14);self.assertEqual(mob.health,19)
        self.assertEqual(self.inventory.inventories[p].held.damage,1);self.assertFalse(self.combat._fighters[p].busy)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(mob.health,19)
    async def test_secondary_commits_survive_late_io_cancellation(self):
        a,b,p,q=await self.pair();first=await self.mob();second=await self.mob((2.4,64.,1.2))
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.entities,'_publish',fail):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(p,q)
        self.assertEqual((first.health,second.health),(19,19));self.assertEqual(self.inventory.inventories[p].held.damage,1)
    async def test_last_sword_sweep_preserves_looting_for_all_kills(self):
        a,b,p,q=await self.pair(sweeping_edge=3,looting=1)
        self.server.install(ZombieLootModule(self.entities,items=self.items,auto_tick=False,rng=LootRandom()))
        await self.inventory.set_item(p,36,self.item('iron_sword',249,enchantments={'sweeping_edge':3,'looting':1}));self.clock.advance(1)
        primary=await self.mob((2.5,64.,.5),1);secondary=await self.mob(health=1)
        await self.combat.attack(p,primary)
        self.assertTrue(primary.dead);self.assertTrue(secondary.dead);self.assertIsNone(self.inventory.inventories[p].held)
        self.assertEqual(sum(v.stack.count for v in self.items.items),6)
        self.assertIsNone(attack_weapon(p,None))
    async def test_native_hotbar_type_swap_resets_charge_but_component_changes_do_not(self):
        a,b,p,q=await self.pair();fighter=self.combat._fighters[p];revision=fighter.revision
        await self.inventory.set_item(p,36,self.item('iron_sword',1,enchantments={'sharpness':1}))
        self.assertEqual(fighter.revision,revision)
        await self.inventory.set_item(p,37,self.item('iron_axe'))
        await a.send(SelectHotbar.ID,PacketWriter().write_short(1).getvalue());await a.barrier()
        self.assertGreater(fighter.revision,revision)
        _,speed,_,_=self.combat.weapon(self.inventory.inventories[p].held.item_id)
        self.assertLess(attack_charge(self.clock(),fighter.last_attack,speed,self.combat._clock_origin),.1)
        self.assertTrue(await self.combat.attack(p,q));self.assertGreater(self.vitals.get(q).health,18)
    async def test_away_back_swap_during_damage_hook_invalidates_old_attack(self):
        a,b,p,q=await self.pair();old=self.inventory.inventories[p].held
        async def change(e):
            await self.inventory.set_item(p,36,self.item('iron_axe'));await self.inventory.set_item(p,36,old)
        remove=self.server.events.on(PlayerDamageEvent,change)
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,20);self.assertEqual(self.inventory.inventories[p].held.damage,0)
    async def test_secondary_player_retains_composite_velocity_and_owner_receives_it(self):
        a,b,p,q=await self.pair()
        def spawn(e):
            if e.player.username=='Gamma':e.spawn=(2.,64.,1.)
        remove=self.server.events.on(PlayerLoginEvent,spawn)
        try:c=await self.client('Gamma')
        finally:remove()
        r=self.player(c);r._handler.on_ground=True
        start=len(c.packets);self.assertTrue(await self.combat.attack(p,q));await c.barrier();await a.barrier()
        self.assertEqual(self.vitals.get(r).health,19)
        velocity,=velocities(c,start,r.entity_id)
        self.assertAlmostEqual(velocity[0],.18973666,delta=1e-4);self.assertAlmostEqual(velocity[2],.46324556,delta=1e-4)
        self.assertAlmostEqual(self.motion.velocity(r)[2],.46324556,places=6)
    async def test_target_moved_by_damage_hook_is_not_hit_at_old_position(self):
        a,b,p,q=await self.pair();mob=await self.mob()
        async def move(e):
            if e.entity is mob:await self.entities.move(mob,(12.,64.,1.))
        remove=self.server.events.on(EntityDamageEvent,move)
        try:await self.combat.attack(p,q)
        finally:remove()
        self.assertEqual(mob.health,20);self.assertEqual(self.vitals.get(q).health,14)
    async def test_context_inherited_by_child_task_releases_broken_weapon(self):
        a,b,p,q=await self.pair(sweeping_edge=3,looting=1)
        await self.inventory.set_item(p,36,self.item('iron_sword',249,enchantments={'sweeping_edge':3,'looting':1}));self.clock.advance(1)
        mob=await self.mob();ready=asyncio.Event();tasks=[]
        async def child():await ready.wait();return attack_weapon(p,None)
        def observe(e):
            if e.entity is mob:tasks.append(asyncio.create_task(child()))
        remove=self.server.events.on(EntityDamageEvent,observe)
        try:await self.combat.attack(p,q)
        finally:remove();ready.set()
        self.assertEqual(await asyncio.gather(*tasks),[None])
