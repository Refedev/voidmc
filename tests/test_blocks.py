import asyncio
import random
import struct
import unittest
from types import SimpleNamespace
from mcserver import Server, ServerConfig, ChunkBlocks, PlatformGenerator
from mcserver.world.blocks import BlockSection
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.connection import Connection
from mcserver.protocol.state import State
from test_framework import Writer, Client
from tools.fake_client import parse_chunk


def read_states(data):
    """Independent first-section wire reader, including direct palettes."""
    r = PacketReader(data)
    counts = (r.read_short(), r.read_short())
    bits = r.read_ubyte()
    if bits == 0:
        return counts, [r.read_varint()] * 4096
    palette = [r.read_varint() for _ in range(r.read_varint())] if bits <= 8 else None
    values = []
    per_long = 64 // bits
    for _ in range((4096 + per_long-1)//per_long):
        word = struct.unpack('>Q', r.read_bytes(8))[0]
        for j in range(per_long):
            value = word >> (j*bits) & ((1 << bits)-1)
            values.append(palette[value] if palette else value)
    return counts, values[:4096]


class BlockTests(unittest.TestCase):
    def setUp(self):
        self.s = Server()
        self.i = self.s.create_instance('blocks')
        self.e = self.i.encoder

    def test_reads_and_noops_do_not_retain_empty_chunks(self):
        for x in range(1000):
            self.assertEqual(self.i.get_block(x*16, 0, -x*16), 0)
            self.assertFalse(self.i.set_block(x*16, 0, 0, 0))
        self.assertEqual(self.i.modified_chunk_count, 0)
        self.assertEqual(len(self.i.cache), 0)

    def test_negative_coordinates_and_height_edges(self):
        for pos in [(-1,-64,-1), (-16,319,-16), (-17,0,16), (16,16,-17)]:
            self.assertTrue(self.i.set_block(*pos, 1))
            self.assertEqual(self.i.get_block(*pos), 1)
        for pos in [(0,-65,0), (0,320,0), (0.1,0,0), (True,0,0)]:
            with self.assertRaises(ValueError): self.i.get_block(*pos)
        for state in [-1,29873,1.0,True]:
            with self.assertRaises(ValueError): self.i.set_block(0,0,0,state)
        self.assertEqual(self.i.modified_chunk_count,3)

    def test_palette_random_edits_and_churn(self):
        rng = random.Random(43)
        sec = BlockSection()
        reference = [0]*4096
        for _ in range(2500):
            index, state = rng.randrange(4096), rng.randrange(300)
            sec.set(index,state)
            reference[index] = state
        self.assertEqual([sec.value(i)>>1 for i in range(4096)],reference)
        for state in range(1,10000): sec.set(0,state)
        self.assertLessEqual(len(sec.palette),4096)
        for i in range(4096): sec.set(i,1)
        self.assertEqual(sec.bits,0)
        self.assertEqual(len(sec.data),0)
        self.assertEqual(sec.nonair,4096)

    def test_uniform_and_empty_sections(self):
        c = ChunkBlocks()
        c.fill_section(0,1)
        data = self.e.encode_chunk(c)
        self.assertEqual(read_states(data),((4096,0),[1]*4096))
        self.assertEqual(len(data),192)
        c.fill_section(0,0)
        self.assertIs(self.e.encode_chunk(c),self.e.empty_data)

    def test_wire_palette_widths_and_global(self):
        for n in (2,16,17,32,33,256,257,4096):
            c = ChunkBlocks()
            for j in range(n): c.set_block(j%16,-64+j//256,(j//16)%16,j+1)
            data = self.e.encode_chunk(c)
            counts, states = read_states(data)
            self.assertEqual(counts,(n,0))
            self.assertEqual(states[:n],list(range(1,n+1)))
            self.assertTrue(all(v==0 for v in states[n:]))
            decoded = self.e.decode_chunk(data)
            self.assertEqual(read_states(self.e.encode_chunk(decoded)),(counts,states))

    def test_generator_overlay_eviction_invalidation_reset(self):
        self.i.generator = PlatformGenerator()
        self.assertEqual(self.i.get_block(0,63,0),1)
        before = self.i.chunk(0,0).section_data
        self.i.set_block(0,63,0,0)
        self.i.set_block(0,64,0,2)
        after = self.i.chunk(0,0).section_data
        self.assertNotEqual(before,after)
        self.i.invalidate()
        self.i.generator.y = 62
        self.assertEqual(self.i.get_block(0,63,0),0)
        self.assertEqual(self.i.get_block(0,64,0),2)
        self.assertEqual(self.i.chunk(0,0).section_data,after)
        self.i.reset_blocks(0,0)
        self.assertEqual(self.i.get_block(0,64,0),0)
        self.assertEqual(self.i.get_block(0,62,0),1)
        self.assertEqual(self.i.modified_chunk_count,0)

    def test_edits_survive_disabled_cache_and_instance_isolation(self):
        self.s.cfg.chunk_cache_bytes=0
        i = self.s.create_instance('zero')
        i.set_block(0,0,0,1)
        i.chunk(0,0); i.invalidate()
        self.assertEqual(i.get_block(0,0,0),1)
        self.assertEqual(self.i.get_block(0,0,0),0)
        self.assertEqual(len(i.cache),0)
        self.s.remove_instance(i)
        self.assertEqual(i.modified_chunk_count,0)

    def test_fluid_counts_updates_and_same_state_change(self):
        self.i.set_block(0,-64,0,86,fluid=True)
        self.assertEqual(read_states(self.i.chunk(0,0).section_data)[0],(1,1))
        self.assertFalse(self.i.set_block(0,-64,0,86,fluid=True))
        self.assertTrue(self.i.set_block(0,-64,0,86,fluid=False))
        self.assertEqual(read_states(self.i.chunk(0,0).section_data)[0],(1,0))
        self.i.set_block(0,-64,0,0)
        self.assertIs(self.i.chunk(0,0).section_data,self.e.empty_data)

    def test_all_air_variants_do_not_inflate_nonair_count(self):
        c = ChunkBlocks()
        for j,state in enumerate((0,15292,15293)): c.set_block(j,-64,0,state)
        self.assertEqual(read_states(self.e.encode_chunk(c))[0],(0,0))
        self.assertEqual(c.get_block(2,-64,0),15293)

    def test_legacy_bytes_and_biomes_survive_edits(self):
        c = ChunkBlocks()
        c.set_block(1,-64,1,1)
        c._biomes[0] = b'\0\1'
        data = self.e.encode_chunk(c)
        self.i.generator = SimpleNamespace(generate=lambda *a: data)
        self.assertEqual(self.i.get_block(1,-64,1),1)
        self.i.set_block(2,-64,1,2)
        result = self.e.decode_chunk(self.i.chunk(0,0).section_data)
        self.assertEqual(result.get_block(1,-64,1),1)
        self.assertEqual(result.get_block(2,-64,1),2)
        self.assertEqual(result._biomes[0],b'\0\1')

    def test_legacy_fluid_section_fails_without_losing_data(self):
        data = self.e.encode_blocks([(0,-64,0,86)],fluid_counts={0:1})
        self.i.generator = SimpleNamespace(generate=lambda *a:data)
        with self.assertRaises(ValueError): self.i.set_block(0,-64,0,0)
        self.assertEqual(self.i.modified_chunk_count,0)
        self.i.set_block(0,0,0,1)  # another, dry section remains editable
        self.assertEqual(read_states(self.i.chunk(0,0).section_data)[0],(1,1))

    def test_cached_native_fluids_remain_editable(self):
        c=ChunkBlocks(); c.set_block(0,-64,0,86,fluid=True)
        self.i.generator=SimpleNamespace(generate=lambda *a:c)
        self.i.chunk(0,0)
        self.i.set_block(0,-64,0,0)
        self.assertEqual(read_states(self.i.chunk(0,0).section_data)[0],(0,0))

    def test_generator_template_is_not_mutated(self):
        c=ChunkBlocks(); c.set_block(0,0,0,1)
        self.i.generator=SimpleNamespace(generate=lambda *a:c)
        self.i.set_block(0,0,0,2)
        self.assertEqual(c.get_block(0,0,0),1)

    def test_budget_failure_is_atomic(self):
        self.s.cfg.block_store_chunks=1
        self.i.set_block(0,0,0,1)
        with self.assertRaises(MemoryError): self.i.set_block(16,0,0,1)
        self.assertEqual(self.i.get_block(16,0,0),0)
        self.i.reset_blocks()
        self.i.set_block(16,0,0,1)
        self.assertEqual(self.i.modified_chunk_count,1)

    def test_packet_structure_after_mutation(self):
        self.i.set_block(0,0,0,1)
        packet=self.i.chunk(0,0); w=PacketWriter(); packet.write(w)
        self.assertEqual(parse_chunk(PacketReader(w.getvalue()),24)['nonair'],1)


class BlockFrameTests(unittest.IsolatedAsyncioTestCase):
    async def test_frame_cache_uses_new_content_after_mutation(self):
        s=Server(); i=s.create_instance('x')
        c=Connection(s,asyncio.StreamReader(),Writer()); c.set_state(State.PLAY)
        await c.send(i.chunk(0,0)); old=bytes(c.writer.data)
        c.writer.data.clear(); i.set_block(0,0,0,1)
        await c.send(i.chunk(0,0))
        self.assertNotEqual(bytes(c.writer.data),old)
        self.assertLessEqual(s.frame_cache.bytes_used,s.cfg.frame_cache_bytes)


class BlockNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_receives_edited_generator_chunk(self):
        s = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2))
        i = s.create_instance("world", PlatformGenerator())
        s.default_instance = i
        i.chunk(0, 0)  # populate old snapshot
        i.set_block(0, 64, 0, 1)
        listener = await s.start()
        c = await Client.open(listener.sockets[0].getsockname()[1])
        try:
            await c.configure("Builder")
            chunks, _, _ = await c.load()
            self.assertEqual(sum(ch["nonair"] for ch in chunks), 26)
        finally:
            await c.close()
            await s.shutdown()
