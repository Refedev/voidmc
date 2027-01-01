import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from mcserver.toml_config import AppConfig
from mcserver.protocol.packets.play import KeepAlive, KeepAliveResponse, ChatCommand
from mcserver.protocol.packets.vitals import Respawn
from mcserver.protocol.buffer import PacketWriter
from mcserver.verdant import configure
from test_framework import Client


class VerdantSettingsTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32" and sys.maxsize > 2**32, "64-bit Windows")
    def test_windows_kernel_reports_requested_process_limit(self):
        # Inspect the child job after its setup handle was closed. Do not allocate 1 GiB.
        child = subprocess.run([sys.executable, "-c", """
from mcserver.process_limit import limit_process_memory
import ctypes
limit_process_memory(1 << 30)
info = ctypes.create_string_buffer(144)
assert ctypes.windll.kernel32.QueryInformationJobObject(None, 9, info, len(info), None)
assert int.from_bytes(info[16:20], "little") & 0x100
assert int.from_bytes(info[112:120], "little") == 1 << 30
"""], timeout=10)
        self.assertEqual(child.returncode, 0)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "server.properties"

    def test_panel_values_and_explicit_overrides(self):
        self.path.write_text(
            "# Verdant\nserver-port=25601\nmax-players=47\nmotd=Çöl = dünya\n"
            "gamemode=Spectator\ndifficulty=hard\nview-distance=3\n",
            encoding="utf-8-sig",
        )
        app = AppConfig()
        resolved, difficulty = configure(app, {}, "1G", path=self.path)
        cfg = resolved.server
        self.assertEqual((cfg.port, cfg.max_players, cfg.motd), (25601, 47, "Çöl = dünya"))
        self.assertEqual((cfg.view_distance, cfg.simulation_distance), (3, 3))
        self.assertEqual((resolved.world.gamemode, difficulty, resolved.world.save_dir), (3, 3, "world"))
        self.assertLessEqual(3 * cfg.chunk_cache_bytes + cfg.frame_cache_bytes
                             + cfg.lighting_cache_bytes + cfg.lighting_prepared_bytes, 64 << 20)
        app.world.save_dir = "custom"
        other, _ = configure(app, {"port": 25565, "gamemode": 1}, "64G", path=self.path)
        self.assertEqual((other.server.port, other.world.gamemode, other.world.save_dir), (25565, 1, "custom"))
        self.assertEqual(other.server.chunk_cache_bytes, app.server.chunk_cache_bytes)

    def test_invalid_settings_do_not_silently_fall_back(self):
        for value in ("difficulty=typo", "gamemode=flying", "server-port=bad", "max-players=0"):
            self.path.write_text(value, encoding="utf-8")
            with self.subTest(value=value), self.assertRaises(ValueError):
                configure(AppConfig(), {}, path=self.path)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "allocated-mem"):
            configure(AppConfig(), {}, "65G", path=self.path)


class VerdantProcessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="VoidMC instance ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "server.properties").write_text("difficulty=easy\ngamemode=survival\n", encoding="utf-8")

    async def launch(self, *extra, session=""):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-X", "utf8", "-u", str(Path(__file__).resolve().parents[1] / "run.py"),
            "--verdant", "--allocated-mem", "1G", "--port", "0", "--host", "127.0.0.1",
            "--world", "platform", "--no-nether", "--no-end", "--cores", "1",
            "--no-auto-op-local", *extra, cwd=self.root, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env=dict(os.environ, VERDANT_SESSION=session),
        )

        async def cleanup():
            if process.returncode is None:
                process.kill()
                await process.communicate()

        self.addAsyncCleanup(cleanup)
        return process

    async def until(self, process, marker):
        output = await asyncio.wait_for(process.stdout.readuntil(marker.encode()), 15)
        return output.decode()

    async def test_player_actions_save_and_restart(self):
        process = await self.launch()
        startup = await self.until(process, "Verdant hazır")
        port = int(re.search(r"\('127\.0\.0\.1', (\d+)\)", startup)[1])
        client = await Client.open(port)
        self.addAsyncCleanup(client.close)
        await asyncio.wait_for(client.configure("Tester"), 5)
        await self.until(process, "[VoidMC]: Tester joined the game")
        process.stdin.write(b"op Tester\ntime set day\nweather clear\ndifficulty\nsave-all\nkick Tester\n")
        output = await self.until(process, "[VoidMC]: Tester left the game")
        for message in ("Made Tester", "Set time to 1000", "Set weather to clear",
                        "Difficulty is Easy", "Saved world and player data"):
            self.assertIn(message, output)
        process.stdin.write(b"stop\n")
        self.assertEqual(await asyncio.wait_for(process.wait(), 10), 0)
        self.assertTrue((self.root / "world").is_dir())
        restarted = await self.launch()
        output, _ = await asyncio.wait_for(restarted.communicate(b"time query\nstop\n"), 15)
        self.assertEqual(restarted.returncode, 0, output)
        self.assertIn(b"Time is 1000", output)

    async def test_chunk_workers_start_with_silent_panel_pipe(self):
        # No console command or probe should be needed to unblock a worker.
        process = await self.launch("--world", "landscape", "--cores", "4", "--chunk-workers", "2")
        startup = await self.until(process, "Verdant hazır")
        port = int(re.search(r"\('127\.0\.0\.1', (\d+)\)", startup)[1])
        client = await Client.open(port)
        self.addAsyncCleanup(client.close)
        await asyncio.wait_for(client.configure("Explorer"), 5)
        await self.until(process, "[VoidMC]: Explorer joined the game")
        chunks, _, _ = await asyncio.wait_for(client.load(), 15)
        self.assertEqual(len(chunks), 25)
        process.stdin.write(b"time query\nstop\n")
        await self.until(process, "Time is")
        self.assertEqual(await asyncio.wait_for(process.wait(), 10), 0)

    async def test_native_panel_updates_and_save_acknowledgement(self):
        session = "a" * 32
        prefix = f"@verdant/1/{session} "
        (self.root / "config.toml").write_text("[server]\nkeepalive_interval = 1.0\n", encoding="utf-8")
        process = await self.launch("--config", "config.toml", "--save-dir", "my world", "--end", session=session)

        async def event(kind):
            await self.until(process, prefix)
            message = json.loads(await asyncio.wait_for(process.stdout.readline(), 5))
            self.assertEqual(message["event"], kind)
            return message

        startup = await self.until(process, "listening: ")
        self.assertIn("Minecraft", startup)
        port = int(re.search(rb"\('127\.0\.0\.1', (\d+)\)", await process.stdout.readline())[1])
        ready = await event("ready")
        self.assertEqual(ready["worlds"], ["lobby", "end"])
        self.assertEqual(ready["save_dir"], "my world")
        client = await Client.open(port)
        self.addAsyncCleanup(client.close)
        await asyncio.wait_for(client.configure("A-"), 5)
        player = await event("player")
        self.assertEqual((player["name"], player["level"], player["mode"]), ("A-", 0, 0))
        await client.load()
        async with asyncio.timeout(10):
            while True:
                pid, reader = await client.recv()
                if pid == KeepAlive.ID:
                    await client.send(KeepAliveResponse.ID, reader.read_rest())
                    break
        process.stdin.write(f"op A-\ngamemode spectator A-\n{prefix}probe\n".encode())
        await event("pong")
        player = await event("player")
        self.assertEqual((player["mode"], player["level"]), (3, 4))
        self.assertIsInstance(player["ping"], int)
        await client.send(ChatCommand.ID, PacketWriter().write_string("world end").getvalue())
        async with asyncio.timeout(5):
            while (await client.recv())[0] != Respawn.ID:
                pass
        process.stdin.write(f"{prefix}probe\n{prefix}backup\nkick A-\n".encode())
        await event("pong")
        self.assertEqual((await event("player"))["world"], "end")
        self.assertTrue((await event("saved"))["ok"])
        self.assertTrue((self.root / "my world/worlds/end/meta.json").is_file())
        self.assertEqual((await event("leave"))["name"], "A-")
        process.stdin.write(b"stop\n")
        self.assertEqual(await asyncio.wait_for(process.wait(), 10), 0)

    async def test_panel_shutdown_without_game_commands(self):
        for payload in (b"stop\n", b""):
            with self.subTest(payload=payload):
                process = await self.launch("--no-commands")
                output, _ = await asyncio.wait_for(process.communicate(payload), 15)
                self.assertEqual(process.returncode, 0, output)
                self.assertIn("Verdant hazır", output.decode())
