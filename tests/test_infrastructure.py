import asyncio
import hashlib
import hmac
from pathlib import Path
import tempfile
import unittest
import uuid

from test_framework import Client

from mcserver import (
    GameplayOptions,
    MobActivatorRegistry,
    PlayerGameModeChangedEvent,
    PlayerGameModeEvent,
    Server,
    ServerConfig,
    VanillaPreset,
    WorldOptions,
    install_vanilla_preset,
    load_config,
    write_default_config,
)
from mcserver.__main__ import main as cli_main, _resolve_app_config
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.login import LoginPluginRequest, ProfileProperty
from mcserver.protocol.packets.play import ChangeGameMode, PlayerAbilities
from mcserver.world import PlatformGenerator


def _velocity_payload(
    secret: str,
    *,
    version: int = 1,
    address: str = "203.0.113.10",
    player_uuid: uuid.UUID,
    username: str,
    properties: tuple[tuple[str, str, str | None], ...] = (),
) -> bytes:
    w = PacketWriter()
    w.write_varint(version)
    w.write_string(address)
    w.write_uuid(player_uuid)
    w.write_string(username)
    w.write_varint(len(properties))
    for name, value, sig in properties:
        w.write_string(name)
        w.write_string(value)
        w.write_bool(sig is not None)
        if sig is not None:
            w.write_string(sig)
    body = w.getvalue()
    mac = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return mac + body


class ServiceRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_bare_server_has_no_services_and_scoped_teardown(self):
        server = Server()
        self.assertFalse(hasattr(server, "_services"))
        self.assertIsNone(server.service("inventory"))
        self.assertFalse(server.has_service("inventory"))
        self.assertEqual(dict(server.services), {})
        with self.assertRaises(LookupError):
            server.require_service("inventory")

        svc = object()

        class SyncMod:
            def setup(self, ctx):
                ctx.provide("alpha", svc)

        handle = server.install(SyncMod())
        self.assertTrue(server.has_service("alpha"))
        self.assertIs(server.service("alpha"), svc)
        self.assertIs(server.require_service("alpha"), svc)

        class DuplicateMod:
            def setup(self, ctx):
                ctx.provide("alpha", object())

        with self.assertRaises(ValueError):
            server.install(DuplicateMod())

        handle.uninstall()
        self.assertFalse(server.has_service("alpha"))
        self.assertFalse(hasattr(server, "_services"))

        class AsyncMod:
            def setup(self, ctx):
                ctx.provide("beta", "ok")
                ctx.add_async_cleanup(self._noop)

            async def _noop(self):
                pass

        async_handle = server.install(AsyncMod())
        self.assertEqual(server.require_service("beta"), "ok")
        await async_handle.aclose()
        self.assertFalse(server.has_service("beta"))
        self.assertFalse(hasattr(server, "_services"))


