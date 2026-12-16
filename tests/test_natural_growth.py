"""Native crop ticks and the bounded, ACK-gated section scheduler."""
import asyncio
from collections import Counter
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent, ChunkPreparedEvent, PlayerViewEvent
from mcserver.modules.natural_growth import NaturalGrowthModule
from mcserver.modules.creative import CreativeModule
from mcserver.protocol.buffer import PacketWriter, ProtocolError
from mcserver.protocol.packets.gameplay import UseItemOn, write_position
from mcserver.world.blocks import ChunkBlocks
from mcserver.world.growth import growth_rules, mask_position, section_masks
from test_interactions import parse_changes
from test_visibility import NAMES, RecordingClient


NATIVE = json.loads((Path(__file__).parent/'data/growth_native.json').read_bytes())
POS = (-1,64,16)


class Draws:
    def __init__(self, *draws, fraction=0.):
        self.draws = iter(draws)
        self.fraction = fraction
        self.bounds = []

    def randrange(self, bound):
        self.bounds.append(bound)
        draw = next(self.draws, 0)
        assert 0 <= draw < bound
        return draw

    def random(self):
        return self.fraction


class Grid:
    def __init__(self, encoder):
        self.encoder = encoder
        self.cells = {}

    def get_block(self, *pos):
        return self.cells.get(pos, 0)


