"""Java 26.1 piston structure, atomic edits and live play-channel coverage."""
import hashlib
import json
from pathlib import Path
import unittest

from mcserver import CommandEvent, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.modules.block_rules import BlockInteractionRules
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.block_events import BlockAction
from mcserver.protocol.packets.gameplay import read_position
from mcserver.protocol.packets.signs import BlockEntityData
from mcserver.world.pistons import piston_data
from test_dust import settle
from test_ender_storage import chunk_rows
from test_visibility import RecordingClient
from test_vitals import Clock


NATIVE = json.loads((Path(__file__).parent / 'data/pistons-native.json').read_bytes())
BASE, HEAD, CARGO, POWER = (15, 64, 0), (16, 64, 0), (17, 64, 0), (14, 64, 0)


def piston_tag(raw):
    reader = PacketReader(raw)

    def text():
        return reader.read_bytes(reader.read_ushort()).decode('utf-8')

    def compound():
        entries = {}
        while (kind := reader.read_ubyte()) != 0:
            key = text()
            value = {1: reader.read_byte, 5: reader.read_float, 8: text, 10: compound}[kind]()
            entries[key] = kind, value
        return entries

    if reader.read_ubyte() != 10:
        raise ValueError('expected compound')
    data = compound()
    if reader.remaining():
        raise ValueError('trailing tag bytes')
    return data


class PistonNativeTests(unittest.TestCase):
    def test_packed_reactions_and_motion_plans_match_java(self):
        data = piston_data()
        metadata = json.loads((Path(__file__).parents[1] / 'mcserver/data/pistons.json').read_bytes())
        values = bytes(map(data.reaction, range(metadata['state_count'])))
        self.assertEqual(hashlib.sha256(values).hexdigest(), metadata['native_sha256'])
        for i, (extends, cells, valid, moved, broken) in enumerate(NATIVE['structures']):
            with self.subTest(case=i):
                states = {(x, y, z): state for x, y, z, state in cells}
                result = data.resolve(lambda pos: states.get(pos, 0), lambda p: -64 <= p[1] < 320,
                                      (0, 64, 0), 5, extends)
                if not valid:
                    self.assertIsNone(result)
                else:
                    self.assertEqual(tuple(set(group) for group in result),
                                     (set(map(tuple, moved)), set(map(tuple, broken))))

    def test_native_action_packets_and_moving_block_tag(self):
        data = piston_data()
        base = data.bases[data.blocks.by_name['piston'].state(facing='east')]
        for action, expected in enumerate(NATIVE['packets'][:3]):
            packet = BlockAction((0, 64, 0), action, base.facing, base.block_id)
            self.assertEqual(Connection._encode_packet(packet).hex(), expected)
        reader = PacketReader(bytes.fromhex(NATIVE['packets'][3]))
        self.assertEqual(reader.read_varint(), BlockEntityData.ID)
        self.assertEqual(read_position(reader), (1, 64, 0))
        self.assertEqual(reader.read_varint(), data.entity_type)
        self.assertEqual(piston_tag(data.tile_tag(base.head, base.facing, 0., True, True)),
                         piston_tag(reader.read_rest()))


class PistonCircuitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=4))
        self.world = self.server.create_instance('pistons', game_mode=1)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.data = piston_data()
        self.redstone = None
        self.addAsyncCleanup(self.server.shutdown)

    def install(self, **options):
        self.redstone = RedstoneModule(auto_tick=False, clock=self.clock, **options)
        return self.server.install(self.redstone)

    def put(self, position, block, **properties):
        state = self.data.blocks.by_name[block].state(**properties)
        self.world.set_block(*position, state)
        return state

    def get(self, position):
        return self.world.get_block(*position)

    async def at(self, tick):
        self.clock.now = self.redstone._tick_origin + tick / 20
        await settle(self, self.redstone)

    def setup_piston(self, kind='sticky_piston'):
        return self.data.bases[self.put(BASE, kind, facing='east')]

    async def test_cross_chunk_extension_retraction_and_single_deadline_slot(self):
        self.install(max_pending=1)
        base = self.setup_piston()
        cargo = self.put(HEAD, 'oak_fence', waterlogged=True)
        self.put(POWER, 'redstone_block')
        await self.at(0)
        self.assertEqual((self.get(BASE), self.get(HEAD), self.get(CARGO)), (base.toggled, base.moving, base.cargo))
        self.assertEqual(len(self.redstone.queue.pending), 1)
        tile = self.world._block_entity_at(CARGO)
        self.assertEqual(piston_tag(tile.tag)['source'], (1, 0))
        await self.at(3)
        self.assertEqual((self.get(HEAD), self.get(CARGO)), (base.head, self.data.dry(cargo)))
        self.put(POWER, 'air')
        await self.at(4)
        self.assertEqual((self.get(BASE), self.get(HEAD), self.get(CARGO)), (base.moving, base.cargo, 0))
        await self.at(7)
        self.assertEqual((self.get(BASE), self.get(HEAD)), (self.data.bases[base.toggled].toggled, self.data.dry(cargo)))
        self.assertFalse(self.redstone.queue.pending or self.redstone.pistons.chunks or self.redstone.pistons.phases)

    async def test_front_power_is_ignored_and_quasi_power_retracts_without_pull(self):
        self.install()
        base = self.setup_piston('piston')
        cargo = self.put(HEAD, 'redstone_block')
        await self.at(0)
        self.assertEqual(self.get(HEAD), cargo)
        diagonal = (14, 65, 0)
        self.put(diagonal, 'redstone_block')
        await self.at(1)
        await self.at(4)
        self.assertEqual(self.get(HEAD), base.head)
        self.put(diagonal, 'air')
        await self.at(5)
        await self.at(8)
        self.assertEqual((self.get(HEAD), self.get(CARGO)), (0, cargo))

    async def test_blocked_push_keeps_layout_and_breakable_releases_loot(self):
        inventory = PlayerInventoryModule(creative_starter=False)
        items = ItemEntitiesModule(inventory, physics=False, auto_tick=False, clock=self.clock)
        self.server.install(inventory)
        self.server.install(items)
        self.install(items=items)
        base = self.setup_piston()
        blocker = self.put(HEAD, 'obsidian')
        self.put(POWER, 'redstone_block')
        await self.at(0)
        self.assertEqual(self.get(HEAD), blocker)
        self.assertFalse(self.data.bases[self.get(BASE)].extended)
        self.put(HEAD, 'dandelion')
        await self.at(1)
        self.assertEqual(self.get(HEAD), base.moving)
        self.assertEqual([item.stack for item in items.items], [inventory.item('dandelion')])
        await self.at(4)
        self.assertEqual(self.get(HEAD), base.head)
        plan = BlockInteractionRules().break_block(self.world, HEAD)
        self.assertEqual(plan.changes, {BASE: 0, HEAD: 0})

    async def test_short_sticky_pulse_drops_cargo_and_uninstall_settles_motion(self):
        handle = self.install()
        base = self.setup_piston()
        stone = self.put(HEAD, 'stone')
        self.put(POWER, 'redstone_block')
        await self.at(0)
        self.put(POWER, 'air')
        await self.at(1)
        self.assertEqual((self.get(BASE), self.get(HEAD), self.get(CARGO)), (base.moving, 0, stone))
        await handle.aclose()
        self.assertEqual((self.get(BASE), self.get(HEAD), self.get(CARGO)), (self.data.bases[base.toggled].toggled, 0, stone))
        self.assertFalse(self.redstone.pistons.chunks or self.redstone.pistons.phases)

    async def test_marker_replacement_and_chunk_reset_release_stale_tiles(self):
        self.install()
        self.setup_piston()
        self.put(HEAD, 'stone')
        self.put(POWER, 'redstone_block')
        await self.at(0)
        self.world.reset_blocks(0, 0)
        replacement = self.put(CARGO, 'glass')
        self.assertIsNone(self.world._block_entity_at(CARGO))
        await self.at(3)
        self.assertEqual((self.get(BASE), self.get(HEAD), self.get(CARGO)), (0, 0, replacement))
        self.assertFalse(self.redstone.pistons.chunks or self.redstone.pistons.phases)

    async def test_play_block_action_and_late_join_tile_state(self):
        self.install()
        base = self.setup_piston()
        self.put(HEAD, 'stone')
        await self.at(0)

        async def barrier(event):
            await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier)
        socket = await self.server.start()
        port = socket.sockets[0].getsockname()[1]

        async def join(name):
            client = await RecordingClient.open(port)
            self.addAsyncCleanup(client.close)
            await client.configure(name)
            await client.load()
            await client.barrier()
            return client

        viewer = await join('Early')
        start = len(viewer.packets)
        self.put(POWER, 'redstone_block')
        await self.at(0)
        packet = await viewer.until('block_action', start=start)
        action = PacketReader(packet)
        self.assertEqual((read_position(action), action.read_ubyte(), action.read_ubyte(), action.read_varint()),
                         (BASE, self.data.extend, base.facing, base.block_id))
        await self.at(2)
        late = await join('Late')
        chunks = [chunk_rows(body) for name, body in late.packets if name == 'map_chunk']
        rows = next(rows for x, z, rows in chunks if (x, z) == (1, 0))
        self.assertEqual(set(rows), {HEAD, CARGO})
        kind, tag = rows[HEAD]
        self.assertEqual((kind, piston_tag(tag)['progress']), (self.data.entity_type, (5, .5)))
        await self.at(3)
        self.assertIsNone(self.world._block_entity_at(HEAD))
