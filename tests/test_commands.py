import asyncio
import tempfile
import unittest

from test_framework import Client

from mcserver import (
    CommandArg,
    CommandModule,
    PermissionOptions,
    PermissionsModule,
    Server,
    ServerConfig,
    VanillaPreset,
)
from mcserver.modules.chat import ChatModule
from mcserver.protocol import nbt
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.commands import (
    NODE_ARGUMENT,
    NODE_LITERAL,
    NODE_ROOT,
    PARSER_ENTITY,
    PARSER_RESOURCE,
    PARSER_INTEGER,
    PARSER_STRING,
    CommandNode,
    DeclareCommands,
    TabCompleteRequest,
    TabCompleteResponse,
    number_properties,
    string_properties,
)
from mcserver.world import PlatformGenerator


def _read_declare_commands(r: PacketReader) -> list[tuple[int, str | None]]:
    count = r.read_varint()
    nodes = []
    for _ in range(count):
        flags = r.read_ubyte()
        kind = flags & 0x03
        child_count = r.read_varint()
        for _ in range(child_count):
            r.read_varint()
        if flags & 0x08:
            r.read_varint()
        name = None
        if kind == NODE_LITERAL:
            name = r.read_string(32767)
        elif kind == NODE_ARGUMENT:
            name = r.read_string(32767)
            parser = r.read_varint()
            if parser == PARSER_STRING:
                r.read_varint()
            elif parser == PARSER_ENTITY:
                if r.read_ubyte() & ~3:
                    raise AssertionError('invalid entity argument flags')
            elif parser == PARSER_RESOURCE:
                if not r.read_string(32767).startswith('minecraft:'):
                    raise AssertionError('missing resource registry')
            elif parser in (1, 2, 3, 4):
                pflags = r.read_ubyte()
                if pflags & 1:
                    r.read_bytes(4 if parser in (1, 3) else 8)
                if pflags & 2:
                    r.read_bytes(4 if parser in (1, 3) else 8)
            if flags & 0x10:
                r.read_string(32767)
        nodes.append((kind, name))
    root = r.read_varint()
    if not 0 <= root < count or nodes[root][0] != NODE_ROOT or r.remaining():
        raise AssertionError('malformed command tree or trailing bytes')
    return nodes


def _read_tab_response(r: PacketReader) -> tuple[int, int, int, list[str]]:
    tx = r.read_varint()
    start = r.read_varint()
    length = r.read_varint()
    count = r.read_varint()
    matches = []
    for _ in range(count):
        text = r.read_string(32767)
        if r.read_bool():
            r.read_rest()  # tooltip NBT if single match
        matches.append(text)
    return tx, start, length, matches


async def _collect_until(client: Client, predicate, timeout: float = 2.0):
    seen = []
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = max(0.05, deadline - asyncio.get_running_loop().time())
        pid, r = await asyncio.wait_for(client.recv(), remaining)
        name = PACKET_NAMES["play"]["clientbound"].get(pid)
        seen.append((name, r))
        if predicate(name, seen):
            return seen


class CommandCodecTests(unittest.TestCase):
    def test_command_codecs_round_trip(self):
        pkt = DeclareCommands(
            nodes=(
                CommandNode(NODE_ROOT, children=(1,)),
                CommandNode(NODE_LITERAL, children=(2,), executable=False, name="give"),
                CommandNode(
                    NODE_ARGUMENT,
                    executable=True,
                    name="count",
                    parser_id=PARSER_INTEGER,
                    properties=number_properties(PARSER_INTEGER, min_val=1, max_val=64),
                    suggestions_type="minecraft:ask_server",
                ),
            ),
            root_index=0,
        )
        w = PacketWriter()
        pkt.write(w)
        parsed = _read_declare_commands(PacketReader(w.getvalue()))
        self.assertEqual(parsed, [(NODE_ROOT, None), (NODE_LITERAL, "give"), (NODE_ARGUMENT, "count")])

        req_bytes = PacketWriter().write_varint(9).write_string("/give Al").getvalue()
        req = TabCompleteRequest.read(PacketReader(req_bytes))
        self.assertEqual((req.transaction_id, req.text), (9, "/give Al"))

        resp = TabCompleteResponse(9, 6, 2, (("Alice", None), ("Alex", nbt.text_component("Player"))))
        rw = PacketWriter()
        resp.write(rw)
        self.assertIn(b"Alice", rw.getvalue())
        self.assertIn(b"Player", rw.getvalue())


class PermissionsAndCommandsTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_permissions_f3_f4_declare_commands_and_tab_complete(self):
        server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=4))
        lobby = server.create_instance("lobby", PlatformGenerator())
        server.default_instance = lobby
        perms = PermissionsModule(ops=("Alice",), default_level=0)
        server.install(perms)
        cmds = CommandModule()
        server.install(cmds)

        # Custom command registration & removal
        ping_calls = []
        unreg_ping = cmds.register("ping", lambda ctx: (ping_calls.append(ctx.args), ctx.reply("pong"))[1])
        self.assertTrue(callable(unreg_ping))

        listener = await server.start()
        port = listener.sockets[0].getsockname()[1]
        clients = []
        try:
            alice_c = await Client.open(port)
            bob_c = await Client.open(port)
            clients.extend((alice_c, bob_c))
            await alice_c.configure("Alice")
            await bob_c.configure("Bob")

            # Capture declare_commands + entity_status from initial load
            async def load_and_inspect(c):
                chunks, in_batch = 0, 0
                statuses = []
                commands = None
                while chunks < 25 or in_batch or commands is None:
                    pid, r = await asyncio.wait_for(c.recv(), 3.0)
                    name = PACKET_NAMES["play"]["clientbound"].get(pid)
                    if name == "position":
                        await c.send(0, PacketWriter().write_varint(r.read_varint()).getvalue())
                    elif name == "map_chunk":
                        chunks += 1
                        in_batch += 1
                    elif name == "chunk_batch_finished":
                        r.read_varint()
                        in_batch = 0
                        await c.ack()
                    elif name == "entity_status":
                        eid = r.read_int()
                        statuses.append((eid, r.read_byte()))
                    elif name == "declare_commands":
                        commands = [n for k, n in _read_declare_commands(r) if k == NODE_LITERAL]
                return statuses, commands

            alice_statuses, alice_cmds = await load_and_inspect(alice_c)
            bob_statuses, bob_cmds = await load_and_inspect(bob_c)

            self.assertIn("gamemode", alice_cmds)
            self.assertIn("stop", alice_cmds)
            self.assertIn("ping", alice_cmds)
            self.assertNotIn("gamemode", bob_cmds)
            self.assertIn("help", bob_cmds)
            self.assertTrue(any(st == 28 for _, st in alice_statuses))
            self.assertTrue(any(st == 24 for _, st in bob_statuses))

            # Bob (non-OP) F3+F4 ChangeGameMode rejected
            await bob_c.send(0x05, PacketWriter().write_varint(0).getvalue())
            pid, r = await asyncio.wait_for(bob_c.recv(), 2.0)
            self.assertEqual(PACKET_NAMES["play"]["clientbound"][pid], "system_chat")
            self.assertIn(b"permission", r.read_rest())

            # Alice (OP) F3+F4 ChangeGameMode succeeds
            await alice_c.send(0x05, PacketWriter().write_varint(0).getvalue())
            seen = await _collect_until(alice_c, lambda name, _: name == "abilities")
            self.assertTrue(any(n == "game_state_change" for n, _ in seen))

            # Tab completion
            await alice_c.send(0x0F, PacketWriter().write_varint(11).write_string("/gamemode cr").getvalue())
            seen = await _collect_until(alice_c, lambda name, _: name == "tab_complete")
            _, tab_r = seen[-1]
            tx, start, length, matches = _read_tab_response(tab_r)
            self.assertEqual((tx, start, length, matches), (11, 10, 2, ["creative"]))

            await alice_c.send(0x0F, PacketWriter().write_varint(12).write_string("/give Bo").getvalue())
            seen = await _collect_until(alice_c, lambda name, _: name == "tab_complete")
            _, tab_r = seen[-1]
            self.assertEqual(_read_tab_response(tab_r)[3], ["Bob"])

            # /op Bob -> Bob receives updated entity_status (28) and declare_commands with gamemode
            await alice_c.send(0x07, PacketWriter().write_string("op Bob").getvalue())
            bob_seen = await _collect_until(bob_c, lambda name, _: name == "declare_commands")
            bob_updated_cmds = [n for k, n in _read_declare_commands(bob_seen[-1][1]) if k == NODE_LITERAL]
            self.assertIn("gamemode", bob_updated_cmds)
            self.assertTrue(perms.is_op(next(p for p in lobby.players if p.username == "Bob")))

            # Unregister custom command
            unreg_ping()
            self.assertIsNone(cmds._resolve("ping"))
        finally:
            for c in clients:
                await c.close()
            await server.shutdown()

    async def test_builtin_commands_over_tcp_and_chat_formatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=4))
            runtime = VanillaPreset.creative(
                type="platform",
                nether=True,
                border_diameter=200.0,
                weather="clear",
                save_dir=tmp,
                autosave_seconds=0,
            )
            runtime = runtime.install(server, create_demo_zombie=False, build_demo_portals=False)
            # Replace chat with custom formatter
            runtime.handles["chat"].uninstall()
            server.install(ChatModule(formatter=lambda p, m: f"[VIP] {p.username}: {m}", scope="server"))
            perms = server.require_service("permissions")
            await perms.set_op("Alice", 4)
            await runtime.prepare()

            listener = await server.start()
            port = listener.sockets[0].getsockname()[1]
            clients = []
            try:
                alice_c = await Client.open(port)
                bob_c = await Client.open(port)
                clients.extend((alice_c, bob_c))
                await alice_c.configure("Alice")
                await bob_c.configure("Bob")
                await alice_c.load()
                await bob_c.load()

                alice = next(p for p in runtime.lobby.players if p.username == "Alice")
                bob = next(p for p in runtime.lobby.players if p.username == "Bob")

                # Custom chat formatting reaches both players
                msg_pkt = (
                    PacketWriter().write_string("hi").write_long(0).write_long(0).write_bool(False)
                    .write_varint(0).write_bytes(b"\0" * 3).write_ubyte(0).getvalue()
                )
                await alice_c.send(0x09, msg_pkt)
                seen_bob = await _collect_until(bob_c, lambda n, _: n == "system_chat")
                self.assertIn(b"[VIP] Alice: hi", seen_bob[-1][1].read_rest())

                # Execute built-in commands
                for cmd in (
                    "help",
                    "list",
                    "seed",
                    "say hello world",
                    "gamemode survival Alice",
                    "tp ~5 ~1 ~-3",
                    "give Alice diamond 3",
                    "time set night",
                    "weather rain 30",
                    "difficulty hard",
                    "gamerule keep_inventory true",
                    "worldborder set 150",
                    "summon zombie",
                    "save",
                ):
                    await alice_c.send(0x07, PacketWriter().write_string(cmd).getvalue())

                # Allow command handlers to finish cleanly
                for _ in range(15):
                    await asyncio.sleep(0.02)

                self.assertEqual(alice.game_mode, 0)
                self.assertEqual(alice.position, (5.5, 65.0, -2.5))
                inv = server.require_service("inventory").inventories[alice]
                self.assertTrue(any(s is not None and s.count == 3 for s in inv.slots))
                self.assertEqual(runtime.lobby.time_of_day, 13000)
                w_state = server.require_service("weather")._worlds[runtime.lobby]
                self.assertEqual(getattr(w_state.rain, "target", w_state.rain), 1.0)
                self.assertIsNotNone(w_state.expires)
                self.assertEqual(server.require_service("vitals").difficulty, 3)
                self.assertTrue(server.require_service("gamerules").get(runtime.lobby, "keep_inventory"))
                self.assertEqual(server.require_service("world_border").size(runtime.lobby)[0], 150.0)
                self.assertTrue(any(e.kind.name == "zombie" for e in server.require_service("entities").entities))

                # /clear Alice
                await alice_c.send(0x07, PacketWriter().write_string("clear Alice").getvalue())
                await asyncio.sleep(0.05)
                self.assertTrue(all(s is None for s in inv.slots[5:46]))

                # /world nether (drain & ACK in-flight chunk batches like a real client)
                await alice_c.send(0x07, PacketWriter().write_string("world nether").getvalue())
                deadline = asyncio.get_running_loop().time() + 3.0
                while alice.instance is not runtime.nether and asyncio.get_running_loop().time() < deadline:
                    try:
                        pid, r = await asyncio.wait_for(alice_c.recv(), 0.05)
                    except asyncio.TimeoutError:
                        continue
                    name = PACKET_NAMES["play"]["clientbound"].get(pid)
                    if name == "position":
                        await alice_c.send(0, PacketWriter().write_varint(r.read_varint()).getvalue())
                    elif name == "chunk_batch_finished":
                        r.read_varint()
                        await alice_c.ack()
                self.assertIs(alice.instance, runtime.nether)

                # /kick Bob
                await alice_c.send(0x07, PacketWriter().write_string("kick Bob bye").getvalue())
                seen_kick = await _collect_until(bob_c, lambda n, _: n == "kick_disconnect")
                self.assertIn(b"bye", seen_kick[-1][1].read_rest())
                self.assertEqual(bob.username, "Bob")
            finally:
                for c in clients:
                    await c.close()
                await server.shutdown()
