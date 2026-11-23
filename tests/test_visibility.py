import asyncio
import math
import struct
import unittest
import uuid
from unittest.mock import patch
from types import SimpleNamespace

from mcserver import (Server, ServerConfig, PlayerLoginEvent, PlayerMoveEvent, CommandEvent,
    PacketReceiveEvent, PlayerPositionEvent, PlayerViewEvent, PlayerLeaveEvent)
from mcserver.modules.creative import CreativeModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.play import (SetPlayerPosition, SetPlayerPositionAndRotation,
    SetPlayerRotation, ChatCommand, PlayClientInformation)
from mcserver.protocol.packets.entities import (SpawnPlayer, EntityEquipment, PlayerInfoUpdate,
    PlayerProfile, angle_byte)
from mcserver.protocol.packets.gameplay import (ItemStack, SelectHotbar, SetCreativeSlot, SwingArm,
    PlayerInput, PlayerAction, ClientAbilities)
from mcserver.protocol.state import State
from mcserver.connection import Connection
from test_framework import Client, Writer


NAMES = PACKET_NAMES['play']['clientbound']
MOTION = {'rel_entity_move', 'entity_move_look', 'entity_look', 'sync_entity_position'}


def parse_spawn(body):
    r = PacketReader(body)
    result = {'id': r.read_varint(), 'uuid': uuid.UUID(bytes=r.read_bytes(16)), 'type': r.read_varint(),
              'position': (r.read_double(), r.read_double(), r.read_double())}
    if r.read_ubyte() != 0:
        raise AssertionError('stationary spawn must use zero lpVec3')
    result['pitch'], result['yaw'], result['head'] = r.read_ubyte(), r.read_ubyte(), r.read_ubyte()
    if r.read_varint() != 0 or r.remaining():
        raise AssertionError('bad spawn packet tail')
    return result


def parse_info(body):
    r = PacketReader(body)
    action, entries = r.read_ubyte(), []
    for _ in range(r.read_varint()):
        entry = {'uuid': uuid.UUID(bytes=r.read_bytes(16))}
        if action & 1:
            entry['name'] = r.read_string()
            for _ in range(r.read_varint()):
                r.read_string(); r.read_string()
                if r.read_bool(): r.read_string()
        if action & 2:
            raise AssertionError('unexpected signed chat session')
        if action & 4: entry['game_mode'] = r.read_varint()
        if action & 8: entry['listed'] = r.read_varint()
        if action & 16: r.read_varint()
        if action & 32: raise AssertionError('unexpected custom display name')
        if action & 128: r.read_varint()
        if action & 64: entry['hat'] = r.read_bool()
        entries.append(entry)
    if r.remaining(): raise AssertionError('player_info trailing bytes')
    return action, entries


def parse_metadata(body):
    r, entries = PacketReader(body), {}
    entity_id = r.read_varint()
    while True:
        key = r.read_ubyte()
        if key == 255: break
        kind = r.read_varint()
        if kind == 0: value = r.read_ubyte()
        elif kind in (1, 20, 42): value = r.read_varint()
        else: raise AssertionError('unexpected metadata type')
        entries[key] = (kind, value)
    if r.remaining(): raise AssertionError('metadata trailing bytes')
    return entity_id, entries


def parse_equipment(body):
    r, entries = PacketReader(body), {}
    entity_id = r.read_varint()
    while True:
        slot = r.read_ubyte()
        count = r.read_varint()
        item = None
        if count:
            item = (r.read_varint(), count)
            if r.read_varint() != 0 or r.read_varint() != 0:
                raise AssertionError('canonical component patch expected')
        entries[slot & 127] = item
        if not slot & 128: break
    if r.remaining(): raise AssertionError('equipment trailing bytes')
    return entity_id, entries


