import asyncio,hashlib,json
from pathlib import Path
import unittest
from unittest.mock import patch
from mcserver import AnimalProductEvent,ItemDropEvent
from mcserver.game_data import game_data
from mcserver.modules.animal_products import AnimalProductsModule,products_data,fill_inventory
from mcserver.modules.inventory import PlayerInventory
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.animal_loot import AnimalLootModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.gameplay import ItemStack
import test_entity_interaction as fixtures

class Low:
    def randrange(self,n):return 0
    def random(self):return .5

class ProductDataTests(unittest.TestCase):
    def test_filled_result_matches_actual_native_creative_and_overflow_branches(self):
        fixture=json.loads((Path(__file__).parent/'data/animal_products_native.json').read_bytes())
        data=game_data();bucket=ItemStack(data.item_id('bucket'));milk=ItemStack(data.item_id('milk_bucket'))
        stone=ItemStack(data.item_id('stone'),64)
        for creative,count,owned,room,result,quantity,left,added,dropped in fixture['filled']:
            inv=PlayerInventory()
            if not room:
                for slot in range(9,45):inv.slots[slot]=stone
            if owned:inv.slots[9]=milk
            inv.slots[36]=source=bucket.with_count(count)
            before=list(inv.slots)
            plan,remainder=fill_inventory(inv,36,source,milk,creative,data)
            self.assertEqual(inv.slots,before)
            self.assertEqual((data.item_name(plan.slots[36].item_id).removeprefix('minecraft:'),plan.slots[36].count),(result,quantity))
            self.assertEqual(plan.slots[36].count if plan.slots[36].item_id==bucket.item_id else 0,left)
            delta=sum(i.count for slot,i in enumerate(plan.slots) if slot!=36 and i is not None and i.item_id==milk.item_id)-int(owned)
            self.assertEqual(delta,added)
            self.assertEqual(remainder.count if remainder is not None else 0,dropped)

    def test_native_sources_metadata_and_zombie_values_are_pinned(self):
        data=products_data();fixture=json.loads((Path(__file__).parent/'data/animal_products_native.json').read_bytes())
        self.assertEqual(data['jar_sha256'],fixture['jar_sha256'])
        self.assertEqual((data['wool_key'],data['byte_serializer']),(18,0))
        self.assertEqual(len(data['colors']),16)
        self.assertEqual(fixture['zombie_xp'],[[False,5,True],[True,12,True]])
        self.assertEqual(hashlib.sha256((Path(__file__).parents[1]/'tools/ExportAnimalProducts.java').read_bytes()).hexdigest(),data['probe_sha256'])

class ProductTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.InteractTCPTests.asyncSetUp(self)
        self.items=self.inventory._item_service
        self.products=AnimalProductsModule(self.inventory,self.entities,rng=Low())
        self.handle=self.server.install(self.products)
    asyncTearDown=fixtures.InteractTCPTests.asyncTearDown
    client=fixtures.InteractTCPTests.client
    player=fixtures.InteractTCPTests.player
    click=fixtures.InteractTCPTests.click

    async def animal(self,kind='cow',baby=False):
        return await self.entities.spawn(self.world,kind,(2.5,64.,.5),baby=baby,max_health=10.)
    async def equip_item(self,c,name,count=1,hand=0,**kwargs):
        p=self.player(c);slot=45 if hand else 36
        await self.inventory.set_item(p,slot,self.inventory.item(name,count,**kwargs))
        return p,self.inventory.inventories[p]
    def flags(self,c,entity):return fixtures.baby_flags(c,entity.entity_id,self.products.data['wool_key'])
    async def full(self,p,inv):
        for slot in range(9,45):
            if slot!=36:inv.slots[slot]=self.inventory.item('stone',64)
        inv.bump();await self.inventory.refresh_inventory(p)

    async def test_single_bucket_becomes_milk_and_offhand_stack_preserves_empty_bucket(self):
        c=await self.client();p,inv=await self.equip_item(c,'bucket');cow=await self.animal()
        await self.click(c,cow.entity_id)
        self.assertEqual(inv.held,self.inventory.item('milk_bucket'))
        await self.equip_item(c,'bucket',2,hand=1)
        await self.click(c,cow.entity_id,hand=1)
        self.assertEqual(inv.slots[45],self.inventory.item('bucket'))
        self.assertEqual(sum(i.count for i in inv.slots if i is not None and i.item_id==self.products.data['items']['milk_bucket']),2)

    async def test_mooshroom_stew_and_milk_but_baby_or_wrong_species_refuse(self):
        c=await self.client();p,inv=await self.equip_item(c,'bowl');moo=await self.animal('mooshroom')
        await self.click(c,moo.entity_id)
        self.assertEqual(inv.held,self.inventory.item('mushroom_stew'))
        await self.equip_item(c,'bucket');await self.click(c,moo.entity_id)
        self.assertEqual(inv.held,self.inventory.item('milk_bucket'))
        infant=await self.animal('cow',baby=True);pig=await self.animal('pig')
        await self.equip_item(c,'bucket')
        for actor in (infant,pig):await self.click(c,actor.entity_id)
        self.assertEqual(inv.held,self.inventory.item('bucket'))

    async def test_creative_keeps_bucket_and_adds_only_first_milk(self):
        c=await self.client('CreativeProducts');p,inv=await self.equip_item(c,'bucket',2);cow=await self.animal()
        await self.click(c,cow.entity_id);state=inv.state
        await self.click(c,cow.entity_id)
        self.assertEqual(inv.state,state)
        self.assertEqual(inv.held,self.inventory.item('bucket',2))
        self.assertEqual(sum(i.count for i in inv.slots if i is not None and i.item_id==self.products.data['items']['milk_bucket']),1)

    async def test_full_survival_overflow_requires_capacity_before_consumption(self):
        c=await self.client();p,inv=await self.equip_item(c,'bucket',2);await self.full(p,inv);cow=await self.animal()
        self.items.max_items=0
        await self.click(c,cow.entity_id)
        self.assertEqual(inv.held,self.inventory.item('bucket',2));self.assertFalse(self.items.items)
        self.items.max_items=8;await self.click(c,cow.entity_id)
        self.assertEqual(inv.held,self.inventory.item('bucket'))
        self.assertEqual([i.stack for i in self.items.items],[self.inventory.item('milk_bucket')])

    async def test_creative_full_inventory_does_not_drop_or_consume(self):
        c=await self.client('CreativeFull');p,inv=await self.equip_item(c,'bucket',2);await self.full(p,inv)
        cow=await self.animal();before=list(inv.slots)
        await self.click(c,cow.entity_id)
        self.assertEqual(inv.slots,before);self.assertFalse(self.items.items)

    async def test_shear_wool_metadata_durability_and_second_use_refused(self):
        c=await self.client();observer=await self.client('Beta');p,inv=await self.equip_item(c,'shears')
        sheep=await self.animal('sheep');await self.click(c,sheep.entity_id);await observer.barrier()
        self.assertTrue(self.products.is_sheared(sheep))
        self.assertEqual(inv.held.damage,1)
        item,=self.items.items;self.assertEqual(item.stack,self.inventory.item('white_wool'))
        self.assertEqual(item.position,(2.5,65.,.5));self.assertEqual(item.velocity,(0.,.2,0.))
        self.assertEqual(self.flags(c,sheep)[-1],16);self.assertEqual(self.flags(observer,sheep)[-1],16)
        await self.click(c,sheep.entity_id)
        self.assertEqual(len(self.items.items),1);self.assertEqual(inv.held.damage,1)

    async def test_colored_wool_late_join_and_death_after_shearing(self):
        c=await self.client();p,inv=await self.equip_item(c,'shears');sheep=await self.animal('sheep')
        await self.products.set_color(sheep,'red')
        await self.click(c,sheep.entity_id)
        self.assertEqual([i.stack for i in self.items.items],[self.inventory.item('red_wool')])
        observer=await self.client('LateWool');self.assertEqual(self.flags(observer,sheep)[-1],self.products.wool_state(sheep))
        self.server.install(AnimalLootModule(self.entities,items=self.items,auto_tick=False,rng=Low()))
        before={i.entity_id for i in self.items.items}
        await self.entities.damage(sheep,50)
        self.assertEqual([i.stack for i in self.items.items if i.entity_id not in before],[self.inventory.item('mutton')])

    async def test_regrowth_api_keeps_color_and_state_limit_releases_default(self):
        c=await self.client();p,inv=await self.equip_item(c,'shears');first=await self.animal('sheep');second=await self.animal('sheep')
        self.products.max_changed=1
        await self.products.set_color(first,'blue')
        await self.click(c,second.entity_id)
        self.assertFalse(self.products.is_sheared(second));self.assertFalse(self.items.items)
        await self.products.set_color(first,'white')
        await self.click(c,second.entity_id)
        self.assertTrue(self.products.is_sheared(second))
        await self.products.set_color(second,'blue');await self.products.set_sheared(second,False)
        self.assertEqual(self.products.color(second),'blue');self.assertFalse(self.products.is_sheared(second))

    async def test_baby_sheep_refuses_and_creative_or_unbreaking_preserves_shears(self):
        c=await self.client();p,inv=await self.equip_item(c,'shears',enchantments={'unbreaking':3})
        infant=await self.animal('sheep',baby=True);await self.click(c,infant.entity_id)
        self.assertEqual(inv.held.damage,0);self.assertFalse(self.items.items)
        adult=await self.animal('sheep');await self.click(c,adult.entity_id)
        self.assertTrue(self.products.is_sheared(adult));self.assertEqual(inv.held.damage,0)
        creative=await self.client('CreativeShearer');p,inv=await self.equip_item(creative,'shears')
        await self.products.set_sheared(adult,False);await self.click(creative,adult.entity_id)
        self.assertEqual(inv.held.damage,0)

    async def test_offhand_last_durability_emits_break_effect(self):
        c=await self.client();p,inv=await self.equip_item(c,'shears',hand=1,damage=self.products.data['shears_damage']-1)
        sheep=await self.animal('sheep');await self.click(c,sheep.entity_id,hand=1)
        self.assertIsNone(inv.slots[45])
        statuses=[]
        for name,body in c.packets:
            if name=='entity_status':
                r=PacketReader(body);statuses.append((r.read_int(),r.read_byte()))
        self.assertIn((p.entity_id,48),statuses)

    async def test_product_and_drop_veto_keep_source_and_sheep(self):
        c=await self.client();p,inv=await self.equip_item(c,'bucket');cow=await self.animal()
        off=self.server.events.on(AnimalProductEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,cow.entity_id);off()
        self.assertEqual(inv.held,self.inventory.item('bucket'))
        await self.equip_item(c,'shears');sheep=await self.animal('sheep')
        self.server.events.on(ItemDropEvent,lambda e:setattr(e,'cancelled',True))
        await self.click(c,sheep.entity_id)
        self.assertFalse(self.products.is_sheared(sheep));self.assertEqual(inv.held.damage,0)
        self.assertFalse(self.items.items or self.items.reserved_count)

    async def test_two_awaiting_players_only_one_shear_commits(self):
        a=await self.client();b=await self.client('ShearerBeta')
        pa,ia=await self.equip_item(a,'shears');pb,ib=await self.equip_item(b,'shears');sheep=await self.animal('sheep')
        entered=asyncio.Event();release=asyncio.Event()
        async def wait(event):
            if event.player is pa:entered.set();await release.wait()
        self.server.events.on(AnimalProductEvent,wait)
        task=asyncio.create_task(self.click(a,sheep.entity_id));await asyncio.wait_for(entered.wait(),3)
        await self.click(b,sheep.entity_id);release.set();await task
        self.assertEqual((ia.held.damage,ib.held.damage),(0,1));self.assertEqual(len(self.items.items),1)

    async def test_late_inventory_publication_cancel_keeps_wool_and_latest_metadata(self):
        c=await self.client();p,inv=await self.equip_item(c,'shears');sheep=await self.animal('sheep')
        async def fail(*args):raise asyncio.CancelledError()
        with patch.object(self.inventory,'refresh_inventory',fail):
            with self.assertRaises(asyncio.CancelledError):await self.products.use(p,inv,sheep,inv.held,0)
        await c.barrier()
        self.assertTrue(self.products.is_sheared(sheep));self.assertEqual(inv.held.damage,1)
        self.assertEqual(len(self.items.items),1);self.assertEqual(self.flags(c,sheep)[-1],16)

    async def test_uninstall_resets_metadata_and_removes_sparse_state_and_provider(self):
        c=await self.client();sheep=await self.animal('sheep')
        await self.products.set_color(sheep,'red');await self.products.set_sheared(sheep,True)
        await self.handle.aclose();await c.barrier()
        self.assertEqual(self.flags(c,sheep)[-1],0)
        self.assertFalse(self.products._states or self.products._pending)
        self.assertFalse(hasattr(self.entities,'_metadata_providers'))

    async def test_uninstall_in_product_hook_does_not_consume(self):
        c=await self.client();p,inv=await self.equip_item(c,'bucket');cow=await self.animal()
        self.server.events.on(AnimalProductEvent,lambda event:self.handle.aclose())
        await self.click(c,cow.entity_id)
        self.assertEqual(inv.held,self.inventory.item('bucket'));self.assertFalse(self.items.items)

    async def test_newer_metadata_wins_while_viewer_lock_is_held(self):
        c=await self.client();p=self.player(c);sheep=await self.animal('sheep')
        await c.barrier()
        viewer=self.entities._viewers[p];before=len(c.packets)
        async with viewer.lock:
            first=asyncio.create_task(self.products.set_color(sheep,'blue'));await asyncio.sleep(0)
            second=asyncio.create_task(self.products.set_sheared(sheep,True));await asyncio.sleep(0)
        await asyncio.gather(first,second);await c.barrier()
        values=fixtures.baby_flags(type('Packets',(),{'packets':c.packets[before:]})(),sheep.entity_id,self.products.data['wool_key'])
        self.assertTrue(values);self.assertEqual(set(values),{self.products.wool_state(sheep)})

    async def test_native_64_sheep_states_match_readiness_and_metadata(self):
        fixture=json.loads((Path(__file__).parent/'data/animal_products_native.json').read_bytes())
        sheep=await self.animal('sheep')
        for color,shorn,baby,after,is_shorn,ready in fixture['sheep']:
            await self.entities.set_baby(sheep,baby)
            await self.products.set_color(sheep,color);await self.products.set_sheared(sheep,shorn)
            self.assertEqual(self.products.is_sheared(sheep),is_shorn)
            self.assertEqual(self.products.ready_for_shearing(sheep),ready)
            self.assertEqual(self.products.metadata(sheep),((18,0,after|(16 if is_shorn else 0)),))

    async def test_metadata_provider_collisions_and_default_limit_are_rejected(self):
        sheep=await self.animal('sheep')
        off=self.entities.observe_metadata(lambda entity:((9,3,1.),))
        with self.assertRaises(ValueError):self.entities._metadata(sheep,10.)
        off()
        with self.assertRaises(ValueError):await self.entities.refresh_metadata(sheep,defaults=((18,0,0),(18,0,1)))

class BabyZombieRewardTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import test_zombie_loot as old
        await old.ZombieLootTCPTests.asyncSetUp(self)
        await self.entities.remove(self.entity)
        self.entity=await self.entities.spawn(self.world,'zombie',(2.5,64.,.5),max_health=1.,baby=True)
    async def asyncTearDown(self):
        import test_zombie_loot as old
        await old.ZombieLootTCPTests.asyncTearDown(self)
    async def test_baby_zombie_keeps_items_and_awards_native_twelve_points(self):
        import test_zombie_loot as old
        from mcserver.protocol.buffer import PacketWriter
        from mcserver.protocol.packets.vitals import Attack
        c=await old.ZombieLootTCPTests.client(self)
        await c.send(Attack.ID,PacketWriter().write_varint(self.entity.entity_id).getvalue());await c.barrier()
        self.assertTrue(self.entity.dead)
        self.assertEqual(sum(e.value*e.count for e in self.xp.orbs),12)
        self.assertEqual([i.stack for i in self.items.items],[self.items.inventory.item('rotten_flesh')])
