import asyncio
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from mcserver import PlayerSpawnEntityEvent
from mcserver.modules.spawn_eggs import SpawnEggModule,egg_data
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.zombies import ZombieModule
from mcserver.protocol.buffer import PacketWriter,PacketReader
from mcserver.protocol.packets.gameplay import UseItemOn,UseItem,write_position
from mcserver.world.item_outline import boxes as outline_boxes,offset
from mcserver.world.experience import f32
import test_durability as fixtures


class SpawnEggTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.WeaponWearTCPTests.asyncSetUp(self)
        self.eggs=SpawnEggModule(self.inventory,self.entities,vitals=self.vitals)
        self.egg_handle=self.server.install(self.eggs)
        self.seq=0

    asyncTearDown=fixtures.WeaponWearTCPTests.asyncTearDown
    client=fixtures.WeaponWearTCPTests.client
    player=fixtures.WeaponWearTCPTests.player

    async def equip(self,name='Alpha',egg='zombie',hand=0):
        c=await self.client(name)
        p=self.player(c)
        await self.inventory.set_item(p,45 if hand else 36,self.inventory.item(egg+'_spawn_egg',3))
        return c,p

    async def use_on(self,c,pos=(2,63,0),face=1,hand=0):
        self.seq+=1
        w=PacketWriter().write_varint(hand)
        write_position(w,pos)
        w.write_varint(face).write_float(.5).write_float(1.).write_float(.5)
        w.write_bool(False).write_bool(False).write_varint(self.seq)
        start=len(c.packets)
        await c.send(UseItemOn.ID,w.getvalue())
        await c.barrier()
        ack=[PacketReader(body).read_varint() for name,body in c.packets[start:] if name=='acknowledge_player_digging']
        self.assertEqual(ack,[self.seq])
        return start

    async def use_water(self,c,pitch=60.,yaw=0.,hand=0):
        self.seq+=1
        await c.send(UseItem.ID,PacketWriter().write_varint(hand).write_varint(self.seq)
                     .write_float(yaw).write_float(pitch).getvalue())
        await c.barrier()

    async def test_survival_block_spawn_consumes_one_and_broadcasts_native_type(self):
        c,p=await self.equip()
        observer=await self.client('Beta')
        await self.use_on(c)
        await observer.barrier()
        entity,=self.entities.entities
        self.assertEqual((entity.kind.name,entity.position,entity.max_health),('zombie',(2.5,64.,.5),20.))
        self.assertEqual(self.inventory.inventories[p].held.count,2)
        for client in (c,observer):
            payloads=[body for name,body in client.packets if name=='spawn_entity']
            reader=PacketReader(payloads[-1])
            self.assertEqual(reader.read_varint(),entity.entity_id)
            reader.read_bytes(16)
            self.assertEqual(reader.read_varint(),entity.kind.id)

    async def test_creative_keeps_offhand_egg_and_native_pig_health(self):
        c,p=await self.equip('CreativeEgg','pig',1)
        held=self.inventory.inventories[p].slots[45]
        await self.use_on(c,hand=1)
        pig,=self.entities.entities
        self.assertEqual((pig.kind.name,pig.max_health),('pig',10.))
        self.assertEqual(self.inventory.inventories[p].slots[45],held)

    async def test_native_bottom_slab_top_slab_and_fence_height(self):
        c,p=await self.equip()
        data=self.eggs.rules.data.by_name
        cases=[('oak_slab',dict(type='bottom'),63.5),
               ('oak_slab',dict(type='top'),64.),('oak_fence',{},64.5)]
        for block,props,expected in cases:
            self.world.set_block(2,63,0,data[block].state(**props))
            await self.use_on(c)
            entity=self.entities.entities[-1]
            self.assertEqual(entity.position,(2.5,expected,.5))

    async def test_empty_shape_uses_clicked_voxel_and_side_uses_adjacent_voxel(self):
        c,p=await self.equip()
        grass=self.eggs.rules.data.by_name['short_grass'].default
        self.world.set_block(2,64,0,grass)
        await self.use_on(c,(2,64,0))
        self.assertEqual(self.entities.entities[-1].position,(2.5,64.,.5))
        await self.use_on(c,(2,63,0),face=5)
        self.assertEqual(self.entities.entities[-1].position,(3.5,64.,.5))
        self.world.set_block(3,63,0,0)
        await self.use_on(c,(2,63,0),face=5)
        self.assertEqual(self.entities.entities[-1].position,(3.5,63.,.5))

    async def test_source_water_spawns_at_source_level_and_flowing_water_does_not(self):
        c,p=await self.equip()
        water=self.eggs.rules.data.by_name['water']
        self.world.set_block(0,64,1,water.state(level=1),fluid=True)
        await self.use_water(c)
        self.assertFalse(self.entities.entities)
        self.world.set_block(0,64,1,water.state(level=0),fluid=True)
        await self.use_water(c)
        entity,=self.entities.entities
        self.assertEqual(entity.position,(.5,64.,1.5))
        self.assertEqual(self.inventory.inventories[p].held.count,2)

    async def test_outline_obstruction_prevents_water_target_through_flower(self):
        c,p=await self.equip()
        self.world.set_block(0,64,1,self.eggs.rules.data.by_name['water'].default,fluid=True)
        self.world.set_block(0,65,0,self.eggs.rules.data.by_name['big_dripleaf'].default)
        await self.use_water(c,pitch=60)
        self.assertFalse(self.entities.entities)
        self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_peaceful_refuses_zombie_accepts_pig_and_creative_does_not_override(self):
        c,p=await self.equip('CreativePeace')
        self.vitals.difficulty=0
        await self.use_on(c)
        self.assertFalse(self.entities.entities)
        await self.inventory.set_item(p,36,self.inventory.item('pig_spawn_egg',2))
        await self.use_on(c)
        self.assertEqual(self.entities.entities[-1].kind.name,'pig')
        self.assertEqual(self.inventory.inventories[p].held.count,2)

    async def test_entity_capacity_and_activation_failure_preserve_egg(self):
        c,p=await self.equip()
        self.entities.max_entities=1
        existing=self.entities.create(self.world,'pig',(5.,64.,.5))
        await self.use_on(c)
        self.assertEqual(self.entities.entities,(existing,))
        await self.entities.remove(existing)
        physics=LivingPhysicsModule(self.entities,auto_tick=False)
        self.server.install(physics)
        def fail(entity):
            physics.track(entity)
            raise MemoryError('behaviour full')
        self.eggs.activate=fail
        await self.use_on(c)
        self.assertFalse(self.entities.entities)
        self.assertEqual(self.inventory.inventories[p].held.count,3)
        self.assertFalse(self.eggs._pending)
        self.assertFalse(physics._bodies)

    async def test_spawn_hook_veto_world_change_and_changed_ground_preserve_egg(self):
        c,p=await self.equip()
        for hook in (lambda e:setattr(e,'cancelled',True),
                     lambda e:self.world.set_block(2,63,0,0),
                     lambda e:setattr(p._handler,'x',10.)):
            self.world.set_block(2,63,0,1)
            p._handler.x=.5
            remove=self.server.events.on(PlayerSpawnEntityEvent,hook)
            await self.use_on(c)
            remove()
            self.assertFalse(self.entities.entities)
            self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_module_removed_during_awaited_hook_cannot_spawn(self):
        c,p=await self.equip()
        async def remove(event):await self.egg_handle.aclose()
        self.server.events.on(PlayerSpawnEntityEvent,remove)
        await self.use_on(c)
        self.assertFalse(self.entities.entities)
        self.assertEqual(self.inventory.inventories[p].held.count,3)
        self.assertFalse(self.eggs._pending)

    async def test_awaited_hooks_limit_pending_spawns_and_release_cancelled_slot(self):
        a,p=await self.equip()
        b,q=await self.equip('Beta')
        self.eggs.max_pending=1
        entered=asyncio.Event()
        async def block(event):
            entered.set()
            await asyncio.Future()
        remove=self.server.events.on(PlayerSpawnEntityEvent,block)
        packet=UseItemOn(0,(2,63,0),1,(.5,1.,.5),False,False,1)
        inv=self.inventory.inventories[p]
        job=asyncio.create_task(self.eggs.use(p,inv,packet,inv.held))
        await asyncio.wait_for(entered.wait(),1)
        other=self.inventory.inventories[q]
        self.assertFalse(await self.eggs.use(q,other,packet,other.held))
        job.cancel()
        with self.assertRaises(asyncio.CancelledError):await job
        remove()
        self.assertFalse(self.eggs._pending)
        self.assertFalse(self.entities.entities)
        self.assertEqual((inv.held.count,other.held.count),(3,3))
        await self.use_on(b)
        self.assertEqual(other.held.count,2)

    async def test_adventure_spectator_dead_and_unconfirmed_chunk_preserve_inventory(self):
        c,p=await self.equip()
        for mode in (2,3):
            p.game_mode=mode
            await self.use_on(c)
            self.assertFalse(self.entities.entities)
        p.game_mode=0
        with patch.object(type(p),'has_chunk',return_value=False):
            await self.use_on(c)
        self.assertFalse(self.entities.entities)
        await self.vitals.damage(p,1000.,bypass_immunity=True)
        await self.use_on(c)
        self.assertFalse(self.entities.entities)

    async def test_unsupported_spawner_does_not_turn_into_adjacent_spawn(self):
        c,p=await self.equip()
        self.world.set_block(2,63,0,self.eggs.rules.data.by_name['spawner'].default)
        await self.use_on(c)
        self.assertFalse(self.entities.entities)
        self.assertEqual(self.inventory.inventories[p].held.count,3)

    async def test_committed_spawn_survives_cancelled_publication_without_double_consumption(self):
        c,p=await self.equip()
        packet=UseItemOn(0,(2,63,0),1,(.5,1.,.5),False,False,1)
        async def fail(**kwargs):raise asyncio.CancelledError()
        with patch.object(self.entities,'refresh',fail):
            with self.assertRaises(asyncio.CancelledError):
                await self.eggs.use(p,self.inventory.inventories[p],packet,self.inventory.inventories[p].held)
        self.assertEqual(len(self.entities.entities),1)
        self.assertEqual(self.inventory.inventories[p].held.count,2)
        self.assertFalse(self.eggs._pending)
        await self.entities.refresh()
        await c.barrier()
        self.assertTrue(any(name=='spawn_entity' for name,_ in c.packets))

    async def test_zombie_activation_tracks_physics_and_attacks_player(self):
        c,p=await self.equip()
        physics=LivingPhysicsModule(self.entities,auto_tick=False)
        self.server.install(physics)
        zombies=ZombieModule(physics,self.vitals,auto_tick=False)
        self.server.install(zombies)
        self.eggs.activate=zombies.track
        await self.use_on(c,(1,63,0))
        entity,=self.entities.entities
        self.assertTrue(physics.tracked(entity))
        self.assertIn(entity,zombies._brains)
        await zombies.tick()
        self.assertEqual(self.vitals.get(p).health,17.)


