import copy
import struct
import unittest
from types import SimpleNamespace
from mcserver import Server,ServerConfig,ChunkBlocks
from mcserver.protocol.buffer import PacketReader,ProtocolError
from mcserver.world.biomes import BiomeSection


def read_biomes(raw):
    """Independent target biome-container reader, no production decoder."""
    r=PacketReader(raw);bits=r.read_ubyte()
    if not bits:
        values=[r.read_varint()]*64
    else:
        palette=[r.read_varint() for _ in range(r.read_varint())] if bits<=3 else None
        values=[];per_long=64//bits
        for _ in range((64+per_long-1)//per_long):
            word=struct.unpack('>Q',r.read_bytes(8))[0]
            for shift in range(per_long):
                value=(word>>(shift*bits))&((1<<bits)-1);values.append(palette[value] if palette is not None else value)
        values=values[:64]
    if r.remaining():raise AssertionError('trailing biome container bytes')
    return bits,values


class BiomeTests(unittest.TestCase):
    def setUp(self):self.server=Server();self.world=self.server.create_instance('world');self.encoder=self.world.encoder
    def test_registry65_entries_requires_seven_direct_bits(self):
        self.assertEqual(len(self.encoder.biome_ids),65);self.assertEqual(self.encoder.biome_bits,7)
        with self.assertRaises(TypeError):self.encoder.biome_ids['minecraft:plains']=3
        section=BiomeSection(range(1,65));encoded=section.encode(65)
        self.assertEqual(read_biomes(encoded),(7,list(range(1,65))))
        self.assertEqual(len(encoded),65);self.assertEqual(BiomeSection.decode(encoded,65),section)
    def test_scalar_indirect_and_direct_boundaries(self):
        for count in (1,2,3,8,9,64):
            values=[i%count for i in range(64)];section=BiomeSection(values)
            bits,decoded=read_biomes(section.encode(65))
            self.assertEqual(decoded,values);self.assertEqual(bits,0 if count==1 else ((count-1).bit_length() if count<=8 else 7))
        scalar=BiomeSection(21);self.assertIs(copy.deepcopy(scalar),scalar)
        self.assertIsNone(scalar.indices)
    def test_mutation_collapses_back_to_scalar_without_retaining_unused_palette(self):
        section=BiomeSection(21).with_value(63,40)
        self.assertEqual(section.value(63),40);self.assertEqual(section.value(0),21)
        self.assertEqual(section.with_value(63,21),BiomeSection(21))
        with self.assertRaises(ValueError):section.with_value(0,True)
    def test_chunk_default_is_shared_across_sections_and_local_quart_edits_are_isolated(self):
        chunk=ChunkBlocks();chunk.set_biomes(21);clone=copy.deepcopy(chunk)
        self.assertIs(clone.biomes,chunk.biomes)
        clone.set_biome(3,-63,2,40)
        self.assertEqual(clone.get_biome(0,-64,0),40);self.assertEqual(clone.get_biome(4,-64,0),21)
        self.assertEqual(clone.get_biome(0,-60,0),21);self.assertEqual(chunk.get_biome(0,-64,0),21)
    def test_native_and_legacy_biomes_survive_block_edits_and_fluid_count(self):
        chunk=ChunkBlocks();chunk.set_biomes([i+1 for i in range(64)])
        chunk.set_block(0,-64,0,86,fluid=True)
        encoded=self.encoder.encode_chunk(chunk);decoded=self.encoder.decode_chunk(encoded)
        self.assertEqual(decoded.get_biome(0,-64,0),1);self.assertEqual(decoded.get_biome(15,-49,15),64)
        self.assertEqual(decoded._unknown_fluids[0],1);self.assertGreater(decoded.byte_size,0)
        decoded.set_block(0,0,0,1);again=self.encoder.decode_chunk(self.encoder.encode_chunk(decoded))
        self.assertEqual(again.get_biome(15,-49,15),64)
    def test_instance_edits_are_authoritative_bounded_and_invalidate_future_packets(self):
        old=self.world.chunk(-1,0).section_data
        self.assertTrue(self.world.set_biome(-1,64,0,21));self.assertEqual(self.world.get_biome(-1,65,0),21)
        self.assertNotEqual(self.world.chunk(-1,0).section_data,old);self.world.invalidate()
        self.assertEqual(self.world.get_biome(-1,64,0),21);self.assertEqual(self.world.modified_chunk_count,1)
        self.server.cfg.block_store_chunks=1
        with self.assertRaises(MemoryError):self.world.set_biome(16,64,0,21)
        self.world.reset_blocks();self.assertEqual(self.world.get_biome(-1,64,0),self.encoder.biome_id)
    def test_generator_sparse_biome_query_does_not_allocate_chunk(self):
        def fail(*args):raise AssertionError('chunk generation unnecessary')
        self.world.generator=SimpleNamespace(generate=fail,get_biome=lambda *args:21)
        self.assertEqual(self.world.get_biome(100,64,100),21);self.assertFalse(self.world.cache)
    def test_malformed_palette_and_registry_mismatch_are_rejected(self):
        with self.assertRaises(ValueError):BiomeSection(65).encode(65)
        with self.assertRaises(ProtocolError):BiomeSection.decode(b'\x04'+bytes(32),65)
        with self.assertRaises(ProtocolError):BiomeSection.decode(b'\x00\x41',65)
    def test_unused_out_of_registry_palette_entry_is_still_invalid(self):
        # The second ID is never referenced; the entire wire palette must
        # nevertheless belong to the registry sent during configuration.
        with self.assertRaises(ProtocolError):
            BiomeSection.decode(b'\x01\x02\x00\x41'+bytes(8),65)
