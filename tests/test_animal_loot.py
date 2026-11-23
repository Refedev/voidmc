import asyncio,hashlib,json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from mcserver import EntityDamageEvent,EntityDeathEvent,ExperienceAwardEvent
from mcserver.modules.animal_loot import AnimalLootModule,animal_loot_data,roll_animal_loot
from mcserver.modules.zombie_loot import ZombieLootModule
from test_zombie_loot import Rolls
import test_zombie_loot as fixtures

class AnimalLootDataTests(unittest.TestCase):
    def test_actual_native_enchanted_count_function_including_empty_stack(self):
        fixture=json.loads((Path(__file__).parent/'data/animal_loot_native.json').read_bytes())
        for level,fraction,before,after,item in fixture['increase']:
            rows=(('leather',None,before,before,True),)
            got=roll_animal_loot(Rolls(fraction),rows,level,False)
            self.assertEqual(got,[(item,after)] if after else [],(level,fraction,before))

    def test_native_uniform_inclusive_counts_and_source_hash(self):
        fixture=json.loads((Path(__file__).parent/'data/animal_loot_native.json').read_bytes())
        for lo,hi,draw,count in fixture['count']:
            got=roll_animal_loot(Rolls(draw),(('leather',None,lo,hi,False),),0,False)
            self.assertEqual(got,[('leather',count)] if count else [])
        data=animal_loot_data()
        self.assertEqual(data['jar_sha256'],fixture['jar_sha256'])
        source=Path(__file__).parents[1]/'tools/ExportAnimalLootMath.java'
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),data['probe_sha256'])
        self.assertEqual(fixture['xp'],[[0,1],[1,2],[2,3]])

    def test_species_smelt_and_sheep_wool_are_native_rows(self):
        data=animal_loot_data()['species']
        self.assertEqual(set(data),{'pig','cow','mooshroom','sheep','chicken'})
        self.assertEqual(data['cow'],data['mooshroom'])
        self.assertEqual(data['sheep'][-1],('white_wool',None,1,1,False))
        self.assertEqual(roll_animal_loot(Rolls(2),data['pig'],0,True),[('cooked_porkchop',3)])

class AnimalRewardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.ZombieRewardTests.asyncSetUp(self)
        await self.handle.aclose()
        self.loot=AnimalLootModule(self.module,items=self.items,experience=self.xp,auto_tick=False)
        self.handle=self.server.install(self.loot)
    asyncTearDown=fixtures.ZombieRewardTests.asyncTearDown
    player=fixtures.ZombieRewardTests.player
    points=fixtures.ZombieRewardTests.points
    stacks=fixtures.ZombieRewardTests.stacks

    def create(self,kind='pig',**kwargs):return self.module.create(self.world,kind,(2.5,64.,.5),max_health=10.,**kwargs)

    async def test_all_five_species_drop_expected_native_items_and_xp(self):
        p=await self.player()
        rows=[('pig',(2,2),[('porkchop',3)]),('cow',(2,2,2),[('beef',3),('leather',2)]),
              ('mooshroom',(2,2,2),[('beef',3),('leather',2)]),
              ('sheep',(1,2),[('mutton',2),('white_wool',1)]),('chicken',(2,2),[('chicken',1),('feather',2)])]
        for kind,draws,expected in rows:
            before={item.entity_id for item in self.items.items}
            points=self.points();animal=self.create(kind)
            self.loot.rng=Rolls(*draws)
            await self.module.damage(animal,50,attacker=p)
            got=sorted((self.inventory.data.item_name(i.stack.item_id).removeprefix('minecraft:'),i.stack.count)
                       for i in self.items.items if i.entity_id not in before)
            self.assertEqual(got,expected,kind)
            self.assertEqual(self.points()-points,3)
            self.assertTrue(all(i.ready_at==self.clock()+.5 for i in self.items.items))

    async def test_babies_other_species_and_despawn_produce_no_rewards(self):
        p=await self.player();self.loot.rng=Rolls()
        for kind in self.loot.data['species']:
            await self.module.damage(self.create(kind,baby=True),50,attacker=p)
        await self.module.damage(self.create('zombie'),50,attacker=p)
        await self.module.remove(self.create())
        self.assertFalse(self.items.items or self.xp.orbs or self.loot._credit)

    async def test_environmental_and_npc_kills_drop_items_without_player_xp(self):
        self.loot.rng=Rolls(0,0)
        await self.module.damage(self.create(),50)
        npc=self.create('zombie')
        await self.module.damage(self.create(),50,attacker=npc)
        self.assertEqual(self.stacks(),[('porkchop',1),('porkchop',1)])
        self.assertFalse(self.xp.orbs)

    async def test_recent_player_credit_survives_disconnect_but_expires(self):
        p=await self.player();first=self.create();second=self.create()
        await self.module.damage(first,1,attacker=p);await self.module.damage(second,1,attacker=p)
        await p.connection.close();self.clock.advance(4.999)
        self.loot.rng=Rolls(0,1,0)
        await self.module.damage(first,50)
        self.assertEqual(self.points(),2)
        self.clock.advance(.001)
        await self.module.damage(second,50)
        self.assertEqual(self.points(),2)
        self.assertFalse(self.loot._credit)

    async def test_looting_255_and_direct_fire_aspect_split_cooked_stacks(self):
        p=await self.player()
        await self.inventory.set_item(p,36,self.inventory.item('diamond_sword',enchantments={'looting':255,'fire_aspect':1}))
        self.loot.rng=Rolls(2,(1<<24)-1,0)
        await self.module.damage(self.create(),50,attacker=p)
        self.assertEqual(self.stacks(),[('cooked_porkchop',2)]+[('cooked_porkchop',64)]*4)
        self.assertEqual(self.points(),1)

    async def test_normal_projectile_does_not_use_held_fire_aspect_but_burning_does(self):
        p=await self.player()
        await self.inventory.set_item(p,36,self.inventory.item('diamond_sword',enchantments={'fire_aspect':1}))
        projectile=SimpleNamespace(entity_id=500,is_projectile=True)
        self.loot.rng=Rolls(0,0,0,0)
        await self.module.damage(self.create(),50,attacker=p,direct=projectile)
        self.loot.burning=lambda actor:True
        await self.module.damage(self.create(),50,attacker=p,direct=projectile)
        self.assertEqual(self.stacks(),[('cooked_porkchop',1),('porkchop',1)])

    async def test_damage_veto_and_duplicate_death_do_not_roll_or_duplicate(self):
        p=await self.player();animal=self.create();self.loot.rng=Rolls(0,0)
        off=self.server.events.on(EntityDamageEvent,lambda e:setattr(e,'cancelled',True))
        self.assertFalse(await self.module.damage(animal,50,attacker=p));off()
        self.assertFalse(self.items.items or self.xp.orbs)
        await self.module.damage(animal,50,attacker=p)
        await self.server.events.emit(EntityDeathEvent(animal,'minecraft:generic',p))
        self.assertEqual(self.stacks(),[('porkchop',1)]);self.assertEqual(self.points(),1)

    async def test_full_pools_keep_one_roll_after_corpse_removal(self):
        p=await self.player();animal=self.create();self.loot.rng=Rolls(2,2)
        self.items.max_items=self.xp.max_items=0
        await self.module.damage(animal,50,attacker=p)
        self.assertEqual(self.loot.pending_count,1)
        await self.module.remove(animal);self.clock.advance(3)
        self.items.max_items=self.xp.max_items=8
        await self.loot.tick()
        self.assertEqual(self.stacks(),[('porkchop',3)]);self.assertEqual(self.points(),3)
        self.assertEqual(self.loot.pending_bytes,0)

    async def test_xp_hook_can_change_or_veto_without_losing_items(self):
        p=await self.player();self.loot.rng=Rolls(0,2,0,2)
        off=self.server.events.on(ExperienceAwardEvent,lambda e:setattr(e,'amount',7))
        await self.module.damage(self.create(),50,attacker=p);off()
        self.server.events.on(ExperienceAwardEvent,lambda e:setattr(e,'cancelled',True))
        await self.module.damage(self.create(),50,attacker=p)
        self.assertEqual(self.points(),7)
        self.assertEqual(self.stacks(),[('porkchop',1),('porkchop',1)])

    async def test_items_only_policy_has_no_idle_worker_and_uninstall_clears_credit(self):
        await self.handle.aclose()
        self.loot=AnimalLootModule(self.module,items=self.items,rng=Rolls(0),auto_tick=True)
        handle=self.server.install(self.loot);p=await self.player();animal=self.create()
        before=set(asyncio.all_tasks())
        await self.module.damage(animal,1,attacker=p)
        self.assertEqual(before,set(asyncio.all_tasks()))
        self.assertIsNone(self.loot.queue.worker)
        await handle.aclose()
        self.assertFalse(self.loot._credit or self.loot._notices or self.loot.queue.slots)
        self.assertFalse(hasattr(self.module,'_animal_loot'))

    async def test_xp_only_policy_queue_capacity_and_provider_removal(self):
        await self.handle.aclose()
        self.loot=AnimalLootModule(self.module,experience=self.xp,rng=Rolls(0,2),auto_tick=False,max_pending=1)
        self.server.install(self.loot);self.xp.max_items=0;p=await self.player()
        for _ in range(2):await self.module.damage(self.create(),50,attacker=p)
        self.assertEqual((self.loot.pending_count,self.loot.capacity_drops),(1,1))
        self.xp.max_items=10;self.clock.advance(.3);await self.loot.tick()
        self.assertEqual(self.points(),1)
        await self.xp_handle.aclose()
        self.assertFalse(self.loot._active or self.loot._credit or self.loot.queue.slots)

    async def test_cancelled_late_item_publication_keeps_committed_rewards(self):
        p=await self.player();animal=self.create();self.loot.rng=Rolls(0,2)
        async def fail(**kwargs):raise asyncio.CancelledError()
        with patch.object(self.items,'refresh',fail):
            with self.assertRaises(asyncio.CancelledError):await self.module.damage(animal,50,attacker=p)
        self.assertTrue(animal.dead)
        self.assertEqual(self.stacks(),[('porkchop',1)]);self.assertEqual(self.points(),3)
        self.assertFalse(self.loot._notices)

    async def test_zombie_policy_coexists_and_npc_does_not_receive_player_credit(self):
        zombie=ZombieLootModule(self.module,items=self.items,experience=self.xp,auto_tick=False,rng=Rolls(1))
        self.server.install(zombie)
        npc=self.create('cow')
        await self.module.damage(self.create('zombie'),50,attacker=npc)
        self.assertEqual(self.stacks(),[('rotten_flesh',1)])
        self.assertFalse(self.xp.orbs)
        self.assertIs(self.module._animal_loot,self.loot)
        self.assertIs(self.module._zombie_loot,zombie)

    async def test_zombie_normal_projectile_does_not_smelt_from_held_sword(self):
        p=await self.player()
        await self.inventory.set_item(p,36,self.inventory.item('diamond_sword',enchantments={'fire_aspect':1}))
        zombie=ZombieLootModule(self.module,items=self.items,experience=self.xp,auto_tick=False,rng=Rolls(1,0,2))
        self.server.install(zombie)
        await self.module.damage(self.create('zombie'),50,attacker=p,direct=SimpleNamespace(entity_id=500,is_projectile=True))
        self.assertEqual(self.stacks(),[('potato',1),('rotten_flesh',1)])
        self.assertEqual(self.points(),5)

    async def test_legacy_and_direct_damage_observers_both_receive_their_fields(self):
        seen=[];p=await self.player();animal=self.create();source=SimpleNamespace(entity_id=500)
        off=self.module.observe_damage_commits(lambda e,a,n:seen.append((e,a,n)))
        direct=self.module.observe_damage_commits(lambda e,a,n,d:seen.append((e,a,n,d)),include_direct=True)
        await self.module.damage(animal,1,attacker=p,direct=source)
        off();direct()
        self.assertEqual(seen,[(animal,p,1),(animal,p,1,source)])

class AnimalLootTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.ZombieLootTCPTests.asyncSetUp(self)
        await self.entities.remove(self.entity)
        self.entity=await self.entities.spawn(self.world,'pig',(2.5,64.,.5),max_health=1.)
        self.loot=AnimalLootModule(self.entities,items=self.items,experience=self.xp,auto_tick=False,rng=Rolls(2,2))
        self.server.install(self.loot)
    asyncTearDown=fixtures.ZombieLootTCPTests.asyncTearDown
    client=fixtures.ZombieLootTCPTests.client

    async def attack(self,c):
        from mcserver.protocol.buffer import PacketWriter
        from mcserver.protocol.packets.vitals import Attack
        await c.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue())
        await c.barrier()

    async def test_attack_item_metadata_xp_and_pickup_to_survival_inventory(self):
        from mcserver.protocol.buffer import PacketReader
        from mcserver.protocol.packets.play import SetPlayerPosition
        from test_items import metadata
        from struct import pack
        c=await self.client();start=len(c.packets)
        await self.attack(c)
        self.assertTrue(self.entity.dead)
        item,=self.items.items
        frames=[body for name,body in c.packets[start:] if name=='entity_metadata' and PacketReader(body).read_varint()==item.entity_id]
        self.assertTrue(frames)
        stack=metadata(frames[-1])[1][8][1]
        self.assertEqual(stack,self.items.inventory.item('porkchop',3))
        spawn_ids={PacketReader(b).read_varint() for n,b in c.packets[start:] if n=='spawn_entity'}
        self.assertEqual(spawn_ids,{e.entity_id for e in (*self.items.items,*self.xp.orbs)})
        self.assertEqual(sum(e.value*e.count for e in self.xp.orbs),3)
        self.clock.advance(1.)
        for step in range(4):
            self.clock.advance(.2)
            await c.send(SetPlayerPosition.ID,pack('>dddB',2.5+step*.01,64.,.5,1));await c.barrier()
        p=next(iter(self.world.players))
        self.assertFalse(self.items.items or self.xp.orbs)
        self.assertIn(self.items.inventory.item('porkchop',3),self.items.inventory.inventories[p].slots)
        self.assertEqual(self.vitals.get(p).experience,3)
        self.assertTrue(any(n=='collect' for n,_ in c.packets[start:]))

    async def test_cancelled_wire_attack_keeps_health_and_has_no_reward(self):
        c=await self.client()
        self.server.events.on(EntityDamageEvent,lambda e:setattr(e,'cancelled',True))
        await self.attack(c)
        self.assertFalse(self.entity.dead)
        self.assertFalse(self.items.items or self.xp.orbs or self.loot.pending_count)

    async def test_wire_death_queues_full_pools_then_publishes_after_corpse_removal(self):
        from mcserver.protocol.buffer import PacketReader
        c=await self.client();self.items.max_items=self.xp.max_items=0
        await self.attack(c)
        self.assertEqual(self.loot.pending_count,1)
        await self.entities.remove(self.entity);self.clock.advance(1.)
        start=len(c.packets);self.items.max_items=self.xp.max_items=8
        await self.loot.tick();await c.barrier()
        ids={PacketReader(b).read_varint() for n,b in c.packets[start:] if n=='spawn_entity'}
        self.assertEqual(ids,{e.entity_id for e in (*self.items.items,*self.xp.orbs)})
        self.assertEqual(len(self.items.items),1)
        self.assertFalse(self.loot.pending_count or self.loot.pending_bytes)

    async def test_xp_veto_keeps_item_visible(self):
        c=await self.client()
        self.server.events.on(ExperienceAwardEvent,lambda e:setattr(e,'cancelled',True))
        await self.attack(c)
        self.assertEqual(len(self.items.items),1)
        self.assertFalse(self.xp.orbs)

    async def test_other_instance_loot_is_not_sent_to_viewer(self):
        from mcserver.protocol.buffer import PacketReader
        c=await self.client();other=self.server.create_instance('other')
        animal=await self.entities.spawn(other,'pig',(2.5,64.,.5),max_health=1.)
        start=len(c.packets);self.loot.rng=Rolls(0)
        await self.entities.damage(animal,50);await c.barrier()
        item,=self.items.items
        self.assertIs(item.instance,other)
        ids={PacketReader(b).read_varint() for n,b in c.packets[start:] if n=='spawn_entity'}
        self.assertNotIn(item.entity_id,ids)