class EggDataTests(unittest.TestCase):
    def test_all_native_outlines_and_position_dependent_offsets(self):
        from mcserver.interaction_data import interaction_data
        fixture=json.loads((Path(__file__).parent/'data/spawn_eggs_native.json').read_bytes())
        data=interaction_data()
        digest=hashlib.sha256()
        # Undo the native origin offset to compare the exported local shapes.
        from mcserver.world.item_outline import _data
        from struct import unpack_from
        raw,states,shapes=_data()
        for state in range(states):
            boxes=list(outline_boxes(data,state,(0,0,0)))
            identity=unpack_from('>H',raw,4+state*2)[0]
            shift=(0.,0.,0.)
            if identity:
                table=4+states*2
                start=table+4*shapes+unpack_from('>I',raw,table+4*(identity-1))[0]
                flag,horizontal,vertical=unpack_from('>Bff',raw,start)
                if flag:shift=offset((0,0,0),flag,horizontal,vertical)
            normalized=sorted([[round(v-shift[i%3],6) for i,v in enumerate(box)] for box in boxes])
            digest.update((json.dumps([state,normalized],separators=(',',':'))+'\n').encode())
        self.assertEqual(digest.hexdigest(),fixture['outline_normalized_sha256'])
        for state,pos,expected in fixture['offsets']:
            identity=unpack_from('>H',raw,4+state*2)[0]
            table=4+states*2
            start=table+4*shapes+unpack_from('>I',raw,table+4*(identity-1))[0]
            flag,horizontal,vertical=unpack_from('>Bff',raw,start)
            for got,want in zip(offset(pos,flag,horizontal,vertical),expected):
                self.assertAlmostEqual(got,want,places=8)

    def test_native_health_peaceful_flags_and_egg_count(self):
        data=egg_data()
        self.assertEqual(len(data),87)
        by_name={name:(health,peaceful) for name,health,peaceful in data.values()}
        self.assertEqual(by_name['pig'],(10.,True))
        self.assertEqual(by_name['zombie'],(20.,False))
        self.assertEqual(by_name['ender_dragon'],(200.,True))

    def test_outline_uses_native_tall_plant_shape_and_bamboo_offset(self):
        from mcserver.interaction_data import interaction_data
        data=interaction_data()
        plant=data.by_name['big_dripleaf'].default
        self.assertNotEqual(list(outline_boxes(data,plant,(0,0,0))),list(data.boxes(plant)))
        bamboo=data.by_name['bamboo'].default
        values=list(outline_boxes(data,bamboo,(13,0,17)))
        self.assertTrue(values)
        dx,_,dz=offset((13,0,17),1,.125,f32(.2))
        self.assertLessEqual(abs(dx),.125)
        self.assertLessEqual(abs(dz),.125)
