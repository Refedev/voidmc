import asyncio
import json
import math
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from mcserver import (Server,ServerConfig,PlatformGenerator,CommandEvent,PlayerLoginEvent,PlayerLeaveEvent,
    PlayerDamageEvent,PlayerHealEvent,PlayerDeathEvent,PlayerRespawnEvent,PlayerRespawnedEvent,PlayerAttackEvent,
    BlockInteractEvent,InventoryPacketEvent,ItemDropEvent,ItemPickupEvent,PlayerVitalsEvent,PlayerMoveEvent,PlayerEquipmentEvent)
from mcserver.events import EventBus,ChatEvent
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.combat import PlayerCombatModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.protocol.buffer import PacketReader,PacketWriter
from mcserver.protocol.packets import vitals as wire
from mcserver.protocol.packets.gameplay import ItemStack,PlayerDigging,SetCreativeSlot,write_position,PlayerInput
from mcserver.protocol.packets.play import SetPlayerPositionAndRotation
from test_visibility import RecordingClient
from test_containers import contents


class Clock:
    def __init__(self):self.now=1000.
    def __call__(self):return self.now
    def advance(self,seconds):self.now+=seconds


def combat_packets(client):
    result=[]
    for name,body in client.packets:
        if name=='enter_combat_event':
            if body:raise AssertionError('non-empty combat entry')
            result.append('enter')
        elif name=='end_combat_event':
            reader=PacketReader(body)
            result.append(reader.read_varint())
            if reader.remaining():raise AssertionError('combat duration tail')
        elif name=='death_combat_event':
            result.append('death')
    return result


def health(body):
    r=PacketReader(body);result=r.read_float(),r.read_varint(),r.read_float()
    if r.remaining():raise AssertionError('health tail')
    return result


def metadata(body):
    r=PacketReader(body);identity=r.read_varint();values={}
    while True:
        key=r.read_ubyte()
        if key==255:break
        kind=r.read_varint()
        if kind==0:value=r.read_byte()
        elif kind==3:value=r.read_float()
        elif kind in (1,20,42):value=r.read_varint()
        else:raise AssertionError('unexpected metadata type '+str(kind))
        values[key]=value
    if r.remaining():raise AssertionError('metadata tail')
    return identity,values


def respawn(body):
    from mcserver.protocol.packets.gameplay import read_position
    r=PacketReader(body);result={'dimension_type':r.read_varint(),'dimension':r.read_string(),'seed':r.read_long(),
        'game_mode':r.read_byte(),'previous_game_mode':r.read_ubyte(),'debug':r.read_bool(),'flat':r.read_bool()}
    result['death']=(r.read_string(),read_position(r)) if r.read_bool() else None
    result.update(cooldown=r.read_varint(),sea=r.read_varint(),copy=r.read_ubyte())
    if r.remaining():raise AssertionError('respawn tail')
    return result


class VitalCodecTests(unittest.TestCase):
    def test_combat_packet_layout_26_1(self):
        # 26.1 GameProtocols clientbound registration order and the two
        # ClientboundPlayerCombat{Enter,End}Packet stream codecs.
        from mcserver.protocol.packets.protocol_extra import EnterCombatEvent,EndCombatEvent
        self.assertEqual((EndCombatEvent.ID,EnterCombatEvent.ID,wire.DeathCombatEvent.ID),(0x42,0x43,0x44))
        for packet,body in ((EnterCombatEvent(),b''),(EndCombatEvent(0),b'\x00'),
                            (EndCombatEvent(320),b'\xc0\x02')):
            writer=PacketWriter()
            packet.write(writer)
            self.assertEqual(writer.getvalue(),body)


    def test_codecs_match_independent_target_schema_fixtures(self):
        reference=json.loads((Path(__file__).parent/'data/vitals_wire.json').read_text(encoding='utf-8'))
        for row in reference['cases']:
            cls=getattr(wire,row['class']);self.assertEqual(cls.ID,row['id'])
            data=bytes.fromhex(row['hex'])
            if row['direction']=='toClient':
                w=PacketWriter();cls(**row['args']).write(w);self.assertEqual(w.getvalue(),data,row['class'])
            else:
                r=PacketReader(data);self.assertEqual(cls.read(r),cls(**row['args']));self.assertFalse(r.remaining())
    def test_event_priorities_keep_registration_order_and_exact_unsubscribe(self):
        async def run():
            bus=EventBus();calls=[];callback=lambda e:calls.append('first')
            bus.on(ChatEvent,callback);bus.on(ChatEvent,lambda e:calls.append('guard'),priority=-100)
            bus.on(ChatEvent,lambda e:calls.append('last'),priority=10)
            remove=bus.on(ChatEvent,callback);remove()
            bus.on(ChatEvent,lambda e:calls.append('second'))
            await bus.emit(ChatEvent(None,'hello'))
            self.assertEqual(calls,['guard','first','second','last'])
        asyncio.run(run())


class VitalNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=64));self.server.default_instance=self.world
        self.clock=Clock();self.vitals=VitalsModule(clock=self.clock)
        self.creative=CreativeModule();self.provider=self.server.install(self.creative)
        self.visibility=PlayerVisibilityModule(equipment=self.creative.equipment,health=self.vitals.status)
        self.visibility_handle=self.server.install(self.visibility)
        # Installed after creative/visibility: packet guards still run first.
        self.handle=self.server.install(self.vitals)
        self.combat=PlayerCombatModule(self.vitals,equipment=self.creative.equipment)
        self.combat_handle=self.server.install(self.combat)
        self.items=ItemEntitiesModule(self.creative,auto_tick=False,physics=False,clock=self.clock)
        self.server.install(self.items)
        self.containers=ContainerModule(self.creative);self.server.install(self.containers)
        async def barrier(e):await e.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        def login(e):
            e.game_mode=1 if e.player.username.startswith('Creative') else 3 if e.player.username.startswith('Spec') else 0
            e.spawn=(2.5,64.,.5) if e.player.username=='Beta' else (.5,64.,.5)
        self.server.events.on(PlayerLoginEvent,login)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[]
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.server.shutdown()
        self.assertFalse(self.vitals._states);self.assertFalse(self.vitals._jobs);self.assertFalse(self.combat._fighters)
    async def client(self,name='Alpha',load=True):
        c=await RecordingClient.open(self.port);self.clients.append(c);c.username=name;await c.configure(name)
        if load:await c.load();await c.barrier()
        return c
    def player(self,c):return next(p for w in self.server.instances.values() for p in w.players if p.username==c.username)
    async def kill(self,c):
        p=self.player(c);self.assertTrue(await self.vitals.damage(p,1000.,bypass_immunity=True))
        self.assertTrue(self.vitals.get(p).dead)
        await c.until('death_combat_event')
    async def load_respawn(self,c,start):
        body=await c.until('respawn',start=start);chunks,_,_=await c.load();self.assertEqual(len(chunks),25)
        await c.barrier()
        jobs=tuple(self.vitals._jobs.values())
        if jobs:await asyncio.wait_for(asyncio.gather(*jobs),2)
        return respawn(body)
    async def next_batch(self,c):
        chunks=0
        while True:
            pid,r=await asyncio.wait_for(c.recv(),3)
            name=c.packets[-1][0]
            if name=='position':await c.send(0,PacketWriter().write_varint(r.read_varint()).getvalue())
            elif name=='map_chunk':chunks+=1
            elif name=='chunk_batch_finished':self.assertEqual(r.read_varint(),chunks);return chunks
    async def test_join_health_food_xp_attributes_and_no_periodic_tick(self):
        c=await self.client();p=self.player(c)
        self.assertEqual(health(await c.until('update_health')),(20.,20,5.))
        body=await c.until('entity_update_attributes');r=PacketReader(body)
        self.assertEqual((r.read_varint(),r.read_varint(),r.read_varint(),r.read_double(),r.read_varint()),(p.entity_id,1,19,20.,0))
        before=self.vitals.get(p).revision;tasks={t for t in asyncio.all_tasks() if not t.done()}
        await asyncio.sleep(.06)
        self.assertEqual(self.vitals.get(p).revision,before);self.assertFalse(self.vitals._jobs)
        self.assertEqual({t for t in asyncio.all_tasks() if not t.done()},tasks)
    async def test_damage_immunity_window_differential_and_heal(self):
        c=await self.client();p=self.player(c)
        self.assertTrue(await self.vitals.damage(p,5));self.assertEqual(self.vitals.get(p).health,15)
        self.assertFalse(await self.vitals.damage(p,3));self.assertEqual(self.vitals.get(p).health,15)
        self.assertTrue(await self.vitals.damage(p,8));self.assertEqual(self.vitals.get(p).health,12)
        self.clock.advance(.51);self.assertTrue(await self.vitals.damage(p,8));self.assertEqual(self.vitals.get(p).health,4)
        self.assertTrue(await self.vitals.heal(p,100));self.assertEqual(self.vitals.get(p).health,20)
    async def test_creative_spectator_and_explicit_invulnerability(self):
        for name in ('Creative','Spec'):
            c=await self.client(name);p=self.player(c)
            self.assertFalse(await self.vitals.damage(p,4))
            self.assertTrue(await self.vitals.damage(p,4,bypass_immunity=True))
        c=await self.client();p=self.player(c);self.vitals.get(p).invulnerable=True
        self.assertFalse(await self.vitals.damage(p,4))
    async def test_damage_and_heal_cancel_reentrant_and_stale_callback(self):
        c=await self.client();p=self.player(c)
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.vitals.damage(p,3));remove()
        self.assertTrue(await self.vitals.damage(p,5));self.clock.advance(1)
        async def mutate(e):
            self.assertFalse(await self.vitals.damage(p,9))
            await asyncio.sleep(0);await self.vitals.heal(p,1)
        remove=self.server.events.on(PlayerDamageEvent,mutate)
        self.assertFalse(await self.vitals.damage(p,3));self.assertEqual(self.vitals.get(p).health,16);remove()
        remove=self.server.events.on(PlayerHealEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.vitals.heal(p,4));remove()
        async def nested(e):self.assertFalse(await self.vitals.heal(p,10))
        self.server.events.on(PlayerHealEvent,nested)
        self.assertTrue(await self.vitals.heal(p,1));self.assertEqual(self.vitals.get(p).health,17)
    async def test_health_food_experience_api_validation(self):
        c=await self.client();p=self.player(c)
        for bad in (math.nan,math.inf,-1,1000001):
            with self.assertRaises(ValueError):await self.vitals.damage(p,bad)
        with self.assertRaises(ValueError):await self.vitals.set_food(p,10,11.)
        with self.assertRaises(ValueError):await self.vitals.set_max_health(p,0.)
        with self.assertRaises(ValueError):await self.vitals.set_experience(p,.2,-1)
        self.assertTrue(await self.vitals.set_max_health(p,40,fill=True))
        self.assertTrue(await self.vitals.set_food(p,7,3.))
        self.assertTrue(await self.vitals.set_experience(p,.5,8,100))
        self.assertEqual((self.vitals.get(p).health,self.vitals.get(p).food,self.vitals.get(p).experience),(40,7,100))
    async def test_melee_attack_uses_separate_packet_and_source_entity_plus_one(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b);start=len(b.packets)
        await a.send(wire.Attack.ID,PacketWriter().write_varint(q.entity_id).getvalue());await a.barrier()
        body=await b.until('damage_event',start=start);r=PacketReader(body)
        self.assertEqual((r.read_varint(),r.read_varint(),r.read_varint(),r.read_varint(),r.read_bool()),(q.entity_id,34,p.entity_id+1,p.entity_id+1,False))
        self.assertEqual(self.vitals.get(q).health,19.)
        self.assertEqual(health(await b.until('update_health',start=start))[0],19.)
        await b.until('entity_velocity',start=start)
        self.assertEqual(combat_packets(b),['enter'])
        self.assertEqual(combat_packets(a),[])
        self.assertTrue(self.vitals.get(q).in_combat)
        self.clock.advance(16)
        queue=self.vitals._combat_queue
        queue.wake.set()
        await asyncio.wait_for(queue.worker,2)
        self.assertIsNone(queue.worker)
        await a.barrier();await b.barrier()
        self.assertEqual(combat_packets(b),['enter',320])
        self.assertEqual(combat_packets(a),[])

    async def test_combat_checks_strict_timeout_and_extends_on_environmental_damage(self):
        self.vitals._auto_combat=False
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        self.clock.advance(.75)
        self.assertTrue(await self.vitals.damage(p,1,attacker=q))
        queue=self.vitals._combat_queue
        self.assertIsNone(queue.worker)
        self.clock.advance(15)
        self.assertTrue(await self.vitals.damage(p,1))
        self.assertEqual(len(queue.heap),1)
        self.clock.advance(.25)
        await self.vitals.tick_combat()
        self.assertTrue(self.vitals.get(p).in_combat)
        self.clock.advance(14.95)
        self.assertEqual(await self.vitals.tick_combat(),0)
        self.clock.advance(.05)
        self.assertEqual(await self.vitals.tick_combat(),1)
        await a.barrier()
        self.assertEqual(combat_packets(a),['enter',605])
        self.assertFalse(self.vitals.get(p).in_combat)
        self.assertFalse(queue.slots)

    async def test_combat_new_hit_after_301_ticks_ends_previous_before_reentry(self):
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        for _ in range(2):
            self.assertTrue(await self.vitals.damage(p,1,attacker=q))
            self.clock.advance(15.05)
        self.assertTrue(await self.vitals.damage(p,1))
        await a.barrier()
        self.assertEqual(combat_packets(a),['enter',301,'enter',301])
        self.assertFalse(self.vitals.get(p).in_combat)
        self.assertFalse(self.vitals._combat_queue.pending)

    async def test_combat_ignores_cancelled_immune_absorbed_and_nonliving_sources(self):
        from types import SimpleNamespace
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.vitals.damage(p,2,attacker=q))
        remove()
        self.assertTrue(await self.vitals.damage(p,1))
        self.assertFalse(await self.vitals.damage(p,1,attacker=q))
        self.clock.advance(1)
        projectile=SimpleNamespace(instance=self.world,entity_id=999,position=q.position,can_interact=True)
        self.assertTrue(await self.vitals.damage(p,1,attacker=projectile))
        self.clock.advance(1)
        await self.vitals.set_absorption(p,2.)
        self.assertTrue(await self.vitals.damage(p,2,attacker=q))
        await a.barrier()
        self.assertEqual(combat_packets(a),[])
        self.assertIsNone(self.vitals._combat_queue)
        self.clock.advance(1)
        self.assertTrue(await self.vitals.damage(p,1,attacker=q,direct=projectile))
        await a.barrier()
        self.assertEqual(combat_packets(a),['enter'])

    async def test_totem_replaces_effects_in_one_commit_without_named_effect_service(self):
        from mcserver.modules.effects import StatusEffectsModule
        self.creative.inventory.game_modes=frozenset((0,1))
        self.provider.provide('inventory',self.creative.inventory)
        effects=StatusEffectsModule(self.vitals,max_effects=3,auto_tick=False)
        self.server.install(effects)
        c=await self.client();p=self.player(c)
        inv=self.creative.inventories[p]
        inv.slots[36+inv.selected]=self.creative.item('totem_of_undying')
        inv.slots[45]=self.creative.item('totem_of_undying')
        await effects.apply(p,'poison',0,100)
        changes=[]
        effects.observe_commits(changes.append)
        self.assertTrue(await self.vitals.damage(p,25))
        await c.barrier()
        self.assertEqual(changes,[p])
        self.assertIsNone(inv.held)
        self.assertIsNotNone(inv.slots[45])
        self.assertEqual(effects.level(p,'poison'),0)
        for name,level,seconds in (('regeneration',2,45),('absorption',2,5),('fire_resistance',1,40)):
            self.assertEqual(effects.level(p,name),level)
            self.assertAlmostEqual(effects.get(p,name).expires-self.clock(),seconds)
        self.assertEqual((self.vitals.get(p).health,self.vitals.get(p).absorption),(1.,8.))

    async def test_totem_saves_without_partial_replacement_when_effect_store_full(self):
        from mcserver.modules.effects import StatusEffectsModule
        self.creative.inventory.game_modes=frozenset((0,1))
        self.provider.provide('inventory',self.creative.inventory)
        effects=StatusEffectsModule(self.vitals,max_effects=2,auto_tick=False)
        self.server.install(effects).provide('effects',effects)
        c=await self.client();p=self.player(c)
        inv=self.creative.inventories[p]
        inv.slots[45]=self.creative.item('totem_of_undying')
        await effects.apply(p,'night_vision',0,-1)
        self.assertTrue(await self.vitals.damage(p,25))
        await c.barrier()
        self.assertIsNone(inv.slots[45])
        self.assertEqual(self.vitals.get(p).health,1.)
        self.assertEqual(effects.level(p,'night_vision'),1)
        self.assertEqual((effects._used,effects._reserved,effects._prepared),(1,0,0))
        self.assertFalse(self.vitals.get(p).busy)

    async def test_combat_mob_totem_death_and_respawn(self):
        from mcserver.modules.entities import LivingEntitiesModule
        entities=LivingEntitiesModule(auto_tick=False,clock=self.clock)
        self.server.install(entities)
        self.creative.inventory.game_modes=frozenset((0,1))
        self.provider.provide('inventory',self.creative.inventory)
        mob=entities.create(self.world,'zombie',(2.5,64.,.5))
        c=await self.client();p=self.player(c)
        inv=self.creative.inventories[p]
        inv.slots[45]=self.creative.item('totem_of_undying')
        self.assertTrue(await self.vitals.damage(p,25,attacker=mob))
        self.assertIsNone(inv.slots[45])
        self.assertTrue(self.vitals.get(p).in_combat)
        self.clock.advance(1.25)
        await self.kill(c);await c.barrier()
        self.assertEqual(combat_packets(c),['enter','death',25])
        self.assertFalse(self.vitals._combat_queue.slots)
        start=len(c.packets)
        self.assertTrue(await self.vitals.respawn(p))
        await self.load_respawn(c,start)
        self.assertFalse(self.vitals.get(p).in_combat)
        self.assertTrue(await self.vitals.damage(p,25,attacker=mob))
        await c.barrier()
        self.assertEqual(combat_packets(c),['enter','death',25,'enter','death',0])
        self.assertFalse(self.vitals._combat_queue.slots)

    async def test_combat_cancel_after_entry_write_can_resync_without_duplicate(self):
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        entered=asyncio.Event()
        original=type(p.connection).send_packets
        async def send(connection,packets,*,on_written=None):
            await original(connection,packets,on_written=on_written)
            if connection is p.connection and on_written:
                entered.set()
                await asyncio.Event().wait()
        with patch.object(type(p.connection),'send_packets',send):
            task=asyncio.create_task(self.vitals.damage(p,25,attacker=q))
            await asyncio.wait_for(entered.wait(),2)
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        self.assertTrue(await self.vitals.sync(p))
        await a.barrier()
        self.assertEqual(combat_packets(a),['enter','death',0])
        self.assertIsNone(self.vitals._combat_queue)

    async def test_combat_disconnect_and_uninstall_clear_deadlines(self):
        a=await self.client();b=await self.client('Beta')
        p,q=self.player(a),self.player(b)
        for victim,source in ((p,q),(q,p)):
            self.assertTrue(await self.vitals.damage(victim,1,attacker=source))
        queue=self.vitals._combat_queue
        self.assertIsNotNone(queue.worker)
        left=asyncio.Event()
        self.server.events.on(PlayerLeaveEvent,lambda e:left.set() if e.player is q else None)
        await b.close();await asyncio.wait_for(left.wait(),2)
        self.assertEqual(set(queue.pending),{p.entity_id})
        self.clock.advance(1.5)
        await self.handle.aclose();await a.barrier()
        self.assertEqual(combat_packets(a),['enter',30])
        self.assertFalse(queue.slots)
        self.assertIsNone(queue.worker)

    async def test_melee_reach_wall_instance_and_ack_guards(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        self.world.set_block(1,65,0,1)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20)
        self.world.set_block(1,65,0,0)
        await q.teleport(10.,64.,.5);self.assertFalse(await self.combat.attack(p,q))
        q._handler.x=2.5;q._handler.tracker.center=(100,100)
        self.assertFalse(await self.combat.attack(p,q))
        other=self.server.create_instance('arena');q._handler.instance=other
        self.assertFalse(await self.combat.attack(p,q));q._handler.instance=self.world
    async def test_common_weapon_armor_stats_and_charge(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        ids=json.loads((Path(__file__).parent/'data/vitals_wire.json').read_text(encoding='utf-8'))['combat_item_ids']
        equipment={p:(ItemStack(ids['iron_sword']),)+(None,)*5,q:(None,)*6}
        self.combat.equipment=lambda player:equipment.get(player,(None,)*6)
        await self.server.events.emit(PlayerEquipmentEvent(p,equipment[p]))
        self.clock.advance(1)
        damage,speed,minimum,special=self.combat.weapon(ids['iron_sword'])
        self.assertEqual(damage,6.);self.assertAlmostEqual(speed,1.6,places=5);self.assertFalse(special)
        self.assertTrue(await self.combat.attack(p,q));self.assertAlmostEqual(self.vitals.get(q).health,14.)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,14.)
        self.clock.advance(1)
        equipment[q]=(None,None,ItemStack(ids['diamond_boots']),ItemStack(ids['diamond_leggings']),ItemStack(ids['diamond_chestplate']),ItemStack(ids['diamond_helmet']))
        self.assertEqual(self.combat.armor(equipment[q]),(20.,8.))
        before=self.vitals.get(q).health;self.assertTrue(await self.combat.attack(p,q))
        self.assertLess(before-self.vitals.get(q).health,2.)
        equipment[q]=(ItemStack(ids['diamond_helmet']),)+(None,)*5
        self.assertEqual(self.combat.armor(equipment[q]),(0.,0.))
    async def test_attack_hook_cancel_stale_equipment_and_reentry(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        remove=self.server.events.on(PlayerAttackEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.combat.attack(p,q));remove()
        async def nested(e):
            self.assertFalse(await self.combat.attack(p,q))
            await asyncio.sleep(0);await q.teleport(20.,64.,.5)
        self.server.events.on(PlayerAttackEvent,nested)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20.)
    async def test_death_freezes_inputs_before_later_creative_handler(self):
        c=await self.client('Creative');p=self.player(c);inv=self.creative.inventories[p]
        await self.kill(c);before=p.position;held=inv.held
        await c.send(SetPlayerPositionAndRotation.ID,struct.pack('>dddffB',5.,64.,.5,0.,0.,1))
        w=PacketWriter().write_varint(0);write_position(w,(2,63,0));w.write_byte(1).write_varint(99)
        start=len(c.packets);await c.send(PlayerDigging.ID,w.getvalue());await c.until('acknowledge_player_digging',start=start)
        await c.send(SetCreativeSlot.ID,PacketWriter().write_short(36).write_varint(1).write_varint(2).write_varint(0).write_varint(0).getvalue())
        await c.barrier()
        self.assertEqual(p.position,before);self.assertEqual(self.world.get_block(2,63,0),1);self.assertEqual(inv.held,held)
        self.assertFalse(await self.vitals.heal(p,20))
    async def test_death_closes_menu_preserves_inventory_and_blocks_pickup(self):
        c=await self.client('Creative');p=self.player(c);inv=self.creative.inventories[p]
        menu=self.containers.create(1);await self.containers.set_item(menu,0,ItemStack(2,7))
        self.assertTrue(await self.containers.open(p,menu));inv.cursor=ItemStack(1,3)
        await self.kill(c);await c.until('close_window')
        self.assertNotIn(p,self.containers._sessions);self.assertIsNone(inv.cursor);self.assertEqual(menu.get_item(0),ItemStack(2,7))
        item=await self.items.spawn(self.world,ItemStack(2),p.position,pickup_delay=0)
        await c.until('spawn_entity');self.assertFalse(await self.items.pickup(p,item));self.assertTrue(item.alive)
    async def test_respawn_full_chunk_reset_health_attributes_and_persistent_xp(self):
        c=await self.client();p=self.player(c)
        await self.vitals.set_max_health(p,40,fill=True);await self.vitals.set_food(p,3,2.);await self.vitals.set_experience(p,.5,8,100)
        await self.kill(c);start=len(c.packets)
        def location(e):e.position=(5.5,64.,-.5);e.rotation=(90.,0.)
        self.server.events.on(PlayerRespawnEvent,location)
        await c.send(wire.ClientCommand.ID,b'\0');result=await self.load_respawn(c,start)
        self.assertEqual(result['death'],('minecraft:overworld',(0,64,0)));self.assertEqual(result['copy'],3)
        state=self.vitals.get(p);self.assertFalse(state.dead);self.assertFalse(state.respawning)
        self.assertEqual((state.health,state.food,state.saturation,state.experience),(40,20,5.,100))
        self.assertEqual(p.position,(5.5,64.,-.5));self.assertEqual(p.rotation,(90.,0.));self.assertTrue(p.has_chunk(0,0))
        self.assertIn((40.,20,5.),[health(body) for name,body in c.packets[start:] if name=='update_health'])
    async def test_respawn_waits_old_batch_ack_and_new_batch_waits_its_own_ack(self):
        c=await self.client(load=False);first=await self.next_batch(c);self.assertEqual(first,8);await c.barrier()
        p=self.player(c);await self.kill(c);start=len(c.packets)
        await c.send(wire.ClientCommand.ID,b'\0');await c.barrier()
        self.assertTrue(self.vitals.get(p).respawning);self.assertTrue(p._handler._chunk_reload)
        self.assertFalse(any(name=='respawn' for name,_ in c.packets[start:]))
        await c.ack();await c.until('respawn',start=start)
        self.assertEqual(await self.next_batch(c),8);self.assertFalse(p.has_chunk(0,0))
        self.assertTrue(p._handler._awaiting_batch)
        await c.ack();chunks,_,_=await c.load(17);self.assertEqual(len(chunks),17);await c.barrier()
        self.assertTrue(p.has_chunk(0,0));self.assertFalse(self.vitals._jobs)
    async def test_cancel_duplicate_and_repeated_respawn_requests(self):
        c=await self.client();p=self.player(c);await self.kill(c)
        remove=self.server.events.on(PlayerRespawnEvent,lambda e:setattr(e,'cancelled',True))
        self.assertTrue(await self.vitals.respawn(p));self.assertFalse(await self.vitals.respawn(p))
        await asyncio.gather(*tuple(self.vitals._jobs.values()))
        self.assertTrue(self.vitals.get(p).dead);self.assertFalse(self.vitals.get(p).respawning);remove()
        for _ in range(3):
            start=len(c.packets);self.assertTrue(await self.vitals.respawn(p));await self.load_respawn(c,start)
            self.assertFalse(self.vitals._jobs);self.assertFalse(self.vitals.get(p).dead)
            await self.kill(c)
    async def test_respawn_resends_other_players_and_items_and_replaces_remote_body(self):
        a=await self.client('CreativeA');b=await self.client('CreativeB');p,q=self.player(a),self.player(b)
        item=await self.items.spawn(self.world,ItemStack(2,3),(4.5,64.,.5),pickup_delay=20)
        await a.until('spawn_entity',lambda body:PacketReader(body).read_varint()==item.entity_id)
        await self.kill(a);start_a=len(a.packets);start_b=len(b.packets)
        await a.send(wire.ClientCommand.ID,b'\0');await self.load_respawn(a,start_a);await b.barrier()
        identities=[PacketReader(body).read_varint() for name,body in a.packets[start_a:] if name=='spawn_entity']
        self.assertIn(q.entity_id,identities);self.assertIn(item.entity_id,identities)
        self.assertTrue(any(name=='entity_destroy' for name,_ in b.packets[start_b:]))
        self.assertEqual(sum(name=='spawn_entity' and PacketReader(body).read_varint()==p.entity_id for name,body in b.packets[start_b:]),1)
    async def test_damage_metadata_and_animations_reach_only_spawned_same_instance_viewers(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        other=self.server.create_instance('other');self.server.events.on(PlayerLoginEvent,lambda e:setattr(e,'instance',other) if e.player.username=='Other' else None)
        c=await self.client('Other');start_b=len(b.packets);start_c=len(c.packets)
        await self.vitals.damage(p,4,attacker=q);await b.barrier();await c.barrier()
        self.assertTrue(any(name=='damage_event' for name,_ in b.packets[start_b:]))
        self.assertTrue(any(name=='entity_metadata' and metadata(body)[0]==p.entity_id and metadata(body)[1].get(9)==16. for name,body in b.packets[start_b:]))
        self.assertFalse(any(name in ('damage_event','hurt_animation','entity_metadata') and PacketReader(body).read_varint()==p.entity_id for name,body in c.packets[start_c:]))
    async def test_uninstall_during_damage_hook_cannot_commit_and_cleans_child(self):
        c=await self.client();p=self.player(c)
        async def remove(e):await self.handle.aclose()
        self.server.events.on(PlayerDamageEvent,remove)
        self.assertFalse(await self.vitals.damage(p,4));self.assertFalse(self.vitals._states)
        self.assertFalse(self.combat._active);self.assertFalse(self.vitals._context._async_cleanups)
        self.assertFalse(p.connection.closing)
    async def test_disconnect_during_waiting_respawn_releases_job_and_health(self):
        c=await self.client(load=False);await self.next_batch(c);await c.barrier();p=self.player(c)
        await self.kill(c);await c.send(wire.ClientCommand.ID,b'\0');await c.barrier()
        self.assertTrue(self.vitals._jobs)
        left=asyncio.Event();self.server.events.on(PlayerLeaveEvent,lambda e:left.set() if e.player is p else None)
        await c.close();await asyncio.wait_for(left.wait(),2)
        self.assertNotIn(p,self.vitals._states);self.assertFalse(self.vitals._jobs)

    async def test_death_during_block_hook_prevents_late_world_commit(self):
        c=await self.client('Creative');p=self.player(c)
        async def die(e):await self.vitals.damage(p,1000,bypass_immunity=True)
        self.server.events.on(BlockInteractEvent,die)
        self.assertFalse(await self.creative.edit(p,(2,64,0),1))
        self.assertEqual(self.world.get_block(2,64,0),0);self.assertFalse(self.items.reserved_count)

    async def test_death_during_inventory_hook_prevents_late_slot_commit(self):
        c=await self.client('Creative');p=self.player(c);old=self.creative.inventories[p].held
        async def die(e):
            if isinstance(e.packet,SetCreativeSlot):await self.vitals.damage(p,1000,bypass_immunity=True)
        self.server.events.on(InventoryPacketEvent,die)
        await c.send(SetCreativeSlot.ID,PacketWriter().write_short(36).write_varint(4).write_varint(2).write_varint(0).write_varint(0).getvalue())
        await c.until('death_combat_event');await c.barrier()
        self.assertEqual(self.creative.inventories[p].held,old)

    async def test_death_during_drop_hook_aborts_reserved_entity(self):
        c=await self.client('Creative');p=self.player(c);old=self.creative.inventories[p].held
        async def die(e):await self.vitals.damage(p,1000,bypass_immunity=True)
        self.server.events.on(ItemDropEvent,die)
        w=PacketWriter().write_varint(4);write_position(w,(0,0,0));w.write_byte(0).write_varint(1)
        await c.send(PlayerDigging.ID,w.getvalue());await c.until('acknowledge_player_digging');await c.barrier()
        self.assertEqual(self.creative.inventories[p].held,old);self.assertFalse(self.items.items);self.assertFalse(self.items.reserved_count)

    async def test_death_during_pickup_hook_preserves_source_stack(self):
        c=await self.client('Creative');p=self.player(c)
        item=await self.items.spawn(self.world,ItemStack(2,7),p.position,pickup_delay=.1);self.clock.advance(.2)
        async def die(e):await self.vitals.damage(p,1000,bypass_immunity=True)
        self.server.events.on(ItemPickupEvent,die)
        self.assertFalse(await self.items.pickup(p,item));self.assertTrue(item.alive);self.assertEqual(item.stack,ItemStack(2,7))

    async def test_damage_hook_moving_target_out_of_melee_range_cancels_commit(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        async def move(e):await q.teleport(20.,64.,.5)
        self.server.events.on(PlayerDamageEvent,move)
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20.)

    async def test_remove_during_health_publication_stops_old_damage_packets(self):
        c=await self.client();p=self.player(c);start=len(c.packets)
        async def remove(e):await self.handle.aclose()
        self.server.events.on(PlayerVitalsEvent,remove)
        self.assertTrue(await self.vitals.damage(p,4));await c.barrier()
        self.assertFalse(any(name=='damage_event' for name,_ in c.packets[start:]))
        self.assertFalse(hasattr(self.server,'_action_guards'));self.assertFalse(self.combat._active)

    async def test_slow_damage_viewer_is_closed_without_blocking_healthy_actor(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        self.vitals.write_timeout=.02
        async def stall():await asyncio.Event().wait()
        with patch.object(q.connection.writer,'drain',stall):
            self.assertTrue(await asyncio.wait_for(self.vitals.damage(p,4),1))
        self.assertTrue(q.connection.closing);self.assertFalse(p.connection.closing)
        self.assertEqual(self.vitals.get(p).health,16.)

    async def test_uninstall_with_pending_respawn_releases_job_and_closes_incomplete_client(self):
        c=await self.client(load=False);await self.next_batch(c);await c.barrier();p=self.player(c)
        await self.kill(c);await c.send(wire.ClientCommand.ID,b'\0');await c.barrier()
        self.assertTrue(self.vitals._jobs)
        await asyncio.wait_for(self.handle.aclose(),2)
        self.assertFalse(self.vitals._jobs);self.assertFalse(self.vitals._states);self.assertTrue(p.connection.closing)

    async def test_special_weapon_is_rejected_without_resetting_health(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        ids=json.loads((Path(__file__).parent/'data/vitals_wire.json').read_text(encoding='utf-8'))['combat_item_ids']
        self.combat.equipment=lambda player:(ItemStack(ids['wooden_spear']),)+(None,)*5
        self.assertTrue(self.combat.weapon(ids['wooden_spear'])[3])
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20.)

    async def test_crouching_uses_lower_eye_for_collision_ray(self):
        a=await self.client();b=await self.client('Beta');p,q=self.player(a),self.player(b)
        slab=self.creative.rules.data.by_name['oak_slab'].state(type='bottom',waterlogged=False)
        self.world.set_block(1,65,0,slab)
        self.assertTrue(self.combat._reachable(p,q))
        await a.send(PlayerInput.ID,b'\x20');await a.barrier()
        self.assertFalse(await self.combat.attack(p,q));self.assertEqual(self.vitals.get(q).health,20.)

    async def test_death_during_move_hook_prevents_late_position_commit(self):
        c=await self.client();p=self.player(c);before=p.position
        async def die(e):await self.vitals.damage(p,1000,bypass_immunity=True)
        self.server.events.on(PlayerMoveEvent,die)
        await c.send(SetPlayerPositionAndRotation.ID,struct.pack('>dddffB',5.,64.,.5,0.,0.,1))
        await c.until('death_combat_event');await c.barrier()
        self.assertEqual(p.position,before)

    async def test_respawned_callback_cannot_accumulate_overlapping_jobs(self):
        c=await self.client();p=self.player(c);await self.kill(c)
        entered=asyncio.Event();release=asyncio.Event()
        async def die_again(e):
            await self.vitals.damage(p,1000,bypass_immunity=True)
            self.assertFalse(await self.vitals.respawn(p))
            entered.set();await release.wait()
        remove=self.server.events.on(PlayerRespawnedEvent,die_again)
        start=len(c.packets);self.assertTrue(await self.vitals.respawn(p))
        await c.until('respawn',start=start);await c.load();await asyncio.wait_for(entered.wait(),2)
        await c.send(wire.ClientCommand.ID,b'\0');await c.barrier()
        self.assertEqual(len(self.vitals._jobs),1)
        self.assertEqual(sum(t.get_name().startswith('respawn-') and not t.done() for t in asyncio.all_tasks()),1)
        release.set();await asyncio.gather(*tuple(self.vitals._jobs.values()));remove()
        start=len(c.packets);self.assertTrue(await self.vitals.respawn(p));await self.load_respawn(c,start)

    async def test_cancelled_death_publish_keeps_policy_event_and_can_resync_then_respawn(self):
        c=await self.client();p=self.player(c);deaths=[]
        self.server.events.on(PlayerDeathEvent,lambda e:deaths.append(e.player))
        original=type(p.connection).send;entered=asyncio.Event()
        async def send(connection,packet):
            await original(connection,packet)
            if connection is p.connection and isinstance(packet,wire.UpdateHealth) and not packet.health:
                entered.set();await asyncio.Event().wait()
        with patch.object(type(p.connection),'send',send):
            task=asyncio.create_task(self.vitals.damage(p,1000,bypass_immunity=True))
            await asyncio.wait_for(entered.wait(),2);task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(deaths,[p]);self.assertTrue(self.vitals.get(p).dead);self.assertFalse(self.vitals.get(p).busy)
        self.assertTrue(await self.vitals.sync(p));await c.until('death_combat_event')
        start=len(c.packets);await c.send(wire.ClientCommand.ID,b'\0');await self.load_respawn(c,start)
        self.assertFalse(self.vitals.get(p).dead);self.assertEqual(len(deaths),1)
