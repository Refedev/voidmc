import asyncio
import math
import unittest
from unittest.mock import patch

from mcserver import (Server,PlatformGenerator,PlayerJoinEvent,EffectApplyEvent,PlayerEffectsEvent,PlayerDeathEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.protocol.state import State
from mcserver.protocol.packets.entities import EntityMetadata
from test_survival import Clock,Writer


class EffectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.clock=Clock();self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.effects=StatusEffectsModule(self.vitals,auto_tick=False);self.handle=self.server.install(self.effects)
        self.player=await self.make_player('Player')
    async def asyncTearDown(self):await self.server.shutdown()
    async def make_player(self,name):
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username=name;c.uuid=offline_uuid(name);c.entity_id=self.server.next_entity_id()
        c.play.instance=self.world;c.play.joined=True;c.play.player.game_mode=0
        self.world.players.add(c.play.player);await self.server.events.emit(PlayerJoinEvent(c.play.player));return c.play.player
    async def step(self,seconds):self.clock.advance(seconds);await self.effects.queue.step()
    async def test_absorption_metadata_and_damage_commit_use_extra_hearts_first(self):
        packets=[];original=Connection.send
        async def send(connection,packet):packets.append(packet);await original(connection,packet)
        with patch.object(Connection,'send',send):
            self.assertTrue(await self.effects.apply(self.player,'absorption',0,200))
            self.assertEqual(self.vitals.get(self.player).absorption,4.)
            self.assertTrue(await self.vitals.damage(self.player,6.))
        state=self.vitals.get(self.player);self.assertEqual((state.health,state.absorption),(18.,0.))
        values=[value for packet in packets if isinstance(packet,EntityMetadata) for key,kind,value in packet.entries if key==17]
        self.assertEqual(values,[4.,0.])
    async def test_expired_absorption_cannot_shield_even_before_expiry_callback(self):
        await self.effects.apply(self.player,'absorption',0,20);self.clock.advance(2.)
        await self.vitals.damage(self.player,3.)
        self.assertEqual((self.vitals.get(self.player).health,self.vitals.get(self.player).absorption),(17.,0.))
    async def test_depleted_absorption_effect_removes_itself_without_polling_while_full(self):
        await self.effects.apply(self.player,'absorption',0,200)
        entry=self.effects.get(self.player,'absorption');self.assertTrue(math.isinf(entry.next_tick))
        await self.vitals.damage(self.player,4.);await self.step(.051)
        self.assertIsNone(self.effects.get(self.player,'absorption'));self.assertFalse(self.effects.queue.slots)
    async def test_resistance_and_fire_tags_respect_exact_native_bypasses(self):
        await self.effects.apply(self.player,'resistance',1,200)
        self.assertTrue(await self.vitals.damage(self.player,10.));self.assertEqual(self.vitals.get(self.player).health,14.)
        self.clock.advance(1);await self.vitals.damage(self.player,2.,damage_type='minecraft:starve')
        self.assertEqual(self.vitals.get(self.player).health,12.)
        await self.effects.apply(self.player,'fire_resistance',0,200)
        self.clock.advance(1);self.assertFalse(await self.vitals.damage(self.player,3.,damage_type='minecraft:lava'))
        self.assertEqual(self.vitals.get(self.player).health,12.)
    async def test_regeneration_sleeps_at_full_health_and_wakes_on_damage(self):
        await self.effects.apply(self.player,'regeneration',1,100)
        entry=self.effects.get(self.player,'regeneration');self.assertTrue(math.isinf(entry.next_tick))
        await self.vitals.damage(self.player,5.)
        self.assertAlmostEqual(entry.next_tick,self.clock()+.05);await self.step(.051)
        self.assertEqual(self.vitals.get(self.player).health,16.)
        self.assertIsNone(self.effects.queue.worker)
    async def test_poison_stops_at_low_health_then_wakes_after_heal(self):
        await self.vitals.damage(self.player,19.)
        await self.effects.apply(self.player,'poison',0,200)
        self.assertTrue(math.isinf(self.effects.get(self.player,'poison').next_tick))
        await self.vitals.heal(self.player,1.);await self.step(.6)
        self.assertEqual(self.vitals.get(self.player).health,1.)
        self.assertTrue(math.isinf(self.effects.get(self.player,'poison').next_tick))
    async def test_stronger_shorter_effect_restores_weaker_unexpired_layer(self):
        await self.effects.apply(self.player,'regeneration',0,200)
        await self.effects.apply(self.player,'regeneration',1,40)
        self.assertEqual(self.effects.level(self.player,'regeneration'),2)
        await self.step(2.01);self.assertEqual(self.effects.level(self.player,'regeneration'),1)
        await self.step(8.);self.assertIsNone(self.effects.get(self.player,'regeneration'))
        self.assertFalse(self.effects._players);self.assertFalse(self.effects.queue.slots)
    async def test_clear_removes_absorption_and_reports_new_hunger_rate(self):
        rates=[];self.server.events.on(PlayerEffectsEvent,lambda e:rates.append(self.effects.hunger_rate(e.player)))
        await self.effects.apply(self.player,'hunger',2,600);await self.effects.apply(self.player,'absorption',0,200)
        self.assertEqual(self.effects.hunger_rate(self.player),.30000000000000004)
        await self.effects.remove(self.player);self.assertEqual(self.vitals.get(self.player).absorption,0.)
        self.assertEqual(rates[-1],0.);self.assertEqual(self.effects._used,0);self.assertFalse(self.effects.queue.slots)
    async def test_prepared_race_cannot_replace_a_newer_effect_state(self):
        first=await self.effects.prepare(self.player,(('poison',0,100,6),))
        second=await self.effects.prepare(self.player,(('hunger',0,100,6),))
        first.commit();self.assertFalse(second.valid());second.abort();await first.publish()
        self.assertEqual(self.effects._prepared,0);self.assertEqual(self.effects._reserved,0)
        self.assertIsNotNone(self.effects.get(self.player,'poison'));self.assertIsNone(self.effects.get(self.player,'hunger'))
    async def test_cancelled_and_unsupported_effects_do_not_allocate_live_state(self):
        remove=self.server.events.on(EffectApplyEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.effects.apply(self.player,'poison',0,100));remove()
        with self.assertRaises(ValueError):await self.effects.apply(self.player,'unknown_effect',0,100)
        self.assertFalse(self.effects._players);self.assertEqual(self.effects._prepared,0);self.assertFalse(self.effects.queue.slots)
    async def test_health_boost_is_supported_and_removal_restores_max_health(self):
        state = self.vitals.get(self.player)
        initial = state.max_health
        self.assertTrue(await self.effects.apply(self.player, 'health_boost', 0, 100))
        self.assertGreater(state.max_health, initial)
        await self.effects.remove(self.player)
        self.assertEqual(state.max_health, initial)
        self.assertFalse(self.effects.queue.slots)

    async def test_infinite_passive_effect_has_no_worker_but_holds_actor_capacity(self):
        self.effects.queue.capacity=1;await self.effects.apply(self.player,'night_vision',0,-1)
        self.assertFalse(self.effects.queue.pending);self.assertIsNone(self.effects.queue.worker)
        other=await self.make_player('Other')
        with self.assertRaises(MemoryError):await self.effects.apply(other,'night_vision',0,-1)
        self.assertEqual(len(self.effects.queue.slots),1);self.assertEqual(self.effects._prepared,0)
        await self.effects.remove(self.player);self.assertFalse(self.effects.queue.slots)
    async def test_removal_from_effect_hook_aborts_old_request(self):
        self.server.events.on(EffectApplyEvent,lambda e:self.handle.aclose())
        self.assertFalse(await self.effects.apply(self.player,'poison',0,100))
        self.assertEqual(self.effects._prepared,0);self.assertFalse(self.effects.queue.slots)
    async def test_heal_guard_and_damage_modifier_are_removable_policies(self):
        await self.vitals.damage(self.player,5.)
        self.assertFalse(await self.vitals.heal(self.player,3.,guard=lambda:False))
        self.assertFalse(self.vitals.get(self.player).healing)
        remove=self.vitals.add_damage_modifier(lambda player,amount,kind:0.)
        self.clock.advance(1.);self.assertFalse(await self.vitals.damage(self.player,3.));remove()
        self.assertTrue(await self.vitals.damage(self.player,3.));self.assertEqual(self.vitals.get(self.player).health,12.)
    async def test_newer_clear_during_network_write_is_repaired_from_current_state(self):
        from mcserver.protocol.packets.effects import EntityEffect,RemoveEntityEffect
        batch=await self.effects.prepare(self.player,(('regeneration',0,200,6),('absorption',0,200,6)))
        batch.commit();packets=[];original=Connection.send;cleared=False
        async def send(connection,packet):
            nonlocal cleared
            packets.append(packet);await original(connection,packet)
            if isinstance(packet,EntityEffect) and not cleared:
                cleared=True;await self.effects.remove(self.player)
        with patch.object(Connection,'send',send):await batch.publish()
        self.assertFalse(self.effects._players)
        relevant=[packet for packet in packets if isinstance(packet,(EntityEffect,RemoveEntityEffect)) and packet.effect_id==21]
        self.assertIsInstance(relevant[-1],RemoveEntityEffect)
        self.assertEqual(self.vitals.get(self.player).absorption,0.)
    async def test_new_passive_effect_cannot_drop_a_repair_left_by_rapid_network_changes(self):
        from mcserver.protocol.packets.effects import RemoveEntityEffect
        original=Connection.send;remaining=4
        async def send(connection,packet):
            nonlocal remaining
            await original(connection,packet)
            if isinstance(packet,RemoveEntityEffect) and packet.effect_id==21 and remaining:
                remaining-=1
                if self.effects.level(self.player,'night_vision'):await self.effects.remove(self.player,'night_vision')
                else:await self.effects.apply(self.player,'night_vision',0,-1)
        with patch.object(Connection,'send',send):
            self.assertFalse(await self.effects.sync(self.player))
        self.assertIn(self.player,self.effects._repairs)
        self.assertTrue(await self.effects.apply(self.player,'night_vision',0,-1))
        self.assertFalse(self.effects._repairs);self.assertFalse(self.effects.queue.pending)
        self.assertEqual(len(self.effects.queue.slots),1);self.assertEqual(self.effects.level(self.player,'night_vision'),1)
    async def test_death_clears_effects_and_actor_reservations(self):
        await self.effects.apply(self.player,'absorption',0,200)
        await self.effects.apply(self.player,'poison',0,200)
        await self.vitals.damage(self.player,100.)
        self.assertFalse(self.effects._players);self.assertFalse(self.effects.queue.slots)
        self.assertEqual(self.vitals.get(self.player).absorption,0.)