class RecordingClient(Client):
    def __init__(self, r, w):
        super().__init__(r, w)
        self.packets = []
        self.record_play = False

    async def configure(self, name):
        await super().configure(name)
        self.record_play = True

    async def recv(self):
        pid, reader = await super().recv()
        body = reader.read_rest()
        if self.record_play:
            self.packets.append((NAMES.get(pid, str(pid)), body))
        return pid, PacketReader(body)

    async def until(self, name, predicate=None, start=0):
        for found, body in self.packets[start:]:
            if found == name and (predicate is None or predicate(body)):
                return body
        while True:
            pid, reader = await asyncio.wait_for(self.recv(), 3)
            body = reader.read_rest()
            if NAMES.get(pid) == name and (predicate is None or predicate(body)):
                return body

    async def barrier(self):
        start = len(self.packets)
        await self.send(ChatCommand.ID, PacketWriter().write_string('barrier').getvalue())
        await self.until('system_chat', lambda b: b'barrier' in b, start)


class EntityCodecTests(unittest.TestCase):
    def test_spawn_velocity_and_26_1_field_order(self):
        identity = uuid.UUID('ffeeddcc-bbaa-9988-7766-554433221100')
        w = PacketWriter()
        SpawnPlayer(42, identity, 155, -1.25, 64., 2.5, 64, 234).write(w)
        expected = b'\x2a' + identity.bytes + b'\x9b\x01' + struct.pack('>ddd', -1.25, 64., 2.5)
        expected += b'\0\xea\x40\x40\0'
        self.assertEqual(w.getvalue(), expected)
        self.assertEqual(parse_spawn(w.getvalue())['type'], 155)

    def test_equipment_continuation_and_zero_slots(self):
        w = PacketWriter()
        EntityEquipment(4, ((0, ItemStack(1, 3)), (1, None), (5, ItemStack(2, 1)))).write(w)
        self.assertEqual(w.getvalue(), b'\x04\x80\x03\x01\0\0\x81\0\x05\x01\x02\0\0')
        self.assertEqual(parse_equipment(w.getvalue()), (4, {0: (1, 3), 1: None, 5: (2, 1)}))

    def test_profile_actions_and_negative_angles(self):
        identity = uuid.uuid4(); w = PacketWriter()
        PlayerInfoUpdate((PlayerProfile(identity, 'Test', 1, False),)).write(w)
        action, entries = parse_info(w.getvalue())
        self.assertEqual(action, 0x4d)
        self.assertEqual(entries, [{'uuid': identity, 'name': 'Test', 'game_mode': 1, 'listed': 1, 'hat': False}])
        self.assertEqual([angle_byte(v) for v in (-360, -90, -.1, 0, 90, 360)], [0, 192, 255, 0, 64, 0])


class ConfirmedViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_radial_watermark_matches_actual_prefix_without_coordinate_set(self):
        from mcserver.world import ChunkTracker
        c = Connection(Server(), asyncio.StreamReader(), Writer())
        c.set_state(State.PLAY)
        h = c.play; h.joined = True
        previous = None
        for cx, cz, radius in ((0, 0, 3), (2, -1, 3), (-3, -2, 2), (-3, -2, 4)):
            old = previous or set()
            chunks, _ = h.tracker.update(cx, cz, radius)
            h._chunk_watermark = None
            wanted = {(x, z) for x in range(cx-radius, cx+radius+1) for z in range(cz-radius, cz+radius+1)}
            loaded = old & wanted
            for count in range(0, len(chunks)+1):
                if count:
                    last = chunks[count-1]
                    loaded.add(last)
                    h._chunk_watermark = h.tracker.order_key(*last, (cx, cz), radius)
                actual = {(x, z) for x in range(cx-radius-1, cx+radius+2)
                          for z in range(cz-radius-1, cz+radius+2) if h.has_chunk(x, z)}
                self.assertEqual(actual, loaded)
            h._confirmed_center, h._confirmed_radius = (cx, cz), radius
            h._chunk_watermark = None
            previous = wanted
        self.assertFalse(hasattr(h.tracker, 'loaded'))


class VisibilityNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=3))
        self.i = self.s.create_instance('lobby'); self.s.default_instance = self.i
        self.creative = CreativeModule(); self.s.install(self.creative)
        self.visibility = PlayerVisibilityModule(equipment=self.creative.equipment)
        self.handle = self.s.install(self.visibility)
        async def barrier(event): await event.player.send_message('barrier')
        self.s.events.on(CommandEvent, barrier)
        self.listener = await self.s.start(); self.port = self.listener.sockets[0].getsockname()[1]
        self.clients = []

    async def client(self, name):
        client = await RecordingClient.open(self.port); self.clients.append(client)
        await client.configure(name); await client.load()
        return client

    def player(self, name):
        return next(p for i in self.s.instances.values() for p in i.players if p.username == name)

    async def pair(self):
        a = await self.client('Alice'); b = await self.client('Bob')
        pa, pb = self.player('Alice'), self.player('Bob')
        await a.until('entity_equipment', lambda data: parse_equipment(data)[0] == pb.entity_id)
        await b.until('entity_equipment', lambda data: parse_equipment(data)[0] == pa.entity_id)
        return a, b, pa, pb

    async def asyncTearDown(self):
        for client in self.clients: await client.close()
        await self.s.shutdown()
        self.assertFalse(self.visibility._players)
        self.assertFalse(self.creative.inventories)
        self.assertFalse(self.s._tasks)

    async def move(self, client, x, y=64., z=.5, yaw=None, pitch=0.):
        if yaw is None:
            await client.send(SetPlayerPosition.ID, struct.pack('>dddB', x, y, z, 1))
        else:
            await client.send(SetPlayerPositionAndRotation.ID, struct.pack('>dddffB', x, y, z, yaw, pitch, 1))

    async def test_profiles_precede_spawn_and_spawns_wait_for_chunk_ack(self):
        a = await self.client('Alice')
        b = await RecordingClient.open(self.port); self.clients.append(b); await b.configure('Bob')
        while True:
            pid, r = await asyncio.wait_for(b.recv(), 3)
            if NAMES.get(pid) == 'position': await b.send(0, PacketWriter().write_varint(r.read_varint()).getvalue())
            if NAMES.get(pid) == 'chunk_batch_finished': break
        await b.barrier()  # consumes remaining join packets without ACKing chunks
        self.assertFalse(any(name == 'spawn_entity' for name, _ in b.packets))
        self.assertFalse(self.player('Bob').has_chunk(0, 0))
        await b.ack()
        body = await b.until('spawn_entity')
        spawn = parse_spawn(body); pa = self.player('Alice')
        self.assertEqual((spawn['id'], spawn['uuid']), (pa.entity_id, pa.uuid))
        spawn_index = next(index for index, (name, _) in enumerate(b.packets) if name == 'spawn_entity')
        profiles = {entry['uuid'] for name, data in b.packets[:spawn_index] if name == 'player_info' for entry in parse_info(data)[1]}
        self.assertIn(pa.uuid, profiles)
        await b.load(22)

    async def test_instance_local_tab_and_entity_isolation(self):
        other = self.s.create_instance('other')
        self.s.events.on(PlayerLoginEvent, lambda e: setattr(e, 'instance', other) if e.player.username == 'Bob' else None)
        a = await self.client('Alice'); b = await self.client('Bob')
        await a.barrier(); await b.barrier()
        for client, own in ((a, self.player('Alice')), (b, self.player('Bob'))):
            names = {entry['uuid'] for name, data in client.packets if name == 'player_info' for entry in parse_info(data)[1]}
            self.assertEqual(names, {own.uuid})
            self.assertFalse(any(name == 'spawn_entity' for name, _ in client.packets))

    async def test_relative_movement_and_rotation_reach_observers_only(self):
        a, b, pa, pb = await self.pair()
        start_a, start_b = len(a.packets), len(b.packets)
        await self.move(a, 2.5)
        data = await b.until('rel_entity_move', start=start_b); r = PacketReader(data)
        self.assertEqual((r.read_varint(), r.read_short(), r.read_short(), r.read_short(), r.read_bool()), (pa.entity_id, 8192, 0, 0, True))
        self.assertEqual(r.remaining(), 0)
        start_b = len(b.packets)
        await a.send(SetPlayerRotation.ID, struct.pack('>ffB', 90., -30., 1))
        r = PacketReader(await b.until('entity_look', start=start_b))
        self.assertEqual((r.read_varint(), r.read_ubyte(), r.read_ubyte(), r.read_bool()), (pa.entity_id, 64, 234, True))
        r = PacketReader(await b.until('entity_head_rotation', start=start_b)); self.assertEqual((r.read_varint(), r.read_ubyte()), (pa.entity_id, 64))
        await a.barrier()
        self.assertFalse(any(name in MOTION for name, _ in a.packets[start_a:]))

    async def test_cancelled_move_does_not_publish_client_prediction(self):
        a, b, pa, _ = await self.pair()
        self.s.events.on(PlayerMoveEvent, lambda event: setattr(event, 'cancelled', True))
        start_b, start_a = len(b.packets), len(a.packets)
        await self.move(a, 10.5)
        await a.until('position', start=start_a); await a.barrier(); await b.barrier()
        self.assertEqual(pa.position, (.5, 64., .5))
        self.assertFalse(any(name in MOTION for name, _ in b.packets[start_b:]))

    async def test_redirected_move_and_teleport_use_absolute_sync(self):
        a, b, pa, _ = await self.pair()
        self.s.events.on(PlayerMoveEvent, lambda event: setattr(event, 'position', (1.25, 65., -1.125)))
        start = len(b.packets)
        await self.move(a, 100., yaw=45., pitch=10.)
        r = PacketReader(await b.until('sync_entity_position', start=start))
        self.assertEqual(r.read_varint(), pa.entity_id)
        self.assertEqual((r.read_double(), r.read_double(), r.read_double()), (1.25, 65., -1.125))
        self.assertEqual([r.read_double() for _ in range(3)], [0., 0., 0.])
        self.assertEqual((r.read_float(), r.read_float(), r.read_bool()), (45., 10., True))
        self.assertEqual(r.remaining(), 0)
        start = len(b.packets)
        await pa.teleport(2.75, 66., -2.125, yaw=180., pitch=20.)
        r = PacketReader(await b.until('sync_entity_position', start=start)); r.read_varint()
        self.assertEqual((r.read_double(), r.read_double(), r.read_double()), (2.75, 66., -2.125))

    async def test_large_delta_uses_sync_and_repeated_pose_is_silent(self):
        a, b, pa, _ = await self.pair()
        start = len(b.packets)
        await self.move(a, 10.5)
        r = PacketReader(await b.until('sync_entity_position', start=start)); self.assertEqual(r.read_varint(), pa.entity_id)
        self.assertEqual(r.read_double(), 10.5)
        start = len(b.packets)
        await self.move(a, 10.5); await a.barrier(); await b.barrier()
        self.assertFalse(any(name in MOTION or name == 'entity_head_rotation' for name, _ in b.packets[start:]))

    async def test_out_of_view_destroy_and_reentry_spawn_keep_tab(self):
        a, b, pa, pb = await self.pair()
        start_a, start_b = len(a.packets), len(b.packets)
        await self.move(a, 100.5)
        r = PacketReader(await b.until('entity_destroy', start=start_b))
        self.assertEqual((r.read_varint(), r.read_varint()), (1, pa.entity_id))
        await a.load(25)
        removed = next(index for index in range(start_a, len(a.packets)) if a.packets[index][0] == 'entity_destroy')
        unloaded = next(index for index in range(start_a, len(a.packets)) if a.packets[index][0] == 'unload_chunk')
        self.assertLess(removed, unloaded)
        self.assertFalse(any(name == 'player_remove' for name, _ in b.packets[start_b:]))
        start_b = len(b.packets)
        await self.move(a, 1.5)
        self.assertEqual(parse_spawn(await b.until('spawn_entity', start=start_b))['id'], pa.entity_id)
        await a.load(25)

    async def test_equipment_updates_main_hand_offhand_and_armor(self):
        a, b, pa, _ = await self.pair()
        initial = [parse_equipment(data)[1] for name, data in b.packets if name == 'entity_equipment' and parse_equipment(data)[0] == pa.entity_id][-1]
        self.assertEqual(initial[0], (self.creative.data.items['stone'], 64))
        start = len(b.packets)
        await a.send(SelectHotbar.ID, PacketWriter().write_short(1).getvalue())
        _, items = parse_equipment(await b.until('entity_equipment', start=start))
        self.assertEqual(items, {0: (self.creative.data.items['grass_block'], 64)})
        for inventory_slot, equipment_slot in ((45, 1), (5, 5)):
            start = len(b.packets)
            w = PacketWriter().write_short(inventory_slot).write_varint(1).write_varint(1).write_varint(0).write_varint(0)
            await a.send(SetCreativeSlot.ID, w.getvalue())
            self.assertEqual(parse_equipment(await b.until('entity_equipment', start=start)), (pa.entity_id, {equipment_slot: (1, 1)}))

    async def test_sneak_sprint_swing_and_flying_pose(self):
        a, b, pa, _ = await self.pair()
        start = len(b.packets)
        await a.send(PlayerInput.ID, b'\x20')
        _, entries = parse_metadata(await b.until('entity_metadata', start=start))
        self.assertEqual((entries[0], entries[6]), ((0, 2), (20, 5)))
        start = len(b.packets)
        await a.send(PlayerAction.ID, PacketWriter().write_varint(pa.entity_id).write_varint(1).write_varint(0).getvalue())
        _, entries = parse_metadata(await b.until('entity_metadata', start=start)); self.assertEqual(entries[0], (0, 10))
        start = len(b.packets)
        await a.send(ClientAbilities.ID, b'\x02')
        _, entries = parse_metadata(await b.until('entity_metadata', start=start)); self.assertEqual(entries[6], (20, 0))
        for hand, animation in ((0, 0), (1, 3)):
            start = len(b.packets); await a.send(SwingArm.ID, bytes([hand]))
            r = PacketReader(await b.until('animation', start=start)); self.assertEqual((r.read_varint(), r.read_ubyte()), (pa.entity_id, animation))

    async def test_skin_and_main_hand_follow_client_settings(self):
        a, b, pa, _ = await self.pair()
        start = len(b.packets)
        w = (PacketWriter().write_string('en_us').write_byte(2).write_varint(0).write_bool(True)
             .write_ubyte(3).write_varint(0).write_bool(False).write_bool(True).write_varint(0))
        await a.send(PlayClientInformation.ID, w.getvalue())
        _, entries = parse_metadata(await b.until('entity_metadata', start=start))
        self.assertEqual((entries[15], entries[16]), ((42, 0), (0, 3)))
        action, entries = parse_info(await b.until('player_info', start=start))
        self.assertEqual(action, 0x4c); self.assertFalse(entries[0]['hat'])

    async def test_disconnect_removes_entity_and_profile(self):
        a, b, pa, _ = await self.pair(); start = len(b.packets)
        await a.close()
        r = PacketReader(await b.until('entity_destroy', start=start)); self.assertEqual((r.read_varint(), r.read_varint()), (1, pa.entity_id))
        r = PacketReader(await b.until('player_remove', start=start)); self.assertEqual(r.read_varint(), 1); self.assertEqual(r.read_bytes(16), pa.uuid.bytes)
        self.assertNotIn(pa, self.visibility._players)

    async def test_async_uninstall_cleans_clients_and_late_refresh_restores_them(self):
        a, b, pa, pb = await self.pair(); start = len(b.packets)
        with self.assertRaises(RuntimeError): self.handle.uninstall()
        self.assertIn(pa, self.visibility._players)
        await self.handle.aclose()
        await b.until('entity_destroy', start=start); await b.until('player_remove', start=start)
        self.assertFalse(self.visibility._players); self.assertNotIn(self.handle, self.s._modules)
        start = len(b.packets)
        module = PlayerVisibilityModule(equipment=self.creative.equipment)
        self.s.install(module); await module.refresh()
        self.assertEqual(parse_spawn(await b.until('spawn_entity', start=start))['id'], pa.entity_id)
        await self.handle.aclose()  # idempotent

    async def test_spectator_tab_visible_but_entity_hidden_from_creative(self):
        self.s.events.on(PlayerLoginEvent, lambda event: setattr(event, 'game_mode', 3) if event.player.username == 'Ghost' else None)
        a = await self.client('Alice'); ghost = await self.client('Ghost')
        await a.barrier(); await ghost.barrier()
        pg = self.player('Ghost')
        entries = [entry for name, data in a.packets if name == 'player_info' for entry in parse_info(data)[1]]
        self.assertTrue(any(e['uuid'] == pg.uuid and e['game_mode'] == 3 for e in entries))
        self.assertFalse(any(name == 'spawn_entity' for name, _ in a.packets))
        self.assertTrue(any(name == 'abilities' and body[0] == 7 for name, body in ghost.packets))
        self.assertEqual(parse_spawn(await ghost.until('spawn_entity'))['id'], self.player('Alice').entity_id)

    async def test_movement_and_join_race_keep_one_spawn_and_correct_relative_base(self):
        a = await self.client('Alice')
        joining = asyncio.create_task(self.client('Bob'))
        for index in range(25):
            await self.move(a, -.3333 + index/9, z=-.6667)
            await asyncio.sleep(0)
        b = await joining; await a.barrier(); await b.barrier()
        actor = self.player('Alice'); base = None; spawns = 0
        for name, body in b.packets:
            if name == 'spawn_entity':
                spawn = parse_spawn(body)
                if spawn['id'] == actor.entity_id:
                    spawns += 1
                    base = [round(v*4096) for v in spawn['position']]
            elif name in ('rel_entity_move', 'entity_move_look'):
                r = PacketReader(body)
                if r.read_varint() == actor.entity_id:
                    self.assertIsNotNone(base)
                    for index in range(3): base[index] += r.read_short()
            elif name == 'sync_entity_position':
                r = PacketReader(body)
                if r.read_varint() == actor.entity_id:
                    base = [round(r.read_double()*4096) for _ in range(3)]
        self.assertEqual(spawns, 1)
        self.assertEqual(base, [math.floor(v*4096) for v in actor.position])


    async def test_view_distance_shrink_culls_entity_before_unload(self):
        self.s.cfg.view_distance = 4
        a, b, pa, _ = await self.pair()
        await self.move(a, 48.5)
        await b.until('entity_destroy')
        await a.load(15)
        def settings(radius):
            return (PacketWriter().write_string('en_us').write_byte(radius).write_varint(0).write_bool(True)
                    .write_ubyte(127).write_varint(1).write_bool(False).write_bool(True).write_varint(0).getvalue())
        start = len(b.packets)
        await b.send(PlayClientInformation.ID, settings(4))
        await b.load(56)
        self.assertEqual(parse_spawn(await b.until('spawn_entity', start=start))['id'], pa.entity_id)
        start = len(b.packets)
        await b.send(PlayClientInformation.ID, settings(2))
        await b.until('entity_destroy', start=start)
        await b.until('unload_chunk', start=start)
        sequence = [name for name, _ in b.packets[start:]]
        self.assertLess(sequence.index('entity_destroy'), sequence.index('unload_chunk'))

    async def test_cancelled_animation_and_foreign_sprint_are_not_relayed(self):
        a, b, pa, pb = await self.pair()
        def filter_swing(event):
            if isinstance(event.packet, SwingArm): event.cancelled = True
        # Filter callbacks must be registered before the behavior module.
        await self.handle.aclose()
        self.s.events.on(PacketReceiveEvent, filter_swing)
        module = PlayerVisibilityModule(equipment=self.creative.equipment)
        self.s.install(module); await module.refresh()
        await a.barrier(); await b.barrier()
        start = len(b.packets)
        await a.send(SwingArm.ID, b'\0')
        await a.send(PlayerAction.ID, PacketWriter().write_varint(pb.entity_id).write_varint(1).write_varint(0).getvalue())
        await a.barrier(); await b.barrier()
        self.assertFalse(any(name in ('animation', 'entity_metadata') for name, _ in b.packets[start:]))


    async def test_slow_observer_is_closed_without_disconnect_of_actor(self):
        a, b, pa, pb = await self.pair()
        self.s.cfg.write_timeout = .02
        async def stall(): await asyncio.Event().wait()
        with patch.object(pb.connection.writer, 'drain', stall):
            await self.move(a, 2.5)
            await a.barrier()
        self.assertEqual(pa.position, (2.5, 64., .5))
        self.assertFalse(pa.connection.closing)
        self.assertTrue(pb.connection.closing)


    async def test_identity_is_reserved_until_leave_hooks_complete(self):
        a, b, pa, _ = await self.pair()
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow_leave(event):
            if event.player is pa:
                entered.set(); await release.wait()
        self.s.events.on(PlayerLeaveEvent, slow_leave)
        await a.close(); await asyncio.wait_for(entered.wait(), 3)
        try:
            duplicate = await RecordingClient.open(self.port); self.clients.append(duplicate)
            await duplicate.send(0, PacketWriter().write_varint(775).write_string('localhost').write_ushort(self.port).write_varint(2).getvalue())
            await duplicate.send(0, PacketWriter().write_string('Alice').write_bytes(bytes(16)).getvalue())
            pid, r = await asyncio.wait_for(duplicate.recv(), 3)
            self.assertEqual(pid, 0)
            self.assertIn('zaten', r.read_string())
        finally:
            release.set()


class ReplicationLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_unchanged_view_does_not_create_chunk_tasks(self):
        server = Server(ServerConfig(view_distance=2))
        c = Connection(server, asyncio.StreamReader(), Writer()); c.set_state(State.PLAY)
        h = c.play; h.instance = server.create_instance('empty'); h.joined = True
        h.tracker.update(0, 0, 2); h._confirmed_center = (0, 0); h._confirmed_radius = 2
        with patch('mcserver.handlers.play.asyncio.create_task', side_effect=AssertionError('unnecessary chunk task')):
            for index in range(100):
                await h.on_position(SetPlayerPosition(index/100, 64., .5, 1))
        self.assertIsNone(h._chunk_task)

    async def test_async_cleanup_guard_and_failed_setup_rollback(self):
        server = Server(); calls = []
        class Module:
            def setup(self, context):
                context.on(PlayerViewEvent, lambda e: calls.append('event'))
                async def close(): calls.append('async')
                context.add_async_cleanup(close)
                context.add_cleanup(lambda: calls.append('sync'))
        handle = server.install(Module())
        with self.assertRaises(RuntimeError): handle.uninstall()
        self.assertTrue(server.events.has(PlayerViewEvent))
        await handle.aclose(); await handle.aclose()
        self.assertEqual(calls, ['async', 'sync'])
        self.assertFalse(server.events.has(PlayerViewEvent)); self.assertFalse(server._modules)
        class Broken:
            def setup(self, context):
                context.on(PlayerViewEvent, lambda e: None)
                async def close(): calls.append('should not acquire resources during setup')
                context.add_async_cleanup(close)
                context.add_cleanup(lambda: calls.append('rollback'))
                raise ValueError('original failure')
        with self.assertRaisesRegex(ValueError, 'original failure'): server.install(Broken())
        self.assertEqual(calls[-1], 'rollback')
        self.assertFalse(server.events.has(PlayerViewEvent)); self.assertFalse(server._modules)


    async def test_concurrent_aclose_waits_for_same_teardown(self):
        server = Server(); started = asyncio.Event(); release = asyncio.Event(); calls = []
        class Module:
            def setup(self, context):
                async def close():
                    calls.append('begin'); started.set()
                    await release.wait(); calls.append('end')
                context.add_async_cleanup(close)
        handle = server.install(Module())
        first = asyncio.create_task(handle.aclose()); await started.wait()
        second = asyncio.create_task(handle.aclose()); await asyncio.sleep(0)
        self.assertFalse(first.done()); self.assertFalse(second.done())
        release.set(); await asyncio.gather(first, second)
        self.assertEqual(calls, ['begin', 'end']); self.assertFalse(server._modules)
