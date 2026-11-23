"""Native shore-plant support, item placement, and scheduled removal."""
from hashlib import sha256
import json
from pathlib import Path
import unittest

from mcserver import BlockPlaceEvent, CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlockInteractEvent
from mcserver.modules.block_rules import BlockInteractionRules, CANE_SOIL, FACES, LILY_ICE, SOIL, PlanRejected
from mcserver.modules.creative import CreativeModule
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.sugar_cane import SugarCaneSupportModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import PlayerDigging, UseItem, UseItemOn, write_position
from mcserver.world.lava import LavaRules
from mcserver.world.water import WaterRules
from test_interactions import parse_changes
from test_visibility import RecordingClient


NATIVE = json.loads((Path(__file__).parent/'data/shore_native.json').read_bytes())
WATER = (0, 64, 2)
LILY = (0, 65, 2)
SOIL_POS = (2, 64, 0)
CANE = (2, 65, 0)
UPPER = (2, 66, 0)
SIDE_WATER = (2, 64, 1)


def put(world, rules, pos, name, **properties):
    state = rules.data.by_name[name].state(**properties)
    world.set_block(*pos, state, fluid=rules.basic.fluid(state))
    return state


class _Grid:
    def __init__(self):
        self.cells = {}

    def read(self, pos):
        return self.cells.get(pos, 0)


class PlantRuleTests(unittest.TestCase):
    def setUp(self):
        self.rules = BlockInteractionRules()
        self.world = Server().create_instance('shore')

    def test_all_720_native_support_cases_and_every_fluid_state(self):
        r = self.rules
        self.assertEqual(CANE_SOIL, set(NATIVE['tags']['supports_sugar_cane']))
        self.assertEqual(LILY_ICE, set(NATIVE['tags']['supports_lily_pad']))
        self.assertEqual(SOIL, set(NATIVE['tags']['supports_vegetation']))
        self.assertEqual(NATIVE['tags']['supports_sugar_cane_adjacently'], ['frosted_ice'])
        self.assertEqual(NATIVE['items'], [
            [r.lily_item, 'PlaceOnWaterBlockItem', 'Pass'],
            [r.basic.item_id('sugar_cane'), 'BlockItem'],
            [r.basic.item_id('firefly_bush'), 'BlockItem']])
        mask = bytes(r.water_fluid(state) | (r.still_water(state) << 1)
                     | ((r.still_water(state) or state == r.lava) << 2)
                     for state in range(len(r.data.state_blocks)))
        self.assertEqual(sha256(mask).hexdigest(), NATIVE['native_fluid_mask_sha256'])
        grid = _Grid()
        pos = (-1, 64, 16)
        for state, ground, neighbor, flooded, allowed in NATIVE['support']:
            grid.cells = {(-1, 63, 16): ground, (0, 63, 16): neighbor,
                          pos: r.water if flooded else 0}
            self.assertEqual(r._supported(grid,pos,state), allowed, (state, ground, neighbor, flooded))

    def test_lily_aim_uses_native_water_ice_and_outline(self):
        r, world = self.rules, self.world

        def aim(pitch=20., reach=4.5, visible=lambda *_: True):
            return r.lily_pad(world,(.5,65.62,.5),0.,pitch,reach,visible)

        for name, props in (('water', {}), ('ice', {}), ('frosted_ice', {'age':2}),
                            ('oak_slab', {'waterlogged':True}), ('bubble_column', {})):
            put(world,r,WATER,name,**props)
            plan = aim()
            self.assertIsNotNone(plan, name)
            self.assertEqual(plan.changes, {LILY:r.data.by_name['lily_pad'].default})
            self.assertEqual(plan.expected[WATER],world.get_block(*WATER))
        put(world,r,WATER,'water',level=6)
        self.assertIsNone(aim())
        put(world,r,WATER,'water')
        put(world,r,LILY,'water',level=6)
        self.assertIsNone(aim())
        put(world,r,LILY,'air')
        self.assertIsNone(aim(reach=1.4))
        self.assertIsNone(aim(visible=lambda *_:False))
        self.assertIsNone(aim(pitch=float('nan')))
        put(world,r,(0,65,1),'stone')
        self.assertIsNone(aim())

    def test_cane_and_firefly_placement_observe_support(self):
        r, world = self.rules, self.world
        cane = r.data.by_name['sugar_cane'].default
        put(world,r,SOIL_POS,'suspicious_sand')
        put(world,r,SIDE_WATER,'ice')
        with self.assertRaises(PlanRejected):
            r.place(world,SOIL_POS,1,(.5,1.,.5),0.,0.,cane)
        put(world,r,SIDE_WATER,'frosted_ice')
        plan = r.place(world,SOIL_POS,1,(.5,1.,.5),0.,0.,cane)
        self.assertEqual(plan.changes, {CANE:cane})
        put(world,r,CANE,'sugar_cane',age=11)
        self.assertEqual(r.place(world,CANE,1,(.5,1.,.5),0.,0.,cane).changes, {UPPER:cane})
        firefly = r.data.by_name['firefly_bush'].default
        with self.assertRaises(PlanRejected):
            r.place(world,(0,63,1),1,(.5,1.,.5),0.,0.,firefly)
        soil=(0,63,1)
        put(world,r,soil,'mud')
        self.assertEqual(r.place(world,soil,1,(.5,1.,.5),0.,0.,firefly).changes, {(0,64,1):firefly})
        put(world,r,(0,64,1),'firefly_bush')
        self.assertEqual(r.break_block(world,soil).changes, {soil:0,(0,64,1):0})
        self.assertEqual({tuple(row) for row in NATIVE['neighbors']}, set(FACES))
        self.assertEqual(NATIVE['updates'][0],[cane,False,cane,1])
        self.assertEqual(NATIVE['updates'][2],[r.data.by_name['lily_pad'].default,False,0,0])
        self.assertEqual(NATIVE['updates'][4],[firefly,False,0,0])

    def test_water_and_lava_can_enter_native_plant_cells(self):
        water = WaterRules()
        lava = LavaRules(water)
        for state, wet, hot in NATIVE['flow_hosts']:
            self.assertEqual((water._host(state,1), lava._host(state,1)),(wet,hot))


class CaneCheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('shore')
        self.clock = 0.
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, max_items=8, auto_tick=False)
        self.server.install(self.items)
        self.cane = SugarCaneSupportModule(self.items, max_pending=1, auto_tick=False, clock=lambda:self.clock)
        self.handle = self.server.install(self.cane)
        self.fluids = WaterFlowModule(self.items,auto_tick=False,clock=lambda:self.clock)
        self.server.install(self.fluids)
        self.rules = self.cane.rules
        self.state = put(self.world,self.rules,CANE,'sugar_cane')
        put(self.world,self.rules,SOIL_POS,'sand')
        put(self.world,self.rules,SIDE_WATER,'water')

    async def asyncTearDown(self):
        await self.server.shutdown()
        self.assertFalse(self.cane.queue.worker or self.cane.queue.slots or self.cane.queue.heap)
        self.assertFalse(hasattr(self.server,'_sugar_cane_support'))

    async def test_diagonal_water_and_restored_support_do_not_drop_cane(self):
        r, world = self.rules, self.world
        self.assertTrue(await self.fluids.set_block(world,SIDE_WATER,0))
        self.assertFalse(self.cane.queue.slots)
        await self.fluids.set_block(world,(1,65,0),r.data.by_name['stone'].default)
        self.assertEqual(len(self.cane.queue.pending),1)
        self.clock=.049
        self.assertEqual(await self.cane.tick(),0)
        put(world,r,SIDE_WATER,'water')
        self.clock=.05
        self.assertEqual(await self.cane.tick(),1)
        self.assertEqual(world.get_block(*CANE),self.state)
        self.assertFalse(self.items.items or self.cane.queue.slots)

    async def test_stacked_cane_reuses_one_slot_with_separate_tick_and_drop(self):
        r, world = self.rules, self.world
        put(world,r,UPPER,'sugar_cane',age=8)
        self.assertTrue(await self.fluids.set_block(world,SOIL_POS,0))
        self.assertEqual(world.get_block(*CANE),self.state)
        self.clock=.05
        self.assertEqual(await self.cane.tick(),1)
        self.assertEqual(world.get_block(*CANE),0)
        self.assertNotEqual(world.get_block(*UPPER),0)
        self.assertEqual(len(self.cane.queue.slots),1)
        self.assertEqual([item.position for item in self.items.items],[(2.5,65.5,.5)])
        self.clock=.10
        self.assertEqual(await self.cane.tick(),1)
        self.assertEqual(world.get_block(*UPPER),0)
        self.assertEqual([item.stack.item_id for item in self.items.items],[self.cane.item_id]*2)
        self.assertFalse(self.cane.queue.slots or self.cane.queue.heap)

    async def test_capacity_rejects_second_edit_and_world_removal_releases_slot(self):
        r, world = self.rules, self.world
        await self.fluids.set_block(world,SOIL_POS,0)
        other = self.server.create_instance('other')
        put(other,r,CANE,'sugar_cane')
        ground = put(other,r,SOIL_POS,'sand')
        with self.assertRaises(MemoryError):
            await self.fluids.set_block(other,SOIL_POS,0)
        self.assertEqual(other.get_block(*SOIL_POS),ground)
        self.server.remove_instance(world)
        self.assertFalse(self.cane.queue.slots)
        self.assertTrue(await self.fluids.set_block(other,SOIL_POS,0))
        await self.handle.aclose()
        self.assertFalse(self.cane.queue.slots or self.cane._checks)

    async def test_full_drop_pool_retains_uncommitted_check_until_resume(self):
        self.items.max_items=0
        await self.fluids.set_block(self.world,SOIL_POS,0)
        self.clock=.05
        self.assertEqual(await self.cane.tick(),1)
        self.assertEqual(self.world.get_block(*CANE),self.state)
        self.assertIn('item entity limit',self.cane.queue.error)
        self.assertEqual((len(self.cane.queue.slots),self.items.reserved_count),(1,0))
        self.items.max_items=8
        self.cane.queue.resume()
        self.clock=.10
        self.assertEqual(await self.cane.tick(),1)
        self.assertEqual(self.world.get_block(*CANE),0)
        self.assertEqual(len(self.items.items),1)

    async def test_water_flow_washes_firefly_bush_into_existing_item_service(self):
        world,r = self.world,self.rules
        source=(9,65,0)
        target=(9,64,0)
        put(world,r,(9,63,0),'mud')
        put(world,r,target,'firefly_bush')
        await self.fluids.set_block(world,source,r.water)
        self.clock=.25
        await self.fluids.tick()
        self.assertEqual(world.get_block(*target),r.data.by_name['water'].state(level=8))
        self.assertEqual([item.stack for item in self.items.items],[self.inventory.item('firefly_bush')])

    async def test_convenience_write_repairs_missing_fluid_flag(self):
        world,r = self.world,self.rules
        pos=(32,64,0)
        world.set_block(*pos,r.water)
        section=(pos[1]-world.encoder.min_y)//16
        self.assertEqual(world._read_blocks(2,0)._sections[section].fluids,0)
        self.assertTrue(await self.fluids.set_block(world,pos,r.water))
        blocks = world._read_blocks(2,0)
        self.assertEqual(blocks._sections[section].fluids,1)
        decoded = world.encoder.decode_chunk(world.encoder.encode_chunk(blocks))
        self.assertEqual(decoded._unknown_fluids[section],1)
        self.assertFalse(await self.fluids.set_block(world,pos,r.water))
        self.assertFalse(self.cane.queue.slots)


class ShoreTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.world = self.server.create_instance('shore', PlatformGenerator(radius=16), game_mode=0)
        self.server.default_instance = self.world
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False)
        self.server.install(self.items)
        self.survival = SurvivalModule(self.inventory,self.items,auto_tick=False)
        self.server.install(self.survival)
        self.server.install(CreativeModule(inventory=self.inventory))
        self.clock = 0.
        self.cane = SugarCaneSupportModule(self.items,auto_tick=False,clock=lambda:self.clock)
        self.server.install(self.cane)
        self.rules = self.survival.rules
        self.server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        self.listener = await self.server.start()
        self.clients = []
        self.sequence = 0

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.listener.is_serving() or self.server.connections or self.server._tasks)
        self.assertFalse(self.cane.queue.slots or self.cane.queue.worker)

    async def connect(self, name):
        client = await RecordingClient.open(self.listener.sockets[0].getsockname()[1])
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client, next(p for p in self.world.players if p.username==name)

    async def act(self, client, packet_id, writer):
        self.sequence+=1
        writer.write_varint(self.sequence)
        start = len(client.packets)
        await client.send(packet_id,writer.getvalue())
        await client.until('acknowledge_player_digging',lambda body:PacketReader(body).read_varint()==self.sequence,start)
        return parse_changes(client.packets[start:])

    async def use(self, client, hand=0, pitch=20.):
        self.sequence+=1
        start = len(client.packets)
        writer = PacketWriter().write_varint(hand).write_varint(self.sequence).write_float(0.).write_float(pitch)
        await client.send(UseItem.ID,writer.getvalue())
        await client.until('acknowledge_player_digging',lambda body:PacketReader(body).read_varint()==self.sequence,start)
        return parse_changes(client.packets[start:])

    async def use_on(self, client, pos, hand=0):
        writer=PacketWriter().write_varint(hand)
        write_position(writer,pos)
        writer.write_varint(1).write_float(.5).write_float(1.).write_float(.5).write_bool(False).write_bool(False)
        return await self.act(client,UseItemOn.ID,writer)

    async def test_offhand_lily_ray_and_bucket_drop_replicate(self):
        r, world = self.rules,self.world
        put(world,r,WATER,'water')
        actor,player = await self.connect('Lily')
        peer,_ = await self.connect('Observer')
        start = len(peer.packets)
        lily = self.inventory.item('lily_pad',2)
        await self.inventory.set_item(player,45,lily)
        await self.use_on(actor,WATER,1)
        self.assertEqual(world.get_block(*LILY),0)
        self.assertEqual(self.inventory.inventories[player].slots[45],lily)
        state = r.data.by_name['lily_pad'].default
        self.assertEqual((await self.use(actor,hand=1))[LILY],state)
        await peer.barrier()
        self.assertEqual(parse_changes(peer.packets[start:])[LILY],state)
        self.assertEqual(self.inventory.inventories[player].slots[45].count,1)
        await self.inventory.set_item(player,36,self.inventory.item('bucket'))
        self.assertEqual(await self.use(actor,pitch=27.),{WATER:0,LILY:0})
        self.assertEqual(self.inventory.inventories[player].held,self.inventory.item('water_bucket'))
        self.assertEqual([item.stack for item in self.items.items],[self.inventory.item('lily_pad')])
        await peer.barrier()
        self.assertEqual(parse_changes(peer.packets[start:])[LILY],0)
        self.assertTrue(any(name=='spawn_entity' for name,_ in peer.packets[start:]))

    async def test_cancelled_and_stale_lily_plans_preserve_stack(self):
        put(self.world,self.rules,WATER,'water')
        actor,player = await self.connect('Lily')
        lily=self.inventory.item('lily_pad')
        await self.inventory.set_item(player,36,lily)
        off=self.server.events.on(BlockPlaceEvent,lambda event:setattr(event,'cancelled',True))
        await self.use(actor)
        off()
        self.assertEqual(self.world.get_block(*LILY),0)
        off=self.server.events.on(BlockInteractEvent,lambda event:put(self.world,self.rules,WATER,'air'))
        await self.use(actor)
        off()
        self.assertEqual(self.world.get_block(*LILY),0)
        self.assertEqual(self.inventory.inventories[player].held,lily)

    async def test_wire_planting_and_losing_cane_support(self):
        r, world = self.rules,self.world
        put(world,r,SOIL_POS,'sand')
        put(world,r,SIDE_WATER,'water',level=3)
        put(world,r,(-2,63,0),'mud')
        actor,player=await self.connect('Planter')
        await self.inventory.set_item(player,36,self.inventory.item('firefly_bush'))
        firefly=r.data.by_name['firefly_bush'].default
        self.assertEqual((await self.use_on(actor,(-2,63,0)))[(-2,64,0)],firefly)
        self.assertIsNone(self.inventory.inventories[player].held)
        cane=self.inventory.item('sugar_cane',2)
        await self.inventory.set_item(player,45,cane)
        state=r.data.by_name['sugar_cane'].default
        self.assertEqual((await self.use_on(actor,SOIL_POS,1))[CANE],state)
        self.assertEqual(self.inventory.inventories[player].slots[45].count,1)
        from mcserver import PlayerLoginEvent
        self.server.events.on(PlayerLoginEvent,lambda event:setattr(event,'game_mode',1))
        builder,_=await self.connect('Builder')
        writer=PacketWriter().write_varint(0)
        write_position(writer,SOIL_POS)
        writer.write_byte(1)
        self.assertEqual((await self.act(builder,PlayerDigging.ID,writer))[SOIL_POS],0)
        self.assertEqual(world.get_block(*CANE),state)
        start=len(actor.packets)
        self.clock=.05
        self.assertEqual(await self.cane.tick(),1)
        await actor.barrier()
        self.assertEqual(parse_changes(actor.packets[start:])[CANE],0)
        self.assertEqual([item.stack for item in self.items.items],[self.inventory.item('sugar_cane')])
