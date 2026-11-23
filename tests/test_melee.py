import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import PlayerAttackEvent,PlayerDamageEvent,PlayerSprintEvent
from mcserver.modules.combat import PlayerCombatModule,_Fighter
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.modules.shields import ShieldModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.gameplay import PlayerAction,PlayerInput
from mcserver.protocol.packets.play import SetPlayerPosition
from mcserver.world.melee import attack_charge,attack_damage,damage_scale,critical_ready,melee_data
from mcserver.world.experience import f32
from test_player_impulse import velocities
import test_durability as fixtures


class MeleeMathTests(unittest.TestCase):
    def test_native_jvm_charge_and_scale(self):
        data=json.loads((Path(__file__).parent/'data/melee_native.json').read_text())
        for speed,ticks,expected,scale in data['charge']:
            actual=attack_charge(ticks/20,0.,speed,0.)
            self.assertEqual(actual,f32(expected),(speed,ticks));self.assertEqual(damage_scale(actual),f32(scale))
    def test_native_jvm_critical_environment_matrix(self):
        data=json.loads((Path(__file__).parent/'data/melee_native.json').read_text())
        for mask,expected in data['critical']:
            self.assertEqual(critical_ready(1.,*(bool(mask&(1<<bit)) for bit in range(6))),expected,mask)
        self.assertEqual(critical_ready(0.,False,False,False,False,False,False),data['fall_zero'])
    def test_critical_multiplies_base_before_scaled_enchantment_bonus(self):
        self.assertEqual(attack_damage(6.,7.5,1.,True),(10.5,1.5))
        self.assertEqual(attack_damage(6.,7.5,1.,False),(7.5,1.5))
        raw,bonus=attack_damage(6.,7.5,.5,True)
        self.assertEqual(bonus,.75);self.assertAlmostEqual(raw,4.35,places=5)
    def test_fighter_flags_share_a_small_cached_integer(self):
        fighter=_Fighter();fighter.crouching=True;fighter.flying=True;fighter.sprinting=True
        self.assertEqual(fighter.flags,7);fighter.sprinting=False
        self.assertEqual(fighter.flags,3);self.assertTrue(fighter.crouching);self.assertTrue(fighter.flying)
    def test_native_sprint_enum_and_wire_values(self):
        data=json.loads((Path(__file__).parent/'data/melee_native.json').read_text())
        self.assertEqual([PlayerAction.START_SPRINTING,PlayerAction.STOP_SPRINTING],data['sprint_actions'])
        self.assertEqual(PlayerAction.ID,0x2a)
        self.assertEqual(PlayerAction.read(PacketReader(bytes.fromhex('b90a0100'))),PlayerAction(1337,1,0))


class MeleeTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.WeaponWearTCPTests.asyncSetUp(self);await self.combat_handle.aclose()
        self.effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(self.effects)
        self.motion=PlayerMotionModule(self.vitals,effects=self.effects,equipment=self.inventory.equipment);self.server.install(self.motion)
        self.meta=MetabolismModule(self.vitals,effects=self.effects,auto_tick=False,natural_regeneration=False);self.server.install(self.meta)
        self.combat=PlayerCombatModule(self.vitals,inventory=self.inventory,entities=self.entities,effects=self.effects,exhaustion=self.meta.exhaust)
        self.combat_handle=self.server.install(self.combat)
    asyncTearDown=fixtures.WeaponWearTCPTests.asyncTearDown
    client=fixtures.WeaponWearTCPTests.client
    player=fixtures.WeaponWearTCPTests.player
    item=fixtures.WeaponWearTCPTests.item
    async def pair(self,**enchantments):
        a,b=await self.client(),await self.client('Beta');p,q=self.player(a),self.player(b)
        await self.inventory.set_item(p,36,self.item('iron_sword',enchantments=enchantments))
        # Native item-type swaps reset the attack meter; these cases test a charged hit.
        self.clock.advance(1)
        q._handler.on_ground=True
        return a,b,p,q
    async def action(self,c,p,action,identity=None):
        await c.send(PlayerAction.ID,PacketWriter().write_varint(p.entity_id if identity is None else identity).write_varint(action).write_varint(0).getvalue())
        await c.barrier()
    async def fall(self,c,p):
        for y in (65.,64.8):
            await c.send(SetPlayerPosition.ID,PacketWriter().write_double(p.position[0]).write_double(y).write_double(p.position[2]).write_ubyte(0).getvalue())
            await c.barrier()
        self.assertGreater(self.motion.fall_distance(p),0.)
    async def reset_target(self,q):
        await self.vitals.heal(q,100);self.vitals.get(q).immune_until=0;self.vitals.get(q).last_damage=0
        self.clock.advance(1)
    async def test_native_sprint_actions_and_observers_precede_visibility_consumption(self):
        a,b,p,q=await self.pair()
        await a.send(PlayerInput.ID,b'\x60');await a.barrier()
        self.assertTrue(self.motion._states[p].crouching);self.assertFalse(self.motion._states[p].sprinting)
        await self.action(a,p,3);self.assertFalse(self.meta._states[p].sprinting)
        await self.action(a,p,PlayerAction.START_SPRINTING)
        self.assertTrue(self.meta._states[p].sprinting);self.assertTrue(self.motion._states[p].sprinting)
        self.assertTrue(self.combat._fighters[p].sprinting);self.assertTrue(self.visibility._players[p].sprinting)
        await self.action(a,p,PlayerAction.STOP_SPRINTING,identity=q.entity_id)
        self.assertTrue(self.combat._fighters[p].sprinting)
        await self.action(a,p,PlayerAction.STOP_SPRINTING)
        self.assertFalse(self.combat._fighters[p].sprinting);self.assertFalse(self.motion._states[p].sprinting);self.assertFalse(self.meta._states[p].sprinting)
    async def test_falling_critical_plus_sharpness_and_native_animations(self):
        a,b,p,q=await self.pair(sharpness=2);await self.fall(a,p);start=len(a.packets)
        self.assertTrue(await self.combat.attack(p,q));await a.barrier()
        self.assertEqual(self.vitals.get(q).health,9.5)
        animations=[]
        for name,body in a.packets[start:]:
            if name=='animation':
                r=PacketReader(body);animations.append((r.read_varint(),r.read_ubyte()))
        self.assertIn((q.entity_id,4),animations);self.assertIn((q.entity_id,5),animations)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
    async def test_blindness_and_climbable_block_suppress_critical(self):
        a,b,p,q=await self.pair();await self.fall(a,p)
        await self.effects.apply(p,'blindness',duration=20)
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
        await self.effects.remove(p,'blindness');await self.reset_target(q)
        ladder=self.combat._rules.data.by_name['ladder'].state(facing='north',waterlogged=False)
        self.world.set_block(0,64,0,ladder)
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
        self.world.set_block(0,64,0,0);await self.reset_target(q)
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,11)
    async def test_trapdoor_ladder_facing_predicate(self):
        a,b,p,q=await self.pair();await self.fall(a,p)
        data=self.combat._rules.data
        ladder=data.by_name['ladder'].state(facing='north',waterlogged=False)
        trap=data.by_name['oak_trapdoor'].state(facing='north',half='bottom',open=True,powered=False,waterlogged=False)
        self.world.set_block(0,63,0,ladder);self.world.set_block(0,64,0,trap)
        self.assertTrue(self.combat._climbing(p))
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
        self.world.set_block(0,63,0,data.by_name['ladder'].state(facing='south',waterlogged=False))
        self.assertFalse(self.combat._climbing(p))
    async def test_sprint_uses_yaw_extra_impulse_and_slows_only_server_velocity(self):
        a,b,p,q=await self.pair();await self.motion.set_velocity(p,(.2,.3,.4))
        self.motion._states[p].known=(.1,0.,.2);await self.action(a,p,PlayerAction.START_SPRINTING)
        start=len(b.packets);self.assertTrue(await self.combat.attack(p,q));await a.barrier();await b.barrier()
        value,=velocities(b,start,q.entity_id)
        self.assertAlmostEqual(value[0],.2,delta=1e-4);self.assertAlmostEqual(value[1],.4,delta=1e-4);self.assertAlmostEqual(value[2],.5,delta=1e-4)
        self.assertEqual(self.motion.velocity(q),(0.,0.,0.));self.assertEqual(self.motion.velocity(p),(.12,.3,.24))
        self.assertEqual(self.motion.known_movement(p),(.1,0.,.2))
        self.assertFalse(self.combat._fighters[p].sprinting);self.assertFalse(self.motion._states[p].sprinting)
        self.assertFalse(self.meta._states[p].sprinting);self.assertFalse(self.visibility._players[p].sprinting)
    async def test_knockback_two_plus_sprint_and_resistance(self):
        a,b,p,q=await self.pair(knockback=2)
        for slot,name in ((5,'helmet'),(6,'chestplate'),(7,'leggings'),(8,'boots')):
            await self.inventory.set_item(q,slot,self.item('netherite_'+name))
        await self.action(a,p,PlayerAction.START_SPRINTING);start=len(b.packets)
        self.assertTrue(await self.combat.attack(p,q));await b.barrier()
        value,=velocities(b,start,q.entity_id)
        self.assertAlmostEqual(value[0],.12,delta=1e-4);self.assertAlmostEqual(value[2],.9,delta=1e-4)
    async def test_stronger_immune_hit_extra_is_retained_and_only_trackers_sync(self):
        a,b,p,q=await self.pair();await self.vitals.damage(q,1)
        await self.motion.set_velocity(q,(0.,0.,0.));await self.action(a,p,PlayerAction.START_SPRINTING)
        await a.barrier();await b.barrier();sa,sb=len(a.packets),len(b.packets)
        self.assertTrue(await self.combat.attack(p,q));await a.barrier();await b.barrier()
        self.assertEqual(velocities(b,sb,q.entity_id),[])
        value,=velocities(a,sa,q.entity_id);self.assertAlmostEqual(value[2],.5,delta=1e-4)
        self.assertEqual(self.motion.velocity(q),(0.,.4,.5));self.assertEqual(self.vitals.get(q).health,14)
    async def test_smite_uses_native_target_tag_and_not_player(self):
        a,b,p,q=await self.pair(smite=5)
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
        self.clock.advance(1)
        zombie=await self.entities.spawn(self.world,'zombie',(2.5,64.,1.5),max_health=40)
        self.assertTrue(await self.combat.attack(p,zombie));self.assertEqual(zombie.health,21.5)
    async def test_shield_rejection_keeps_attacker_sprint_velocity_and_weapon(self):
        a,b,p,q=await self.pair(knockback=2);shield=ShieldModule(self.inventory,self.vitals,auto_tick=False);self.server.install(shield)
        q._handler.yaw=90.;await self.inventory.set_item(q,45,self.item('shield'));await shield.begin(q,1);self.clock.advance(.25)
        await self.motion.set_velocity(p,(.2,.3,.4));await self.action(a,p,PlayerAction.START_SPRINTING)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20)
        self.assertTrue(self.combat._fighters[p].sprinting);self.assertEqual(self.motion.velocity(p),(.2,.3,.4))
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
    async def test_late_health_cancel_keeps_source_slowdown_and_sprint_metadata(self):
        a,b,p,q=await self.pair();await self.motion.set_velocity(p,(.2,.3,.4));await self.action(a,p,PlayerAction.START_SPRINTING)
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',fail):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(p,q)
        self.assertEqual(self.vitals.get(q).health,14);self.assertEqual(self.motion.velocity(p),(.12,.3,.24))
        self.assertFalse(self.combat._fighters[p].sprinting);self.assertFalse(self.visibility._players[p].sprinting)
        self.assertEqual(self.inventory.inventories[p].held.damage,1);self.assertFalse(self.combat._fighters[p].busy)
    async def test_damage_hook_pose_change_invalidates_old_critical_and_wear(self):
        a,b,p,q=await self.pair();await self.fall(a,p)
        def changed(event):p._handler.yaw+=30
        remove=self.server.events.on(PlayerDamageEvent,changed)
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,20);self.assertEqual(self.inventory.inventories[p].held.damage,0)
    async def test_living_physics_gets_base_then_extra_yaw_impulse(self):
        a,b,p,q=await self.pair();physics=LivingPhysicsModule(self.entities,auto_tick=False);self.server.install(physics)
        zombie=await self.entities.spawn(self.world,'zombie',(2.5,64.,1.5),max_health=40);physics.track(zombie)
        await self.action(a,p,PlayerAction.START_SPRINTING)
        self.assertTrue(await self.combat.attack(p,zombie));self.assertEqual(zombie.health,34)
        self.assertGreater(zombie.velocity[0],0.);self.assertGreater(zombie.velocity[2],.5)
    async def test_fighter_capacity_and_parent_close_are_bounded(self):
        self.combat.max_players=1
        a=await self.client();p=self.player(a)
        with self.assertRaises((EOFError,ConnectionError)):
            await self.client('Beta')
        rejected=self.clients.pop()
        try:await rejected.close()
        except ConnectionError:pass
        self.assertEqual(len(self.combat._fighters),1)
        await self.combat_handle.aclose();self.assertFalse(self.combat._fighters)
    async def test_weak_sprint_hit_has_no_sprint_bonus_or_sprint_stop(self):
        a,b,p,q=await self.pair();await self.action(a,p,PlayerAction.START_SPRINTING)
        self.combat._fighters[p].last_attack=self.clock();self.clock.advance(.1)
        start=len(b.packets);self.assertTrue(await self.combat.attack(p,q));await b.barrier()
        self.assertTrue(self.combat._fighters[p].sprinting)
        value,=velocities(b,start,q.entity_id);self.assertAlmostEqual(value[2],0.,delta=1e-4)
        self.assertGreater(self.vitals.get(q).health,18)
    async def test_weak_enchanted_knockback_still_stops_sprint(self):
        a,b,p,q=await self.pair(knockback=1);await self.action(a,p,PlayerAction.START_SPRINTING)
        self.combat._fighters[p].last_attack=self.clock();self.clock.advance(.1)
        start=len(b.packets);self.assertTrue(await self.combat.attack(p,q));await b.barrier()
        self.assertFalse(self.combat._fighters[p].sprinting)
        value,=velocities(b,start,q.entity_id);self.assertAlmostEqual(value[2],.5,delta=1e-4)
    async def test_water_suppresses_critical_even_with_preexisting_fall_distance(self):
        a,b,p,q=await self.pair();await self.fall(a,p)
        water=self.combat._rules.data.by_name['water'].state(level=0)
        self.world.set_block(0,64,0,water)
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
    async def test_attack_veto_and_unsupported_custom_level_leave_resources_intact(self):
        a,b,p,q=await self.pair(knockback=3)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
        await self.inventory.set_item(p,36,self.item('iron_sword'))
        remove=self.server.events.on(PlayerAttackEvent,lambda e:setattr(e,'cancelled',True))
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
    async def test_late_sprint_notice_cannot_clear_newer_input(self):
        a,b,p,q=await self.pair();await self.action(a,p,PlayerAction.START_SPRINTING)
        async def restarted(e):
            if not e.sprinting:self.combat._fighters[p].sprinting=True
        remove=self.server.events.on(PlayerSprintEvent,restarted,priority=-70)
        try:self.assertTrue(await self.combat.attack(p,q))
        finally:remove()
        self.assertTrue(self.combat._fighters[p].sprinting);self.assertTrue(self.visibility._players[p].sprinting)
    async def test_shallow_flow_below_body_does_not_suppress_critical(self):
        a,b,p,q=await self.pair();await self.fall(a,p)
        water=self.combat._rules.data.by_name['water'].state(level=7)
        self.world.set_block(0,64,0,water)
        self.assertFalse(self.motion._water(p,p.position,1.8))
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,11)
    async def test_waterlogged_light_level_is_brightness_not_fluid_depth(self):
        a,b,p,q=await self.pair();await self.fall(a,p)
        light=self.combat._rules.data.by_name['light'].state(level=7,waterlogged=True)
        self.world.set_block(0,64,0,light)
        self.assertTrue(self.motion._water(p,p.position,1.8))
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