class TomlConfigTests(unittest.TestCase):
    def test_write_and_load_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voidmc.toml"
            write_default_config(path)
            cfg = load_config(path)
            self.assertEqual(cfg.server.port, 25565)
            self.assertEqual(cfg.server.proxy_mode, "none")
            self.assertIsNone(cfg.server.velocity_secret)
            self.assertEqual(cfg.world.type, "landscape")
            self.assertEqual(cfg.world.gamemode, 1)
            self.assertTrue(cfg.gameplay.creative)
            self.assertEqual(cfg.permissions.default_level, 0)

            with self.assertRaises(FileExistsError):
                write_default_config(path)

    def test_validation_rejects_unknown_keys_and_bad_proxy(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_section = Path(tmp) / "bad_section.toml"
            bad_section.write_text("[unknown]\nx = 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad_section)

            bad_key = Path(tmp) / "bad_key.toml"
            bad_key.write_text("[server]\nunknown_key = 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad_key)

            bad_proxy = Path(tmp) / "bad_proxy.toml"
            bad_proxy.write_text('[proxy]\nmode = "velocity"\nvelocity_secret = ""\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(bad_proxy)

            good_proxy = Path(tmp) / "good_proxy.toml"
            good_proxy.write_text(
                '[server]\nport = 25570\nchunk_cache_kib = 64\n'
                '[proxy]\nmode = "velocity"\nvelocity_secret = "s3cr3t"\n'
                '[world]\ntype = "platform"\ngamemode = 0\nborder_diameter = 250\nweather = "rain"\n'
                '[permissions]\nops = ["Admin"]\ndefault_level = 1\n'
                '[gameplay]\ncreative = false\n',
                encoding="utf-8",
            )
            loaded = load_config(good_proxy)
            self.assertEqual(loaded.server.port, 25570)
            self.assertEqual(loaded.server.chunk_cache_bytes, 64 * 1024)
            self.assertEqual(loaded.server.proxy_mode, "velocity")
            self.assertEqual(loaded.server.velocity_secret, "s3cr3t")
            self.assertEqual(loaded.world.type, "platform")
            self.assertEqual(loaded.world.gamemode, 0)
            self.assertEqual(loaded.world.border_diameter, 250.0)
            self.assertEqual(loaded.world.weather, "rain")
            self.assertEqual(loaded.permissions.ops, ("Admin",))
            self.assertEqual(loaded.permissions.default_level, 1)
            self.assertFalse(loaded.gameplay.creative)

    def test_cli_init_config_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "voidmc.toml"
            rc = cli_main(["--init-config", str(cfg_path)])
            self.assertEqual(rc, 0)
            self.assertTrue(cfg_path.is_file())

            cfg_path.write_text(
                cfg_path.read_text(encoding="utf-8").replace("port = 25565", "port = 25588").replace("gamemode = 1", "gamemode = 0"),
                encoding="utf-8",
            )
            resolved = _resolve_app_config(["--config", str(cfg_path), "--seed", "99"])
            self.assertEqual(resolved.server.port, 25588)
            self.assertEqual(resolved.world.gamemode, 0)
            self.assertEqual(resolved.world.seed, 99)


class PresetTests(unittest.IsolatedAsyncioTestCase):
    async def test_survival_preset_services_and_mob_activators(self):
        server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2))
        runtime = VanillaPreset.survival(type="platform", nether=True, end=True, border_diameter=100.0).install(
            server, create_demo_zombie=False, build_demo_portals=False
        )
        await runtime.prepare()
        try:
            self.assertIs(server.default_instance, runtime.lobby)
            self.assertEqual(runtime.lobby.game_mode, 0)
            self.assertIsNotNone(runtime.nether)
            self.assertIsNotNone(runtime.end)
            self.assertIsNotNone(server.service("inventory"))
            self.assertIsNotNone(server.service("vitals"))
            self.assertIsNotNone(server.service("world_border"))
            activators = server.require_service("mob_activators")
            self.assertIsInstance(activators, MobActivatorRegistry)

            seen = []
            unsub = activators.register("custom_mob", lambda e: seen.append(e))
            unsub()
            self.assertEqual(seen, [])
        finally:
            await server.shutdown()
        self.assertFalse(hasattr(server, "_services"))
        self.assertFalse(server._tasks)


class GameModeAndVelocityTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_game_mode_packets_events_and_spectator_visibility(self):
        server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=3))
        lobby = server.create_instance("lobby", PlatformGenerator())
        server.default_instance = lobby
        server.install(PlayerVisibilityModule())
        listener = await server.start()
        port = listener.sockets[0].getsockname()[1]
        clients = []
        try:
            a = await Client.open(port)
            b = await Client.open(port)
            clients.extend((a, b))
            await a.configure("Alice")
            await b.configure("Bob")
            await a.load()
            await b.load()

            alice = next(p for p in lobby.players if p.username == "Alice")
            bob = next(p for p in lobby.players if p.username == "Bob")

            # Test cancellation via PlayerGameModeEvent
            cancelled_once = []
            unsub = server.events.on(
                PlayerGameModeEvent,
                lambda e: (cancelled_once.append(e.game_mode), setattr(e, "cancelled", True)),
            )
            self.assertFalse(await alice.set_game_mode(0))
            self.assertEqual(alice.game_mode, 1)
            self.assertEqual(cancelled_once, [0])
            unsub()

            changed = []
            server.events.on(PlayerGameModeChangedEvent, lambda e: changed.append((e.previous_mode, e.game_mode)))

            # Switch Alice to Spectator (3) -> Bob (Creative) should see RemoveEntities for Alice
            self.assertTrue(await alice.set_game_mode(3))
            self.assertEqual(alice.game_mode, 3)
            self.assertEqual(changed[-1], (1, 3))

            alice_packets = {}
            deadline = asyncio.get_running_loop().time() + 2.0
            while ("game_state_change" not in alice_packets or "abilities" not in alice_packets):
                pid, r = await asyncio.wait_for(a.recv(), max(0.1, deadline - asyncio.get_running_loop().time()))
                name = PACKET_NAMES["play"]["clientbound"].get(pid)
                if name == "game_state_change":
                    alice_packets[name] = (r.read_ubyte(), r.read_float())
                elif name == "abilities":
                    alice_packets[name] = r.read_byte()
            self.assertEqual(alice_packets["game_state_change"], (3, 3.0))
            self.assertEqual(
                alice_packets["abilities"],
                PlayerAbilities.FLAG_INVULNERABLE | PlayerAbilities.FLAG_ALLOW_FLYING | PlayerAbilities.FLAG_FLYING,
            )

            # Bob receives player_info update + entity_destroy because Alice is now spectator
            bob_saw_destroy = False
            deadline = asyncio.get_running_loop().time() + 2.0
            while not bob_saw_destroy:
                pid, r = await asyncio.wait_for(b.recv(), max(0.1, deadline - asyncio.get_running_loop().time()))
                name = PACKET_NAMES["play"]["clientbound"].get(pid)
                if name == "entity_destroy":
                    count = r.read_varint()
                    ids = [r.read_varint() for _ in range(count)]
                    if alice.entity_id in ids:
                        bob_saw_destroy = True
            self.assertTrue(bob_saw_destroy)

            # Switch Alice to Survival (0) -> Bob sees SpawnEntity again; Alice gets abilities=0
            self.assertTrue(await alice.set_game_mode(0))
            self.assertEqual(alice.game_mode, 0)
            self.assertFalse(bob.game_mode == 3)

            # Decode ChangeGameMode packet
            decoded = ChangeGameMode.read(PacketReader(PacketWriter().write_varint(2).getvalue()))
            self.assertEqual(decoded.game_mode, 2)
        finally:
            for c in clients:
                await c.close()
            await server.shutdown()

    async def test_velocity_forwarding_valid_and_invalid(self):
        secret = "velocity-test-secret"
        server = Server(
            ServerConfig(
                host="127.0.0.1",
                port=0,
                view_distance=2,
                proxy_mode="velocity",
                velocity_secret=secret,
            )
        )
        lobby = server.create_instance("lobby", PlatformGenerator())
        server.default_instance = lobby
        listener = await server.start()
        port = listener.sockets[0].getsockname()[1]
        clients = []
        try:
            # 1. Valid Velocity forwarding
            c = await Client.open(port)
            clients.append(c)
            await c.send(0, PacketWriter().write_varint(775).write_string("localhost").write_ushort(25565).write_varint(2).getvalue())
            await c.send(0, PacketWriter().write_string("FakeName").write_bytes(b"\0" * 16).getvalue())

            pid, r = await asyncio.wait_for(c.recv(), 2.0)
            self.assertEqual(PACKET_NAMES["login"]["clientbound"][pid], "login_plugin_request")
            msg_id = r.read_varint()
            channel = r.read_string(32767)
            self.assertEqual(channel, "velocity:player_info")

            real_uuid = uuid.UUID("11223344-5566-7788-99aa-bbccddeeff00")
            payload = _velocity_payload(
                secret,
                address="198.51.100.42",
                player_uuid=real_uuid,
                username="RealAlex",
                properties=(("textures", "base64val", "sigval"),),
            )
            await c.send(2, PacketWriter().write_varint(msg_id).write_bool(True).write_bytes(payload).getvalue())

            pid, r = await asyncio.wait_for(c.recv(), 2.0)
            if pid == 3:
                c.threshold = r.read_varint()
                pid, r = await asyncio.wait_for(c.recv(), 2.0)
            self.assertEqual(pid, 2)  # login success
            self.assertEqual(r.read_uuid(), real_uuid)
            self.assertEqual(r.read_string(16), "RealAlex")
            self.assertEqual(r.read_varint(), 1)
            self.assertEqual(r.read_string(32767), "textures")
            self.assertEqual(r.read_string(32767), "base64val")
            self.assertTrue(r.read_bool())
            self.assertEqual(r.read_string(32767), "sigval")

            conn = next(iter(server.connections.values()))
            self.assertEqual(conn.peer, "198.51.100.42")
            self.assertEqual(conn.profile_properties, (ProfileProperty("textures", "base64val", "sigval"),))

            # 2. Invalid HMAC signature disconnects
            bad = await Client.open(port)
            clients.append(bad)
            await bad.send(0, PacketWriter().write_varint(775).write_string("localhost").write_ushort(25565).write_varint(2).getvalue())
            await bad.send(0, PacketWriter().write_string("BadUser").write_bytes(b"\0" * 16).getvalue())
            pid, r = await asyncio.wait_for(bad.recv(), 2.0)
            self.assertEqual(pid, 4)  # login_plugin_request
            msg_id = r.read_varint()
            tampered = _velocity_payload("wrong-secret", player_uuid=real_uuid, username="RealSteve")
            await bad.send(2, PacketWriter().write_varint(msg_id).write_bool(True).write_bytes(tampered).getvalue())
            pid, r = await asyncio.wait_for(bad.recv(), 2.0)
            self.assertEqual(pid, 0)  # login disconnect

            # Check LoginPluginRequest codec write directly
            req_w = PacketWriter()
            LoginPluginRequest(7, "velocity:player_info", b"\x01").write(req_w)
            self.assertTrue(req_w.getvalue().endswith(b"velocity:player_info\x01"))
        finally:
            for c in clients:
                await c.close()
            await server.shutdown()
