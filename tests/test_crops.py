"""Native tilling, planting, fertilizing and harvesting through 26.1 gameplay."""
import json
from pathlib import Path
from random import Random
import unittest

from mcserver import BlockInteractEvent, CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.modules.block_rules import BlockInteractionRules, DIRECTION, FACES, offset, relative
from mcserver.modules.creative import CreativeModule
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.pick_item import block_stack
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import PlayerDigging, UseItemOn, read_position, write_position
from test_interactions import parse_changes
from test_visibility import RecordingClient


NATIVE=json.loads((Path(__file__).parent/'data/crops_native.json').read_bytes())
DATA=json.loads((Path(__file__).parents[1]/'mcserver/data/crops.json').read_bytes())
FIELD=(2,63,0)
PLANT=(2,64,0)


class Draws:
    def __init__(self,*draws):
        self.values=iter(draws)
        self.bounds=[]

    def randrange(self,bound):
        self.bounds.append(bound)
        draw=next(self.values,0)
        if not 0<=draw<bound:
            raise AssertionError((draw,bound))
        return draw


class _Blocks:
    def __init__(self,encoder):
        self.encoder=encoder
        self.cells={}

    def get_block(self,*pos):
        return self.cells.get(pos,0)


class CropRuleTests(unittest.TestCase):
    def setUp(self):
        self.rules=BlockInteractionRules()
        self.crops=self.rules.crops
        self.blocks=self.rules.data.by_name
        self.grid=_Blocks(Server().create_instance('plot').encoder)

    def put(self,pos,name,**props):
        state=self.blocks[name].state(**props)
        self.grid.cells[pos]=state
        return state

    def test_native_seed_hierarchy_and_tilling_profiles(self):
        for name,(item,block,state,count) in DATA['seeds'].items():
            self.assertEqual(self.rules.basic.item_id(name),item)
            self.assertEqual(self.rules.basic.block_for_item(item),state)
            self.assertEqual(self.blocks[block].maximum-self.blocks[block].minimum+1,count)
            self.assertEqual(block_stack(self.rules.basic,state,False).item_id,item)
        for item,maximum in DATA['hoes'].items():
            self.assertEqual(self.rules.basic.item_info(int(item))[0],maximum)
        for soil,face,blocked,result,after,sound in NATIVE['till']:
            self.grid.cells.clear()
            previous=self.put(FIELD,soil)
            if blocked:self.put(PLANT,'stone')
            plan=self.crops.till_plan(self.rules,self.grid,FIELD,DIRECTION[face])
            self.assertEqual(plan is not None,result=='Success')
            self.assertEqual(plan.changes[FIELD] if plan else previous,after)
            self.assertEqual(bool(plan and plan.sound),sound)
        self.put(FIELD,'rooted_dirt')
        self.put(PLANT,'stone')
        root=self.crops.till_plan(self.rules,self.grid,FIELD,0)
        self.assertEqual((root.changes[FIELD],root.drop_face),(self.blocks['dirt'].default,0))

    def test_native_crop_support_light_and_soil(self):
        for plant,light,soil,valid in NATIVE['support']:
            self.put(FIELD,soil)
            allowed=self.crops.supported(lambda pos:self.grid.get_block(*pos),PLANT,plant)
            self.assertEqual(allowed and light>=self.crops.light.get(plant,0),valid,(plant,light,soil))

    def test_192_native_bone_meal_results(self):
        for name,before,draw,after,count,result,particles in NATIVE['meal']:
            self.grid.cells.clear()
            self.put(FIELD,'soul_sand' if name=='nether_wart' else 'farmland')
            self.grid.cells[PLANT]=before
            plan=self.crops.meal_plan(self.rules,self.grid,PLANT,Draws(draw,1))
            self.assertEqual(plan is not None,result=='Success')
            self.assertEqual(plan.changes.get(PLANT,before) if plan else before,after,(name,before,draw))
            self.assertEqual(1 if plan is not None else 2,count)
            self.assertEqual(bool(plan and plan.particles),particles)

    def test_native_gourd_fruit_competes_for_a_cell_and_restores_stem(self):
        for stem,direction,light,after,product in NATIVE['fruit']:
            self.grid.cells.clear()
            self.put(FIELD,'farmland')
            self.put(PLANT,stem,age=5)
            target=relative(PLANT,self.crops.directions[direction])
            self.put(relative(target,'down'),'dirt')
            rng=Draws(0,0,direction)
            plan=self.crops.meal_plan(self.rules,self.grid,PLANT,rng,light=light)
            self.assertEqual((plan.changes[PLANT],plan.changes.get(target,0)),(after,product))
            if product:
                self.assertEqual(rng.bounds,[4,13,4])
                self.grid.cells.update(plan.changes)
                broken=self.rules.break_block(self.grid,target)
                self.assertEqual(broken.changes,{target:0,PLANT:self.blocks[stem].state(age=7)})
        target=relative(PLANT,'north')
        self.put(target,'stone')
        self.put(relative(target,'down'),'dirt')
        self.put(PLANT,'pumpkin_stem',age=6)
        plan=self.crops.meal_plan(self.rules,self.grid,PLANT,Draws())
        self.assertEqual(plan.changes,{PLANT:self.blocks['pumpkin_stem'].state(age=7)})

    def test_native_bush_spread_for_every_neighbor_mask(self):
        for mask,expected,direction in NATIVE['bush']:
            self.grid.cells.clear()
            bush=self.put(PLANT,'firefly_bush')
            self.put(FIELD,'mud')
            for index,side in enumerate(self.crops.directions):
                if mask&(1<<index):self.put(relative(relative(PLANT,side),'down'),'mud')
            plan=self.crops.meal_plan(self.rules,self.grid,PLANT,Draws())
            self.assertEqual(plan is not None,expected)
            if expected:
                self.assertEqual(plan.changes,{relative(PLANT,self.crops.directions[direction]):bush})

    def test_native_growth_speed_accounting_for_moisture_and_crowding(self):
        for moisture,around,crowded,expected in NATIVE['growth']:
            self.grid.cells.clear()
            if moisture>=0:
                extent=1 if around else 0
                for dz in range(-extent,extent+1):
                    for dx in range(-extent,extent+1):
                        self.put(offset(FIELD,(dx,0,dz)),'farmland',moisture=moisture)
            if crowded in (1,2):self.put(relative(PLANT,'east'),'wheat')
            if crowded==2:self.put(relative(PLANT,'north'),'wheat')
            if crowded==3:self.put(offset(PLANT,(1,0,-1)),'wheat')
            if crowded==4:self.put(relative(PLANT,'north'),'carrots')
            self.assertEqual(self.crops.growth_speed(lambda pos:self.grid.get_block(*pos),PLANT,'wheat'),expected)


class CropTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world=self.server.create_instance('field',PlatformGenerator(radius=16),game_mode=0)
        self.server.default_instance=self.world
        self.inventory=PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        self.items=ItemEntitiesModule(self.inventory,auto_tick=False)
        self.server.install(self.items)
        self.survival=SurvivalModule(self.inventory,self.items,auto_tick=False,rng=Random(4))
        self.server.install(self.survival)
        self.creative=CreativeModule(inventory=self.inventory)
        self.server.install(self.creative)
        self.rules=self.survival.rules
        self.server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        self.listener=await self.server.start()
        self.clients=[]
        self.sequence=0

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.listener.is_serving() or self.server._tasks or self.server.connections)
        self.assertFalse(self.items.reserved_count)

    def put(self,pos,name,**props):
        state=self.rules.data.by_name[name].state(**props)
        self.world.set_block(*pos,state,fluid=self.rules.basic.fluid(state))
        return state

    async def client(self,name='Gardener'):
        client=await RecordingClient.open(self.listener.sockets[0].getsockname()[1])
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        player=next(p for world in self.server.instances.values() for p in world.players if p.username==name)
        return client,player

    async def action(self,client,packet_id,writer):
        self.sequence+=1
        start=len(client.packets)
        await client.send(packet_id,writer.write_varint(self.sequence).getvalue())
        await client.until('acknowledge_player_digging',lambda body:PacketReader(body).read_varint()==self.sequence,start)
        return client.packets[start:]

    async def use(self,client,pos,hand=0,face=1):
        writer=PacketWriter().write_varint(hand)
        write_position(writer,pos)
        writer.write_varint(face).write_float(.5).write_float(1.).write_float(.5).write_bool(False).write_bool(False)
        return await self.action(client,UseItemOn.ID,writer)

    async def dig(self,client,pos):
        writer=PacketWriter().write_varint(0)
        write_position(writer,pos)
        return await self.action(client,PlayerDigging.ID,writer.write_byte(1))

    def particles(self,packets):
        result=[]
        for name,body in packets:
            if name=='world_event':
                reader=PacketReader(body)
                identity,pos,value,global_event=reader.read_int(),read_position(reader),reader.read_int(),reader.read_bool()
                if identity==1505:result.append((identity,pos,value,global_event))
        return result

    async def test_survival_till_plant_fertilize_and_harvest(self):
        self.put(FIELD,'grass_block')
        actor,player=await self.client()
        observer,_=await self.client('Witness')
        start=len(observer.packets)
        inv=self.inventory.inventories[player]
        await self.inventory.set_item(player,36,self.inventory.item('wooden_hoe'))
        self.assertEqual(parse_changes(await self.use(actor,FIELD))[FIELD],self.rules.data.by_name['farmland'].default)
        self.assertEqual(inv.held.damage,1)
        await observer.barrier()
        sounds=[body for name,body in observer.packets[start:] if name=='sound_effect']
        self.assertEqual(len(sounds),1)
        effect=PacketReader(sounds[0])
        self.assertEqual((effect.read_varint(),effect.read_string()),(0,'minecraft:item.hoe.till'))
        await self.inventory.set_item(player,45,self.inventory.item('wheat_seeds',2))
        wheat=self.rules.data.by_name['wheat']
        self.assertEqual(parse_changes(await self.use(actor,FIELD,1))[PLANT],wheat.default)
        self.assertEqual(inv.slots[45].count,1)
        self.rules.crop_rng=Draws(3,0)
        await self.inventory.set_item(player,45,self.inventory.item('bone_meal',2))
        start=len(observer.packets)
        packets=await self.use(actor,PLANT,1)
        self.assertEqual(parse_changes(packets)[PLANT],wheat.state(age=5))
        self.assertEqual(self.particles(packets),[(1505,PLANT,15,False)])
        self.assertEqual(inv.slots[45].count,1)
        await self.use(actor,PLANT,1)
        self.assertIsNone(inv.slots[45])
        self.assertEqual(self.world.get_block(*PLANT),wheat.state(age=7))
        await observer.barrier()
        self.assertEqual(self.particles(observer.packets[start:]),[(1505,PLANT,15,False)]*2)
        await self.inventory.set_item(player,36,None)
        self.assertEqual(parse_changes(await self.dig(actor,PLANT))[PLANT],0)
        self.assertIn(self.inventory.item('wheat'),[item.stack for item in self.items.items])

    async def test_beetroot_zero_growth_mature_and_cancelled_actions(self):
        self.put(FIELD,'farmland')
        initial=self.put(PLANT,'beetroots')
        actor,player=await self.client()
        inv=self.inventory.inventories[player]
        self.rules.crop_rng=Draws(0,3)
        meal=self.inventory.item('bone_meal',3)
        await self.inventory.set_item(player,36,meal)
        self.assertEqual(self.particles(await self.use(actor,PLANT)),[(1505,PLANT,15,False)])
        self.assertEqual((inv.held.count,self.world.get_block(*PLANT)),(2,initial))
        off=self.server.events.on(BlockInteractEvent,lambda event:setattr(event,'cancelled',True))
        self.assertEqual(self.particles(await self.use(actor,PLANT)),[])
        off()
        self.assertEqual((inv.held.count,self.world.get_block(*PLANT)),(2,initial))
        self.put(PLANT,'beetroots',age=3)
        self.assertEqual(self.particles(await self.use(actor,PLANT)),[])
        self.assertEqual(inv.held.count,2)

    async def test_rooted_dirt_drop_capacity_and_tool_break_are_atomic(self):
        rooted=self.put(FIELD,'rooted_dirt')
        self.put(PLANT,'stone')
        actor,player=await self.client()
        inv=self.inventory.inventories[player]
        hoe=self.inventory.item('wooden_hoe',damage=DATA['hoes'][str(self.rules.basic.item_id('wooden_hoe'))]-1)
        await self.inventory.set_item(player,45,hoe)
        self.items.max_items=0
        await self.use(actor,FIELD,1,face=0)
        self.assertEqual((inv.slots[45],self.world.get_block(*FIELD)),(hoe,rooted))
        self.items.max_items=8
        await self.use(actor,FIELD,1,face=0)
        self.assertIsNone(inv.slots[45])
        self.assertEqual(self.world.get_block(*FIELD),self.rules.data.by_name['dirt'].default)
        item,=self.items.items
        self.assertEqual(item.stack,self.inventory.item('hanging_roots'))
        self.assertEqual(item.position[1],62.75)

    async def test_creative_stem_attachment_and_fruit_break_preserve_seed(self):
        self.server.events.on(PlayerLoginEvent,lambda event:setattr(event,'game_mode',1))
        self.put(FIELD,'farmland')
        self.put(PLANT,'melon_stem',age=5)
        fruit=relative(PLANT,'north')
        self.put(relative(fruit,'down'),'dirt')
        actor,player=await self.client()
        meal=self.inventory.item('bone_meal',2)
        await self.inventory.set_item(player,36,meal)
        self.creative.rules.crop_rng=Draws(0,0,0)
        states=parse_changes(await self.use(actor,PLANT))
        self.assertEqual(states[fruit],self.rules.data.by_name['melon'].default)
        self.assertEqual(states[PLANT],self.rules.data.by_name['attached_melon_stem'].state(facing='north'))
        self.assertEqual(self.inventory.inventories[player].held,meal)
        self.assertFalse(self.items.items)
        states=parse_changes(await self.dig(actor,fruit))
        self.assertEqual(states,{fruit:0,PLANT:self.rules.data.by_name['melon_stem'].state(age=7)})
        self.assertFalse(self.items.items)

    async def test_lighting_checks_planting_then_allows_it_under_lamp(self):
        light=LightingModule(self.world,coalesce_delay=.001)
        self.server.install(light)
        self.put(FIELD,'farmland')
        for direction in FACES[2:]:
            self.put(offset(PLANT,direction),'stone')
        lamp=relative(PLANT,'up')
        self.put(lamp,'stone')
        actor,player=await self.client()
        await self.inventory.set_item(player,36,self.inventory.item('wheat_seeds',2))
        inv=self.inventory.inventories[player]
        self.assertLess(max(await light.levels(self.world,*PLANT)),8)
        await self.use(actor,FIELD)
        self.assertEqual((self.world.get_block(*PLANT),inv.held.count),(0,2))
        self.put(lamp,'sea_lantern')
        self.assertGreaterEqual(max(await light.levels(self.world,*PLANT)),8)
        await self.use(actor,FIELD)
        self.assertEqual((self.world.get_block(*PLANT),inv.held.count),(self.rules.data.by_name['wheat'].default,1))

    async def test_water_washes_a_crop_and_publishes_seed_drop(self):
        time=0.
        flow=WaterFlowModule(self.items,auto_tick=False,clock=lambda:time)
        self.server.install(flow)
        self.put(FIELD,'farmland')
        self.put(PLANT,'wheat')
        actor,_=await self.client()
        source=relative(PLANT,'up')
        await flow.set_block(self.world,source,self.rules.water)
        time=.25
        start=len(actor.packets)
        await flow.tick()
        await actor.barrier()
        self.assertEqual(parse_changes(actor.packets[start:])[PLANT],self.rules.data.by_name['water'].state(level=8))
        self.assertEqual([item.stack for item in self.items.items],[self.inventory.item('wheat_seeds')])
        self.assertTrue(any(name=='spawn_entity' for name,_ in actor.packets[start:]))