class GrowthRuleTests(unittest.TestCase):
    def setUp(self):
        self.rules = growth_rules()
        self.blocks = self.rules.blocks.data.by_name
        self.encoder = Server().create_instance('growth').encoder
        self.grid = Grid(self.encoder)

    def put(self, pos, name, **properties):
        state = self.blocks[name].state(**properties)
        self.grid.cells[pos] = state
        return state

    def test_90_native_crop_ticks_preserve_draw_order_and_light(self):
        x,y,z=POS
        self.assertEqual(self.rules.default_speed,3)
        for name,light,moisture,draw,expected,bounds in NATIVE['crop']:
            self.grid.cells.clear()
            if name=='nether_wart':
                self.put((x,y-1,z),'soul_sand')
            else:
                self.put((x,y-1,z),'farmland',moisture=moisture)
            old=self.put(POS,name)
            rng=Draws(draw,0)
            plan=self.rules.plan(self.grid,POS,rng,light=light)
            self.assertEqual(plan.changes.get(POS,old),expected,(name,light,moisture,draw))
            self.assertEqual(rng.bounds,bounds)

    def test_24_native_cane_ticks_cover_ages_and_height_limit(self):
        x,y,z=POS
        above=x,y+1,z
        for age,count,blocked,state,other in NATIVE['cane']:
            self.grid.cells.clear()
            for depth in range(1,count):
                self.put((x,y-depth,z),'sugar_cane')
            old=self.put(POS,'sugar_cane',age=age)
            upper=self.put(above,'stone') if blocked else 0
            plan=self.rules.plan(self.grid,POS,Draws())
            self.assertEqual((plan.changes.get(POS,old),plan.changes.get(above,upper)),(state,other))

    def test_30_native_farmland_ticks_cover_rain_and_waterlogged_support(self):
        x,y,z=POS
        for moisture,wet,planted,state in NATIVE['farm']:
            self.grid.cells.clear()
            old=self.put(POS,'farmland',moisture=moisture)
            if planted:self.put((x,y+1,z),'wheat')
            if wet==1:self.put((x+4,y,z-4),'water')
            if wet==2:self.put((x+4,y+1,z-4),'oak_slab',waterlogged=True)
            if wet==3:self.put((x+5,y,z-4),'water')
            plan=self.rules.plan(self.grid,POS,Draws(),rain=wet==4)
            self.assertEqual(plan.changes.get(POS,old),state,(moisture,wet,planted))

    def test_mature_stem_fruits_in_selected_direction(self):
        x,y,z=POS
        self.put((x,y-1,z),'farmland')
        self.put((x,y-1,z+1),'dirt')
        self.put(POS,'pumpkin_stem',age=7)
        plan=self.rules.plan(self.grid,POS,Draws(0,2),light=9)
        self.assertEqual(plan.changes,{POS:self.blocks['attached_pumpkin_stem'].state(facing='south'),
                                      (x,y,z+1):self.blocks['pumpkin'].default})

    def test_masks_read_uniform_local_and_global_palettes_with_biomes(self):
        e=self.encoder
        chunk=ChunkBlocks(e.min_y,e.height)
        cane=self.blocks['sugar_cane'].default
        chunk.fill_section(4,cane)
        chunk.set_block(2,e.min_y+5*16,0,cane)
        chunk.set_block(15,e.min_y+6*16-1,15,cane)
        chunk.set_block(1,e.min_y+5*16,0,self.blocks['water'].default,fluid=True)
        for state in range(2,302):
            i=state-2
            chunk.set_block(i%16,e.min_y+6*16+i//256,(i//16)%16,state)
        chunk.set_block(15,e.min_y+7*16-1,15,cane)
        chunk.set_biome(0,e.min_y+4*16,0,e.biome_ids['minecraft:swamp'],default=e.biome_id)
        raw=e.encode_chunk(chunk)
        selected={i:m for i,m in section_masks(e,raw,self.rules.flags) if m}
        self.assertEqual(set(selected),{4,5,6})
        self.assertEqual(selected[4].bit_count(),4096)
        self.assertEqual([mask_position(selected[5],rank) for rank in range(2)],[2,4095])
        self.assertEqual(selected[6],1<<4095)
        self.assertEqual(dict(section_masks(e,e.empty_data,self.rules.flags)),{})
        self.assertEqual(e.decode_chunk(raw)._unknown_fluids[5],1)
        with self.assertRaises(ProtocolError):
            list(section_masks(e,raw[:-1],self.rules.flags))


class Viewer:
    def __init__(self, world, position=(.5,64.,.5)):
        self.instance = world
        self.position = position
        self.game_mode = 0
        self.confirmed = set()
        self.connection = SimpleNamespace(play_joined=True,closing=False,send=self.send)
        self.packets = []
        world.players.add(self)

    def has_chunk(self, cx, cz):
        return (cx,cz) in self.confirmed

    async def send(self, packet):
        self.packets.append(packet)


class GrowthScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 0.
        self.server = Server(ServerConfig(simulation_distance=1))
        self.world = self.server.create_instance('growth')
        self.growth = NaturalGrowthModule(auto_tick=False, clock=lambda:self.now,
                                          rng=Draws(), max_sections=8, max_chunks=8)
        self.handle = self.server.install(self.growth)
        self.rules = self.growth.rules.blocks
        self.viewer = Viewer(self.world)

    async def asyncTearDown(self):
        await self.server.shutdown()
        self.assertFalse(self.growth._chunks or self.growth._waiting or self.growth.queue.slots)
        self.assertFalse(hasattr(self.server,'_block_commit_observers'))

    def put(self, pos, name, **properties):
        state = self.rules.data.by_name[name].state(**properties)
        self.world.set_block(*pos,state,fluid=self.rules.basic.fluid(state))
        return state

    async def prepare(self,cx=0,cz=0):
        packet=self.world.chunk(cx,cz)
        await self.server.events.emit(ChunkPreparedEvent(self.viewer,self.world,cx,cz,packet.section_data))

    async def confirm(self,cx=0,cz=0):
        self.viewer.confirmed.add((cx,cz))
        await self.server.events.emit(PlayerViewEvent(self.viewer,((cx,cz),)))

    async def test_simulation_limit_reschedules_confirmed_crops(self):
        pos = (32, 64, 0)
        before = self.put(pos, 'nether_wart')
        await self.prepare(2, 0)
        await self.confirm(2, 0)
        self.assertFalse(self.growth.queue.pending)
        await self.server.set_simulation_distance(2)
        self.assertTrue(self.growth.queue.pending)
        await self.server.set_simulation_distance(1)
        self.assertFalse(self.growth.queue.pending)
        await self.server.set_simulation_distance(2)
        self.now += .051
        self.assertEqual(await self.growth.tick(), 1)
        self.assertEqual(self.world.get_block(*pos), before + 1)

    async def test_default_growth_tracks_live_random_tick_rule(self):
        from mcserver.modules.gamerules import GameRulesModule

        rules = GameRulesModule()
        self.server.install(rules)
        before = self.put((0,64,0), 'nether_wart')
        await self.prepare()
        await self.confirm()
        self.assertTrue(self.growth.queue.pending)
        await rules.set(self.world, 'random_tick_speed', 0)
        self.now = 100.
        self.assertEqual(await self.growth.tick(), 0)
        self.assertEqual(self.world.get_block(0,64,0), before)
        await rules.set(self.world, 'random_tick_speed', 7)
        self.now += .051
        self.assertEqual(await self.growth.tick(), 1)
        self.assertEqual(self.world.get_block(0,64,0), before+1)

    async def test_only_confirmed_in_range_sections_tick_and_two_viewers_share(self):
        pos=(33,64,0)
        start=self.put(pos,'nether_wart')
        await self.prepare(2,0)
        self.assertEqual(self.growth.section_count,1)
        self.assertFalse(self.growth.queue.slots)
        await self.confirm(2,0)
        self.assertFalse(self.growth.queue.slots)
        self.viewer.position=(17.,64.,0.)
        second=Viewer(self.world,(33.,64.,0.))
        second.confirmed.add((2,0))
        await self.server.events.emit(PlayerViewEvent(self.viewer))
        self.assertEqual(len(self.growth.queue.slots),1)
        self.now=.05
        self.assertEqual(await self.growth.tick(),1)
        self.assertEqual(self.world.get_block(*pos),start+1)
        self.assertEqual((len(self.viewer.packets),len(second.packets)),(1,1))
        self.viewer.confirmed.clear()
        second.confirmed.clear()
        await self.server.events.emit(PlayerViewEvent(second))
        self.assertFalse(self.growth.queue.pending or self.growth.section_count)

    async def test_geometric_skip_and_three_attempts_can_share_one_tick(self):
        start=self.put((0,64,0),'nether_wart')
        self.growth.rng=Draws(fraction=.5)
        await self.prepare()
        await self.confirm()
        due, _ = next(iter(self.growth.queue.pending.values()))
        self.assertEqual(due,47.35)
        self.now=1.
        self.assertEqual(await self.growth.tick(),0)
        self.growth.rng=Draws()
        self.now=due
        self.assertEqual(await self.growth.tick(),1)
        self.assertEqual(self.world.get_block(0,64,0), start+1)
        # A fresh section at tick zero has exactly three available draws at .05.
        self.world.reset_blocks()
        self.now=0.
        self.put((0,64,0),'nether_wart')
        self.now=.05
        for _ in range(3):
            self.assertEqual(await self.growth.tick(),1)
        self.assertEqual(self.world.get_block(0,64,0),start+3)
        self.assertFalse(self.growth.queue.slots)

    async def test_raw_changes_during_snapshot_are_merged_before_ack(self):
        self.put((0,64,0),'nether_wart')
        ready,proceed=asyncio.Event(),asyncio.Event()
        async def pause(_):
            ready.set()
            await proceed.wait()
        with patch('mcserver.modules.natural_growth.CooperativeWork.pause',pause):
            capture=asyncio.create_task(self.prepare())
            try:
                await asyncio.wait_for(ready.wait(),1)
                self.put((0,64,0),'air')
                self.put((1,64,0),'nether_wart')
            finally:
                proceed.set()
                await capture
        await self.confirm()
        self.now=.05
        self.assertEqual(await self.growth.tick(),1)
        self.assertEqual(self.world.get_block(0,64,0),0)
        self.assertEqual(self.world.get_block(1,64,0),self.rules.data.by_name['nether_wart'].state(age=1))

    async def test_section_capacity_and_raw_reset_release_work(self):
        self.growth.max_sections=1
        self.put((0,64,0),'nether_wart')
        self.put((0,80,0),'nether_wart')
        await self.prepare()
        await self.confirm()
        self.assertEqual((self.growth.section_count,self.growth.skipped),(1,1))
        self.world.reset_blocks(0,0)
        self.assertEqual(self.growth.section_count,0)
        self.assertFalse(self.growth.queue.pending)
        self.put((0,80,0),'nether_wart')
        self.assertEqual(self.growth.section_count,1)

    async def test_losing_audience_while_waiting_for_light_cancels_growth(self):
        initial=self.put((0,64,0),'wheat')
        await self.prepare()
        await self.confirm()
        ready,release=asyncio.Event(),asyncio.Event()
        async def levels(*args):
            ready.set()
            await release.wait()
            return 15,0
        self.world.lighting=SimpleNamespace(revision=0,_active=True,levels=levels)
        self.now=.05
        tick=asyncio.create_task(self.growth.tick())
        try:
            await asyncio.wait_for(ready.wait(),1)
            self.viewer.confirmed.clear()
            await self.server.events.emit(PlayerViewEvent(self.viewer))
        finally:
            release.set()
            await tick
            self.world.lighting=None
        self.assertEqual(self.world.get_block(0,64,0),initial)
        self.assertFalse(self.growth.queue.slots)


class CaneGenerator:
    def __init__(self):
        self.calls = Counter()

    def generate(self, cx, cz, encoder):
        self.calls[cx,cz] += 1
        if (cx,cz)!=(0,0):
            return None
        rules = growth_rules().blocks
        names=rules.data.by_name
        chunk=ChunkBlocks(encoder.min_y,encoder.height)
        chunk.set_block(2,63,0,names['sand'].default)
        chunk.set_block(2,63,1,rules.water,fluid=True)
        chunk.set_block(2,64,0,names['sugar_cane'].state(age=15))
        return chunk


class GrowthTCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_growth_adds_no_observers_or_deadlines(self):
        server=Server()
        world=server.create_instance('plot')
        module=NaturalGrowthModule(world,random_tick_speed=0)
        server.install(module)
        self.assertFalse(server.events.has(ChunkPreparedEvent) or hasattr(server,'_block_commit_observers'))
        self.assertIsNone(module.queue.worker)
        await server.shutdown()

    async def test_generated_cane_waits_for_wire_ack_with_cache_disabled(self):
        now=0.
        server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_cache_bytes=0,chunk_batch_size=1))
        generator=CaneGenerator()
        world=server.create_instance('growth',generator)
        server.default_instance=world
        module=NaturalGrowthModule(auto_tick=False, clock=lambda:now,rng=Draws())
        server.install(module)
        server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        seen=[]
        server.events.on(BlocksChangedEvent, lambda event:seen.append(event.changes))
        listener=await server.start()
        client=await RecordingClient.open(listener.sockets[0].getsockname()[1])
        try:
            await client.configure('Growth')
            while True:
                packet, reader=await asyncio.wait_for(client.recv(),3)
                if NAMES.get(packet)=='position':
                    await client.send(0,PacketWriter().write_varint(reader.read_varint()).getvalue())
                if NAMES.get(packet)=='chunk_batch_finished':
                    break
            await client.barrier()
            self.assertEqual(generator.calls[0,0],1)
            self.assertEqual(module.section_count,1)
            self.assertFalse(module.queue.slots)
            start=len(client.packets)
            await client.ack()
            await client.until('chunk_batch_finished',start=start)
            self.assertEqual(len(module.queue.slots),1)
            now=.05
            self.assertEqual(await module.tick(),1)
            await client.barrier()
            cane=module.rules.blocks.data.by_name['sugar_cane'].default
            self.assertEqual(parse_changes(client.packets[start:]),{(2,64,0):cane,(2,65,0):cane})
            self.assertEqual(len(seen),1)
            native=world._read_blocks(0,0)
            self.assertEqual(native._sections[(63-world.encoder.min_y)//16].fluids,1)
            decoded=world.encoder.decode_chunk(world.encoder.encode_chunk(native))
            self.assertEqual(decoded._unknown_fluids[(63-world.encoder.min_y)//16],1)
        finally:
            await client.close()
            await server.shutdown()
        self.assertFalse(listener.is_serving() or module.queue.slots or module._chunks or server._tasks)

    async def test_tilled_soil_hydrates_and_planted_crop_grows_over_tcp(self):
        now=0.
        server=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        world=server.create_instance('plot',PlatformGenerator(radius=32))
        server.default_instance=world
        creative=CreativeModule()
        server.install(creative)
        growth=NaturalGrowthModule(world,auto_tick=False,clock=lambda:now,rng=Draws())
        server.install(growth)
        root,leaf=(2,63,0),(2,64,0)
        r=creative.rules
        world.set_block(*root,r.data.by_name['grass_block'].default)
        world.set_block(2,63,1,r.water,fluid=True)
        server.events.on(CommandEvent,lambda event:event.player.send_message('barrier'))
        listener=await server.start()
        client=await RecordingClient.open(listener.sockets[0].getsockname()[1])
        try:
            await client.configure('Gardener')
            await client.load()
            await client.barrier()
            player,=world.players
            self.assertFalse(growth.queue.slots or growth.section_count)
            for seq, item in enumerate(('wooden_hoe','wheat_seeds'),1):
                await creative.set_item(player,36,creative.item(item))
                writer=PacketWriter().write_varint(0)
                write_position(writer,root)
                writer.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
                writer.write_bool(False).write_bool(False).write_varint(seq)
                await client.send(UseItemOn.ID,writer.getvalue())
                await client.barrier()
            self.assertEqual(len(growth.queue.slots),2)
            now=.05
            start=len(client.packets)
            self.assertEqual(await growth.tick(),2)
            await client.barrier()
            self.assertEqual(parse_changes(client.packets[start:]),
                {root:r.data.by_name['farmland'].state(moisture=7),leaf:r.data.by_name['wheat'].state(age=1)})
        finally:
            await client.close()
            await server.shutdown()
        self.assertFalse(listener.is_serving() or growth.queue.slots or server._tasks)
