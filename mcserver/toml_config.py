"""Pure-stdlib TOML configuration loader and validator for VoidMC."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
import math
from pathlib import Path
import tomllib

from .config import ServerConfig

_TOP_SECTIONS = frozenset(("server", "threading", "world", "gameplay", "proxy", "permissions"))
_WORLD_TYPES = frozenset(("landscape", "platform", "empty"))
_WEATHERS = frozenset((None, "clear", "rain", "thunder"))
_LOG_LEVELS = frozenset(("TRACE", "DEBUG", "INFO", "WARNING", "ERROR"))


def _check_bool(name: str, value: object) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _check_int(name: str, value: object) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _check_str(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _optional_str(name: str, value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value or None


@dataclass(slots=True)
class WorldOptions:
    type: str = "landscape"
    seed: int = 42
    gamemode: int = 1
    nether: bool = True
    end: bool = True
    caves: bool = True
    surface_details: bool = True
    structures: bool = True
    time: int = 6000
    real_time: bool = False
    border_diameter: float | None = None
    weather: str | None = "clear"
    weather_cycle: bool = False
    save_dir: str | None = None
    autosave_seconds: float = 300.0

    def __post_init__(self) -> None:
        if self.type not in _WORLD_TYPES:
            raise ValueError(f"world.type must be one of {sorted(_WORLD_TYPES)}")
        _check_int("world.seed", self.seed)
        if type(self.gamemode) is not int or self.gamemode not in (0, 1, 2, 3):
            raise ValueError("world.gamemode must be 0, 1, 2 or 3")
        for key in ("nether", "end", "caves", "surface_details", "structures", "real_time", "weather_cycle"):
            _check_bool(f"world.{key}", getattr(self, key))
        _check_int("world.time", self.time)
        if self.border_diameter is not None:
            if isinstance(self.border_diameter, bool) or not isinstance(self.border_diameter, (int, float)):
                raise ValueError("world.border_diameter must be a number")
            if self.border_diameter == 0:
                self.border_diameter = None
            elif not math.isfinite(self.border_diameter) or self.border_diameter < 1:
                raise ValueError("world.border_diameter must be >= 1")
            else:
                self.border_diameter = float(self.border_diameter)
        if self.weather == "":
            self.weather = None
        if self.weather not in _WEATHERS:
            raise ValueError("world.weather must be '', 'clear', 'rain', or 'thunder'")
        self.save_dir = _optional_str("world.save_dir", self.save_dir)
        if isinstance(self.autosave_seconds, bool) or not isinstance(self.autosave_seconds, (int, float)):
            raise ValueError("world.autosave_seconds must be a number")
        if not math.isfinite(self.autosave_seconds) or self.autosave_seconds < 0:
            raise ValueError("world.autosave_seconds must be >= 0")
        self.autosave_seconds = float(self.autosave_seconds)


@dataclass(slots=True)
class GameplayOptions:
    creative: bool = True
    inventory: bool = True
    survival: bool = True
    crafting: bool = True
    processing: bool = True
    containers: bool = True
    hoppers: bool = True
    items: bool = True
    vitals: bool = True
    experience: bool = True
    death_drops: bool = True
    keep_inventory: bool = False
    effects: bool = True
    food: bool = True
    metabolism: bool = True
    player_motion: bool = True
    enchantments: bool = True
    armor: bool = True
    combat: bool = True
    shields: bool = True
    bows: bool = True
    fire: bool = True
    fishing: bool = True
    sleeping: bool = True
    breathing: bool = True
    statistics: bool = True
    advancements: bool = True
    redstone: bool = True
    signs: bool = True
    item_frames: bool = True
    gamerules: bool = True
    local_rule_editor: bool = False
    entities: bool = True
    entity_physics: bool = True
    ai: bool = True
    explosions: bool = True
    tnt: bool = True
    spawning: bool = True
    animal_spawning: bool = True
    zombie_loot: bool = True
    skeleton_loot: bool = True
    creeper_loot: bool = True
    animal_loot: bool = True
    animal_products: bool = True
    animal_variants: bool = True
    grazing: bool = True
    fluids: bool = True
    lava: bool = True
    natural_growth: bool = True
    lighting: bool = True
    visibility: bool = True
    chat: bool = True
    welcome: bool = True
    commands: bool = True
    hud: bool = True
    mob_registry: bool = True
    workstations: bool = True
    cactus: bool = True
    falling_blocks: bool = True
    hazards: bool = True
    tool_actions: bool = True
    trading: bool = True
    throwables: bool = True
    fire_physics: bool = True
    advanced_workstations: bool = True
    mechanisms: bool = True
    villages: bool = True
    wildlife: bool = True
    bosses: bool = True
    vehicles: bool = True
    taming: bool = True
    crossbows: bool = True
    special_gear: bool = True
    special_items: bool = True
    mob_abilities: bool = True
    decor_blocks: bool = True
    sculk_conduit: bool = True
    world_cycle: bool = True
    wildlife_behaviors: bool = True

    def __post_init__(self) -> None:
        for f in fields(self):
            _check_bool(f"gameplay.{f.name}", getattr(self, f.name))


@dataclass(slots=True)
class PermissionOptions:
    ops: tuple[str, ...] = ()
    default_level: int = 0
    auto_op_local: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.ops, str) or not isinstance(self.ops, (tuple, list)):
            raise ValueError("permissions.ops must be a list of usernames")
        cleaned = []
        for entry in self.ops:
            name = _check_str("permissions.ops[]", entry).strip()
            if not name:
                raise ValueError("permissions.ops cannot contain empty names")
            cleaned.append(name)
        self.ops = tuple(cleaned)
        if type(self.default_level) is not int or not 0 <= self.default_level <= 4:
            raise ValueError("permissions.default_level must be in 0..4")
        _check_bool("permissions.auto_op_local", self.auto_op_local)


@dataclass(slots=True)
class AppConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    world: WorldOptions = field(default_factory=WorldOptions)
    gameplay: GameplayOptions = field(default_factory=GameplayOptions)
    permissions: PermissionOptions = field(default_factory=PermissionOptions)


_SERVER_RAW_KEYS = frozenset((
    "host", "port", "motd", "brand", "max_players", "view_distance", "simulation_distance",
    "compression_threshold", "compression_level", "chunk_batch_size", "chunk_prefetch_batches",
    "pending_block_updates", "block_store_chunks",
    "chunk_cache_bytes", "chunk_cache_entries", "chunk_cache_kib",
    "frame_cache_bytes", "frame_cache_entries", "frame_cache_kib",
    "lighting_cache_bytes", "lighting_cache_entries", "lighting_cache_kib",
    "lighting_prepared_bytes", "lighting_prepared_entries", "lighting_prepared_kib",
    "worker_cores", "chunk_workers", "network_workers", "physics_workers",
    "keepalive_interval", "keepalive_timeout", "read_timeout", "write_timeout",
    "log_level", "log_dir", "file_log_level",
))
_THREADING_KEYS = frozenset(("cores", "chunk_workers", "network_workers", "physics_workers"))
_WORLD_KEYS = frozenset(f.name for f in fields(WorldOptions))
_GAMEPLAY_KEYS = frozenset(f.name for f in fields(GameplayOptions))
_PROXY_KEYS = frozenset(("mode", "velocity_secret"))
_PERMISSION_KEYS = frozenset(("ops", "default_level", "auto_op_local"))


def _validate_section(raw: dict, name: str, allowed: frozenset[str]) -> dict:
    section = raw.get(name, {})
    if not isinstance(section, dict):
        raise ValueError(f"[{name}] must be a TOML table")
    unknown = set(section) - allowed
    if unknown:
        raise ValueError(f"unknown keys in [{name}]: {', '.join(sorted(unknown))}")
    return section


def load_config(path: str | Path) -> AppConfig:
    """Load and validate a VoidMC TOML configuration file."""
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    unknown_sections = set(data) - _TOP_SECTIONS
    if unknown_sections:
        raise ValueError(f"unknown config sections: {', '.join(sorted(unknown_sections))}")

    server_sec = _validate_section(data, "server", _SERVER_RAW_KEYS)
    threading_sec = _validate_section(data, "threading", _THREADING_KEYS)
    world_sec = _validate_section(data, "world", _WORLD_KEYS)
    gameplay_sec = _validate_section(data, "gameplay", _GAMEPLAY_KEYS)
    proxy_sec = _validate_section(data, "proxy", _PROXY_KEYS)
    perm_sec = _validate_section(data, "permissions", _PERMISSION_KEYS)

    server_kwargs = dict(server_sec)
    for kib_key, bytes_key in (
        ("chunk_cache_kib", "chunk_cache_bytes"),
        ("frame_cache_kib", "frame_cache_bytes"),
        ("lighting_cache_kib", "lighting_cache_bytes"),
        ("lighting_prepared_kib", "lighting_prepared_bytes"),
    ):
        if kib_key in server_kwargs:
            if bytes_key in server_kwargs:
                raise ValueError(f"specify only one of server.{kib_key} or server.{bytes_key}")
            server_kwargs[bytes_key] = _check_int(f"server.{kib_key}", server_kwargs.pop(kib_key)) * 1024
    for thr_key, dst_key in (
        ("cores", "worker_cores"),
        ("chunk_workers", "chunk_workers"),
        ("network_workers", "network_workers"),
        ("physics_workers", "physics_workers"),
    ):
        if thr_key in threading_sec:
            if dst_key in server_kwargs:
                raise ValueError(f"specify only one of server.{dst_key} or threading.{thr_key}")
            server_kwargs[dst_key] = _check_int(f"threading.{thr_key}", threading_sec[thr_key])
    if "log_dir" in server_kwargs:
        server_kwargs["log_dir"] = _optional_str("server.log_dir", server_kwargs["log_dir"])
    for lvl_key in ("log_level", "file_log_level"):
        if lvl_key in server_kwargs and server_kwargs[lvl_key] not in _LOG_LEVELS:
            raise ValueError(f"server.{lvl_key} must be one of {sorted(_LOG_LEVELS)}")

    if "mode" in proxy_sec:
        server_kwargs["proxy_mode"] = _check_str("proxy.mode", proxy_sec["mode"])
    if "velocity_secret" in proxy_sec:
        server_kwargs["velocity_secret"] = _optional_str("proxy.velocity_secret", proxy_sec["velocity_secret"])

    return AppConfig(
        server=ServerConfig(**server_kwargs),
        world=WorldOptions(**world_sec),
        gameplay=GameplayOptions(**gameplay_sec),
        permissions=PermissionOptions(**perm_sec),
    )


def default_config_toml() -> str:
    """Return an annotated default voidmc.toml document."""
    cfg = ServerConfig()
    world = WorldOptions()
    return (
        "# VoidMC configuration\n\n"
        "[server]\n"
        f'host = "{cfg.host}"\n'
        f"port = {cfg.port}\n"
        f'motd = "{cfg.motd}"\n'
        f'brand = "{cfg.brand}"\n'
        f"max_players = {cfg.max_players}\n"
        f"view_distance = {cfg.view_distance}          # 2..32 chunks\n"
        f"simulation_distance = {cfg.simulation_distance}    # 1..32 chunks\n"
        f"compression_threshold = {cfg.compression_threshold}\n"
        f"compression_level = {cfg.compression_level}\n"
        f"chunk_batch_size = {cfg.chunk_batch_size}      # 1..64 chunks per batch\n"
        f"chunk_prefetch_batches = {cfg.chunk_prefetch_batches} # 0..8 batches prepared ahead in parallel\n"
        f"chunk_cache_kib = {cfg.chunk_cache_bytes // 1024}\n"
        f"frame_cache_kib = {cfg.frame_cache_bytes // 1024}\n"
        f"lighting_cache_kib = {cfg.lighting_cache_bytes // 1024}\n"
        f"lighting_prepared_kib = {cfg.lighting_prepared_bytes // 1024}\n"
        f'log_level = "{cfg.log_level}"\n'
        'log_dir = ""\n'
        f'file_log_level = "{cfg.file_log_level}"\n\n'
        "[threading]\n"
        f"cores = {cfg.worker_cores}                  # 0 = auto (all CPU cores), 1 = single-core inline\n"
        f"chunk_workers = {cfg.chunk_workers}          # 0 = auto; subinterpreter workers for chunk gen & lighting\n"
        f"network_workers = {cfg.network_workers}        # 0 = auto; threads for packet framing & zlib compression\n"
        f"physics_workers = {cfg.physics_workers}        # 0 = auto; threads for off-loop collision physics\n\n"
        "[proxy]\n"
        'mode = "none"          # "none" or "velocity"\n'
        'velocity_secret = ""   # required when mode = "velocity"\n\n'
        "[world]\n"
        f'type = "{world.type}"    # "landscape", "platform", or "empty"\n'
        f"seed = {world.seed}\n"
        f"gamemode = {world.gamemode}          # 0=survival, 1=creative, 2=adventure, 3=spectator\n"
        "nether = true\n"
        "end = true\n"
        "caves = true\n"
        "surface_details = true\n"
        "structures = true\n"
        f"time = {world.time}\n"
        "real_time = false\n"
        "border_diameter = 0    # 0 disables the world border\n"
        'weather = "clear"      # "", "clear", "rain", or "thunder"\n'
        "weather_cycle = false\n"
        'save_dir = ""          # set a directory path to enable disk persistence\n'
        "autosave_seconds = 300.0\n\n"
        "[permissions]\n"
        "ops = []\n"
        "default_level = 0\n"
        "auto_op_local = false\n\n"
        "[gameplay]\n"
        "creative = true\n"
        "inventory = true\n"
        "survival = true\n"
        "crafting = true\n"
        "processing = true\n"
        "containers = true\n"
        "hoppers = true\n"
        "items = true\n"
        "vitals = true\n"
        "experience = true\n"
        "death_drops = true\n"
        "keep_inventory = false\n"
        "effects = true\n"
        "food = true\n"
        "metabolism = true\n"
        "player_motion = true\n"
        "enchantments = true\n"
        "armor = true\n"
        "combat = true\n"
        "shields = true\n"
        "bows = true\n"
        "fire = true\n"
        "fishing = true\n"
        "sleeping = true\n"
        "breathing = true\n"
        "statistics = true\n"
        "advancements = true\n"
        "redstone = true\n"
        "signs = true\n"
        "item_frames = true\n"
        "gamerules = true\n"
        "local_rule_editor = false\n"
        "entities = true\n"
        "entity_physics = true\n"
        "ai = true\n"
        "explosions = true\n"
        "tnt = true\n"
        "spawning = true\n"
        "animal_spawning = true\n"
        "zombie_loot = true\n"
        "skeleton_loot = true\n"
        "creeper_loot = true\n"
        "animal_loot = true\n"
        "animal_products = true\n"
        "animal_variants = true\n"
        "grazing = true\n"
        "fluids = true\n"
        "lava = true\n"
        "natural_growth = true\n"
        "lighting = true\n"
        "visibility = true\n"
        "chat = true\n"
        "welcome = true\n"
        "commands = true\n"
        "hud = true\n"
        "mob_registry = true\n"
        "workstations = true\n"
        "cactus = true\n"
        "falling_blocks = true\n"
        "hazards = true\n"
        "tool_actions = true\n"
        "trading = true\n"
        "throwables = true\n"
        "fire_physics = true\n"
        "advanced_workstations = true\n"
        "mechanisms = true\n"
        "villages = true\n"
        "wildlife = true\n"
        "bosses = true\n"
        "vehicles = true\n"
        "taming = true\n"
        "crossbows = true\n"
        "special_gear = true\n"
        "special_items = true\n"
        "mob_abilities = true\n"
        "decor_blocks = true\n"
        "sculk_conduit = true\n"
        "world_cycle = true\n"
        "wildlife_behaviors = true\n"
    )


def write_default_config(path: str | Path, *, overwrite: bool = False) -> Path:
    """Write the default voidmc.toml file to disk."""
    target = Path(path)
    if target.exists() and not overwrite:
        raise FileExistsError(f"{target} already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(default_config_toml(), encoding="utf-8", newline="\n")
    return target
