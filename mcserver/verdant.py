"""Optional Verdant process adapter. No imports from the desktop application."""
from dataclasses import replace
import json
import os
from pathlib import Path
import re

from .events import PlayerJoinEvent, PlayerLeaveEvent
from .toml_config import AppConfig


def _choice(key, value, names):
    value = value.lower()
    if value in ("0", "1", "2", "3"):
        return int(value)
    if value in names:
        return names.index(value)
    raise ValueError(f"server.properties: invalid {key}={value}")


def configure(app: AppConfig, explicit, memory=None, *, path=Path("server.properties")):
    """Apply the subset written by Verdant, keeping explicit CLI overrides."""
    props = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith(("#", "!")):
                props[key.strip()] = value.strip()

    updates = {}
    for key, field in (("server-port", "port"), ("max-players", "max_players"),
                       ("view-distance", "view_distance"), ("simulation-distance", "simulation_distance")):
        if key in props and field not in explicit:
            try:
                updates[field] = int(props[key])
            except ValueError:
                raise ValueError(f"server.properties: invalid {key}={props[key]}") from None
    if "motd" in props and "motd" not in explicit:
        updates["motd"] = props["motd"]
    if os.environ.get("VERDANT_SESSION"):
        expected_port = os.environ.get("VERDANT_PORT")
        expected_memory = os.environ.get("VERDANT_MEMORY")
        if expected_port and str(updates.get("port", app.server.port)) != expected_port:
            raise ValueError("Port conflicts with Verdant. Use --port {port} in the image.")
        if expected_memory and (memory or "").upper() != expected_memory:
            raise ValueError("Memory conflicts with Verdant. Use --allocated-mem {memory} in the image.")
    if "view_distance" in updates and "simulation-distance" not in props and "simulation_distance" not in explicit:
        updates["simulation_distance"] = min(app.server.simulation_distance, updates["view_distance"])

    world = app.world
    if "gamemode" in props and "gamemode" not in explicit:
        mode = _choice("gamemode", props["gamemode"], ("survival", "creative", "adventure", "spectator"))
        world = replace(world, gamemode=mode)
    if world.save_dir is None and "save_dir" not in explicit:
        world = replace(world, save_dir="world")
    difficulty = _choice("difficulty", props.get("difficulty", "normal"), ("peaceful", "easy", "normal", "hard"))

    if memory is not None:
        if not re.fullmatch(r"[1-9][0-9]?[Gg]", memory) or int(memory[:-1]) > 64:
            raise ValueError("--allocated-mem must be 1G..64G")
        # Limit cache payloads to 1/16 of the hint. Never grow configured
        # caches. Chunk caches are per dimension, frame and light caches shared.
        dimensions = 1 + world.nether + world.end
        limits = ("chunk_cache_bytes", "frame_cache_bytes", "lighting_cache_bytes", "lighting_prepared_bytes")
        total = sum(getattr(app.server, key) for key in limits) + (dimensions - 1) * app.server.chunk_cache_bytes
        budget = int(memory[:-1]) * (1 << 30) // 16
        if total > budget:
            for key in limits:
                updates[key] = getattr(app.server, key) * budget // total
    return replace(app, server=replace(app.server, **updates), world=world), difficulty


class Panel:
    """Versioned, process-local messages. Only a cooperating panel requests these."""

    def __init__(self, server, session, limit_kind):
        self.server = server
        self.prefix = f"@verdant/1/{session} "
        self.limit_kind = limit_kind
        self.players = {}
        self.permissions = server.service("permissions")
        server.events.on(PlayerJoinEvent, self.join)
        server.events.on(PlayerLeaveEvent, self.leave)

    def send(self, kind, **fields):
        print(self.prefix + json.dumps(dict(event=kind, **fields), separators=(",", ":")), flush=True)

    def ready(self):
        storage = self.server.service("persistence")
        folder = None
        if storage is not None:
            root = storage.storage.root.resolve()
            if root.is_relative_to(Path.cwd()):
                folder = root.relative_to(Path.cwd()).as_posix()
        self.send("ready", worlds=list(self.server.instances), memory=self.limit_kind,
                  commands=self.server.has_service("commands"), save_dir=folder)

    def update(self, player):
        level = self.permissions.level(player) if self.permissions else 0
        state = (player.instance.name, player.game_mode, level, player.latency_ms)
        if self.players.get(player) != state:
            self.players[player] = state
            self.send("player", name=player.username, world=state[0], mode=state[1], level=level, ping=state[3])

    def join(self, event):
        self.update(event.player)

    def leave(self, event):
        if self.players.pop(event.player, None) is not None:
            self.send("leave", name=event.player.username)

    async def request(self, action):
        if action == "probe":
            self.send("pong")
            for player in self.players:
                if player.instance is not None:
                    self.update(player)
        elif action == "backup":
            store = self.server.service("persistence")
            if store is None:
                self.send("saved", ok=False)
                return
            try:
                await store.save_all()
            except Exception:
                self.send("saved", ok=False)
                raise
            self.send("saved", ok=True)


def attach(server, difficulty, limit_kind=None):
    vitals = server.service("vitals")
    if vitals is not None:
        vitals.difficulty = difficulty

    session = os.environ.pop("VERDANT_SESSION", "")
    if re.fullmatch("[0-9a-f]{32}", session):
        return Panel(server, session, limit_kind)

    # Verdant reads the merged process output, independently of log verbosity.
    def joined(event):
        print(f"[VoidMC]: {event.player.username} joined the game", flush=True)

    def left(event):
        print(f"[VoidMC]: {event.player.username} left the game", flush=True)

    server.events.on(PlayerJoinEvent, joined)
    server.events.on(PlayerLeaveEvent, left)
