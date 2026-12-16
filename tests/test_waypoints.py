import asyncio
import hashlib
import json
import math
from pathlib import Path
import struct
import unittest
from uuid import UUID

from mcserver import CommandEvent, Server, ServerConfig
from mcserver.events import PlayerFlagsEvent
from mcserver.game_data import game_data
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.visibility import PlayerVisibilityModule, _MASKS
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import PlayerInput
from mcserver.protocol.packets.gamerules import SetGameRule
from mcserver.protocol.packets.hud import TrackedWaypoint
from mcserver.protocol.packets.play import SetPlayerPosition
from test_visibility import RecordingClient


class NativeWaypointTests(unittest.TestCase):
    def test_pinned_26_1_packets_and_head_modifiers(self):
        root = Path(__file__).resolve().parents[1]
        data = json.loads((root / 'tests/data/waypoints_native.json').read_bytes())
        source = (root / 'tools/ExportWaypoints.java').read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(), data['exporter_sha256'])
        self.assertEqual(_MASKS, frozenset(data['masks'].values()))
        for name, item in data['masks'].items():
            self.assertEqual(game_data().item_id(name), item)
        uid = UUID('00112233-4455-6677-8899-aabbccddeeff')
        for name, operation, pos in (
            ('block', 0, (-257, -45, 987654)), ('move', 2, (123, 100, -33)),
            ('chunk', 0, (-17, 333)), ('shift', 2, (222, -3)),
            ('angle', 0, -1.25), ('turn', 2, .5), ('remove', 1, None),
        ):
            with self.subTest(name=name):
                packet = TrackedWaypoint(operation, uid, pos, color=0x123456 if operation == 2 else None)
                writer = PacketWriter().write_varint(packet.ID)
                packet.write(writer)
                self.assertEqual(writer.getvalue().hex(), data['frames'][name])


def parse(payload):
    r = PacketReader(payload)
    op = r.read_varint()
    assert r.read_bool()
    uid = r.read_uuid()
    assert r.read_string() == 'minecraft:default' and not r.read_bool()
    kind = r.read_varint()
    if kind == 3:
        pos = r.read_float()
    else:
        pos = tuple(r.read_varint() for _ in range((0, 3, 2)[kind]))
    assert not r.remaining()
    return op, uid, pos


class LocatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, worker_cores=1))
        self.addAsyncCleanup(self.s.shutdown)
        self.world = self.s.create_instance('lobby')
        self.s.default_instance = self.world
        self.rules = GameRulesModule(authorize=lambda p: p.username == 'Alice')
        self.s.install(self.rules)
        self.inv = PlayerInventoryModule(creative_starter=False)
        self.s.install(self.inv)
        self.flags = {}
        self.visibility = PlayerVisibilityModule(locator_bar=True, equipment=self.inv.equipment,
                                                 extra_flags=lambda p: self.flags.get(p, 0))
        self.handle = self.s.install(self.visibility)
        self.s.events.on(CommandEvent, lambda e: e.player.send_message('barrier'))
        self.port = (await self.s.start()).sockets[0].getsockname()[1]
        self.a, self.pa = await self.join('Alice')
        self.b, self.pb = await self.join('Bob')
        await self.a.barrier()

    async def join(self, name):
        client = await RecordingClient.open(self.port)
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client, next(p for p in self.world.players if p.username == name)

    async def markers(self, client):
        await client.barrier()
        found = [parse(data) for name, data in client.packets if name == 'tracked_waypoint']
        client.packets.clear()
        return found

    async def move(self, client, x, z=.5):
        await client.send(SetPlayerPosition.ID, struct.pack('>dddB', x, 64., z, 1))
        await client.barrier()

    async def test_ack_precision_motion_and_crouch(self):
        uid = self.pa.uuid
        self.assertEqual(await self.markers(self.b), [(0, uid, (0, 0)), (1, uid, ()), (0, uid, (0, 64, 0))])
        self.assertEqual(await self.markers(self.a), [(0, self.pb.uuid, (0, 64, 0))])
        await self.move(self.a, .9)
        self.assertFalse(await self.markers(self.b))
        await self.move(self.a, -.01)
        self.assertEqual(await self.markers(self.b), [(2, uid, (-1, 64, 0))])
        await self.a.send(PlayerInput.ID, b'\x20')
        await self.a.barrier()
        await self.move(self.a, 1.2)
        self.assertEqual(await self.markers(self.b), [(1, uid, ())])
        await self.a.send(PlayerInput.ID, b'\x00')
        await self.a.barrier()
        self.assertEqual(await self.markers(self.b), [(0, uid, (1, 64, 0))])

    async def test_distance_and_receiver_bearing(self):
        uid = self.pa.uuid
        await self.markers(self.b)
        await self.move(self.a, 332.5)
        self.assertEqual(await self.markers(self.b), [(1, uid, ()), (0, uid, (20, 0))])
        await self.move(self.a, 333.)
        gone, bearing = await self.markers(self.b)
        self.assertEqual(gone, (1, uid, ()))
        self.assertEqual(bearing[:2], (0, uid))
        self.assertAlmostEqual(bearing[2], -math.pi / 2, places=6)
        await self.move(self.b, .5, 1.)
        self.assertFalse(await self.markers(self.b))
        await self.move(self.b, .5, 8.)
        change, = await self.markers(self.b)
        self.assertEqual(change[:2], (2, uid))
        self.assertAlmostEqual(change[2], math.atan2(-332.5, -7.5), places=6)

    async def test_equipment_invisibility_spectator_and_rule(self):
        uid = self.pa.uuid
        await self.markers(self.b)
        await self.inv.set_item(self.pa, 5, self.inv.item('carved_pumpkin'))
        self.assertEqual(await self.markers(self.b), [(1, uid, ())])
        await self.inv.set_item(self.pa, 5, None)
        self.assertEqual(await self.markers(self.b), [(0, uid, (0, 64, 0))])
        self.flags[self.pa] = 32
        await self.s.events.emit(PlayerFlagsEvent(self.pa))
        self.assertEqual(await self.markers(self.b), [(1, uid, ())])
        self.flags.clear()
        await self.s.events.emit(PlayerFlagsEvent(self.pa))
        self.assertEqual(await self.markers(self.b), [(0, uid, (0, 64, 0))])
        await self.pa.set_game_mode(3)
        self.assertEqual(await self.markers(self.b), [(1, uid, ())])
        await self.pb.set_game_mode(3)
        self.assertEqual(await self.markers(self.b), [(0, uid, (0, 64, 0))])
        await self.rules.set(self.world, 'locator_bar', False)
        self.assertEqual(await self.markers(self.b), [(1, uid, ())])
        await self.rules.set(self.world, 'locator_bar', True)
        self.assertEqual(await self.markers(self.b), [(0, uid, (0, 64, 0))])
        await self.handle.aclose()
        self.assertEqual(await self.markers(self.b), [(1, uid, ())])
        self.assertFalse(self.visibility._players)

    async def test_world_change_and_disconnect(self):
        await self.markers(self.b)
        other = self.s.create_instance('other')
        self.assertTrue(self.pa.transfer(other))
        await self.a.load()
        await self.a.barrier()
        self.assertEqual(await self.markers(self.b), [(1, self.pa.uuid, ())])
        await self.move(self.a, 2.)
        self.assertFalse(await self.markers(self.b))
        c, pc = await self.join('Clara')
        self.assertEqual(await self.markers(self.b), [(0, pc.uuid, (0, 64, 0))])
        await c.close()
        await self.b.until('tracked_waypoint', lambda body: parse(body) == (1, pc.uuid, ()))
        self.assertNotIn(pc, self.visibility._players[self.pb].profiles)

    async def test_rule_editor_authority_and_shared_position(self):
        c, pc = await self.join('Clara')
        states = self.visibility._players
        await self.markers(self.b)
        await self.markers(c)
        await self.move(self.a, 4.)
        self.assertIs(states[self.pb].profiles[self.pa].marker, states[pc].profiles[self.pa].marker)
        self.assertEqual(await self.markers(self.b), [(2, self.pa.uuid, (4, 64, 0))])
        w = PacketWriter()
        SetGameRule((('minecraft:locator_bar', 'false'),)).write(w)
        await c.send(SetGameRule.ID, w.getvalue())
        await c.barrier()
        self.assertTrue(self.rules.get(self.world, 'locator_bar'))
        self.assertFalse(await self.markers(self.b))
        await self.a.send(SetGameRule.ID, w.getvalue())
        await self.a.barrier()
        self.assertFalse(self.rules.get(self.world, 'locator_bar'))
        self.assertCountEqual(await self.markers(self.b), [(1, self.pa.uuid, ()), (1, pc.uuid, ())])
        await self.move(self.a, 5.)
        self.assertFalse(await self.markers(self.b))
