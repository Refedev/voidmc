import asyncio
import json
import math
from pathlib import Path
import random
import unittest

from mcserver import (Server,ServerConfig,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent,
    BlockInteractEvent,BlockLootEvent,ItemDropEvent,InventoryChangeEvent,PlayerPositionEvent,
    BlocksChangedEvent,PlayerDeathEvent,PlayerWorldResetEvent,CommandEvent,PlayerLoginEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.inventory import PlayerInventory
from mcserver.protocol.buffer import PacketReader,PacketWriter,ProtocolError
from mcserver.protocol.state import State
from mcserver.protocol.packets.gameplay import (ItemStack,BlockBreakAnimation,SetCreativeSlot,ContainerClick,
    ClientAbilities,SelectHotbar,PickBlock,PlayerDigging,UseItemOn,UseItem,write_position,read_untrusted_slot)
from mcserver.world.mining import mining_data
from mcserver.world.loot import block_loot,UnsupportedLoot
from test_visibility import RecordingClient

REFERENCE=json.loads((Path(__file__).parent/'data/survival_wire.json').read_text(encoding='utf-8'))
IDS=REFERENCE['items']


class Clock:
    def __init__(self):self.now=1000.
    def __call__(self):return self.now
    def advance(self,value):self.now+=value


class Writer:
    def __init__(self):self.data=[]
    def get_extra_info(self,name):return ('127.0.0.1',25565)
    def write(self,data):self.data.append(data)
    async def drain(self):pass
    def close(self):pass
    async def wait_closed(self):pass


def stack(name,count=1):return ItemStack(IDS[name],count)


class SurvivalDataTests(unittest.TestCase):
    def setUp(self):self.m=mining_data();self.d=self.m.data;self.loot=block_loot()
    def state(self,name,**props):return self.d.by_name[name].state(**props)
    def roll(self,name,tool=None,**props):
        return self.loot.roll(self.state(name,**props),tool,(2,63,0),lambda p:0,random.Random(123))
    def test_break_animation_uses_independent_26_1_wire_fixture(self):
        self.assertEqual(BlockBreakAnimation.ID,REFERENCE['break_animation_id'])
        for case in REFERENCE['break_animation']:
            w=PacketWriter();BlockBreakAnimation(case['entity_id'],tuple(case['position']),case['stage']).write(w)
            self.assertEqual(w.getvalue().hex(),case['hex'])
    def test_damage_and_block_state_roundtrip_through_untrusted_slot(self):
        for original in (stack('diamond_pickaxe').with_damage(300),stack('beehive').with_block_state({'honey_level':'5'})):
            w=PacketWriter().write_varint(original.count).write_varint(original.item_id).write_varint(len(original.components)).write_varint(0)
            for kind,payload in original.components:w.write_varint(kind).write_byte_array(payload)
            r=PacketReader(w.getvalue());self.assertEqual(read_untrusted_slot(r),original);self.assertFalse(r.remaining())
            self.assertTrue(self.m.items.valid_item(original))
        self.assertFalse(self.m.items.valid_item(stack('stone').with_damage(1)))
        self.assertFalse(self.m.items.valid_item(stack('diamond_pickaxe').with_damage(1561)))
        self.assertFalse(self.m.items.valid_item(ItemStack(1,1,((3,b'\x01\x00'),))))
    def test_slot_and_untrusted_component_bytes_match_independent_target_schema(self):
        for row in REFERENCE['slots']:
            item=stack(row['name'],row['count'])
            item=item.with_damage(row['value']) if row['component']=='damage' else item.with_block_state(row['value'])
            w=PacketWriter();item.write(w);self.assertEqual(w.getvalue().hex(),row['slot_hex'])
            reader=PacketReader(bytes.fromhex(row['untrusted_hex']))
            self.assertEqual(read_untrusted_slot(reader),item);self.assertFalse(reader.remaining())
    def test_tool_rule_speed_and_harvest_are_independent(self):
        diamond=self.state('diamond_ore')
        self.assertEqual(self.m.tool(diamond,stack('wooden_pickaxe')),(2.,False))
        self.assertEqual(self.m.tool(diamond,stack('iron_pickaxe')),(6.,True))
        self.assertEqual(self.m.tool(self.state('oak_log'),None),(1.,True))
        self.assertEqual(self.m.seconds(self.state('stone'),stack('wooden_pickaxe')),1.15)
        self.assertEqual(self.m.seconds(self.state('oak_log'),None),3.)
        self.assertGreater(self.m.seconds(diamond,stack('wooden_pickaxe')),self.m.seconds(diamond,stack('iron_pickaxe')))
        self.assertEqual(self.m.seconds(self.state('poppy'),None),0.)
        self.assertTrue(math.isinf(self.m.seconds(self.state('bedrock'),stack('diamond_pickaxe'))))
        self.assertTrue(math.isinf(self.m.seconds(self.state('water'),None)))
        self.assertTrue(math.isinf(self.m.seconds(self.state('lava'),None)))

    def test_ore_fortune_formulas_split_large_counts_and_silk_takes_priority(self):
        class Maximum:
            def randint(self, low, high):return high
            def randrange(self, size):return size - 1
        pick = stack('diamond_pickaxe').with_enchantments({'fortune':255})
        def drop(name, tool):
            return self.loot.roll(self.state(name),tool,(0,0,0),lambda p:0,Maximum())
        copper = drop('copper_ore',pick)
        self.assertEqual(sum(s.count for s in copper), 5*256)
        self.assertTrue(all(s.count <= 64 and s.item_id == self.m.items.item_id('raw_copper') for s in copper))
        self.assertEqual(sum(s.count for s in drop('redstone_ore',pick)), 5+255)
        silk = pick.with_enchantments({'fortune':255,'silk_touch':1})
        self.assertEqual(drop('deepslate_lapis_ore',silk), (ItemStack(self.m.items.item_id('deepslate_lapis_ore')),))
    def test_airborne_and_submerged_penalties(self):
        state=self.state('oak_log')
        self.assertEqual(self.m.seconds(state,None,on_ground=False),15.)
        self.assertEqual(self.m.seconds(state,None,submerged=True),15.)
        self.assertEqual(self.m.seconds(state,None,on_ground=False,submerged=True),75.)
    def test_common_loot_and_paired_loot_conditions(self):
        self.assertEqual(self.roll('stone'),(stack('cobblestone'),))
        self.assertEqual(self.roll('grass_block'),(stack('dirt'),))
        self.assertEqual(self.roll('oak_log'),(stack('oak_log'),))
        self.assertEqual(self.roll('oak_slab',type='double'),(stack('oak_slab',2),))
        self.assertEqual(self.roll('oak_door',half='lower'),(stack('oak_door'),))
        self.assertEqual(self.roll('oak_door',half='upper'),())
        self.assertEqual(self.roll('red_bed',part='head'),(stack('red_bed'),))
        self.assertEqual(self.roll('red_bed',part='foot'),())
        self.assertEqual(self.roll('snow',stack('shears'),layers=8),(stack('snowball',8),))
        self.assertEqual(self.roll('oak_leaves',stack('shears')),(stack('oak_leaves'),))
    def test_copy_state_is_preserved_in_canonical_loot(self):
        honey=self.roll('beehive',honey_level=5)
        # Honey is copied only by the Silk Touch branch, absent here.
        self.assertEqual(honey,(stack('beehive'),))
        statue=self.roll('copper_golem_statue',copper_golem_pose='sitting')
        self.assertEqual(statue,(stack('copper_golem_statue').with_block_state({'copper_golem_pose':'sitting'}),))
    def test_seeded_crop_and_leaf_chances_are_bounded(self):
        crops=[];leaves=set();rng=random.Random(321)
        for i in range(100):
            crops.extend(self.loot.roll(self.state('wheat',age=7),None,(0,64,0),lambda p:0,rng))
            leaves.update(s.item_id for s in self.loot.roll(self.state('oak_leaves'),None,(0,64,0),lambda p:0,rng))
        self.assertEqual(sum(s.count for s in crops if s.item_id==IDS['wheat']),100)
        self.assertTrue(100<=sum(s.count for s in crops if s.item_id==IDS['wheat_seeds'])<=400)
        self.assertIn(IDS['oak_sapling'],leaves);self.assertNotIn(IDS['oak_leaves'],leaves)
    def test_survival_clicks_filter_armor_and_never_clone(self):
        inv=PlayerInventory();inv.slots[9]=stack('stone',4)
        inv.click(9,2,3,self.m.items);self.assertIsNone(inv.cursor)
        inv.cursor=stack('stone',4);inv.click(5,0,0,self.m.items)
        self.assertIsNone(inv.slots[5]);self.assertEqual(inv.cursor,stack('stone',4))
        inv.cursor=None;inv.slots[10]=stack('diamond_helmet').with_damage(3)
        inv.click(10,0,1,self.m.items);self.assertEqual(inv.slots[5],stack('diamond_helmet').with_damage(3));self.assertIsNone(inv.slots[10])
        inv.cursor=stack('stone');inv.click(-999,8,5,self.m.items);inv.click(11,9,5,self.m.items);inv.click(-999,10,5,self.m.items)
        self.assertIsNone(inv.slots[11]);self.assertEqual(inv.cursor,stack('stone'))
    def test_differently_damaged_tools_do_not_merge(self):
        inv=PlayerInventory();a=stack('diamond_pickaxe').with_damage(1);b=stack('diamond_pickaxe').with_damage(2)
        inv.slots[9]=a;inv.cursor=b;inv.click(9,0,0,self.m.items)
        self.assertEqual((inv.slots[9],inv.cursor),(b,a))
    def test_compact_name_registry_matches_target_ids(self):
        for name,item_id in IDS.items():
            self.assertEqual(self.m.items.item_id(name),item_id)
            self.assertEqual(self.m.items.item_id('minecraft:'+name),item_id)
            self.assertEqual(self.m.items.item_name(item_id),'minecraft:'+name)
        with self.assertRaises(ValueError):self.m.items.item_id('minecraft:not_an_item')


class SurvivalTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=16),game_mode=0)
        self.inventory=PlayerInventoryModule();self.provider=self.server.install(self.inventory)
        self.creative=CreativeModule(inventory=self.inventory);self.server.install(self.creative)
        self.clock=Clock();self.items=ItemEntitiesModule(self.inventory,auto_tick=False,physics=False,clock=self.clock)
        self.item_handle=self.server.install(self.items)
        self.module=SurvivalModule(self.inventory,self.items,auto_tick=False,clock=self.clock,rng=random.Random(1))
        self.handle=self.server.install(self.module);self.connections=[];self.seq=0
        self.player=await self.add_player('Miner');self.inv=self.inventory.inventories[self.player]
        self.pos=(2,63,0)
    async def asyncTearDown(self):
        for c in self.connections:await c.play.on_close();await c.close()
        await self.server.shutdown()
        self.assertFalse(self.module.miners);self.assertFalse(self.module._jobs);self.assertFalse(self.module._heap)
        self.assertEqual(self.items.reserved_count,0)
    async def add_player(self,name,mode=0):
        c=Connection(self.server,asyncio.StreamReader(),Writer());c.set_state(State.PLAY)
        c.username=name;c.uuid=offline_uuid(name);c.entity_id=self.server.next_entity_id()
        h=c.play;h.instance=self.world;h.joined=True;h.x,h.y,h.z=.5,64.,.5;h.on_ground=True
        h.player.game_mode=mode;h.tracker.update(0,0,2);h._confirmed_center=(0,0);h._confirmed_radius=2
        self.world.players.add(h.player);self.connections.append(c)
        await self.server.events.emit(PlayerJoinEvent(h.player));return h.player
    def state(self,name,**props):return self.module.rules.data.by_name[name].state(**props)
    async def send(self,packet,player=None):
        player=self.player if player is None else player
        event=await self.server.events.emit(PacketReceiveEvent(player.connection,packet));self.assertTrue(event.cancelled)
    async def dig(self,status,pos=None,player=None):
        self.seq+=1;await self.send(PlayerDigging(status,self.pos if pos is None else pos,1,self.seq),player)
    async def equip(self,name,count=1,damage=0,slot=36):
        item=stack(name,count)
        if damage:item=item.with_damage(damage)
        await self.inventory.set_item(self.player,slot,item)
    async def finish(self,pos=None):
        await self.dig(0,pos)
        node=self.module.miners.get(self.player)
        if node is not None:self.clock.advance(node.duration+.00001);await self.dig(2,pos)
    async def test_empty_survival_adventure_and_legacy_creative_starter(self):
        self.assertFalse(any(self.inv.slots))
        adventure=await self.add_player('Adventure',2);creative=await self.add_player('Builder',1)
        self.assertFalse(any(self.inventory.inventories[adventure].slots))
        self.assertEqual(self.inventory.inventories[creative].held,stack('stone',64))
        self.assertIs(self.creative.inventory_owner,self.inventory)
    async def test_mining_exhaustion_is_charged_only_at_successful_world_commit(self):
        costs=[]
        self.module.exhaustion=lambda player,amount,reason:costs.append((player,amount,reason,self.world.get_block(*self.pos)))
        await self.equip('wooden_pickaxe')
        remove=self.server.events.on(BlockInteractEvent,lambda event:setattr(event,'cancelled',True))
        await self.finish();self.assertFalse(costs);self.assertEqual(self.world.get_block(*self.pos),1)
        remove();await self.finish()
        self.assertEqual(costs,[(self.player,.005,'mining',0)])
    async def test_no_creative_packets_or_middle_click_duplication_in_survival(self):
        await self.send(SetCreativeSlot(36,stack('stone',64)));self.assertIsNone(self.inv.held)
        await self.equip('stone',4);await self.send(ContainerClick(0,self.inv.state,36,2,3));self.assertIsNone(self.inv.cursor)
        await self.send(ClientAbilities(2));self.assertFalse(self.inv.flying)
        await self.send(PickBlock(self.pos,False));self.assertEqual(self.inv.held,stack('stone',4))
        await self.inventory.set_item(self.player,36,None);await self.send(PickBlock(self.pos,False));self.assertIsNone(self.inv.held)
    async def test_early_finish_waits_for_deadline_and_spends_durability_once(self):
        await self.equip('wooden_pickaxe');await self.dig(0);node=self.module.miners[self.player]
        await self.dig(2);self.assertEqual(self.world.get_block(*self.pos),1);self.assertFalse(self.items.items)
        self.clock.advance(node.duration-.01);await self.module.tick();self.assertEqual(self.world.get_block(*self.pos),1)
        self.clock.advance(.02);await self.module.tick()
        if self.module._jobs:await asyncio.gather(*tuple(self.module._jobs.values()))
        self.assertEqual(self.world.get_block(*self.pos),0);self.assertEqual(self.inv.held.damage,1)
        self.assertEqual(tuple(e.stack for e in self.items.items),(stack('cobblestone'),))
        await self.dig(2);self.assertEqual(len(self.items.items),1);self.assertFalse(self.module.miners)
    async def test_abort_tool_swap_and_reach_changes_cancel_without_edits(self):
        await self.equip('wooden_pickaxe');await self.dig(0);await self.dig(1)
        self.clock.advance(10);await self.dig(2);self.assertEqual(self.world.get_block(*self.pos),1)
        await self.dig(0);await self.send(SelectHotbar(1));self.assertFalse(self.module.miners)
        await self.send(SelectHotbar(0));await self.dig(0)
        self.player._handler.x=100.;await self.server.events.emit(PlayerPositionEvent(self.player))
        self.assertFalse(self.module.miners);self.assertFalse(self.items.items);self.assertEqual(self.inv.slots[36].damage,0)
    async def test_unbreakable_and_fluids_never_start(self):
        for name in ('bedrock','water','lava','bubble_column'):
            self.world.set_block(*self.pos,self.state(name));await self.dig(0);self.assertFalse(self.module.miners)
            await self.dig(2);self.assertEqual(self.world.get_block(*self.pos),self.state(name))
        self.assertFalse(self.items.items)
    async def test_wrong_tool_breaks_without_drops_but_wears(self):
        self.world.set_block(*self.pos,self.state('diamond_ore'));await self.equip('wooden_pickaxe');await self.finish()
        self.assertEqual(self.world.get_block(*self.pos),0);self.assertFalse(self.items.items);self.assertEqual(self.inv.held.damage,1)
    async def test_correct_tool_loot_and_last_durability_break(self):
        self.world.set_block(*self.pos,self.state('diamond_ore'));await self.equip('diamond_pickaxe',damage=1560);await self.finish()
        self.assertEqual(self.world.get_block(*self.pos),0);self.assertIsNone(self.inv.held)
        self.assertEqual(tuple(e.stack for e in self.items.items),(stack('diamond'),))
    async def test_damaged_tool_pickup_keeps_components_and_remaining_durability(self):
        tool=stack('diamond_pickaxe').with_damage(1559)
        entity=await self.items.spawn(self.world,tool,(.5,64.,.5),pickup_delay=.1)
        self.clock.advance(.2);self.assertTrue(await self.items.pickup(self.player,entity))
        self.assertEqual(self.inv.held,tool);self.assertFalse(entity.alive)
        self.world.set_block(*self.pos,self.state('diamond_ore'));await self.finish()
        self.assertEqual(self.inv.held.damage,1560)
    async def test_instant_flower_does_not_damage_tool(self):
        self.pos=(2,64,0);self.world.set_block(*self.pos,self.state('poppy'));await self.equip('wooden_axe');await self.dig(0)
        self.assertEqual(self.world.get_block(*self.pos),0);self.assertEqual(self.inv.held.damage,0)
        self.assertEqual(tuple(e.stack for e in self.items.items),(stack('poppy'),));self.assertFalse(self.module.miners)
    async def test_cancelled_loot_hook_and_full_item_budget_keep_world_and_tool(self):
        await self.equip('wooden_pickaxe');self.items.max_items=0;await self.finish()
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,0)
        self.items.max_items=1024
        remove=self.server.events.on(BlockLootEvent,lambda e:setattr(e,'cancelled',True));await self.finish();remove()
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,0);self.assertFalse(self.items.items)
    async def test_custom_loot_and_invalid_stack_rejection(self):
        await self.equip('wooden_pickaxe')
        remove=self.server.events.on(BlockLootEvent,lambda e:setattr(e,'stacks',(stack('apple',2),)))
        await self.finish();remove();self.assertEqual(tuple(e.stack for e in self.items.items),(stack('apple',2),))
        self.world.set_block(*self.pos,1)
        remove=self.server.events.on(BlockLootEvent,lambda e:setattr(e,'stacks',(ItemStack(1,99),)))
        await self.finish();remove();self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,1)
    async def test_inventory_mutation_during_await_aborts_reserved_loot(self):
        await self.equip('wooden_pickaxe');entered=asyncio.Event();release=asyncio.Event()
        async def hook(e):entered.set();await release.wait()
        self.server.events.on(ItemDropEvent,hook)
        await self.dig(0);self.clock.advance(2);job=asyncio.create_task(self.dig(2));await entered.wait()
        self.assertEqual(self.items.reserved_count,1)
        self.inv.slots[9]=stack('apple');self.inv.bump();release.set();await job
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,0)
        self.assertFalse(self.items.items);self.assertEqual(self.items.reserved_count,0)
    async def test_death_during_loot_callback_prevents_commit(self):
        await self.equip('wooden_pickaxe')
        async def hook(e):
            await self.server.events.emit(PlayerDeathEvent(self.player,'test',None,'test'))
        self.server.events.on(BlockLootEvent,hook);await self.finish()
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,0);self.assertFalse(self.items.items)
    async def test_stale_block_dependencies_and_memory_budget_are_atomic(self):
        await self.equip('wooden_pickaxe')
        def alter(e):self.world.set_block(*self.pos,self.state('dirt'))
        remove=self.server.events.on(BlockLootEvent,alter);await self.finish();remove()
        self.assertEqual(self.world.get_block(*self.pos),self.state('dirt'));self.assertEqual(self.inv.held.damage,0);self.assertFalse(self.items.items)
        self.world.set_block(*self.pos,1)
        from unittest.mock import patch
        with patch.object(type(self.world),'set_blocks',side_effect=MemoryError('limit')):await self.finish()
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,0);self.assertFalse(self.items.items)
    async def test_door_bed_and_double_slab_drop_once(self):
        for name,props,delta,count in (('oak_door',{'half':'lower'},(0,1,0),1),('red_bed',{'part':'foot','facing':'east'},(1,0,0),1),('oak_slab',{'type':'double'},None,2)):
            pos=(2,64,0);self.pos=pos;block=self.module.rules.data.by_name[name];state=block.state(**props)
            self.world.set_block(*pos,state)
            if delta is not None:
                partner=tuple(a+b for a,b in zip(pos,delta));other={'half':'upper'} if name=='oak_door' else {'part':'head','facing':'east'}
                self.world.set_block(*partner,block.state(**other))
                await self.finish(partner)
                self.assertEqual(self.world.get_block(*partner),0)
            else:await self.finish(pos)
            self.assertEqual(self.world.get_block(*pos),0)
            self.assertEqual(sum(e.stack.count for e in self.items.items if e.stack.item_id==IDS[name]),count)
    async def test_survival_placement_consumes_one_and_failed_plan_preserves_stack(self):
        await self.equip('stone',3)
        p=UseItemOn(0,self.pos,1,(.5,1.,.5),False,False,1);await self.send(p)
        self.assertEqual(self.world.get_block(2,64,0),1);self.assertEqual(self.inv.held,stack('stone',2))
        remove=self.server.events.on(BlockInteractEvent,lambda e:setattr(e,'cancelled',True))
        await self.send(UseItemOn(0,(3,63,0),1,(.5,1.,.5),False,False,2));remove()
        self.assertEqual(self.world.get_block(3,64,0),0);self.assertEqual(self.inv.held,stack('stone',2))
    async def test_paired_placement_costs_one_offhand_item(self):
        await self.equip('oak_door',2,slot=45)
        await self.send(UseItemOn(1,self.pos,1,(.5,1.,.5),False,False,1))
        self.assertEqual(self.inv.slots[45],stack('oak_door'))
        self.assertEqual(self.module.rules.data.block(self.world.get_block(2,65,0)).name,'oak_door')
    async def test_adventure_allows_door_interaction_but_no_mining_or_placement(self):
        self.player.game_mode=2;await self.equip('stone',2)
        await self.dig(0);await self.dig(2);self.assertEqual(self.world.get_block(*self.pos),1)
        await self.send(UseItemOn(0,self.pos,1,(.5,1.,.5),False,False,1));self.assertEqual(self.world.get_block(2,64,0),0)
        door=self.module.rules.data.by_name['oak_door'];self.world.set_block(2,64,0,door.state(half='lower'));self.world.set_block(2,65,0,door.state(half='upper'))
        await self.send(UseItemOn(0,(2,64,0),1,(.5,.5,.5),False,False,2))
        self.assertTrue(door.properties(self.world.get_block(2,64,0))['open']);self.assertEqual(self.inv.held,stack('stone',2))
    async def test_bucket_consumption_and_stacked_empty_bucket_result(self):
        # Eye ray points south/down at a source block outside the player's body.
        self.world.set_block(0,64,2,self.state('water'));self.player._handler.pitch=20.
        await self.equip('bucket',2);await self.send(UseItem(0,1,0.,20.))
        self.assertEqual(self.world.get_block(0,64,2),0);self.assertEqual(self.inv.held,stack('bucket'))
        self.assertIn(stack('water_bucket'),self.inv.slots)
        await self.inventory.set_item(self.player,36,stack('water_bucket'))
        await self.send(UseItem(0,2,0.,45.))
        self.assertEqual(self.inv.held,stack('bucket'))
        self.assertTrue(any(self.module.rules.data.block(self.world.get_block(0,y,z)).name=='water' for y in (63,64) for z in range(1,4)))
    async def test_bounded_miner_heap_and_no_idle_worker(self):
        self.assertIsNone(self.module._worker)
        for i in range(100):
            await self.dig(0);await self.dig(1)
            if i%10==0:await asyncio.sleep(0)
        self.assertFalse(self.module._heap);self.assertFalse(self.module.miners);self.assertIsNone(self.module._worker)
        self.module.auto_tick=True;await self.dig(0);self.assertIsNotNone(self.module._worker)
        await self.dig(1);await asyncio.sleep(0);await asyncio.sleep(0)
        self.assertIsNone(self.module._worker)
    async def test_named_item_api_and_component_placement(self):
        item=self.inventory.item('copper_golem_statue',2,block_state={'copper_golem_pose':'star'})
        await self.inventory.set_item(self.player,36,item)
        await self.send(UseItemOn(0,self.pos,1,(.5,1.,.5),False,False,1))
        self.assertEqual(self.module.rules.data.properties(self.world.get_block(2,64,0))['copper_golem_pose'],'star')
        self.assertEqual(self.inv.held,item.with_count(1))
        with self.assertRaises(ValueError):self.inventory.item('stone',damage=1)
    async def test_max_miners_and_finished_without_client_finish_expire(self):
        self.module.max_miners=1;other=await self.add_player('Other')
        await self.dig(0);node=self.module.miners[self.player]
        await self.dig(0,player=other);self.assertEqual(len(self.module.miners),1)
        self.clock.advance(node.duration+.01);await self.module.tick()
        self.assertIn(self.player,self.module.miners);self.assertEqual(self.world.get_block(*self.pos),1)
        self.clock.advance(2);await self.module.tick();self.assertFalse(self.module.miners);self.assertFalse(self.module._heap)
    async def test_reset_and_ground_change_cancel_active_progress(self):
        await self.dig(0);self.player._handler.on_ground=False
        await self.server.events.emit(PlayerPositionEvent(self.player));self.assertFalse(self.module.miners)
        self.player._handler.on_ground=True;await self.dig(0)
        await self.server.events.emit(PlayerWorldResetEvent(self.player));self.assertFalse(self.module.miners)
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertFalse(self.items.items)
    async def test_eye_outside_vertical_world_does_not_crash(self):
        self.player._handler.y=321.;self.pos=(2,319,0);self.world.set_block(*self.pos,1)
        await self.dig(0);self.assertIn(self.player,self.module.miners)
        await self.dig(1);self.assertEqual(self.world.get_block(*self.pos),1)
    async def test_bucket_overflow_capacity_failure_keeps_source_and_empty_buckets(self):
        self.world.set_block(0,64,2,self.state('water'));await self.equip('bucket',2)
        for slot in range(9,45):
            if slot!=36:self.inv.slots[slot]=stack('stone',64)
        self.inv.bump();self.items.max_items=0
        await self.send(UseItem(0,1,0.,20.))
        self.assertEqual(self.world.get_block(0,64,2),self.state('water'))
        self.assertEqual(self.inv.held,stack('bucket',2));self.assertEqual(self.items.reserved_count,0)
    async def test_uninstall_cancels_deferred_completion_and_releases_drop_reservation(self):
        await self.equip('wooden_pickaxe');entered=asyncio.Event()
        async def hook(e):entered.set();await asyncio.Event().wait()
        self.server.events.on(ItemDropEvent,hook)
        await self.dig(0);await self.dig(2);self.clock.advance(2);await self.module.tick()
        await asyncio.wait_for(entered.wait(),1);self.assertEqual(self.items.reserved_count,1)
        await self.handle.aclose()
        self.assertFalse(self.module._jobs);self.assertFalse(self.module.miners);self.assertEqual(self.items.reserved_count,0)
        self.assertEqual(self.world.get_block(*self.pos),1);self.assertEqual(self.inv.held.damage,0)
    async def test_service_removal_cancels_mining_and_unsubscribes_children(self):
        await self.dig(0);await self.item_handle.aclose()
        self.assertTrue(self.handle._closed);self.assertFalse(self.module.miners);self.assertFalse(self.module._heap)
        self.assertFalse(hasattr(self.inventory,'_survival_service'));self.assertFalse(self.module._jobs)
    async def test_shared_container_respects_survival_clone_policy_and_component_damage(self):
        containers=ContainerModule(self.inventory);self.server.install(containers)
        container=containers.create(rows=1);tool=stack('diamond_pickaxe').with_damage(37)
        await containers.set_item(container,0,tool);self.assertTrue(await containers.open(self.player,container))
        session=containers._sessions[self.player]
        await self.send(ContainerClick(session.window,session.state,0,2,3));self.assertIsNone(self.inv.cursor)
        await self.send(ContainerClick(session.window,session.state,0,0,0))
        self.assertEqual(self.inv.cursor,tool);self.assertIsNone(container.get_item(0))
        with self.assertRaises(ValueError):await containers.set_item(container,0,stack('stone').with_damage(1))


class SurvivalNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=32),game_mode=0);self.server.default_instance=self.world
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.clock=Clock();self.items=ItemEntitiesModule(self.inventory,auto_tick=False,physics=False,clock=self.clock)
        self.server.install(self.items)
        vitals = VitalsModule(clock=self.clock)
        self.server.install(vitals)
        self.xp = ExperienceModule(vitals, physics=False, auto_tick=False, clock=self.clock)
        self.server.install(self.xp)
        self.module=SurvivalModule(self.inventory,self.items,experience=self.xp,auto_tick=False,clock=self.clock)
        self.server.install(self.module);self.server.install(CreativeModule(inventory=self.inventory))
        self.server.events.on(PlayerLoginEvent,lambda e:setattr(e,'game_mode',1 if e.player.username=='Builder' else 0))
        async def barrier(e):await e.player.send_message('barrier')
        self.server.events.on(CommandEvent,barrier)
        listener=await self.server.start();self.port=listener.sockets[0].getsockname()[1];self.clients=[]
    async def asyncTearDown(self):
        for c in self.clients:await c.close()
        await self.server.shutdown()
    async def client(self,name):
        c=await RecordingClient.open(self.port);self.clients.append(c);c.username=name
        await c.configure(name);await c.load();await c.barrier()
        p=next(p for p in self.world.players if p.username==name);p._handler.on_ground=True;return c,p
    async def dig(self,c,status,sequence=1):
        start=len(c.packets);w=PacketWriter().write_varint(status);write_position(w,(2,63,0));w.write_byte(1).write_varint(sequence)
        await c.send(PlayerDigging.ID,w.getvalue());await c.until('acknowledge_player_digging',lambda b:PacketReader(b).read_varint()==sequence,start)
        await c.barrier()
    async def test_tcp_mode_separation_timed_break_and_observer_animation(self):
        a,p=await self.client('Miner');b,viewer=await self.client('Viewer')
        await self.inventory.set_item(p,36,stack('wooden_pickaxe'));await a.barrier()
        await self.dig(a,0);await self.dig(a,2,2);self.assertEqual(self.world.get_block(2,63,0),1)
        body=await b.until('block_break_animation');r=PacketReader(body)
        self.assertEqual(r.read_varint(),p.entity_id);from mcserver.protocol.packets.gameplay import read_position
        self.assertEqual(read_position(r),(2,63,0));self.assertEqual(r.read_byte(),0);self.assertFalse(r.remaining())
        node=self.module.miners[p];self.clock.advance(node.duration+.01);await self.module.tick()
        if self.module._jobs:await asyncio.gather(*tuple(self.module._jobs.values()))
        await a.barrier();await b.barrier();self.assertEqual(self.world.get_block(2,63,0),0)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
        self.assertEqual(tuple(e.stack for e in self.items.items),(stack('cobblestone'),))
        stages=[PacketReader(body).read_rest()[-1] for name,body in b.packets if name=='block_break_animation']
        self.assertIn(255,stages);self.assertFalse(self.module.miners)
        from struct import pack
        packed = pack('>iQi?',2001,(2<<38)|63,1,False)
        self.assertEqual([body for kind,body in b.packets if kind=='world_event'],[packed])
        self.assertFalse(any(kind=='world_event' for kind,_ in a.packets))

    async def test_creative_break_effect_requires_commit_and_strict_native_distance(self):
        from struct import pack
        from mcserver import BlockBreakEvent
        from mcserver.protocol.packets.play import SetPlayerPosition
        builder, _ = await self.client('Builder')
        near, _ = await self.client('Near')
        far, watcher = await self.client('Boundary')
        await far.send(SetPlayerPosition.ID,pack('>dddB',2.,127.,0.,0))
        await far.barrier()
        self.assertEqual(watcher.position,(2.,127.,0.))
        veto = self.server.events.on(BlockBreakEvent,lambda e:setattr(e,'cancelled',True))
        try:
            await self.dig(builder,0)
            await near.barrier()
            self.assertFalse(any(n=='world_event' for n,_ in near.packets))
            self.assertEqual(self.world.get_block(2,63,0),1)
        finally:veto()
        await self.dig(builder,0,2)
        await near.barrier();await far.barrier()
        self.assertEqual(sum(n=='world_event' for n,_ in near.packets),1)
        self.assertFalse(any(n=='world_event' for n,_ in far.packets))
        self.assertFalse(any(n=='world_event' for n,_ in builder.packets))

    async def test_tcp_ore_harvest_and_xp_are_committed_together(self):
        client, player = await self.client('Miner')
        ore = self.module.rules.data.by_name['deepslate_diamond_ore'].state()
        self.world.set_block(2, 63, 0, ore)
        await self.inventory.set_item(player, 36, self.inventory.item('diamond_pickaxe'))
        async def mine(sequence):
            await self.dig(client, 0, sequence)
            self.clock.advance(self.module.miners[player].duration + .01)
            await self.dig(client, 2, sequence+1)

        self.xp.max_items = 0
        await mine(1)
        self.assertEqual(self.world.get_block(2,63,0), ore)
        self.assertFalse(self.items.items)
        self.assertEqual(self.inventory.inventories[player].held.damage, 0)
        self.assertEqual(self.items.reserved_count, 0)
        self.xp.max_items = 8
        start = len(client.packets)
        await mine(3)
        self.assertEqual(self.world.get_block(2,63,0), 0)
        self.assertEqual(self.items.items[0].stack, self.inventory.item('diamond'))
        self.assertIn(sum(o.value*o.count for o in self.xp.orbs), range(3,8))
        self.assertTrue(all(o.position == (2.5,63.5,.5) for o in self.xp.orbs))
        seen = {PacketReader(body).read_varint() for name,body in client.packets[start:] if name=='spawn_entity'}
        self.assertTrue(all(o.entity_id in seen for o in self.xp.orbs))
        previous = tuple((o.entity_id,o.count) for o in self.xp.orbs)
        self.world.set_block(2,63,0,ore)
        await self.inventory.set_item(player,36,self.inventory.item('diamond_pickaxe',enchantments={'silk_touch':1}))
        await mine(5)
        self.assertEqual(self.items.items[-1].stack,self.inventory.item('deepslate_diamond_ore'))
        self.assertEqual(tuple((o.entity_id,o.count) for o in self.xp.orbs), previous)
    async def test_tcp_survival_rejects_creative_slot_and_creative_remains_infinite(self):
        a,p=await self.client('Miner');b,builder=await self.client('Builder')
        await a.send(SetCreativeSlot.ID,PacketWriter().write_short(36).write_varint(64).write_varint(IDS['stone']).write_varint(0).write_varint(0).getvalue())
        await a.barrier();self.assertIsNone(self.inventory.inventories[p].held)
        await self.dig(b,0);self.assertEqual(self.world.get_block(2,63,0),0)
        self.assertFalse(self.items.items);self.assertEqual(self.inventory.inventories[builder].held,stack('stone',64))
