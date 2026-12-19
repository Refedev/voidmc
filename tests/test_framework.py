import asyncio
import random
import struct
import unittest
import zlib
from types import SimpleNamespace
from mcserver import Server, ServerConfig, PlatformGenerator, ChatEvent, CommandEvent, PlayerLoginEvent, PlayerLeaveEvent
from mcserver.cache import ByteCache
from mcserver.connection import Connection
from mcserver.modules.chat import ChatModule
from mcserver.protocol import nbt
from mcserver.protocol.buffer import PacketReader, PacketWriter, ProtocolError, encode_varint
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.play import SystemChat
from mcserver.protocol.state import State
from mcserver.world import ChunkTracker
from tools.fake_client import parse_chunk


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.instance = self.server.create_instance("test", PlatformGenerator())

    def test_26_1_section_lengths_and_counts(self):
        self.assertEqual(len(self.instance.chunk(1, 0).section_data), 192)
        total = 0
        for x, z, count in [(0, 0, 9), (0, -1, 6), (-1, 0, 6), (-1, -1, 4)]:
            packet, w = self.instance.chunk(x, z), PacketWriter()
            self.assertEqual(len(packet.section_data), 2242)
            packet.write(w)
            result = parse_chunk(PacketReader(w.getvalue()), 24)
            self.assertEqual(result["nonair"], count)
            total += count
        self.assertEqual(total, 25)

    def test_empty_shared_without_coordinate_cache(self):
        first = self.instance.chunk(10, 10)
        for x in range(1000):
            p = self.instance.chunk(x + 10, 100)
            self.assertIs(first.section_data, p.section_data)
            self.assertIs(first.light_data, p.light_data)
        self.assertEqual(len(self.instance.cache), 0)
        self.assertIs(self.instance.encoder, self.server.create_instance("other").encoder)

    def test_five_bit_palette_round_trip(self):
        r = PacketReader(self.instance.encoder.encode_blocks([(x % 16, -64, x // 16, x + 1) for x in range(20)]))
        self.assertEqual((r.read_short(), r.read_short(), r.read_ubyte()), (20, 0, 5))
        palette = [r.read_varint() for _ in range(r.read_varint())]
        values = []
        for _ in range((4096 + 11) // 12):
            v = struct.unpack(">Q", r.read_bytes(8))[0]
            values.extend(palette[(v >> (j * 5)) & 31] for j in range(12))
        self.assertEqual(values[:20], list(range(1, 21)))
        self.assertTrue(all(v == 0 for v in values[20:4096]))

    def test_cache_budget_lru_and_disable(self):
        c = ByteCache(10, 2)
        c.put("a", b"a" * 4, 4); c.put("b", b"b" * 4, 4)
        c.get("a"); c.put("c", b"c" * 4, 4)
        self.assertIsNone(c.get("b"))
        self.assertLessEqual(c.bytes_used, 10)
        c.put("a", b"x" * 20, 20)
        self.assertIsNone(c.get("a"))
        c.clear(); self.assertEqual(c.bytes_used, 0)
        c = ByteCache(0, 10); c.put("x", b"x", 1)
        self.assertEqual(len(c), 0)

    def test_tracker_against_set_reference(self):
        rng, tracker, loaded = random.Random(33), ChunkTracker(), set()
        for _ in range(80):
            x, z, radius = rng.randrange(-20, 20), rng.randrange(-20, 20), rng.randrange(2, 10)
            wanted = {(a, b) for a in range(x-radius, x+radius+1) for b in range(z-radius, z+radius+1)}
            new, old = tracker.update(x, z, radius)
            self.assertEqual(set(new), wanted-loaded); self.assertEqual(set(old), loaded-wanted)
            self.assertEqual(tracker.loaded_count, len(wanted)); loaded = wanted
        self.assertFalse(hasattr(tracker, "loaded")); self.assertFalse(hasattr(tracker, "__dict__"))

    def test_invalidate_remove_and_generator_contract(self):
        old = self.instance.chunk(0, 0).section_data
        self.instance.generator.y = 62
        self.assertEqual(old, self.instance.chunk(0, 0).section_data)
        self.instance.invalidate(0, 0)
        self.assertNotEqual(old, self.instance.chunk(0, 0).section_data)
        self.server.remove_instance(self.instance); self.assertFalse(self.server._encoders)
        bad = self.server.create_instance("bad", SimpleNamespace(generate=lambda *a: bytearray(b"x")))
        with self.assertRaises(TypeError): bad.chunk(0, 0)

    def test_registry_does_not_keep_full_json_tree(self):
        self.assertEqual(list(self.server.registries._nodes), ["minecraft:dimension_type"])
        self.assertEqual(self.server.registries.entry("minecraft:worldgen/biome", "minecraft:plains")["type"], "compound")
        self.assertEqual(len(self.server.registries._nodes), 1)


class Writer:
    def __init__(self, stall=False): self.data, self.stall = bytearray(), stall
    def get_extra_info(self, name): return ("127.0.0.1", 1)
    def write(self, data): self.data.extend(data)
    async def drain(self):
        if self.stall: await asyncio.Event().wait()
    def close(self): pass
    async def wait_closed(self): pass


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_module_uninstall_and_failed_setup(self):
        s, calls = Server(), []
        class Module:
            def setup(self, ctx): ctx.on(ChatEvent, lambda e: calls.append(e.message))
        h = s.install(Module()); await s.events.emit(ChatEvent(None, "one"))
        h.uninstall(); h.uninstall(); await s.events.emit(ChatEvent(None, "two"))
        self.assertEqual(calls, ["one"]); self.assertFalse(s.events.has(ChatEvent)); self.assertFalse(s._modules)
        class Broken:
            def setup(self, ctx):
                ctx.on(ChatEvent, lambda e: None)
                raise ValueError("broken")
        with self.assertRaises(ValueError): s.install(Broken())
        self.assertFalse(s._modules); self.assertFalse(s.events.has(ChatEvent))

    async def test_lazy_handler_and_slots(self):
        c = Connection(Server(), asyncio.StreamReader(), Writer())
        self.assertEqual(type(c._handler).__name__, "HandshakeHandler")
        self.assertFalse(hasattr(c, "_handlers")); self.assertFalse(hasattr(c, "__dict__"))
        self.assertFalse(hasattr(SystemChat(nbt.text_component("x")), "__dict__"))
        c.set_state(State.STATUS); self.assertEqual(type(c._handler).__name__, "StatusHandler")

    async def test_custom_packet_hooks_without_core_edits(self):
        from mcserver import PacketReceiveEvent, RawPacketEvent
        from mcserver.protocol.packets.handshake import Handshake
        c = Connection(Server(), asyncio.StreamReader(), Writer())
        def intercept(event):
            event.cancelled = True
        c.server.events.on(PacketReceiveEvent, intercept)
        w = PacketWriter().write_varint(775).write_string("localhost").write_ushort(25565).write_varint(1)
        await c._handle_frame(b"\0" + w.getvalue())
        self.assertEqual(c.state, State.HANDSHAKE)
        seen = []
        def raw(event):
            seen.append((event.connection.state, event.packet_id, event.body))
            event.handled = True
        c.server.events.on(RawPacketEvent, raw)
        c.set_state(State.PLAY)
        await c._handle_frame(encode_varint(0x7fffffff) + b"\0")
        self.assertEqual(seen, [(State.PLAY, 0x7fffffff, b"\0")])
        self.assertFalse(c._warned)

    async def test_duplicate_listener_unsubscribes_exact_registration(self):
        from mcserver.events import EventBus
        bus, calls = EventBus(), []
        callback = lambda e: calls.append("a")
        bus.on(ChatEvent, callback)
        bus.on(ChatEvent, lambda e: calls.append("b"))
        remove = bus.on(ChatEvent, callback)
        remove()
        await bus.emit(ChatEvent(None, "x"))
        self.assertEqual(calls, ["a", "b"])

    async def test_run_cancellation_closes_open_connections(self):
        s = Server(ServerConfig(host="127.0.0.1", port=0))
        run = asyncio.create_task(s.run())
        while s._listener is None:
            await asyncio.sleep(0)
        r, w = await asyncio.open_connection("127.0.0.1", s._listener.sockets[0].getsockname()[1])
        await asyncio.sleep(0)
        run.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(run, 2)
        w.close()
        await w.wait_closed()
        self.assertFalse(s.connections)
        self.assertFalse(s._tasks)

    async def test_demo_entity_update_survives_transient_chunk_writer_contention(self):
        from mcserver import VanillaPreset
        server = Server()
        self.addAsyncCleanup(server.shutdown)
        runtime = VanillaPreset.creative(type='platform').install(server, create_demo_zombie=False)
        c = Connection(server, asyncio.StreamReader(), Writer())
        c.set_state(State.PLAY)
        c.play.instance = runtime.lobby
        c.play.joined = True
        entities = server.require_service('entities')
        await c._send_lock.acquire()
        asyncio.get_running_loop().call_later(.35, c._send_lock.release)
        packet = SystemChat(nbt.text_component('delivery'))
        self.assertTrue(await entities._send(c.play.player, packet))
        self.assertEqual(c.packets_out, 1)
        self.assertFalse(c.closing)
        # A genuinely stalled writer is still bounded and the first closer is visible.
        c.writer.stall = True
        entities.write_timeout = .02
        with self.assertLogs('mc.conn', level='WARNING') as logs:
            self.assertFalse(await entities._send(c.play.player, packet))
        self.assertTrue(c.closing)
        self.assertIn('LivingEntitiesModule._send', logs.output[0])
        self.assertIn('TimeoutError', logs.output[0])

    async def test_writer_timeout(self):
        c = Connection(Server(ServerConfig(write_timeout=0.02)), asyncio.StreamReader(), Writer(True))
        c.set_state(State.PLAY)
        with self.assertRaises(asyncio.TimeoutError): await c.send(SystemChat(nbt.text_component("x")))

    async def test_decompression_limit(self):
        r = asyncio.StreamReader(); c = Connection(Server(), r, Writer()); c.compression_threshold = 0
        data = encode_varint(1) + zlib.compress(b"x" * 100000)
        r.feed_data(encode_varint(len(data)) + data)
        with self.assertRaises(ProtocolError): await c._read_frame(False)

    async def test_frame_cache_shared_with_correct_threshold(self):
        s = Server(ServerConfig(frame_cache_bytes=200000)); i = s.create_instance("x")
        a, b = [Connection(s, asyncio.StreamReader(), Writer()) for _ in range(2)]
        for c in (a, b): c.set_state(State.PLAY); c.compression_threshold = 256
        await a.send(i.chunk(0, 0)); await b.send(i.chunk(0, 0))
        self.assertEqual(a.writer.data, b.writer.data); self.assertEqual(s.frame_cache.hits, 1)
        b.compression_threshold = -1; b.writer.data.clear(); await b.send(i.chunk(0, 0))
        self.assertNotEqual(a.writer.data, b.writer.data)
        self.assertLessEqual(s.frame_cache.bytes_used, s.cfg.frame_cache_bytes)


class Client:
    def __init__(self, r, w): self.r, self.w, self.threshold = r, w, -1
    @classmethod
    async def open(cls, port): return cls(*await asyncio.open_connection("127.0.0.1", port))
    async def send(self, pid, body=b""):
        raw = encode_varint(pid) + body
        if self.threshold >= 0:
            raw = encode_varint(len(raw)) + zlib.compress(raw) if len(raw) >= self.threshold else b"\0" + raw
        self.w.write(encode_varint(len(raw)) + raw); await self.w.drain()
    async def vi(self):
        value = 0
        for i in range(5):
            b = (await self.r.readexactly(1))[0]; value |= (b & 127) << (i*7)
            if not b & 128: return value
        raise ValueError("VarInt")
    async def recv(self):
        raw = await self.r.readexactly(await self.vi()); r = PacketReader(raw)
        if self.threshold >= 0:
            size = r.read_varint(); r = PacketReader(zlib.decompress(r.read_rest()) if size else r.read_rest())
        return r.read_varint(), r
    async def configure(self, name, view_distance=2):
        await self.send(0, PacketWriter().write_varint(775).write_string("localhost").write_ushort(25565).write_varint(2).getvalue())
        await self.send(0, PacketWriter().write_string(name).write_bytes(b"\0"*16).getvalue())
        pid, r = await self.recv()
        if pid == 3: self.threshold = r.read_varint(); pid, r = await self.recv()
        assert pid == 2, pid
        await self.send(3)
        while (await self.recv())[0] != 3: pass
        data = (PacketWriter().write_string("en_us").write_byte(view_distance).write_varint(0).write_bool(True)
                .write_ubyte(127).write_varint(1).write_bool(False).write_bool(True).write_varint(0).getvalue())
        await self.send(0, data); await self.send(3)
    async def ack(self): await self.send(11, struct.pack(">f", 7.0))
    async def load(self, count=25, *, sections=24):
        chunks, sizes, messages, in_batch = [], [], [], 0
        while len(chunks) < count or in_batch:
            pid, r = await asyncio.wait_for(self.recv(), 3)
            name = PACKET_NAMES["play"]["clientbound"].get(pid)
            if name == "position": await self.send(0, encode_varint(r.read_varint()))
            elif name == "map_chunk": chunks.append(parse_chunk(r, sections)); in_batch += 1
            elif name == "chunk_batch_finished":
                size = r.read_varint(); assert size == in_batch
                sizes.append(size); in_batch = 0; await self.ack()
            elif name == "system_chat": messages.append(r.read_rest())
        return chunks, sizes, messages
    async def close(self): self.w.close(); await self.w.wait_closed()


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=3))
        self.lobby = self.s.create_instance("lobby", PlatformGenerator()); self.s.default_instance = self.lobby
        listener = await self.s.start(); self.port = listener.sockets[0].getsockname()[1]; self.clients = []
    async def client(self, name="Test"):
        c = await Client.open(self.port); self.clients.append(c); await c.configure(name); return c
    async def asyncTearDown(self):
        for c in self.clients: await c.close()
        await self.s.shutdown()
        self.assertFalse(self.s.connections); self.assertFalse(self.s._tasks); self.assertFalse(self.lobby.players)
    async def test_login_small_batches_no_default_gameplay(self):
        c = await self.client(); chunks, sizes, messages = await c.load()
        self.assertEqual(sum(ch["nonair"] for ch in chunks), 25)
        self.assertTrue(all(0 < size <= 3 for size in sizes)); self.assertEqual(sum(sizes), 25)
        self.assertEqual(messages, [])
    async def test_batch_waits_for_ack(self):
        c = await self.client()
        while True:
            pid, r = await asyncio.wait_for(c.recv(), 3); name = PACKET_NAMES["play"]["clientbound"].get(pid)
            if name == "position": await c.send(0, encode_varint(r.read_varint()))
            if name == "chunk_batch_finished": self.assertEqual(r.read_varint(), 3); break
        with self.assertRaises(asyncio.TimeoutError): await asyncio.wait_for(c.recv(), 0.03)
        await c.ack(); chunks, _, _ = await c.load(22); self.assertEqual(len(chunks), 22)
    async def test_without_compression(self):
        self.s.cfg.compression_threshold = -1; c = await self.client(); chunks, _, _ = await c.load()
        self.assertEqual(len(chunks), 25); self.assertEqual(c.threshold, -1)
    async def test_chat_instance_isolation_and_leave_cleanup(self):
        other = self.s.create_instance("other")
        self.s.events.on(PlayerLoginEvent, lambda e: setattr(e, "instance", other) if e.player.username == "Other" else None)
        left = []; self.s.events.on(PlayerLeaveEvent, lambda e: left.append(e.player.username))
        self.s.install(ChatModule())
        async def barrier(e): await e.player.send_message("barrier")
        self.s.events.on(CommandEvent, barrier)
        a, b = await self.client("Sender"), await self.client("Other")
        await a.load(); await b.load()
        self.assertEqual(len(other.players), 1); self.assertEqual(len(self.lobby.players), 1)
        msg = (PacketWriter().write_string("hello").write_long(0).write_long(0).write_bool(False)
               .write_varint(0).write_bytes(b"\0"*3).write_ubyte(0).getvalue())
        await a.send(9, msg); _, r = await asyncio.wait_for(a.recv(), 3); self.assertIn(b"hello", r.read_rest())
        await b.send(7, PacketWriter().write_string("barrier").getvalue())
        _, r = await asyncio.wait_for(b.recv(), 3); self.assertIn(b"barrier", r.read_rest())
        await self.s.shutdown(); self.assertEqual(set(left), {"Sender", "Other"}); self.assertFalse(other.players)

    async def test_move_can_be_cancelled(self):
        from mcserver import PlayerMoveEvent
        c = await self.client()
        await c.load()
        self.s.events.on(PlayerMoveEvent, lambda e: setattr(e, "cancelled", True))
        await c.send(0x1f, struct.pack(">dddffB", 100.5, 64.0, 0.5, 0.0, 0.0, 1))
        pid, r = await asyncio.wait_for(c.recv(), 3)
        self.assertEqual(PACKET_NAMES["play"]["clientbound"][pid], "position")
        r.read_varint()
        self.assertEqual((r.read_double(), r.read_double(), r.read_double()), (0.5, 64.0, 0.5))
