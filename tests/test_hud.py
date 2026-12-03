import asyncio
import unittest
import uuid

from test_framework import Client

from mcserver import (
    CommandModule,
    HudModule,
    PermissionsModule,
    Server,
    ServerConfig,
    VanillaPreset,
)
from mcserver.protocol import nbt
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.hud import (
    BossBar,
    ClearTitles,
    PlayerListHeader,
    ResetScore,
    ScoreboardDisplayObjective,
    ScoreboardObjective,
    ScoreboardScore,
    SetTitleSubtitle,
    SetTitleText,
    SetTitleTime,
)
from mcserver.protocol.packets.vitals import ActionBarText
from mcserver.world import PlatformGenerator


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


async def _finish_initial_load(client: Client, timeout: float = 3.0):
    chunks = 0
    in_batch = 0
    seen = []
    deadline = asyncio.get_running_loop().time() + timeout
    while chunks < 25 or in_batch:
        remaining = max(0.05, deadline - asyncio.get_running_loop().time())
        pid, r = await asyncio.wait_for(client.recv(), remaining)
        name = PACKET_NAMES["play"]["clientbound"].get(pid)
        seen.append((name, r))
        if name == "position":
            await client.send(0, PacketWriter().write_varint(r.read_varint()).getvalue())
        elif name == "map_chunk":
            chunks += 1
            in_batch += 1
        elif name == "chunk_batch_finished":
            r.read_varint()
            in_batch = 0
            await client.ack()
    return seen


class HudCodecTests(unittest.TestCase):
    def test_bossbar_actions_encode(self):
        bar_id = uuid.uuid4()
        w = PacketWriter()
        BossBar(
            bar_id,
            BossBar.ACTION_ADD,
            title=nbt.text_component("Dragon"),
            health=0.75,
            color=BossBar.COLOR_PURPLE,
            dividers=BossBar.DIV_10,
            flags=BossBar.FLAG_DARKEN_SKY,
        ).write(w)
        r = PacketReader(w.getvalue())
        self.assertEqual(r.read_uuid(), bar_id)
        self.assertEqual(r.read_varint(), BossBar.ACTION_ADD)
        self.assertIn(b"Dragon", r.read_bytes(r.remaining() - 7))
        self.assertAlmostEqual(r.read_float(), 0.75, places=5)
        self.assertEqual(r.read_varint(), BossBar.COLOR_PURPLE)
        self.assertEqual(r.read_varint(), BossBar.DIV_10)
        self.assertEqual(r.read_ubyte(), BossBar.FLAG_DARKEN_SKY)
        self.assertEqual(r.remaining(), 0)

        w2 = PacketWriter()
        BossBar(bar_id, BossBar.ACTION_UPDATE_HEALTH, health=0.5).write(w2)
        r2 = PacketReader(w2.getvalue())
        self.assertEqual(r2.read_uuid(), bar_id)
        self.assertEqual(r2.read_varint(), BossBar.ACTION_UPDATE_HEALTH)
        self.assertAlmostEqual(r2.read_float(), 0.5, places=5)
        self.assertEqual(r2.remaining(), 0)

        w3 = PacketWriter()
        BossBar(bar_id, BossBar.ACTION_REMOVE).write(w3)
        r3 = PacketReader(w3.getvalue())
        self.assertEqual(r3.read_uuid(), bar_id)
        self.assertEqual(r3.read_varint(), BossBar.ACTION_REMOVE)
        self.assertEqual(r3.remaining(), 0)

    def test_titles_tab_and_scoreboard_codecs(self):
        for pkt in (
            ActionBarText(nbt.text_component("Action")),
            SetTitleText(nbt.text_component("Main")),
            SetTitleSubtitle(nbt.text_component("Sub")),
            SetTitleTime(5, 40, 10),
            ClearTitles(True),
            PlayerListHeader(nbt.text_component("Top"), nbt.text_component("Bottom")),
            ScoreboardDisplayObjective(ScoreboardDisplayObjective.SLOT_SIDEBAR, "board"),
            ScoreboardObjective(
                "board",
                ScoreboardObjective.ACTION_CREATE,
                display_text=nbt.text_component("Board"),
                render_type=ScoreboardObjective.TYPE_INTEGER,
                number_format=ScoreboardObjective.FORMAT_FIXED,
                styling=nbt.text_component("100"),
            ),
            ScoreboardScore("Alice", "board", 42, display_name=nbt.text_component("Alice")),
            ResetScore("Alice", "board"),
        ):
            w = PacketWriter()
            pkt.write(w)
            self.assertGreater(len(w.getvalue()), 0)

        w_time = PacketWriter()
        SetTitleTime(10, 60, 20).write(w_time)
        rt = PacketReader(w_time.getvalue())
        self.assertEqual((rt.read_int(), rt.read_int(), rt.read_int()), (10, 60, 20))

        w_disp = PacketWriter()
        ScoreboardDisplayObjective(1, "stats").write(w_disp)
        rd = PacketReader(w_disp.getvalue())
        self.assertEqual((rd.read_varint(), rd.read_string()), (1, "stats"))


class HudTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_titles_bossbar_scoreboard_tablist_and_commands(self):
        server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=4))
        lobby = server.create_instance("lobby", PlatformGenerator())
        server.default_instance = lobby
        perms = PermissionsModule(ops=("Alice",), default_level=0)
        server.install(perms)
        cmds = CommandModule()
        server.install(cmds)
        hud = HudModule()
        server.install(hud)

        self.assertIs(server.require_service("hud"), hud)

        await hud.set_tab_header_footer("VoidMC Server", "Online!")
        obj = await hud.create_objective("kills", "Kills Board")
        await hud.set_display("sidebar", "kills")
        await hud.set_score("kills", "Global", 7)
        global_bar = hud.create_bossbar("welcome", "Boss Fight", progress=0.8, global_visible=True)
        self.assertEqual(obj.scores["Global"][0], 7)

        listener = await server.start()
        port = listener.sockets[0].getsockname()[1]
        clients = []
        try:
            alice_c = await Client.open(port)
            clients.append(alice_c)
            await alice_c.configure("Alice")
            join_seen = await _finish_initial_load(alice_c)
            join_names = [n for n, _ in join_seen]
            self.assertIn("playerlist_header", join_names)
            self.assertIn("boss_bar", join_names)
            self.assertIn("scoreboard_objective", join_names)
            self.assertIn("scoreboard_score", join_names)
            self.assertIn("scoreboard_display_objective", join_names)

            alice = next(p for p in lobby.players if p.username == "Alice")
            self.assertIn(alice, global_bar.viewers)

            # Programmatic title, action bar, clear
            await hud.show_title(alice, "Hello", "Sub", fade_in=2, stay=20, fade_out=5)
            await hud.show_action_bar(alice, "BarMsg")
            await hud.clear_titles(alice)
            seen = await _collect_until(alice_c, lambda n, _: n == "clear_titles")
            names = [n for n, _ in seen]
            self.assertEqual(
                [n for n in names if n in ("set_title_time", "set_title_subtitle", "set_title_text", "action_bar", "clear_titles")],
                ["set_title_time", "set_title_subtitle", "set_title_text", "action_bar", "clear_titles"],
            )

            # /title & /bossbar commands by OP
            await alice_c.send(0x07, PacketWriter().write_string("title Alice title CmdTitle").getvalue())
            seen = await _collect_until(alice_c, lambda n, _: n == "system_chat")
            self.assertIn("set_title_text", [n for n, _ in seen])

            await alice_c.send(0x07, PacketWriter().write_string("bossbar add event Raid Boss").getvalue())
            seen = await _collect_until(alice_c, lambda n, _: n == "system_chat")
            self.assertIn("boss_bar", [n for n, _ in seen])
            self.assertIsNotNone(hud.get_bossbar("event"))

            await alice_c.send(0x07, PacketWriter().write_string("bossbar set event value 50").getvalue())
            await _collect_until(alice_c, lambda n, _: n == "system_chat")
            self.assertAlmostEqual(hud.get_bossbar("event").progress, 0.5, places=4)

            # Scoreboard update & reset
            await hud.reset_score("Global", "kills")
            seen = await _collect_until(alice_c, lambda n, _: n == "reset_score")
            self.assertEqual(seen[-1][0], "reset_score")
            await hud.remove_objective("kills")
            await _collect_until(alice_c, lambda n, _: n == "scoreboard_objective")

            # Late joiner sees current bossbars & tab header
            bob_c = await Client.open(port)
            clients.append(bob_c)
            await bob_c.configure("Bob")
            bob_seen = await _finish_initial_load(bob_c)
            self.assertIn("playerlist_header", [n for n, _ in bob_seen])
            self.assertIn("boss_bar", [n for n, _ in bob_seen])

            # Non-OP rejected from /title
            await bob_c.send(0x07, PacketWriter().write_string("title Bob title Nope").getvalue())
            seen = await _collect_until(bob_c, lambda n, _: n == "system_chat")
            self.assertIn(b"permission", seen[-1][1].read_rest())

            # Disconnect cleans up bossbar viewer
            await bob_c.close()
            clients.remove(bob_c)
            await asyncio.sleep(0.05)
            self.assertEqual(len(global_bar.viewers), 1)
        finally:
            for c in clients:
                await c.close()
            await server.shutdown()
