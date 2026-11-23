"""Byte-for-byte section checks against a deliberately simple wire writer."""
import struct
import unittest

from mcserver import ChunkBlocks, Server
from mcserver.protocol.buffer import encode_varint
from mcserver.world.blocks import AIR_STATES, BlockSection


def reference_section(section, biome):
    # This path never uses the production encoder, compact-array expansion,
    # native-endian words, or the production decoder.
    values = [section.value(i) for i in range(4096)]
    states = list(dict.fromkeys(value >> 1 for value, count
                                in zip(section.palette, section.counts) if count))
    nonair = sum(value >> 1 not in AIR_STATES for value in values)
    fluids = sum(value & 1 for value in values)
    result = bytearray(struct.pack('>hh', nonair, fluids))
    if len(states) == 1:
        result.append(0)
        result.extend(encode_varint(states[0]))
    else:
        direct = len(states) > 256
        bits = 15 if direct else max(4, (len(states) - 1).bit_length())
        result.append(bits)
        if not direct:
            result.extend(encode_varint(len(states)))
            for state in states:
                result.extend(encode_varint(state))
        packed = [value >> 1 if direct else states.index(value >> 1) for value in values]
        per_word = 64 // bits
        for first in range(0, 4096, per_word):
            word = sum(value << (offset * bits)
                       for offset, value in enumerate(packed[first:first + per_word]))
            result.extend(struct.pack('>Q', word))
    result.append(0)
    result.extend(encode_varint(biome))
    return bytes(result)


class CompactSectionEncodingTests(unittest.TestCase):
    def setUp(self):
        self.encoder = Server().create_instance('encoding').encoder

    def check(self, section):
        chunk = ChunkBlocks()
        chunk._sections[0] = section
        expected = reference_section(section, self.encoder.biome_id)
        expected += self.encoder.empty_section * (self.encoder.section_count - 1)
        self.assertEqual(self.encoder.encode_chunk(chunk), expected)

    def test_all_compact_widths_and_padded_network_words(self):
        for count in (2, 3, 4, 5, 9, 16, 17, 31, 32, 33, 64, 65, 128, 129, 256):
            with self.subTest(palette=count):
                # Include multi-byte VarInts, air variants, and a wet state.
                palette = [0, 86, *range(128, 128 + count - 2)]
                if count >= 5:
                    palette[-2:] = [15292, 15293]
                indices = bytes((index * 37 + index // count) % count for index in range(4096))
                self.check(BlockSection.from_palette(palette, indices, (86,)))

    def test_equal_state_with_different_fluid_flags_uses_fallback(self):
        section = BlockSection(1)
        section.set(0, 1, True)
        section.set(1, 2)
        self.assertEqual(len(section.palette), 3)
        self.check(section)

    def test_dead_palette_slots_do_not_leak_into_wire_palette(self):
        section = BlockSection.from_palette((0, 1, 2, 3), bytes(index % 4 for index in range(4096)))
        for index in range(2, 4096, 4):
            section.set(index, 1)
        self.assertIn(0, section.counts)
        self.check(section)

    def test_global_palette_uses_fifteen_bit_states(self):
        section = BlockSection()
        for index in range(257):
            section.set(index, 29000 + index)
        self.assertEqual(section.bits, 16)
        self.check(section)

    def test_shrunken_palette_with_wide_storage_uses_correct_indices(self):
        section = BlockSection()
        for index in range(257):
            section.set(index, 1000 + index)
        for index in range(1, 257):
            section.set(index, 1000)
        self.assertEqual(section.bits, 16)
        self.check(section)
