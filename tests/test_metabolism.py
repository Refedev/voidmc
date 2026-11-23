import asyncio
import math
import unittest
from unittest.mock import patch

from mcserver import (Server,PlatformGenerator,PlayerJoinEvent,PlayerPositionEvent,
    PacketReceiveEvent,PlayerFlightEvent,PlayerHealEvent,PlayerWorldResetEvent,PlayerLeaveEvent,PlayerAttackEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.modules.combat import PlayerCombatModule
from mcserver.protocol.packets.vitals import UpdateHealth
from mcserver.protocol.packets.gameplay import PlayerAction,PlayerInput
from mcserver.protocol.state import State
from test_survival import Clock,Writer


class MetabolismTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.clock=Clock();self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.effects=StatusEffectsModule(self.vitals,auto_tick=False);self.server.install(self.effects)
        self.meta=MetabolismModule(self.vitals,effects=self.effects,auto_tick=False);self.handle=self.server.install(self.meta)
        self.player=await self.make_player('Player');self.health=self.vitals.get(self.player)
    async def asyncTearDown(self):
        await self.server.shutdown();self.assertFalse(self.meta.queue.slots);self.assertFalse(self.meta._states)
    async def make_player(self,name,mode=0):
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username=name;c.uuid=offline_uuid(name);c.entity_id=self.server.next_entity_id()
        c.play.instance=self.world;c.play.joined=True;c.play.player.game_mode=mode
        c.play.x,c.play.y,c.play.z=.5,64.,.5;c.play.on_ground=True
        c.play.tracker.update(0,0,2);c.play._confirmed_center=(0,0);c.play._confirmed_radius=2
        self.world.players.add(c.play.player);await self.server.events.emit(PlayerJoinEvent(c.play.player));return c.play.player
    async def step(self,seconds):self.clock.advance(seconds);await self.meta.queue.step()
    async def move(self,x,y=64.,z=.5,ground=True,teleported=False):
        h=self.player._handler;h.x,h.y,h.z=x,y,z;h.on_ground=ground
        await self.server.events.emit(PlayerPositionEvent(self.player,teleported))
    async def sprint(self):
        await self.server.events.emit(PacketReceiveEvent(self.player.connection,PlayerAction(self.player.entity_id,PlayerAction.START_SPRINTING,0)))
    async def test_healthy_idle_player_keeps_a_bounded_record_without_a_job(self):
        await self.step(1000.)
        self.assertEqual(len(self.meta._states),1);self.assertFalse(self.meta.queue.pending)
        self.assertIsNone(self.meta.queue.worker);self.assertEqual(len(self.meta.queue.slots),1)
        self.assertEqual((self.health.health,self.health.food,self.health.saturation),(20.,20,5.))
    async def test_strict_exhaustion_threshold_and_one_drain_per_tick(self):
        self.meta.set_exhaustion(self.player,4.);await self.step(.2)
        self.assertEqual(self.health.saturation,5.);self.assertFalse(self.meta.queue.pending)
        self.meta.exhaust(self.player,8.);await self.step(.05)
        self.assertEqual(self.health.saturation,4.);self.assertEqual(self.meta.exhaustion(self.player),8.)
        await self.step(.05);self.assertEqual(self.health.saturation,3.)
        self.assertEqual(self.meta.exhaustion(self.player),4.);self.assertFalse(self.meta.queue.pending)
    async def test_exhaustion_drains_saturation_before_food_and_caps_at_40(self):
        await self.vitals.set_food(self.player,10,.5);self.meta.exhaust(self.player,1000.)
        self.assertEqual(self.meta.exhaustion(self.player),40.)
        await self.step(.051);self.assertEqual((self.health.food,self.health.saturation),(10,0.))
        await self.step(.05);self.assertEqual(self.health.food,9)
    async def test_ordinary_walking_is_free_sprint_and_jump_use_native_costs(self):
        await self.move(10.5);self.assertEqual(self.meta.exhaustion(self.player),0.)
        await self.sprint();await self.move(20.5);self.assertAlmostEqual(self.meta.exhaustion(self.player),1.)
        await self.move(20.5,64.4,ground=False);self.assertAlmostEqual(self.meta.exhaustion(self.player),1.2)
        await self.move(20.5);await self.server.events.emit(PacketReceiveEvent(self.player.connection,PlayerAction(self.player.entity_id,PlayerAction.STOP_SPRINTING,0)))
        await self.move(20.5,64.4,ground=False);self.assertAlmostEqual(self.meta.exhaustion(self.player),1.25)
    async def test_teleport_and_flight_do_not_add_motion_exhaustion(self):
        await self.sprint();await self.move(1000.5,teleported=True)
        await self.server.events.emit(PlayerFlightEvent(self.player,True));await self.move(2000.5)
        self.assertEqual(self.meta.exhaustion(self.player),0.)
    async def test_water_swimming_counts_vertical_distance_lava_does_not(self):
        self.world.set_block(0,64,0,86,fluid=True);self.world.set_block(0,66,0,86,fluid=True)
        await self.move(.5,64.5);self.assertAlmostEqual(self.meta.exhaustion(self.player),.005)
        self.world.set_block(0,64,0,102,fluid=True);self.world.set_block(0,65,0,102,fluid=True)
        await self.move(.5,64.8);self.assertAlmostEqual(self.meta.exhaustion(self.player),.005)
    async def test_fast_regeneration_interval_and_cost(self):
        await self.vitals.set_food(self.player,20,6.);await self.vitals.damage(self.player,5.)
        await self.step(.499);self.assertEqual(self.health.health,15.)
        await self.step(.002);self.assertEqual(self.health.health,16.)
        self.assertEqual(self.meta.exhaustion(self.player),6.)
        await self.step(.05);self.assertEqual(self.health.saturation,5.)
    async def test_slow_regeneration_requires_18_food_and_preserves_shared_timer(self):
        await self.vitals.set_food(self.player,18,0.);await self.vitals.damage(self.player,5.)
        await self.step(3.999);self.assertEqual(self.health.health,15.)
        await self.step(.002);self.assertEqual(self.health.health,16.)
        self.assertEqual(self.meta.exhaustion(self.player),6.)
        await self.vitals.set_food(self.player,17,0.);await self.step(10.)
        self.assertEqual(self.health.health,16.)
    async def test_fast_to_slow_change_keeps_food_tick_timer(self):
        await self.vitals.damage(self.player,5.);await self.step(.3)
        await self.vitals.set_food(self.player,18,0.);await self.step(3.699)
        self.assertEqual(self.health.health,15.);await self.step(.002)
        self.assertEqual(self.health.health,16.)
    async def test_normal_starvation_stops_at_half_heart_without_background_work(self):
        await self.vitals.damage(self.player,18.);await self.vitals.set_food(self.player,0,0.)
        await self.step(4.001);self.assertEqual(self.health.health,1.)
        self.assertFalse(self.meta.queue.pending);await self.step(100.)
        self.assertEqual(self.health.health,1.)
    async def test_easy_starvation_floor_and_hard_lethal_starvation(self):
        self.vitals.difficulty=1;await self.vitals.damage(self.player,9.)
        await self.vitals.set_food(self.player,0,0.);await self.step(4.001)
        self.assertEqual(self.health.health,10.);self.assertFalse(self.meta.queue.pending)
        self.vitals.difficulty=3;await self.vitals.damage(self.player,9.,bypass_immunity=True)
        await self.step(4.001);self.assertTrue(self.health.dead);self.assertNotIn(self.player,self.meta._states)
    async def test_peaceful_restores_food_health_and_saturation_then_sleeps(self):
        self.vitals.difficulty=0;await self.vitals.set_food(self.player,10,0.)
        await self.vitals.damage(self.player,2.);await self.step(.501)
        self.assertEqual(self.health.food,11);await self.step(.5)
        self.assertEqual(self.health.health,19.);self.assertEqual(self.health.saturation,1.)
        for _ in range(40):await self.step(.5)
        self.assertEqual((self.health.health,self.health.food,self.health.saturation),(20.,20,20.))
        self.assertFalse(self.meta.queue.pending)
    async def test_hunger_short_effect_is_lazy_and_never_integrates_past_expiry(self):
        await self.effects.apply(self.player,'hunger',0,600)
        self.assertFalse(self.meta.queue.pending)
        self.clock.advance(100.);self.assertAlmostEqual(self.meta.exhaustion(self.player),3.)
        await self.effects.queue.step();self.assertAlmostEqual(self.meta.exhaustion(self.player),3.)
    async def test_hunger_predicts_budget_crossing_and_integrates_hidden_layers(self):
        await self.effects.apply(self.player,'hunger',0,2000)
        await self.effects.apply(self.player,'hunger',2,200)
        self.clock.advance(15.);await self.effects.queue.step()
        self.assertAlmostEqual(self.meta.exhaustion(self.player),3.5)
        self.assertTrue(self.meta.queue.pending)
        await self.step(5.1);self.assertEqual(self.health.saturation,4.)
        self.assertAlmostEqual(self.meta.exhaustion(self.player),.01,places=6)
    async def test_milk_removal_accounts_for_elapsed_hunger_before_clearing_rate(self):
        await self.effects.apply(self.player,'hunger',0,600);self.clock.advance(8.)
        await self.effects.remove(self.player);self.clock.advance(50.)
        self.assertAlmostEqual(self.meta.exhaustion(self.player),.8);self.assertFalse(self.meta.queue.pending)
    async def test_damage_exhaustion_uses_native_type_data(self):
        await self.vitals.damage(self.player,1.,damage_type='minecraft:player_attack')
        self.assertAlmostEqual(self.meta.exhaustion(self.player),.1)
        self.clock.advance(1.);await self.vitals.damage(self.player,1.,damage_type='minecraft:fall')
        self.assertAlmostEqual(self.meta.exhaustion(self.player),.1)
    async def test_fully_absorbed_damage_does_not_exhaust_the_victim(self):
        await self.effects.apply(self.player,'absorption',0,200)
        await self.vitals.damage(self.player,2.,damage_type='minecraft:player_attack')
        self.assertEqual(self.health.health,20.);self.assertEqual(self.meta.exhaustion(self.player),0.)
    async def test_attack_cost_commits_even_when_damage_publication_is_cancelled(self):
        target=await self.make_player('Target')
        combat=PlayerCombatModule(self.vitals,effects=self.effects,exhaustion=self.meta.exhaust);self.server.install(combat)
        original=Connection.send
        async def cancel(connection,packet):
            if connection is target.connection and isinstance(packet,UpdateHealth):raise asyncio.CancelledError()
            await original(connection,packet)
        with patch.object(Connection,'send',cancel):
            with self.assertRaises(asyncio.CancelledError):await combat.attack(self.player,target)
        self.assertEqual(self.vitals.get(target).health,19.)
        self.assertAlmostEqual(self.meta.exhaustion(self.player),.1)
        self.assertAlmostEqual(self.meta.exhaustion(target),.1)
    async def test_effect_change_inside_attack_hook_cannot_commit_stale_damage_bonus(self):
        target=await self.make_player('Target');await self.effects.apply(self.player,'strength',0,200)
        combat=PlayerCombatModule(self.vitals,effects=self.effects,exhaustion=self.meta.exhaust);self.server.install(combat)
        self.server.events.on(PlayerAttackEvent,lambda event:self.effects.remove(event.player,'strength'))
        self.assertFalse(await combat.attack(self.player,target));self.assertEqual(self.vitals.get(target).health,20.)
        self.assertEqual(self.meta.exhaustion(self.player),0.)
    async def test_session_limit_rejects_excess_actor_without_growing_queue(self):
        self.meta.queue.capacity=1;other=await self.make_player('Other')
        self.assertTrue(other.connection.closing);self.assertEqual(len(self.meta._states),1)
        self.assertEqual(len(self.meta.queue.slots),1);self.assertGreaterEqual(self.meta.limit_hits,1)
    async def test_cancelled_heal_is_not_retried_every_tick_and_has_native_cost(self):
        self.server.events.on(PlayerHealEvent,lambda event:setattr(event,'cancelled',True))
        await self.vitals.set_food(self.player,18,0.);await self.vitals.damage(self.player,2.)
        await self.step(4.001);self.assertEqual(self.health.health,18.)
        self.assertEqual(self.meta.exhaustion(self.player),6.)
        await self.step(.05);self.assertEqual(self.health.food,17);self.assertFalse(self.meta.queue.pending)
    async def test_removal_during_heal_hook_cancels_stale_health_and_releases_leases(self):
        await self.vitals.damage(self.player,5.)
        self.server.events.on(PlayerHealEvent,lambda event:self.handle.aclose())
        await self.step(.501);self.assertEqual(self.health.health,15.)
        self.assertFalse(self.meta.queue.slots);self.assertFalse(self.meta._states)
    async def test_creative_and_spectator_have_no_metabolic_record(self):
        for mode in (1,3):
            player=await self.make_player('Mode'+str(mode),mode)
            self.assertFalse(self.meta.exhaust(player,100.));self.assertNotIn(player,self.meta._states)
    async def test_reset_and_leave_drop_timers_and_budgets(self):
        self.meta.exhaust(self.player,10.);await self.server.events.emit(PlayerWorldResetEvent(self.player))
        self.assertFalse(self.meta._states);self.assertFalse(self.meta.queue.slots)
        self.meta.on_vitals_player(self.player);self.assertEqual(self.meta.exhaustion(self.player),0.)
        await self.server.events.emit(PlayerLeaveEvent(self.player))
        self.assertFalse(self.meta._states);self.assertFalse(self.meta.queue.slots)

