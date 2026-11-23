import asyncio,json,math
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import PlayerDamageEvent,EntityDamageEvent,PlayerWorldResetEvent
from mcserver.modules.fire import FireModule
from mcserver.modules.armor_enchantments import ArmorEnchantmentsModule
from mcserver.modules.shields import ShieldModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets.play import SetPlayerRotation
from mcserver.world.fire import ignition_ticks,fire_data,fluid_data
from mcserver.world.experience import f32
import test_melee as fixtures

def shared_flags(client,identity,start=0):
    result=[]
    for name,body in client.packets[start:]:
        if name!='entity_metadata':continue
        r=PacketReader(body)
        if r.read_varint()==identity and r.read_ubyte()==0 and r.read_varint()==0:result.append(r.read_byte()&255)
    return result

class FireMathTests(unittest.TestCase):
    def test_actual_native_ignition_floor_then_burning_attribute_ceil(self):
        data=json.loads((Path(__file__).parent/'data/fire_native.json').read_text())
        for seconds,factor,expected in data['ignite']:self.assertEqual(ignition_ticks(seconds,factor),expected,(seconds,factor))
    def test_native_resources_and_immune_entities(self):
        data=fire_data();self.assertEqual((data['version'],data['protocol']),('26.1',775))
        self.assertEqual((data['fire_aspect_max'],data['fire_protection_max']),(2,4))
        self.assertIn('blaze',data['immune']);self.assertNotIn('zombie',data['immune']);self.assertEqual(len(data['immune']),15)
        self.assertIn('minecraft:on_fire',data['is_fire'])
    def test_invalid_time_or_attribute_is_rejected(self):
        for seconds in (-1,math.inf,math.nan,3601):
            with self.assertRaises(ValueError):ignition_ticks(seconds)
        for factor in (-1,math.inf,math.nan,1025):
            with self.assertRaises(ValueError):ignition_ticks(1,factor)
    def test_compact_fluid_bytes_match_all_existing_pinned_block_schemas(self):
        from mcserver.game_data import game_data
        from mcserver.interaction_data import interaction_data
        basic=game_data();blocks=interaction_data();fluids=fluid_data()
        self.assertEqual(len(fluids),len(basic.flags))
        for state,value in enumerate(fluids):
            self.assertEqual(bool(value),basic.fluid(state),state)
            if not value:continue
            block=blocks.block(state);self.assertEqual(value>8,block.name=='lava',state)
            if block.name in ('water','lava'):
                level=block.properties(state)['level'];expected=(8 if level>=8 else 8-level)
            else:expected=8
            self.assertEqual(value-8 if value>8 else value,expected,state)

class FireTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.MeleeTCPTests.asyncSetUp(self)
        self.fire=FireModule(self.vitals,entities=self.entities,equipment=self.inventory.equipment,auto_tick=False)
        self.fire_handle=self.server.install(self.fire)
        self.visibility.extra_flags=self.entities.extra_flags=self.fire.flags
    async def asyncTearDown(self):
        await fixtures.MeleeTCPTests.asyncTearDown(self)
        self.assertFalse(self.fire._burning);self.assertFalse(self.fire.queue.slots);self.assertIsNone(self.fire.queue.worker)
    client=fixtures.MeleeTCPTests.client
    player=fixtures.MeleeTCPTests.player
    item=fixtures.MeleeTCPTests.item
    async def pair(self,**ench):
        a,b,p,q=await fixtures.MeleeTCPTests.pair(self,**ench);p._handler.on_ground=True
        return a,b,p,q
    async def steps(self,n=1):
        for _ in range(n):self.clock.advance(.051);await self.fire.tick()
    async def mob(self,health=20):return await self.entities.spawn(self.world,'zombie',(2.5,64.,1.),max_health=health)
    async def test_idle_has_no_actor_records_or_worker(self):
        a=await self.client();self.assertFalse(self.fire._burning);self.assertIsNone(self.fire.queue.worker)
        self.assertFalse(self.fire.queue.pending);self.assertEqual(await self.fire.tick(),0)
    async def test_one_second_is_twenty_steps_and_first_tick_pulses(self):
        a=await self.client();p=self.player(a);await self.fire.ignite(p,1)
        self.assertEqual(self.fire.remaining_ticks(p),20);await self.steps()
        self.assertEqual(self.vitals.get(p).health,19);self.assertEqual(self.fire.remaining_ticks(p),19)
        await self.steps(19);await a.barrier()
        self.assertFalse(self.fire.is_burning(p));self.assertEqual(self.vitals.get(p).health,19)
        self.assertEqual(shared_flags(a,p.entity_id)[-1],0);self.assertFalse(self.fire.queue.pending)
    async def test_longer_reignition_extends_and_shorter_one_preserves_ticks(self):
        a=await self.client();p=self.player(a)
        self.assertTrue(await self.fire.ignite(p,5));await self.steps()
        self.assertFalse(await self.fire.ignite(p,4));self.assertEqual(self.fire.remaining_ticks(p),99)
        self.assertTrue(await self.fire.ignite(p,8));self.assertEqual(self.fire.remaining_ticks(p),160)
    async def test_fixed_step_does_not_replay_elapsed_wall_clock_damage(self):
        a=await self.client();p=self.player(a);await self.fire.ignite(p,8)
        self.clock.advance(100);await self.fire.tick()
        self.assertEqual(self.fire.remaining_ticks(p),159);self.assertEqual(self.vitals.get(p).health,19)
    async def test_fire_resistance_suppresses_damage_but_keeps_visual_and_timer(self):
        a=await self.client();p=self.player(a);await self.effects.apply(p,'fire_resistance',duration=100)
        await self.fire.ignite(p,4);await self.steps()
        self.assertEqual(self.vitals.get(p).health,20);self.assertEqual(self.fire.remaining_ticks(p),79)
        await a.barrier();self.assertTrue(shared_flags(a,p.entity_id)[-1]&1)
    async def test_native_immune_mob_and_creative_player_allocate_no_fire(self):
        a=await self.client('Creative');p=self.player(a)
        self.assertFalse(await self.fire.ignite(p,8))
        blaze=await self.entities.spawn(self.world,'blaze',(2.5,64.,1.))
        self.assertFalse(await self.fire.ignite(blaze,8));self.assertFalse(self.fire._burning)
    async def test_waterlogged_light_extinguishes_without_reading_brightness_as_depth(self):
        a=await self.client();p=self.player(a);p._handler.y=64.7
        light=self.combat._rules.data.by_name['light'].state(level=7,waterlogged=True)
        self.world.set_block(0,64,0,light);await self.fire.ignite(p,4);await self.steps()
        self.assertFalse(self.fire.is_burning(p));self.assertEqual(self.vitals.get(p).health,20)
    async def test_shallow_water_below_body_does_not_extinguish(self):
        a=await self.client();p=self.player(a);p._handler.y=64.7
        water=self.combat._rules.data.by_name['water'].state(level=7);self.world.set_block(0,64,0,water)
        await self.fire.ignite(p,4);await self.steps()
        self.assertTrue(self.fire.is_burning(p));self.assertEqual(self.vitals.get(p).health,19)
    async def test_lava_suppresses_on_fire_pulse_and_keeps_timer(self):
        a=await self.client();p=self.player(a)
        lava=self.combat._rules.data.by_name['lava'].state(level=0);self.world.set_block(0,64,0,lava)
        await self.fire.ignite(p,4);await self.steps()
        self.assertTrue(self.fire.is_burning(p));self.assertEqual(self.vitals.get(p).health,20)
    async def test_rain_provider_extinguishes_without_scanning_other_actors(self):
        a,b,p,q=await self.pair();self.fire.wet=lambda actor:actor is p
        await self.fire.ignite(p,4);await self.fire.ignite(q,4);await self.steps()
        self.assertFalse(self.fire.is_burning(p));self.assertTrue(self.fire.is_burning(q))
    async def test_appearance_keeps_crouch_and_sprint_bits_for_owner_and_viewer(self):
        a,b,p,q=await self.pair();participant=self.visibility._players[p]
        participant.crouching=participant.sprinting=True
        await self.fire.ignite(p,4);await a.barrier();await b.barrier()
        self.assertEqual(shared_flags(a,p.entity_id)[-1],11);self.assertEqual(shared_flags(b,p.entity_id)[-1],11)
        await self.fire.extinguish(p);await b.barrier();self.assertEqual(shared_flags(b,p.entity_id)[-1],10)
    async def test_late_joining_viewer_gets_current_living_fire_flag(self):
        a=await self.client();mob=await self.mob();await self.fire.ignite(mob,8)
        b=await self.client('Beta');await b.barrier()
        self.assertTrue(shared_flags(b,mob.entity_id)[-1]&1)
    async def test_reset_removal_and_close_release_records_and_clear_owner_flags(self):
        a=await self.client();p=self.player(a);mob=await self.mob()
        await self.fire.ignite(p,4);await self.fire.ignite(mob,4)
        await self.server.events.emit(PlayerWorldResetEvent(p));self.assertFalse(self.fire.is_burning(p))
        await self.entities.remove(mob);self.assertFalse(self.fire.is_burning(mob))
        await self.fire.ignite(p,4);await self.fire_handle.aclose();await a.barrier()
        self.assertEqual(shared_flags(a,p.entity_id)[-1]&1,0);self.assertFalse(self.fire.queue.slots)
    async def test_prepared_capacity_is_reserved_and_abort_releases_it(self):
        a,b,p,q=await self.pair();self.fire.queue.capacity=1
        plan=self.fire.prepare(p,4)
        with self.assertRaises(MemoryError):self.fire.prepare(q,4)
        plan.abort();self.assertEqual(self.fire._prepared,0);self.assertFalse(self.fire.queue.slots)
        self.assertTrue(await self.fire.ignite(q,4));self.assertEqual(len(self.fire._burning),1)
    async def test_fire_protection_reduces_duration_and_stacks_across_armor_slots(self):
        a=await self.client();p=self.player(a)
        await self.inventory.set_item(p,5,self.item('diamond_helmet',enchantments={'fire_protection':4}))
        await self.fire.ignite(p,8);self.assertEqual(self.fire.remaining_ticks(p),64)
        await self.fire.extinguish(p)
        await self.inventory.set_item(p,8,self.item('diamond_boots',enchantments={'fire_protection':4}))
        self.assertFalse(await self.fire.ignite(p,8));self.assertFalse(self.fire.queue.pending)
    async def test_fire_protection_epf_reduces_on_fire_but_not_unrelated_damage(self):
        a=await self.client();p=self.player(a);magic=ArmorEnchantmentsModule(self.vitals,self.inventory);self.server.install(magic)
        await self.inventory.set_item(p,5,self.item('diamond_helmet',enchantments={'fire_protection':4}))
        self.assertAlmostEqual(magic.modify_damage(p,1.,'minecraft:on_fire'),.68,places=6)
        self.assertEqual(magic.modify_damage(p,1.,'minecraft:generic'),1.)
        await self.fire.ignite(p,8);await self.steps(5);self.assertAlmostEqual(self.vitals.get(p).health,19.32,places=6)
    async def test_fire_aspect_commits_on_primary_and_sweep_targets_and_wears_once(self):
        a,b,p,q=await self.pair(fire_aspect=2);mob=await self.mob()
        self.assertTrue(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14)
        self.assertEqual((self.fire.remaining_ticks(q),self.fire.remaining_ticks(mob)),(160,160))
        self.assertEqual(self.inventory.inventories[p].held.damage,1);self.assertAlmostEqual(self.meta.exhaustion(p),.1)
    async def test_cancelled_or_shield_blocked_attack_never_ignites(self):
        a,b,p,q=await self.pair(fire_aspect=1)
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertFalse(self.fire.is_burning(q));self.clock.advance(1)
        await self.inventory.set_item(q,45,self.item('shield'));shield=ShieldModule(self.inventory,self.vitals,auto_tick=False);self.server.install(shield)
        await b.send(SetPlayerRotation.ID,PacketWriter().write_float(90).write_float(0).write_ubyte(1).getvalue());await b.barrier()
        await shield.begin(q,1);self.clock.advance(.25)
        self.assertFalse(await self.combat.attack(p,q));self.assertFalse(self.fire.is_burning(q));self.assertEqual(self.fire._prepared,0)
    async def test_last_sword_hit_preserves_fire_aspect_on_all_targets(self):
        a,b,p,q=await self.pair(fire_aspect=1)
        await self.inventory.set_item(p,36,self.item('iron_sword',249,enchantments={'fire_aspect':1}));mob=await self.mob()
        self.assertTrue(await self.combat.attack(p,q));self.assertIsNone(self.inventory.inventories[p].held)
        self.assertEqual((self.fire.remaining_ticks(q),self.fire.remaining_ticks(mob)),(80,80))
    async def test_late_health_cancel_retains_fire_and_does_not_duplicate_pulse(self):
        a=await self.client();p=self.player(a);await self.fire.ignite(p,1)
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',fail):await self.steps()
        self.assertEqual(self.vitals.get(p).health,19);self.assertEqual(self.fire.remaining_ticks(p),19)
        await self.steps();self.assertEqual(self.vitals.get(p).health,19);self.assertFalse(self.vitals.get(p).busy)
    async def test_fire_module_removed_inside_damage_hook_invalidates_prepared_hit(self):
        a,b,p,q=await self.pair(fire_aspect=1)
        async def close(event):await self.fire_handle.aclose()
        remove=self.server.events.on(PlayerDamageEvent,close)
        try:self.assertFalse(await self.combat.attack(p,q))
        finally:remove()
        self.assertEqual(self.vitals.get(q).health,20);self.assertEqual(self.inventory.inventories[p].held.damage,0)
        self.assertEqual(self.fire._prepared,0)
    async def test_late_primary_health_cancel_keeps_primary_and_secondary_ignition(self):
        a,b,p,q=await self.pair(fire_aspect=2);mob=await self.mob()
        async def fail(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',fail):
            with self.assertRaises(asyncio.CancelledError):await self.combat.attack(p,q)
        self.assertEqual(self.vitals.get(q).health,14);self.assertEqual(mob.health,19)
        self.assertEqual((self.fire.remaining_ticks(q),self.fire.remaining_ticks(mob)),(160,160))
        self.assertEqual(self.fire._prepared,0);self.assertFalse(self.combat._fighters[p].busy)
    async def test_full_fire_capacity_prevents_primary_damage_and_weapon_wear(self):
        a,b,p,q=await self.pair(fire_aspect=1);self.fire.queue.capacity=1
        await self.fire.ignite(p,8)
        with self.assertRaises(MemoryError):await self.combat.attack(p,q)
        self.assertEqual(self.vitals.get(q).health,20);self.assertEqual(self.inventory.inventories[p].held.damage,0)
        self.assertFalse(self.combat._fighters[p].busy);self.assertEqual(self.fire._prepared,0)
    async def test_broken_defender_armor_uses_remaining_equipment_for_ignition_duration(self):
        from mcserver.modules.player_armor import PlayerArmorModule
        a,b,p,q=await self.pair(fire_aspect=2)
        self.server.install(PlayerArmorModule(self.vitals,self.inventory))
        await self.inventory.set_item(q,5,self.item('diamond_helmet',362,enchantments={'fire_protection':4}))
        self.assertTrue(await self.combat.attack(p,q));self.assertIsNone(self.inventory.inventories[q].slots[5])
        self.assertEqual(self.fire.remaining_ticks(q),160)
    async def test_queued_entity_extinguish_reads_latest_flags_under_viewer_lock(self):
        a=await self.client();p=self.player(a);mob=await self.mob();await self.fire.ignite(mob,8)
        viewer=self.entities._viewers[p];await viewer.lock.acquire();start=len(a.packets)
        task=asyncio.create_task(self.fire.extinguish(mob))
        try:
            for _ in range(20):
                if not self.fire.is_burning(mob):break
                await asyncio.sleep(0)
            self.assertFalse(self.fire.is_burning(mob))
            plan=self.fire.prepare(mob,8)
            try:plan.commit()
            finally:plan.abort()
        finally:viewer.lock.release()
        await task;await a.barrier();self.assertTrue(shared_flags(a,mob.entity_id,start)[-1]&1)
    async def test_fire_death_clears_record_after_accepted_pulse(self):
        a=await self.client();p=self.player(a);mob=await self.mob(health=1)
        await self.fire.ignite(mob,4);await self.steps()
        self.assertTrue(mob.dead);self.assertFalse(self.fire.is_burning(mob));self.assertFalse(self.fire.queue.pending)
    async def test_auto_worker_exists_only_during_active_burning(self):
        a=await self.client();p=self.player(a);self.fire.queue.auto=True
        await self.fire.ignite(p,.05);self.assertIsNotNone(self.fire.queue.worker)
        for _ in range(20):
            if self.fire.queue.worker is None:break
            self.clock.advance(.051);self.fire.queue.wake.set();await asyncio.sleep(.01)
        self.assertIsNone(self.fire.queue.worker);self.assertFalse(self.fire._burning)
    async def test_close_attempts_all_flag_repairs_after_one_callback_fails(self):
        a,b,p,q=await self.pair();await self.fire.ignite(p,4);await self.fire.ignite(q,4)
        original=self.fire._publish;seen=[]
        async def fail(actor):
            seen.append(actor)
            if actor is p:raise RuntimeError('application flag hook failed')
            await original(actor)
        with patch.object(self.fire,'_publish',fail):
            with self.assertRaisesRegex(RuntimeError,'application flag hook failed'):await self.fire.close()
        self.assertEqual(seen,[p,q]);await b.barrier();self.assertEqual(shared_flags(b,q.entity_id)[-1]&1,0)
        self.assertFalse(self.fire.queue.slots);self.assertFalse(self.fire._burning)
