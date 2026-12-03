"""Native Java 26.1 sign bytes, placement and the bounded block entity store."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import unittest

from mcserver import PlatformGenerator, Server
from mcserver.connection import Connection
from mcserver.game_data import game_data
from mcserver.interaction_data import interaction_data
from mcserver.modules.block_rules import BlockInteractionRules, FACES, PlanRejected, offset
from mcserver.modules.signs import SignsModule, _native_signs
from mcserver.protocol.buffer import PacketReader, PacketWriter, ProtocolError
from mcserver.protocol.packets.gameplay import write_position
from mcserver.protocol.packets.signs import BlockEntityData, OpenSignEditor, UpdateSign
from mcserver.world.sign_placement import is_front_text, sign_geometry, support_flags, supported
from mcserver.world.signs import EMPTY_SIGN, EMPTY_LINES, Sign, SignText, strip_sign_formatting


DATA = Path(__file__).parent / 'data'
WIRE = json.loads((DATA / 'signs_native.json').read_bytes())
PLACEMENT = json.loads((DATA / 'sign_placement_native.json').read_bytes())


def body(packet):
    w = PacketWriter()
    packet.write(w)
    return w.getvalue()


class NativeSignTests(unittest.TestCase):
    def test_native_packet_ids_both_sides_and_utf8(self):
        position, lines = tuple(WIRE['position']), tuple(WIRE['update_lines'])
        for front, side in ((True, 'front'), (False, 'back')):
            for name, packet in (('open', OpenSignEditor(position, front)), ('update', UpdateSign(position, front, lines))):
                self.assertEqual(body(packet).hex(), WIRE[f'{name}_{side}_body_hex'])
                self.assertEqual(Connection._encode_packet(packet).hex(), WIRE[f'{name}_{side}_packet_hex'])
            self.assertEqual(UpdateSign.read(PacketReader(bytes.fromhex(WIRE[f'update_{side}_body_hex']))),
                             UpdateSign(position, front, lines))

    def test_native_line_length_uses_utf16_units_and_requires_exact_packet(self):
        cases = [(name, {'ascii': 'a', 'bmp': '界', 'emoji': '🚀'}[name.split('_')[0]]
                        * int(name.split('_')[1]), accepted) for name, accepted in WIRE['decoder_accepts'].items()]
        for name, line, accepted in cases:
            w = PacketWriter()
            write_position(w, (1, 64, 3))
            w.write_bool(False)
            for text in (line, '', '', ''):
                w.write_string(text)
            with self.subTest(name=name):
                if accepted:
                    self.assertEqual(UpdateSign.read(PacketReader(w.getvalue())).lines[0], line)
                else:
                    with self.assertRaises(ProtocolError):
                        UpdateSign.read(PacketReader(w.getvalue()))
                    with self.assertRaises(ValueError):
                        body(UpdateSign((1, 64, 3), True, (line, '', '', '')))
        sample = bytes.fromhex(WIRE['update_front_body_hex'])
        for malformed in (sample[:-1], sample + b'\0'):
            with self.assertRaises(ProtocolError):
                UpdateSign.read(PacketReader(malformed))

    def test_native_live_tags_and_chunk_rows_including_modified_utf8(self):
        row_bytes = {}
        for name, sample in WIRE['samples'].items():
            if name == 'filtered':
                continue
            faces = [SignText(tuple(sample[key]['lines']), sample[key]['color'], sample[key]['glowing'])
                     for key in ('front', 'back')]
            record = Sign(*faces, waxed=sample['waxed'])
            self.assertEqual(record.encode().hex(), sample['nbt_hex'])
            packet = BlockEntityData(tuple(sample['position']), sample['type'], record.encode())
            self.assertEqual(body(packet).hex(), sample['block_entity_body_hex'])
            self.assertEqual(Connection._encode_packet(packet).hex(), sample['block_entity_packet_hex'])
            writer = PacketWriter()
            packet.write_chunk_row(writer)
            row_bytes[name] = writer.getvalue()
            self.assertEqual(row_bytes[name].hex(), sample['chunk_row_hex'])
        self.assertEqual((b'\x02' + row_bytes['two_sided'] + row_bytes['styled_hanging']).hex(), WIRE['chunk_list_hex'])
        self.assertEqual({line: strip_sign_formatting(line) for line in WIRE['stripped_formatting']},
                         WIRE['stripped_formatting'])

    def test_native_support_items_sounds_and_hitbox_geometry(self):
        blocks, items = interaction_data(), game_data()
        flags = bytes(support_flags(state) for state in range(len(blocks.state_blocks)))
        self.assertEqual(hashlib.sha256(flags).hexdigest(), PLACEMENT['support_sha256'])
        for name, first, last, item in PLACEMENT['variants']:
            block = blocks.by_name[name]
            self.assertEqual((block.minimum, block.maximum), (first, last), name)
            self.assertTrue(all(items.item_for_state(state) == item for state in range(first, last + 1)), name)
        for state, cx, cz, yaw in PLACEMENT['geometry']:
            b = blocks.block(state)
            self.assertEqual(sign_geometry(b, state), (cx, cz, yaw), b.properties(state))
        actions, sounds, types, wax = _native_signs()
        self.assertEqual(types, WIRE['block_entity_types'])
        self.assertEqual(wax, PLACEMENT['wax_event'])
        self.assertEqual({name: parts[0] for name, parts in sounds.items()}, PLACEMENT['sounds'])
        for identity, name in actions.items():
            item = name if name in ('honeycomb', 'ink_sac', 'glow_ink_sac') else name + '_dye'
            self.assertEqual(items.item_id(item), identity)

    def test_native_support_examples_for_all_four_variants(self):
        blocks = interaction_data()
        origin = (0, 64, 0)
        neighbors = {offset(origin, face) for face in FACES}
        standing = blocks.by_name['oak_sign'].default
        wall = blocks.by_name['oak_wall_sign'].state(facing='north')
        hanging = blocks.by_name['oak_hanging_sign'].default
        wall_hanging = blocks.by_name['oak_wall_hanging_sign'].state(facing='north')
        for state, *expected in PLACEMENT['support']:
            def sample(position):
                return state if position in neighbors else 0

            actual = [supported(sample, origin, blocks, mode) for mode in (standing, wall, hanging, wall_hanging)]
            actual.append(supported(sample, origin, blocks, wall_hanging, placing=True))
            self.assertEqual(actual, expected, (blocks.block(state).name, state))


class SignsStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('signs', PlatformGenerator(radius=128))
        self.blocks = interaction_data()
        self.standing = self.blocks.by_name['oak_sign']
        self.position = -17, 64, 35

    async def asyncTearDown(self):
        await self.server.shutdown()

    async def test_empty_signs_share_state_and_caches_read_latest_text(self):
        signs = SignsModule()
        handle = self.server.install(signs)
        self.world.set_block(*self.position, self.standing.default)
        self.assertIs(signs.get(self.world, self.position), EMPTY_SIGN)
        first = self.world.chunk(-2, 2)
        self.assertEqual(first.block_entities, b'\0')
        self.assertTrue(await signs.set_text(self.world, self.position, ('Merhaba', '', '', '')))
        next_packet = self.world.chunk(-2, 2)
        self.assertEqual(first.section_data, next_packet.section_data)
        self.assertNotEqual(first.cache_key(), next_packet.cache_key())
        self.assertEqual(next_packet.block_entities[0], 1)
        self.assertEqual(signs.get(self.world, self.position).front.lines[0], 'Merhaba')
        self.assertFalse(await signs.set_text(self.world, self.position, ('Merhaba', '', '', '')))
        wet = self.standing.state(waterlogged=True)
        self.world.set_block(*self.position, wet, fluid=True)
        self.assertEqual(signs.get(self.world, self.position).front.lines[0], 'Merhaba')
        self.world.set_block(*self.position, self.blocks.by_name['spruce_sign'].default)
        self.assertEqual((signs.sign_count, signs.tag_bytes, self.world.chunk(-2, 2).block_entities), (0, 0, b'\0'))
        await handle.aclose()
        self.assertFalse(hasattr(self.server, '_block_entity_sources'))

    async def test_global_column_and_byte_limits_are_atomic_and_reusable(self):
        one_tag = replace(EMPTY_SIGN, front=SignText(('X', '', '', ''))).encode()
        signs = SignsModule(max_signs=2, max_bytes=2 * len(one_tag), max_chunk_signs=1)
        self.server.install(signs)
        first, same, next_chunk = (0, 64, 1), (1, 64, 1), (16, 64, 1)
        for pos in (first, same, next_chunk):
            self.world.set_block(*pos, self.standing.default)
        lines = 'X', '', '', ''
        await signs.set_text(self.world, first, lines)
        with self.assertRaises(MemoryError):
            await signs.set_text(self.world, same, lines)
        await signs.set_text(self.world, next_chunk, lines, front=False)
        with self.assertRaises(MemoryError):
            await signs.set_text(self.world, next_chunk, ('ab', '', '', ''), front=False)
        self.assertEqual(signs.get(self.world, next_chunk).back.lines, lines)
        self.assertTrue(await signs.set_text(self.world, first, EMPTY_LINES))
        await signs.set_text(self.world, same, lines)
        self.world.reset_blocks(0, 0)
        self.assertEqual((signs.sign_count, signs.tag_bytes), (1, len(one_tag)))
        self.server.remove_instance(self.world)
        self.assertEqual((signs.sign_count, signs.tag_bytes), (0, 0))

    async def test_horizontal_ceiling_and_falling_support_apply_through_game_plans(self):
        rules = BlockInteractionRules()
        blocks, world = self.blocks, self.world
        stone = blocks.by_name['stone'].default
        cursor = .5, .5, .5
        standing = rules.place(world, (0, 63, 0), 1, cursor, 27., 10., self.standing.default)
        self.assertEqual(self.standing.properties(standing.changes[0, 64, 0])['rotation'], 9)
        world.set_block(0, 64, 0, stone)
        wall = rules.place(world, (0, 64, 0), 5, cursor, 0., 0., self.standing.default)
        state = wall.changes[1, 64, 0]
        block = blocks.block(state)
        self.assertEqual((block.name, block.properties(state)['facing']), ('oak_wall_sign', 'east'))
        self.assertTrue(is_front_text(block, state, (1, 64, 0), (3., 64., .5)))
        self.assertFalse(is_front_text(block, state, (1, 64, 0), (.5, 64., .5)))
        world.set_block(1, 64, 0, state)
        broken = rules.break_block(world, (0, 64, 0))
        self.assertEqual(broken.changes, {(0, 64, 0): 0, (1, 64, 0): 0})
        world.set_block(3, 66, 0, stone)
        source = rules.water
        world.set_block(3, 65, 0, source, fluid=True)
        hanging_block = blocks.by_name['oak_hanging_sign']
        for sneak, expected_rotation in ((False, 8), (True, 9)):
            hanging = rules.place(world, (3, 66, 0), 0, cursor, 27., -45., hanging_block.default, sneaking=sneak)
            self.assertEqual(hanging_block.properties(hanging.changes[3, 65, 0]),
                             dict(attached=sneak, rotation=expected_rotation, waterlogged=True))
        with self.assertRaises(PlanRejected):
            rules.place(world, (10, 81, 10), 1, cursor, 0., 0., hanging_block.default)
