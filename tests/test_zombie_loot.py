import asyncio
import unittest
from mcserver import EntityDamageEvent, EntityDeathEvent, ExperienceAwardEvent
from mcserver.modules.zombie_loot import ZombieLootModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketWriter, PacketReader
from mcserver.protocol.packets.vitals import Attack
import test_entities as fixtures


class Rolls:
    def __init__(self,*values):
        self.values = iter(values)
    def randrange(self,n):
        value = next(self.values)
        assert 0 <= value < n
        return value
    def random(self):return .5


class ZombieRewardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.EntityStoreTests.asyncSetUp(self)
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory,clock=self.clock,physics=False,auto_tick=False)
        self.server.install(self.items)
        self.vitals = VitalsModule(clock=self.clock)
        self.server.install(self.vitals)
        self.xp = ExperienceModule(self.vitals,clock=self.clock,physics=False,auto_tick=False)
        self.xp_handle = self.server.install(self.xp)
        self.loot = ZombieLootModule(self.module,items=self.items,experience=self.xp,auto_tick=False)
        self.handle = self.server.install(self.loot)

    asyncTearDown = fixtures.EntityStoreTests.asyncTearDown
    player = fixtures.EntityStoreTests.player
    create = fixtures.EntityStoreTests.create
    def points(self):return sum(orb.value*orb.count for orb in self.xp.orbs)
    def stacks(self):
        return sorted((self.inventory.data.item_name(item.stack.item_id).removeprefix('minecraft:'),item.stack.count)
                      for item in self.items.items)

    async def test_direct_hit_uses_actual_weapon_and_high_looting_splits_into_legal_stacks(self):
        player = await self.player()
        await self.inventory.set_item(player,36,self.inventory.item('diamond_sword',
                                      enchantments={'looting':255,'fire_aspect':1}))
        entity = self.create()
        self.loot.rng = Rolls(2,(1<<24)-1,0,2)
        await self.module.damage(entity,50,attacker=player)
        self.assertEqual(self.stacks(),[('baked_potato',1),('rotten_flesh',1)]+[('rotten_flesh',64)]*4)
        self.assertEqual(self.points(),5)
        self.assertTrue(all(e.ready_at == self.clock()+.5 and e.position==entity.position for e in self.items.items))
        await self.server.events.emit(EntityDeathEvent(entity,'minecraft:generic',player))
        self.assertEqual(self.points(),5)
        self.assertEqual(len(self.items.items),6)

    async def test_environmental_finisher_retains_credit_but_not_weapon_bonus(self):
        player = await self.player()
        await self.inventory.set_item(player,36,self.inventory.item('diamond_sword',enchantments={'looting':3,'fire_aspect':2}))
        entity=self.create()
        await self.module.damage(entity,1,attacker=player)
        self.clock.advance(4.999)
        self.loot.rng=Rolls(1,0,2)
        await self.module.damage(entity,50)
        self.assertEqual(self.stacks(),[('potato',1),('rotten_flesh',1)])
        self.assertEqual(self.points(),5)

    async def test_credit_expires_at_five_seconds_and_rejected_hits_do_not_refresh_it(self):
        p=await self.player();entity=self.create()
        await self.module.damage(entity,1,attacker=p)
        self.clock.advance(4.)
        remove=self.server.events.on(EntityDamageEvent,lambda event:setattr(event,'cancelled',True))
        self.assertFalse(await self.module.damage(entity,1,attacker=p))
        remove();self.clock.advance(1.)
        self.loot.rng=Rolls(2)
        await self.module.damage(entity,50)
        self.assertEqual(self.stacks(),[('rotten_flesh',2)])
        self.assertEqual(self.points(),0)
        self.assertFalse(self.loot._credit)

    async def test_departed_attacker_leaves_xp_eligibility_without_rare_item(self):
        p=await self.player();entity=self.create()
        await self.module.damage(entity,1,attacker=p);await p.connection.close()
        self.clock.advance(.6);self.loot.rng=Rolls(0)
        await self.module.damage(entity,50)
        self.assertFalse(self.stacks());self.assertEqual(self.points(),5)

    async def test_full_pools_keep_one_roll_after_corpse_removal(self):
        player=await self.player();entity=self.create()
        self.items.max_items=self.xp.max_items=0
        self.loot.rng=Rolls(2,1<<23)
        await self.module.damage(entity,50,attacker=player)
        self.assertEqual(self.loot.pending_count,1)
        await self.module.remove(entity)
        self.clock.advance(3)
        self.items.max_items=self.xp.max_items=8
        await self.loot.tick()
        self.assertEqual(self.stacks(),[('rotten_flesh',2)])
        self.assertEqual(self.points(),5)
        self.assertEqual(self.items.items[0].ready_at,self.clock())
        self.assertEqual(self.loot.pending_bytes,0)

    async def test_xp_hook_veto_only_affects_xp(self):
        p=await self.player();entity=self.create()
        self.server.events.on(ExperienceAwardEvent,lambda event:setattr(event,'cancelled',True))
        self.loot.rng=Rolls(1,1<<23)
        await self.module.damage(entity,50,attacker=p)
        self.assertEqual(self.stacks(),[('rotten_flesh',1)])
        self.assertFalse(self.xp.orbs)

    async def test_xp_only_policy_and_bounded_queue(self):
        await self.handle.aclose()
        loot=ZombieLootModule(self.module,experience=self.xp,auto_tick=False,max_pending=1)
        self.server.install(loot)
        self.xp.max_items=0
        p=await self.player()
        for _ in range(2):await self.module.damage(self.create(),50,attacker=p)
        self.assertEqual((loot.pending_count,loot.capacity_drops),(1,1))
        self.xp.max_items=10;self.clock.advance(.3);await loot.tick()
        self.assertEqual(self.points(),5)
        self.assertFalse(self.items.items)
        await self.xp_handle.aclose()
        self.assertFalse(loot._active)
        self.assertFalse(self.module._removal_observers)

    async def test_no_idle_job_no_reward_for_despawn_or_unrelated_mob(self):
        before=set(asyncio.all_tasks());zombie=self.create();p=await self.player()
        await self.module.damage(zombie,1,attacker=p)
        await self.module.remove(zombie)
        await self.module.damage(self.create(kind='cow'),50,attacker=p)
        self.assertEqual(before,set(asyncio.all_tasks()))
        self.assertFalse(self.loot._credit or self.items.items or self.xp.orbs)

    async def test_async_xp_hook_removal_cannot_award_to_closed_provider(self):
        p=await self.player();entity=self.create()
        async def remove(event):
            await self.xp_handle.aclose()
        self.server.events.on(ExperienceAwardEvent,remove)
        self.loot.rng=Rolls(1,1<<23)
        await self.module.damage(entity,50,attacker=p)
        self.assertTrue(entity.dead)
        self.assertEqual(self.stacks(),[('rotten_flesh',1)])
        self.assertFalse(self.xp.orbs)
        self.assertFalse(self.loot._active)


class ZombieLootTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        inv=PlayerInventoryModule();self.server.install(inv)
        self.items=ItemEntitiesModule(inv,physics=False,auto_tick=False,clock=self.clock)
        self.server.install(self.items)
        self.xp=ExperienceModule(self.vitals,physics=False,auto_tick=False,clock=self.clock)
        self.server.install(self.xp)
        self.server.install(ZombieLootModule(self.entities,items=self.items,experience=self.xp,
                                            auto_tick=False,rng=Rolls(1,1<<23)))

    asyncTearDown=fixtures.EntityNetworkTests.asyncTearDown
    client=fixtures.EntityNetworkTests.client

    async def test_attack_kills_zombie_and_publishes_item_and_xp(self):
        c=await self.client()
        packet=PacketWriter().write_varint(self.entity.entity_id).getvalue()
        await c.send(Attack.ID,packet);await c.barrier()
        self.clock.advance(2);start=len(c.packets)
        await c.send(Attack.ID,packet);await c.barrier()
        self.assertTrue(self.entity.dead)
        ids={PacketReader(b).read_varint() for n,b in c.packets[start:] if n=='spawn_entity'}
        self.assertEqual(ids,{e.entity_id for e in (*self.items.items,*self.xp.orbs)})
        self.assertEqual(len(self.items.items),1)
        self.assertEqual(sum(e.value*e.count for e in self.xp.orbs),5)
        self.assertTrue(any(n=='entity_status' and b[-1]==3 for n,b in c.packets[start:]))
        self.clock.advance(1)
        start=len(c.packets)
        await self.entities.tick();await c.barrier()
        frames=[(n,b) for n,b in c.packets[start:] if n in ('entity_status','entity_destroy')]
        self.assertEqual([n for n,_ in frames],['entity_status','entity_destroy'])
        r=PacketReader(frames[0][1])
        self.assertEqual((r.read_int(),r.read_byte(),r.remaining()),(self.entity.entity_id,60,0))
        from mcserver.protocol.packets.play import SetPlayerPosition
        from struct import pack
        start=len(c.packets)
        for offset in range(4):
            self.clock.advance(.2)
            await c.send(SetPlayerPosition.ID,pack('>dddB',2.5+offset*.01,64.,.5,1))
            await c.barrier()
        player=next(iter(self.world.players))
        self.assertFalse(self.xp.orbs or self.items.items)
        self.assertEqual(self.vitals.get(player).experience,5)
        self.assertIn(self.items.inventory.item('rotten_flesh'),self.items.inventory.inventories[player].slots)
        self.assertTrue(any(n=='collect' for n,_ in c.packets[start:]))
        self.assertTrue(any(n=='experience' for n,_ in c.packets[start:]))
