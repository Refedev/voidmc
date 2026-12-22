import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from mcserver import (Server,ServerConfig,PlatformGenerator,PlayerJoinEvent,PlayerLeaveEvent,
    PlayerViewEvent,PlayerWorldResetEvent,PacketReceiveEvent,CommandEvent,EntityDamageEvent,EntityDeathEvent)
from mcserver.connection import Connection
from mcserver.interaction_data import interaction_data
from mcserver.handlers.login import offline_uuid
from mcserver.modules.entities import LivingEntitiesModule,living_entity_types
from mcserver.modules.entity_commands import EntityCommandsModule,create_demo_target
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.combat import PlayerCombatModule
from mcserver.protocol.state import State
from mcserver.protocol.packets.vitals import Attack
from mcserver.protocol.packets.entities import SpawnEntity,RemoveEntities,EntityMetadata
from mcserver.protocol.buffer import PacketWriter,PacketReader
from test_survival import Clock,Writer
from test_visibility import RecordingClient,parse_spawn


def entity_health(body):
    reader=PacketReader(body);identity=reader.read_varint();values={}
    while True:
        key=reader.read_ubyte()
        if key==255:break
        kind=reader.read_varint()
        if kind==3:value=reader.read_float()
        elif kind==8:value=reader.read_bool()
        elif kind==20:value=reader.read_varint()
        else:raise AssertionError('unexpected living entity metadata')
        values[key]=value
    if reader.remaining():raise AssertionError('metadata tail')
    return identity,values


class EntityStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0)
        self.other=self.server.create_instance('other')
        self.clock=Clock();self.module=LivingEntitiesModule(auto_tick=False,clock=self.clock,max_entities=8,max_visible=4)
        self.handle=self.server.install(self.module);self.players=[]
    async def asyncTearDown(self):await self.server.shutdown()
    async def player(self,name='Alpha',world=None,ack=True):
        connection=Connection(self.server,asyncio.StreamReader(),Writer());connection.set_state(State.PLAY)
        connection.username=name;connection.uuid=offline_uuid(name);connection.entity_id=self.server.next_entity_id()
        handler=connection.play;handler.instance=world or self.world;handler.joined=True
        handler.x,handler.y,handler.z=.5,64.,.5;handler.player.game_mode=0
        handler.tracker.update(0,0,2)
        if ack:handler._confirmed_center=(0,0);handler._confirmed_radius=2
        player=handler.player;handler.instance.players.add(player);self.players.append(player)
        await self.server.events.emit(PlayerJoinEvent(player));return player
    def create(self,pos=(2.5,64.,.5),kind='zombie',**kwargs):return self.module.create(self.world,kind,pos,**kwargs)

    async def test_body_lookup_checks_neighbour_cells_and_live_dimensions_only(self):
        from mcserver.world.item_physics import ItemPhysics
        from mcserver.modules.entities import baby_entity_types, _max_body_radius
        self.assertLessEqual(max(b.width for b, _ in baby_entity_types().values()), 2 * _max_body_radius())
        dragon = self.create((-23., 64., 16.5), 'ender_dragon')
        body = (-15.9, 64., 15.2, -15.1, 65., 15.8)
        self.assertTrue(self.module._intersects_body(self.world, body))
        self.assertFalse(self.module._intersects_body(self.other, body))
        await self.module.move(dragon, (1000., 64., 1000.))
        self.assertFalse(self.module._intersects_body(self.world, body))
        pig = self.create((-16.1, 64., 15.5), 'pig', baby=True)
        for baby in (True, False):
            if not baby:
                await self.module.set_baby(pig, False)
            x, y, z = pig.position
            r = pig.width / 2
            bounds = (x-r, y, z-r, x+r, y+pig.height, z+r)
            for delta in (-1e-6, -1e-10, 0., 1e-6):
                probe = (x+r+delta, y, z, x+2., y+1., z+1.)
                self.assertEqual(self.module._intersects_body(self.world, probe),
                                 ItemPhysics.overlaps(probe, bounds))
            self.assertFalse(self.module._intersects_body(self.world, (x,y+pig.height,z,x+1,y+3,z+1)))
        await self.module.damage(pig, 100.)
        self.assertTrue(pig.dead)
        self.assertFalse(self.module._intersects_body(self.world, bounds))

    async def test_body_lookup_does_not_visit_distant_entities(self):
        class DistantCell(set):
            def __iter__(self):
                raise AssertionError("distant cell scanned")
        class LocalOnly(dict):
            def values(self):
                raise AssertionError("all entities scanned")
        distant = self.create((128., 64., 128.))
        cell = self.module._cell(distant)
        with patch.dict(self.module._cells, {cell: DistantCell({distant.entity_id})}), \
             patch.object(self.module, '_entities', LocalOnly(self.module._entities)):
            self.assertFalse(self.module._intersects_body(self.world, (0., 64., 0., 1., 65., 1.)))

    async def test_target_registry_only_contains_exact_living_types(self):
        types=living_entity_types();self.assertEqual(len(types),91)
        data=json.loads((Path(__file__).parents[1]/'mcserver/data/living_entities.json').read_text())
        self.assertEqual(data['sha256'],'e65d88a15fac5fc090cb2555c8cddaa80d9daf8c554d252680cec60a1d6eefc3')
        self.assertEqual(types['zombie'].width,.6);self.assertEqual(types['zombie'].height,1.95)
        for name in ('player','item','falling_block','does_not_exist'):
            with self.assertRaises(ValueError):self.create(kind=name)
        with self.assertRaises(ValueError):self.create(pos=(0.,float('nan'),0.))
        with self.assertRaises(ValueError):self.create(max_health=0)
        with self.assertRaises(ValueError):self.module.create(Server().create_instance('foreign'),'zombie',(0.,64.,0.))
    async def test_canonical_identity_budget_and_no_idle_worker(self):
        before=set(asyncio.all_tasks());entities=[self.create((i+.5,64.,.5)) for i in range(8)]
        self.assertEqual(len({e.entity_id for e in entities}),8);self.assertEqual(len({e.uuid for e in entities}),8)
        with self.assertRaises(MemoryError):self.create()
        self.assertIsNone(self.module._worker);self.assertEqual(before,set(asyncio.all_tasks()))
        await self.module.remove(entities[0]);self.assertFalse(entities[0].alive);self.create()
        self.assertEqual(len(self.module.entities),8)
        await self.module.clear();self.assertFalse(self.module._cells);self.assertFalse(self.module._watchers)
    async def test_spawn_waits_for_ack_and_is_instance_local(self):
        target=self.create();alpha=await self.player(ack=False);beta=await self.player('Beta',self.other)
        self.assertFalse(self.module.visible_to(alpha,target));self.assertFalse(self.module.visible_to(beta,target))
        handler=alpha._handler;handler._confirmed_center=(0,0);handler._confirmed_radius=2
        await self.server.events.emit(PlayerViewEvent(alpha))
        self.assertTrue(self.module.visible_to(alpha,target));self.assertFalse(self.module.visible_to(beta,target))
        old=alpha.connection.packets_out;await self.module.refresh();self.assertEqual(old,alpha.connection.packets_out)
    async def test_bounded_view_and_distance_reselection(self):
        self.module.max_visible=1;near=self.create();far=self.create((5.,64.,0.));player=await self.player()
        self.assertTrue(self.module.visible_to(player,near));self.assertFalse(self.module.visible_to(player,far))
        await self.module.move(near,(20.,64.,0.));self.assertFalse(self.module.visible_to(player,near))
        self.assertTrue(self.module.visible_to(player,far));self.assertEqual(len(self.module._viewers[player].seen),1)
    async def test_health_immunity_differential_and_deadline_removal(self):
        entity=self.create();self.assertTrue(await self.module.damage(entity,5));self.assertEqual(entity.health,15.)
        self.assertFalse(await self.module.damage(entity,3));self.assertEqual(entity.health,15.)
        self.assertTrue(await self.module.damage(entity,8));self.assertEqual(entity.health,12.)
        self.clock.advance(.51);self.assertTrue(await self.module.damage(entity,100));self.assertTrue(entity.dead)
        self.assertFalse(await self.module.heal(entity,20));self.assertFalse(await self.module.damage(entity,2))
        self.clock.advance(.9);await self.module.tick();self.assertTrue(entity.alive)
        self.clock.advance(.11);await self.module.tick();self.assertFalse(entity.alive)
        self.assertFalse(self.module._deadlines);self.assertFalse(self.module._cells);self.assertFalse(self.module._watchers)
    async def test_cancelled_reentrant_stale_and_invalid_damage_hook(self):
        entity=self.create()
        remove=self.server.events.on(EntityDamageEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.module.damage(entity,4));remove();self.assertEqual(entity.health,20.)
        async def move(event):
            self.assertFalse(await self.module.damage(entity,6))
            await self.module.move(entity,(3.,64.,.5))
        remove=self.server.events.on(EntityDamageEvent,move)
        self.assertFalse(await self.module.damage(entity,4));remove();self.assertEqual(entity.health,20.)
        remove=self.server.events.on(EntityDamageEvent,lambda e:setattr(e,'amount',float('nan')))
        with self.assertRaises(ValueError):await self.module.damage(entity,4)
        remove();self.assertFalse(entity._busy)
        self.assertTrue(await self.module.damage(entity,4));self.assertTrue(await self.module.heal(entity,100))
        self.assertEqual(entity.health,20.)
    async def test_death_is_committed_before_cancelled_publication(self):
        entity=self.create();deaths=[]
        self.server.events.on(EntityDeathEvent,lambda e:deaths.append((e.entity,e.entity.dead)))
        async def cancel(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.module,'_publish',cancel):
            with self.assertRaises(asyncio.CancelledError):await self.module.damage(entity,100)
        self.assertEqual(deaths,[(entity,True)]);self.assertIn(entity,self.module._deadlines)
        self.assertFalse(entity._busy);self.clock.advance(2);await self.module.tick();self.assertFalse(entity.alive)
    async def test_uninstall_during_damage_prevents_late_commit(self):
        entity=self.create()
        self.server.events.on(EntityDamageEvent,lambda e:self.handle.aclose())
        self.assertFalse(await self.module.damage(entity,4));self.assertEqual(entity.health,20.)
        self.assertFalse(entity.alive);self.assertFalse(self.module.entities)
    async def test_respawn_and_leave_drop_only_viewer_state(self):
        entity=self.create();player=await self.player()
        self.assertTrue(self.module.visible_to(player,entity))
        await self.server.events.emit(PlayerWorldResetEvent(player));self.assertFalse(self.module._viewers)
        await self.module.refresh();self.assertTrue(self.module.visible_to(player,entity))
        await self.server.events.emit(PlayerLeaveEvent(player));self.assertFalse(self.module._viewers)
        self.assertTrue(entity.alive)
    async def test_cancelled_spawn_can_be_removed_and_rebuilt(self):
        entity=self.create();player=await self.player(ack=False)
        player._handler._confirmed_center=(0,0);player._handler._confirmed_radius=2
        original=Connection.send
        async def send(connection,packet):
            await original(connection,packet)
            if isinstance(packet,SpawnEntity):raise asyncio.CancelledError()
        with patch.object(Connection,'send',send):
            with self.assertRaises(asyncio.CancelledError):await self.module.refresh()
        self.assertFalse(self.module.visible_to(player,entity))
        await self.module.refresh();self.assertTrue(self.module.visible_to(player,entity))
        await self.handle.aclose();self.assertFalse(self.module._viewers)
    async def test_reentrant_removal_from_send_does_not_deadlock(self):
        player=await self.player();self.create();original=Connection.send;done=False
        async def send(connection,packet):
            nonlocal done
            if not done and isinstance(packet,SpawnEntity):
                done=True;await self.handle.aclose()
            else:await original(connection,packet)
        with patch.object(Connection,'send',send):await asyncio.wait_for(self.module.refresh(),1.)
        self.assertTrue(player.connection.closing);self.assertFalse(self.module._viewers);self.assertFalse(self.module._sending)
    async def test_auto_deadline_worker_exists_only_while_corpses_wait(self):
        self.module.auto_tick=True;self.module.death_delay=.01
        entity=self.create();self.assertIsNone(self.module._worker)
        await self.module.damage(entity,100);job=self.module._worker;self.assertIsNotNone(job)
        self.clock.advance(.02);self.module._wake.set();await asyncio.wait_for(job,1.)
        self.assertFalse(entity.alive);self.assertIsNone(self.module._worker)
    async def test_demo_target_and_commands_have_explicit_bounded_lifetime(self):
        target=create_demo_target(self.module,self.world);self.assertIsNotNone(target)
        self.assertEqual(target.position,(.5,64.,3.5));self.assertEqual(target.kind.name,'zombie')
        command=self.server.install(EntityCommandsModule(self.module));player=await self.player()
        event=CommandEvent(player,'spawn pig');await self.server.events.emit(event)
        self.assertTrue(event.handled);self.assertEqual(len(self.module.entities),2)
        await self.server.events.emit(CommandEvent(player,'spawn clear'));self.assertFalse(self.module.entities)
        await self.handle.aclose();self.assertTrue(command._closed)

    async def test_demo_zombie_skips_water_and_uses_dry_support(self):
        water = interaction_data().by_name['water'].default
        self.world.set_block(0, 64, 3, water, fluid=True)
        target = create_demo_target(self.module, self.world)
        self.assertIsNotNone(target)
        self.assertNotEqual(target.position, (.5, 64., 3.5))
        x, y, z = (int(v // 1) for v in target.position)
        self.assertEqual(self.world.get_block(x, y, z), 0)
        self.assertEqual(self.world.get_block(x, y - 1, z), self.world.generator.state)

    async def test_removal_before_the_deadline_task_starts_releases_its_handle(self):
        self.module.auto_tick=True;entity=self.create();await self.module.damage(entity,100)
        self.assertIsNotNone(self.module._worker);await self.handle.aclose()
        self.assertIsNone(self.module._worker);self.assertFalse(self.module._deadlines)
    async def test_reentrant_removal_from_the_deadline_workers_send_finishes(self):
        entity=self.create();player=await self.player();self.module.auto_tick=True
        await self.module.damage(entity,100);worker=self.module._worker;original=Connection.send
        async def send(connection,packet):
            if isinstance(packet,RemoveEntities):await self.handle.aclose()
            else:await original(connection,packet)
        self.clock.advance(2);self.module._wake.set()
        with patch.object(Connection,'send',send):await asyncio.wait_for(worker,1.)
        self.assertTrue(player.connection.closing);self.assertFalse(self.module._viewers)
        self.assertIsNone(self.module._worker);self.assertFalse(self.module._sending)


class EntityNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=64),game_mode=0)
        self.server.default_instance=self.world;self.clock=Clock()
        self.entities=LivingEntitiesModule(clock=self.clock,auto_tick=False);self.handle=self.server.install(self.entities)
        self.vitals=VitalsModule(clock=self.clock);self.server.install(self.vitals)
        self.combat=PlayerCombatModule(self.vitals,entities=self.entities);self.combat_handle=self.server.install(self.combat)
        self.entity=self.entities.create(self.world,'zombie',(2.5,64.,.5),max_health=2.)
        self.server.events.on(CommandEvent,lambda e:e.player.send_message('barrier'))
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[]
    async def asyncTearDown(self):
        for client in self.clients:await client.close()
        await self.server.shutdown();self.assertFalse(self.entities._sending)
    async def client(self):
        client=await RecordingClient.open(self.port);self.clients.append(client)
        await client.configure('Alpha');await client.load();await client.barrier();return client
    async def test_tcp_native_spawn_metadata_attack_damage_death_and_remove(self):
        client=await self.client();body=await client.until('spawn_entity');spawn=parse_spawn(body)
        self.assertEqual(spawn['id'],self.entity.entity_id);self.assertEqual(spawn['type'],living_entity_types()['zombie'].id)
        self.assertEqual(spawn['position'],(2.5,64.,.5))
        self.assertEqual(entity_health(await client.until('entity_metadata')),(self.entity.entity_id,{5:True,9:2.,6:0}))
        start=len(client.packets);await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue())
        await client.barrier();self.assertEqual(self.entity.health,1.)
        self.assertTrue(any(n=='damage_event' for n,_ in client.packets[start:]))
        self.clock.advance(1.);start=len(client.packets)
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertTrue(self.entity.dead)
        statuses=[b for n,b in client.packets[start:] if n=='entity_status']
        self.assertTrue(statuses)
        reader=PacketReader(statuses[-1]);self.assertEqual((reader.read_int(),reader.read_byte()),(self.entity.entity_id,3))
        self.clock.advance(2);await self.entities.tick();await client.barrier()
        self.assertTrue(any(n=='entity_destroy' for n,_ in client.packets[start:]));self.assertFalse(self.entity.alive)
    async def test_tcp_unseen_or_wall_blocked_target_cannot_be_attacked(self):
        client=await self.client();player=next(iter(self.world.players))
        await self.entities.move(self.entity,(100.,64.,.5))
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertEqual(self.entity.health,2.)
        await self.entities.move(self.entity,(2.5,64.,.5));self.world.set_block(1,65,0,1)
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertEqual(self.entity.health,2.)
        self.world.set_block(1,65,0,0)
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertEqual(self.entity.health,1.)
    async def test_provider_removal_cleans_clients_and_dependent_combat(self):
        client=await self.client();start=len(client.packets);await self.handle.aclose();await client.barrier()
        self.assertFalse(self.combat._active);self.assertFalse(self.entity.alive)
        self.assertTrue(any(n=='entity_destroy' for n,_ in client.packets[start:]))
    async def test_damage_hook_moving_target_cancels_the_pending_melee_hit(self):
        client=await self.client()
        async def move(event):await self.entities.move(event.entity,(15.,64.,.5))
        remove=self.server.events.on(EntityDamageEvent,move)
        await client.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await client.barrier()
        self.assertEqual(self.entity.health,2.);remove()
