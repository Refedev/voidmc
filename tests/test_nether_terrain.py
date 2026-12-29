import asyncio
from collections import Counter
from math import floor
import unittest
from unittest.mock import patch

from mcserver import CommandEvent, NetherGenerator, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.lighting import LightingModule
from mcserver.modules.nether_portals import NetherPortalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.world.light_data import light_data
from mcserver.world.nether import BIOMES
from light_helpers import level, light_layers
from test_visibility import RecordingClient
from tools.fake_client import parse_chunk


def world_for(server, generator):
    return server.create_instance('nether',generator,dimension='minecraft:the_nether',biome='minecraft:nether_wastes')


def states_in(chunk):
    values = Counter()
    for section in chunk._sections.values():
        values.update({state>>1:count for state,count in zip(section.palette,section.counts)})
    return values


def chunk_fields(payload, encoder):
    summary = parse_chunk(PacketReader(payload),encoder.section_count)
    reader = PacketReader(payload)
    coord = reader.read_int(),reader.read_int()
    for _ in range(reader.read_varint()):
        reader.read_varint()
        reader.read_bytes(reader.read_varint()*8)
    sections = reader.read_byte_array()
    if reader.read_varint():
        raise AssertionError('terrain should contain no block entities')
    lights = light_layers(reader.read_rest(),encoder.height)
    return coord,sections,lights,summary


class NetherTerrainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server()
        cls.generator = NetherGenerator(42)
        cls.world = world_for(cls.server,cls.generator)
        cls.encoder = cls.world.encoder

    def test_five_biome_palettes_and_biome_specific_decor(self):
        g,e = self.generator,self.encoder
        cases = {
            (-3,0): ('nether_wastes',('netherrack','brown_mushroom')),
            (-7,0): ('soul_sand_valley',('soul_sand','soul_soil','soul_fire')),
            (3,0): ('crimson_forest',('crimson_nylium','crimson_stem','nether_wart_block','shroomlight','weeping_vines')),
            (-4,-4): ('warped_forest',('warped_nylium','warped_stem','warped_wart_block','nether_sprouts')),
            (0,0): ('basalt_deltas',('basalt','blackstone','glowstone')),
        }
        self.assertEqual({biome for biome,_ in cases.values()},set(BIOMES))
        for (cx,cz),(biome,names) in cases.items():
            with self.subTest(biome=biome):
                chunk = g.generate(cx,cz,e)
                self.assertEqual(chunk.get_biome(8,48,8),e.biome_ids['minecraft:'+biome])
                self.assertEqual(g.get_biome(cx*16+8,48,cz*16+8,e),chunk.get_biome(8,48,8))
                counts = states_in(chunk)
                for name in names:
                    self.assertGreater(counts[g.materials[name]],0,name)

    def test_cavern_volume_bedrock_and_unallocated_upper_sections(self):
        g,e = self.generator,self.encoder
        chunk = g.generate(0,0,e)
        self.assertEqual((chunk.min_y,chunk.height,g.sea_level),(0,256,32))
        self.assertFalse(e.has_skylight)
        self.assertFalse(g.is_flat)
        self.assertTrue(all(section<8 for section in chunk._sections))
        for z in range(16):
            for x in range(16):
                self.assertEqual(chunk.get_block(x,0,z),g.materials['bedrock'])
                self.assertEqual(chunk.get_block(x,127,z),g.materials['bedrock'])
                self.assertEqual(chunk.get_block(x,128,z),0)
        self.assertGreater(states_in(chunk)[0],2048)

    def test_lower_passages_and_rock_ledges_match_block_sampler(self):
        g,e = self.generator,self.encoder
        seen = set()
        for cx,cz in ((0,0),(-2,0),(3,0),(-7,0),(0,-5),(11,-6),(-4,-4)):
            columns = g._columns(cx,cz)
            chunk = g.generate(cx,cz,e)
            for index,(ledge,tunnel) in enumerate(zip(columns.ledge,columns.tunnel)):
                x,z = index%16,index//16
                if ledge and 'ledge' not in seen:
                    seen.add('ledge')
                    for y in range(ledge-2,ledge+1):
                        self.assertEqual(chunk.get_block(x,y,z),g.materials['netherrack'])
                        self.assertEqual(g.get_block(cx*16+x,y,cz*16+z,e),g.materials['netherrack'])
                if tunnel and 'tunnel' not in seen:
                    seen.add('tunnel')
                    start = g.sea_level+(tunnel>>4)
                    for y in range(start,start+(tunnel&15)):
                        self.assertEqual(chunk.get_block(x,y,z),0)
                        self.assertEqual(g.get_block(cx*16+x,y,cz*16+z,e),0)
        self.assertEqual(seen,{'ledge','tunnel'})

    def test_decoration_seams_and_scalar_sampler_match_without_column_cache(self):
        g,e = self.generator,self.encoder
        scalar = NetherGenerator(42,sample_cache_bytes=0)
        # Include the eastern crimson forest, its neighbor and negative warped chunks.
        for cx,cz in ((2,0),(3,0),(-5,-4),(-4,-4)):
            chunk = g.generate(cx,cz,e)
            for x in (0,1,7,14,15):
                for z in range(16):
                    for y in range(0,128):
                        expected = scalar.get_block(cx*16+x,y,cz*16+z,e)
                        if expected != chunk.get_block(x,y,z):
                            self.fail(f'divergent state at {(cx*16+x,y,cz*16+z)}')
            self.assertEqual(e.encode_chunk(chunk),e.encode_chunk(scalar.generate(cx,cz,e)))

    def test_lava_sea_and_falling_lava_set_fluid_counts_in_section_header(self):
        g,e = self.generator,self.encoder
        fluids = {g.materials[name]:name for name in ('lava','falling_lava')}
        for coord,label in (((11,-6),'lava'),((3,0),'falling_lava')):
            chunk = g.generate(*coord,e)
            data = e.encode_chunk(chunk)
            found = tuple(e.select_blocks(data,fluids))
            self.assertTrue(any(kind==label for _,_,_,kind in found))
            expected = Counter(y//16 for _,y,_,_ in found)
            self.assertEqual(e.decode_chunk(data)._unknown_fluids,expected)
            self.assertEqual({si:s.fluids for si,s in chunk._sections.items() if s.fluids},expected)
            if label=='lava':
                self.assertTrue(any(y==31 and kind=='lava' for _,y,_,kind in found))

    def test_live_block_edit_in_generated_lava_updates_the_chunk_cache(self):
        g,e = self.generator,self.encoder
        world = world_for(Server(),g)
        original = world.chunk(11,-6).section_data
        x,y,z,_ = next(e.select_blocks(original,{g.materials['lava']:True}))
        self.assertTrue(world.set_block(176+x,y,-96+z,g.materials['netherrack']))
        changed = world.chunk(11,-6).section_data
        self.assertEqual(e.decode_chunk(changed)._unknown_fluids.get(y//16,0),
                         e.decode_chunk(original)._unknown_fluids[y//16]-1)
        self.assertEqual(world.get_block(176+x,y,-96+z),g.materials['netherrack'])

    def test_dry_spawn_has_support_and_headroom(self):
        e = self.encoder
        for seed in (0,42,-31,31415):
            g = NetherGenerator(seed)
            x,y,z = map(floor,g.find_dry_spawn(e))
            ground = g.get_block(x,y-1,z,e)
            self.assertTrue(interaction_data().supports(ground,1))
            self.assertNotEqual(ground,g.materials['magma_block'])
            self.assertGreaterEqual(y,g.sea_level+1)
            self.assertEqual((g.get_block(x,y,z,e),g.get_block(x,y+1,z,e)),(0,0))

    def test_seed_determinism_and_small_cache_budget(self):
        e = self.encoder
        g = NetherGenerator(309,sample_cache_bytes=4000,sample_cache_entries=2)
        before = e.encode_chunk(g.generate(-3,-9,e))
        for index in range(7):
            g.generate(index,-index,e)
        self.assertLessEqual(len(g._samples),2)
        self.assertLessEqual(g._samples.bytes_used,4000)
        self.assertEqual(e.encode_chunk(g.generate(-3,-9,e)),before)
        self.assertNotEqual(e.encode_chunk(NetherGenerator(310).generate(-3,-9,e)),before)
        with self.assertRaises(ValueError):
            g.generate(0,0,self.server.create_instance('overworld').encoder)


class NetherTerrainPortalTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_templates_preserve_fluids_and_concurrent_edits(self):
        server = Server(ServerConfig(worker_cores=4, chunk_workers=2))
        self.addAsyncCleanup(server.shutdown)
        world = world_for(server, NetherGenerator())
        # A generated lava sea ensures the template carries actual fluid flags.
        pos = (174, 75, -145)
        key = pos[0]//16, pos[2]//16
        prepared = await world._prepare_edit_chunks([pos])
        self.assertEqual(server.workers.chunks_offloaded, 1)
        blocks = prepared[key]
        expected = world.generator.generate(*key, world.encoder)
        self.assertTrue(any(s.fluids for s in blocks._sections.values()))
        self.assertFalse(blocks._unknown_fluids)
        self.assertEqual(world.encoder.encode_chunk(blocks), world.encoder.encode_chunk(expected))
        self.assertEqual(world.modified_chunk_count, 0)
        self.assertEqual(len(world.cache), 0)
        marker = (175, 75, -145)
        stone = interaction_data().by_name['stone'].default
        world.set_block(*marker, stone)
        current = world.get_block(*pos)
        update = (*pos, stone, False)
        self.assertTrue(world._set_blocks([update], {pos:current}, 1, 1, prepared=prepared))
        self.assertEqual(world.get_block(*marker), stone)
        self.assertEqual(world.get_block(*pos), stone)
        self.assertFalse(world._set_blocks([(*pos,0,False)], {pos:current}, 1, 1, prepared=prepared))

    async def test_terrain_ready_after_origin_lost_does_not_build_exit(self):
        server = Server(ServerConfig(worker_cores=4, chunk_workers=2))
        self.addAsyncCleanup(server.shutdown)
        source = server.create_instance('overworld')
        world = world_for(server, NetherGenerator())
        portals = NetherPortalModule(source,world,auto_tick=False)
        server.install(portals)
        valid = True
        prepare = type(server.workers).build_edit_chunks

        async def invalidate(workers, spec, coords):
            nonlocal valid
            templates = await prepare(workers, spec, coords)
            valid = False
            return templates

        with patch.object(type(server.workers), 'build_edit_chunks', invalidate):
            frame = await portals._build_exit(world,(0.,75.,-2.),'x', guard=lambda:valid)
        self.assertFalse(valid)
        self.assertIsNone(frame)
        self.assertFalse(portals.frames(world))
        self.assertEqual(world.modified_chunk_count, 0)

    async def test_generated_exit_checks_actual_floor_and_both_paths(self):
        server = Server()
        self.addAsyncCleanup(server.shutdown)
        source = server.create_instance('overworld')
        g = NetherGenerator()
        world = world_for(server,g)
        portals = NetherPortalModule(source,world,auto_tick=False)
        server.install(portals)
        frame = await portals._build_exit(world,(0.,75.,-2.),'x')
        self.assertIsNotNone(frame)
        x,y,z = frame.base
        self.assertEqual(y,g.portal_floor(x,z,world.encoder)+2)
        self.assertLess(max(abs(x),abs(z+2)),16)
        self.assertTrue(portals.geometry.intact(world,frame))
        for along in range(frame.width):
            for side in (-1,1):
                for up in (0,1):
                    self.assertEqual(world.get_block(*frame.cell(along,up,side*2)),0)
                states = [world.get_block(*frame.cell(along,up,side*2)) for up in (-1,-2)]
                self.assertTrue(any(interaction_data().supports(state,1) for state in states))

    async def test_lava_ocean_without_footing_gets_a_supported_exit(self):
        server = Server()
        self.addAsyncCleanup(server.shutdown)
        source = server.create_instance('overworld')
        g = NetherGenerator()
        world = world_for(server,g)
        portals = NetherPortalModule(source,world,auto_tick=False)
        server.install(portals)
        # Check a connected patch of the generated sea, not an artificial void.
        x,z = 174,-145
        self.assertTrue(all(g.portal_floor(x+dx,z+dz,world.encoder) is None
                            for dx in range(-16,17) for dz in range(-16,17)))
        frame = await portals._build_exit(world,(x,75.,z),'x')
        self.assertIsNotNone(frame)
        self.assertEqual(frame.base,(x,75,z))
        for pos in frame.interior():
            self.assertEqual(world.get_block(*pos),portals.geometry.states['x'])
        for pos in frame.outline():
            self.assertEqual(world.get_block(*pos),portals.geometry.obsidian)
        for along in range(frame.width):
            for side in (-1,1):
                self.assertEqual(world.get_block(*frame.cell(along,-1,side)),portals.geometry.obsidian)
                for up in range(frame.height):
                    self.assertEqual(world.get_block(*frame.cell(along,up,side)),0)


class NetherTerrainTCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_biome_lava_and_block_light_in_first_acknowledged_chunk_batch(self):
        server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=3))
        self.addAsyncCleanup(server.shutdown)
        g = NetherGenerator()
        world = world_for(server,g)
        world.spawn = g.find_dry_spawn(world.encoder,52,8)
        server.default_instance = world
        module = LightingModule(world)
        server.install(module)

        async def barrier(event):
            await event.player.send_message('barrier')

        server.events.on(CommandEvent,barrier)
        listener = await server.start()
        client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure('NetherTerrain')
        chunks = {}
        async with asyncio.timeout(10):
            while True:
                _,reader = await client.recv()
                name = client.packets[-1][0]
                if name=='position':
                    await client.send(0,PacketWriter().write_varint(reader.read_varint()).getvalue())
                elif name=='map_chunk':
                    coord,data,lights,summary = chunk_fields(reader.read_rest(),world.encoder)
                    chunks[coord] = data,lights,summary
                elif name=='chunk_batch_finished':
                    self.assertEqual(reader.read_varint(),3)
                    self.assertEqual(len(chunks),3)
                    await client.ack()
                    break
        data,(sky,block),summary = chunks[(3,0)]
        self.assertEqual(summary['sky'],0)
        self.assertFalse(any(sky))
        fluids = {g.materials[name]:name for name in ('lava','falling_lava')}
        states = {**fluids,g.materials['shroomlight']:'shroomlight'}
        seen = set()
        for x,y,z,name in world.encoder.select_blocks(data,states):
            if name not in seen:
                native = light_data().properties[g.materials[name]]>>4
                self.assertGreater(native,0)
                self.assertEqual(level(block,x,y,z,min_y=0),native)
                seen.add(name)
        self.assertEqual(seen,{'lava','falling_lava','shroomlight'})
        chunk = world.encoder.decode_chunk(data)
        self.assertEqual(chunk.get_biome(8,52,8),world.encoder.biome_ids['minecraft:crimson_forest'])
        self.assertGreater(sum(chunk._unknown_fluids.values()),0)
        await client.barrier()
        player, = world.players
        self.assertTrue(player.has_chunk(3,0))
