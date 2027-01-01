"""Demo application: python run.py. The library does not install these modules."""
from __future__ import annotations

import argparse
import asyncio
import os
from dataclasses import replace
from ipaddress import ip_address
import sys
import threading

from .config import ServerConfig
from .log import get_logger, setup_logging
from .presets import install_vanilla_preset
from .server import Server
from .toml_config import AppConfig, GameplayOptions, PermissionOptions, WorldOptions, load_config, write_default_config


def _build_parser(*, use_defaults: bool = True) -> argparse.ArgumentParser:
    d = ServerConfig()
    def opt(val):
        return val if use_defaults else argparse.SUPPRESS

    ap = argparse.ArgumentParser(description="Lightweight Minecraft framework demo (26.1)")
    ap.add_argument("--verdant", action="store_true", default=opt(False),
                    help="read instance server.properties and accept Verdant console commands")
    ap.add_argument("--allocated-mem", default=opt(None), help="Verdant process memory limit, e.g. 2G")
    ap.add_argument("--config", default=opt(None), help="path to voidmc.toml configuration file")
    ap.add_argument("--init-config", default=opt(None), help="write default voidmc.toml to PATH and exit")
    ap.add_argument("--host", default=opt(d.host))
    ap.add_argument("--port", type=int, default=opt(d.port))
    ap.add_argument("--motd", default=opt(d.motd))
    ap.add_argument("--max-players", type=int, default=opt(d.max_players))
    ap.add_argument("--view-distance", type=int, default=opt(d.view_distance), help="server view distance in chunks (2..32)")
    ap.add_argument("--simulation-distance", type=int, default=opt(None), help="simulation distance in chunks (1..32)")
    ap.add_argument("--gamemode", type=int, choices=range(4), default=opt(1))
    ap.add_argument("--compression", type=int, default=opt(d.compression_threshold))
    ap.add_argument("--compression-level", type=int, default=opt(d.compression_level))
    ap.add_argument("--batch-size", type=int, default=opt(d.chunk_batch_size), help="chunks per protocol batch (1..64)")
    ap.add_argument("--chunk-prefetch", type=int, default=opt(d.chunk_prefetch_batches), help="batches prefetched ahead in parallel (0..8)")
    ap.add_argument("--chunk-cache-kib", type=int, default=opt(d.chunk_cache_bytes // 1024))
    ap.add_argument("--frame-cache-kib", type=int, default=opt(d.frame_cache_bytes // 1024))
    ap.add_argument("--lighting-cache-kib", type=int, default=opt(d.lighting_cache_bytes // 1024))
    ap.add_argument("--lighting-prepared-kib", type=int, default=opt(d.lighting_prepared_bytes // 1024))
    ap.add_argument("--cores", type=int, default=opt(d.worker_cores), help="CPU core budget (0 = auto, 1 = single-core inline)")
    ap.add_argument("--chunk-workers", type=int, default=opt(d.chunk_workers), help="chunk gen/lighting workers (0 = auto)")
    ap.add_argument("--network-workers", type=int, default=opt(d.network_workers), help="network compression threads (0 = auto)")
    ap.add_argument("--physics-workers", type=int, default=opt(d.physics_workers), help="physics worker threads (0 = auto)")
    ap.add_argument("--world", choices=("platform", "landscape", "empty"), default=opt("landscape"))
    ap.add_argument("--nether", dest="nether", action="store_true", default=opt(True), help="enable Nether world and portals (default)")
    ap.add_argument("--no-nether", dest="nether", action="store_false", default=opt(True), help="disable Nether world and portals")
    ap.add_argument("--end", dest="end", action="store_true", default=opt(True), help="enable End world and portals (default)")
    ap.add_argument("--no-end", dest="end", action="store_false", default=opt(True), help="disable End world and portals")
    ap.add_argument("--demo-portals", action="store_true", default=opt(False), help="build starter Nether/End portals near spawn")
    ap.add_argument("--seed", type=int, default=opt(42))
    ap.add_argument("--no-caves", action="store_true", default=opt(False), help="generate landscape with solid underground terrain and ore veins")
    ap.add_argument("--no-surface-details", action="store_true", default=opt(False), help="disable rock outcrops, fallen logs and underwater decoration")
    ap.add_argument("--no-structures", action="store_true", default=opt(False), help="disable Overworld structures including underground strongholds")
    ap.add_argument("--creative", dest="creative", action="store_true", default=opt(True), help="install creative block policy and starter items")
    ap.add_argument("--no-creative", dest="creative", action="store_false", default=opt(True))
    ap.add_argument("--no-inventory", action="store_true", default=opt(False), help="disable inventory and its creative/survival/crafting/item/container components")
    ap.add_argument("--no-survival", action="store_true", default=opt(False), help="disable timed mining, block loot and survival placement")
    ap.add_argument("--no-crafting", action="store_true", default=opt(False), help="disable player/workbench crafting")
    ap.add_argument("--no-processing", action="store_true", default=opt(False), help="disable furnace, blast furnace and smoker")
    ap.add_argument("--no-items", action="store_true", default=opt(False), help="disable dropped item entities and pickup")
    ap.add_argument("--no-vitals", action="store_true", default=opt(False), help="disable health, damage, death and respawn")
    ap.add_argument("--no-experience", action="store_true", default=opt(False), help="disable XP orbs and furnace XP payout")
    ap.add_argument("--no-death-drops", action="store_true", default=opt(False), help="disable the player death loot module")
    ap.add_argument("--keep-inventory", action="store_true", default=opt(False), help="keep inventory and experience on player death")
    ap.add_argument("--no-effects", action="store_true", default=opt(False), help="disable server status effects and effect-bearing consumables")
    ap.add_argument("--no-food", action="store_true", default=opt(False), help="disable authoritative eating and drinking")
    ap.add_argument("--no-metabolism", action="store_true", default=opt(False), help="disable hunger exhaustion and natural regeneration")
    ap.add_argument("--no-player-motion", action="store_true", default=opt(False), help="disable player block collision, support validation and landing damage")
    ap.add_argument("--no-enchantments", action="store_true", default=opt(False), help="disable Protection and Feather Falling armor behavior")
    ap.add_argument("--no-armor", action="store_true", default=opt(False), help="disable canonical player armor absorption and durability policy")
    ap.add_argument("--no-combat", action="store_true", default=opt(False), help="disable melee player attacks")
    ap.add_argument("--no-shields", action="store_true", default=opt(False), help="disable optional shield blocking")
    ap.add_argument("--no-bows", action="store_true", default=opt(False), help="disable ordinary bows and arrows")
    ap.add_argument("--no-fishing", action="store_true", default=opt(False), help="disable fishing rods and fishing rewards")
    ap.add_argument("--no-sleeping", action="store_true", default=opt(False), help="disable beds, saved spawn points and night skipping")
    ap.add_argument("--no-breathing", action="store_true", default=opt(False), help="disable the player air supply and drowning policy")
    ap.add_argument("--no-statistics", action="store_true", default=opt(False), help="disable the in-memory player statistics module")
    ap.add_argument("--no-advancements", action="store_true", default=opt(False), help="disable the demo advancement tree")
    ap.add_argument("--no-redstone", action="store_true", default=opt(False), help="disable the demo redstone controls and receivers")
    ap.add_argument("--no-mechanisms", action="store_true", default=opt(False), help="disable observers, dispensers, droppers, rails, and interactive mechanisms")
    ap.add_argument("--no-advanced-workstations", action="store_true", default=opt(False), help="disable enchanting table, brewing stand, beacon, loom, and cartography table")
    ap.add_argument("--no-signs", action="store_true", default=opt(False), help="disable sign text and editing")
    ap.add_argument("--no-item-frames", action="store_true", default=opt(False), help="disable item frame placement and interaction")
    ap.add_argument("--no-gamerules", action="store_true", default=opt(False), help="disable the optional game rule module")
    ap.add_argument("--local-rule-editor", action="store_true", default=opt(False), help="enable the native rule editor for loopback peers")
    ap.add_argument("--border-diameter", type=float, default=opt(None), help="enable a world border centered on the demo spawn")
    ap.add_argument("--weather", choices=("clear", "rain", "thunder"), default=opt("clear"), help="set the demo's initial weather")
    ap.add_argument("--weather-cycle", action="store_true", default=opt(False), help="enable automatic rain and thunder cycles")
    ap.add_argument("--no-entities", action="store_true", default=opt(False), help="disable demo living targets and /spawn commands")
    ap.add_argument("--no-entity-physics", action="store_true", default=opt(False), help="disable demo terrestrial entity gravity/collision/knockback")
    ap.add_argument("--no-ai", action="store_true", default=opt(False), help="disable hostile mob pursuit and attacks")
    ap.add_argument("--no-explosions", action="store_true", default=opt(False), help="disable explosions, creeper fuses and TNT")
    ap.add_argument("--no-tnt", action="store_true", default=opt(False), help="disable TNT ignition and chain reactions")
    ap.add_argument("--no-spawning", action="store_true", default=opt(False), help="disable natural Overworld mob spawning")
    ap.add_argument("--no-animal-spawning", action="store_true", default=opt(False), help="disable natural farm animal packs")
    ap.add_argument("--no-zombie-loot", action="store_true", default=opt(False), help="disable zombie item and XP drops")
    ap.add_argument("--no-skeleton-loot", action="store_true", default=opt(False), help="disable skeleton item and XP drops")
    ap.add_argument("--no-creeper-loot", action="store_true", default=opt(False), help="disable creeper item and XP drops")
    ap.add_argument("--no-animal-loot", action="store_true", default=opt(False), help="disable farm-animal item and XP drops")
    ap.add_argument("--no-animal-products", action="store_true", default=opt(False), help="disable cow products, sheep shearing and dyeing")
    ap.add_argument("--no-animal-variants", action="store_true", default=opt(False), help="disable climate models and offspring appearance")
    ap.add_argument("--no-grazing", action="store_true", default=opt(False), help="disable optional sheep grazing and wool regrowth")
    ap.add_argument("--time", type=int, default=opt(6000), help="initial world clock ticks (18000 is midnight)")
    ap.add_argument("--save-dir", default=opt(None), help="directory path to enable disk persistence")
    ap.add_argument("--autosave-seconds", type=float, default=opt(300.0), help="autosave interval in seconds (0 disables)")
    ap.add_argument("--no-fluids", action="store_true", default=opt(False), help="disable event-driven water and lava")
    ap.add_argument("--no-natural-growth", action="store_true", default=opt(False), help="disable random crop ticks and farmland moisture")
    ap.add_argument("--no-lava", action="store_true", default=opt(False), help="keep water flow only")
    ap.add_argument("--no-lighting", action="store_true", default=opt(False), help="disable optional physical light and heightmap generation")
    ap.add_argument("--no-containers", action="store_true", default=opt(False), help="disable chest/barrel and custom container screens")
    ap.add_argument("--no-hoppers", action="store_true", default=opt(False), help="disable hopper menus and item transfer")
    ap.add_argument("--no-visibility", action="store_true", default=opt(False), help="disable player entities and instance-local Tab")
    ap.add_argument("--no-fire", action="store_true", default=opt(False), help="disable living fire timers, Fire Aspect and Flame arrows")
    ap.add_argument("--no-fire-physics", action="store_true", default=opt(False), help="disable block fire spread, burn-out, and lava ignition")
    ap.add_argument("--no-platform", action="store_true", default=opt(False))
    ap.add_argument("--no-chat", action="store_true", default=opt(False))
    ap.add_argument("--no-welcome", action="store_true", default=opt(False))
    ap.add_argument("--no-commands", action="store_true", default=opt(False), help="disable built-in Brigadier commands")
    ap.add_argument("--op", action="append", default=opt([]), help="grant operator status to USERNAME (repeatable)")
    ap.add_argument("--default-op-level", type=int, choices=range(5), default=opt(None), help="default permission level (0..4)")
    ap.add_argument("--no-auto-op-local", action="store_true", default=opt(False), help="disable automatic OP level 4 for loopback connections")
    ap.add_argument("--real-time", action="store_true", default=opt(False))
    levels = ["TRACE", "DEBUG", "INFO", "WARNING", "ERROR"]
    ap.add_argument("--log-level", choices=levels, default=opt(d.log_level))
    ap.add_argument("--log-dir", default=opt(d.log_dir), help="optional; file logging is disabled by default")
    ap.add_argument("--file-log-level", choices=levels, default=opt(d.file_log_level))
    return ap


def parse_args(argv=None):
    return _build_parser(use_defaults=True).parse_args(argv)


def _resolve_app_config(argv=None) -> AppConfig:
    a = parse_args(argv)
    if a.config is None:
        cfg = ServerConfig(
            host=a.host,
            port=a.port,
            motd=a.motd,
            max_players=a.max_players,
            view_distance=a.view_distance,
            simulation_distance=(min(a.view_distance, ServerConfig().simulation_distance)
                                 if a.simulation_distance is None else a.simulation_distance),
            compression_threshold=a.compression,
            compression_level=a.compression_level,
            chunk_batch_size=a.batch_size,
            chunk_prefetch_batches=a.chunk_prefetch,
            chunk_cache_bytes=a.chunk_cache_kib * 1024,
            frame_cache_bytes=a.frame_cache_kib * 1024,
            lighting_cache_bytes=a.lighting_cache_kib * 1024,
            lighting_prepared_bytes=a.lighting_prepared_kib * 1024,
            worker_cores=a.cores,
            chunk_workers=a.chunk_workers,
            network_workers=a.network_workers,
            physics_workers=a.physics_workers,
            log_level=a.log_level,
            log_dir=a.log_dir,
            file_log_level=a.file_log_level,
        )
        world = WorldOptions(
            type="empty" if a.no_platform else a.world,
            seed=a.seed,
            gamemode=a.gamemode,
            nether=a.nether,
            end=a.end,
            caves=not a.no_caves,
            surface_details=not a.no_surface_details,
            structures=not a.no_structures,
            time=a.time,
            real_time=a.real_time,
            border_diameter=a.border_diameter,
            weather=a.weather,
            weather_cycle=a.weather_cycle,
            save_dir=a.save_dir or None,
            autosave_seconds=a.autosave_seconds,
        )
        gameplay = GameplayOptions(
            creative=a.creative,
            inventory=not a.no_inventory,
            survival=not a.no_survival,
            crafting=not a.no_crafting,
            processing=not a.no_processing,
            containers=not a.no_containers,
            hoppers=not a.no_hoppers,
            items=not a.no_items,
            vitals=not a.no_vitals,
            experience=not a.no_experience,
            death_drops=not a.no_death_drops,
            keep_inventory=a.keep_inventory,
            effects=not a.no_effects,
            food=not a.no_food,
            metabolism=not a.no_metabolism,
            player_motion=not a.no_player_motion,
            enchantments=not a.no_enchantments,
            armor=not a.no_armor,
            combat=not a.no_combat,
            shields=not a.no_shields,
            bows=not a.no_bows,
            fire=not a.no_fire,
            fishing=not a.no_fishing,
            sleeping=not a.no_sleeping,
            breathing=not a.no_breathing,
            statistics=not a.no_statistics,
            advancements=not a.no_advancements,
            redstone=not a.no_redstone,
            signs=not a.no_signs,
            item_frames=not a.no_item_frames,
            gamerules=not a.no_gamerules,
            local_rule_editor=a.local_rule_editor,
            entities=not a.no_entities,
            entity_physics=not a.no_entity_physics,
            ai=not a.no_ai,
            explosions=not a.no_explosions,
            tnt=not a.no_tnt,
            spawning=not a.no_spawning,
            animal_spawning=not a.no_animal_spawning,
            zombie_loot=not a.no_zombie_loot,
            skeleton_loot=not a.no_skeleton_loot,
            creeper_loot=not a.no_creeper_loot,
            animal_loot=not a.no_animal_loot,
            animal_products=not a.no_animal_products,
            animal_variants=not a.no_animal_variants,
            grazing=not a.no_grazing,
            fluids=not a.no_fluids,
            lava=not a.no_lava,
            natural_growth=not a.no_natural_growth,
            lighting=not a.no_lighting,
            visibility=not a.no_visibility,
            fire_physics=not a.no_fire_physics,
            advanced_workstations=not a.no_advanced_workstations,
            mechanisms=not a.no_mechanisms,
            chat=not a.no_chat,
            welcome=not a.no_welcome,
            commands=not a.no_commands,
        )
        default_lvl = 0 if a.default_op_level is None else a.default_op_level
        auto_local = (not a.no_auto_op_local) and (not a.op) and (a.default_op_level is None)
        return AppConfig(
            server=cfg,
            world=world,
            gameplay=gameplay,
            permissions=PermissionOptions(
                ops=tuple(a.op),
                default_level=default_lvl,
                auto_op_local=auto_local,
            ),
        )

    base = load_config(a.config)
    explicit = vars(_build_parser(use_defaults=False).parse_args(argv))

    server_updates = {}
    for src, dst in (
        ("host", "host"), ("port", "port"), ("motd", "motd"), ("max_players", "max_players"),
        ("view_distance", "view_distance"), ("simulation_distance", "simulation_distance"),
        ("compression", "compression_threshold"),
        ("compression_level", "compression_level"), ("batch_size", "chunk_batch_size"),
        ("chunk_prefetch", "chunk_prefetch_batches"),
        ("cores", "worker_cores"), ("chunk_workers", "chunk_workers"),
        ("network_workers", "network_workers"), ("physics_workers", "physics_workers"),
        ("log_level", "log_level"), ("log_dir", "log_dir"), ("file_log_level", "file_log_level"),
    ):
        if src in explicit and explicit[src] is not None:
            server_updates[dst] = explicit[src]
    if "view_distance" in explicit and "simulation_distance" not in explicit:
        server_updates["simulation_distance"] = min(base.server.simulation_distance, explicit["view_distance"])
    if "chunk_cache_kib" in explicit:
        server_updates["chunk_cache_bytes"] = explicit["chunk_cache_kib"] * 1024
    if "frame_cache_kib" in explicit:
        server_updates["frame_cache_bytes"] = explicit["frame_cache_kib"] * 1024
    if "lighting_cache_kib" in explicit:
        server_updates["lighting_cache_bytes"] = explicit["lighting_cache_kib"] * 1024
    if "lighting_prepared_kib" in explicit:
        server_updates["lighting_prepared_bytes"] = explicit["lighting_prepared_kib"] * 1024

    world_updates = {}
    if "no_platform" in explicit and explicit["no_platform"]:
        world_updates["type"] = "empty"
    elif "world" in explicit:
        world_updates["type"] = explicit["world"]
    for key in ("seed", "gamemode", "nether", "end", "time", "real_time", "border_diameter", "weather", "weather_cycle", "save_dir", "autosave_seconds"):
        if key in explicit:
            world_updates[key] = explicit[key]
    if "no_caves" in explicit:
        world_updates["caves"] = not explicit["no_caves"]
    if "no_surface_details" in explicit:
        world_updates["surface_details"] = not explicit["no_surface_details"]
    if "no_structures" in explicit:
        world_updates["structures"] = not explicit["no_structures"]

    gameplay_updates = {}
    for key in ("creative", "keep_inventory", "local_rule_editor"):
        if key in explicit:
            gameplay_updates[key] = explicit[key]
    for cli_key, opt_key in (
        ("no_inventory", "inventory"), ("no_survival", "survival"), ("no_crafting", "crafting"),
        ("no_processing", "processing"), ("no_items", "items"), ("no_vitals", "vitals"),
        ("no_experience", "experience"), ("no_death_drops", "death_drops"), ("no_effects", "effects"),
        ("no_food", "food"), ("no_metabolism", "metabolism"), ("no_player_motion", "player_motion"),
        ("no_enchantments", "enchantments"), ("no_armor", "armor"), ("no_combat", "combat"),
        ("no_shields", "shields"), ("no_bows", "bows"), ("no_fishing", "fishing"),
        ("no_sleeping", "sleeping"), ("no_breathing", "breathing"), ("no_statistics", "statistics"),
        ("no_advancements", "advancements"), ("no_redstone", "redstone"), ("no_signs", "signs"),
        ("no_item_frames", "item_frames"), ("no_gamerules", "gamerules"), ("no_entities", "entities"),
        ("no_entity_physics", "entity_physics"), ("no_ai", "ai"), ("no_explosions", "explosions"),
        ("no_tnt", "tnt"), ("no_spawning", "spawning"), ("no_animal_spawning", "animal_spawning"),
        ("no_zombie_loot", "zombie_loot"), ("no_skeleton_loot", "skeleton_loot"),
        ("no_creeper_loot", "creeper_loot"), ("no_animal_loot", "animal_loot"),
        ("no_animal_products", "animal_products"), ("no_animal_variants", "animal_variants"),
        ("no_grazing", "grazing"), ("no_fluids", "fluids"), ("no_natural_growth", "natural_growth"),
        ("no_lava", "lava"), ("no_lighting", "lighting"), ("no_containers", "containers"),
        ("no_hoppers", "hoppers"), ("no_visibility", "visibility"), ("no_fire", "fire"), ("no_fire_physics", "fire_physics"),
        ("no_advanced_workstations", "advanced_workstations"), ("no_mechanisms", "mechanisms"),
        ("no_chat", "chat"), ("no_welcome", "welcome"), ("no_commands", "commands"),
    ):
        if cli_key in explicit:
            gameplay_updates[opt_key] = not explicit[cli_key]

    perms = base.permissions
    perm_updates = {}
    if "op" in explicit:
        perm_updates["ops"] = tuple(dict.fromkeys((*perms.ops, *explicit["op"])))
    if "default_op_level" in explicit and explicit["default_op_level"] is not None:
        perm_updates["default_level"] = explicit["default_op_level"]
    if explicit.get("no_auto_op_local"):
        perm_updates["auto_op_local"] = False
    if perm_updates:
        perms = replace(perms, **perm_updates)

    return AppConfig(
        server=replace(base.server, **server_updates) if server_updates else base.server,
        world=replace(base.world, **world_updates) if world_updates else base.world,
        gameplay=replace(base.gameplay, **gameplay_updates) if gameplay_updates else base.gameplay,
        permissions=perms,
    )


def _local_rule_editor(player):
    peer = player.connection.writer.get_extra_info('peername')
    if peer is None:
        return False
    address = ip_address(peer[0])
    return address.is_loopback or getattr(address, 'ipv4_mapped', None) is not None and address.ipv4_mapped.is_loopback


def _start_console(server, *, managed, panel=None):
    commands = server.service("commands")
    stream = sys.stdin
    if stream is None:
        return
    interactive = stream.isatty()
    if not managed and (commands is None or not interactive):
        return
    # Windows subinterpreters inspect fd 0 during creation. A pending read on
    # the same pipe blocks that inspection, even across duplicate handles.
    private_pipe = os.name == "nt" and managed and not interactive and stream.fileno() == 0
    if private_pipe:
        stream = os.fdopen(os.dup(0), encoding="utf-8", errors="replace")
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
    loop = asyncio.get_running_loop()
    log = get_logger("console")
    if panel is not None:
        panel.ready()
    log.info("Verdant hazır" if managed else "Console ready: type 'op <player>', 'deop <player>', 'help', or 'stop'")

    def console_reader():
        while not server._closing:
            try:
                line = stream.readline()
            except (OSError, ValueError):
                line = ""
            if not line:
                if not managed or interactive:
                    return
                # The panel closed its pipe. Do not leave an orphaned server.
                line = "stop"
            line = line.strip()
            if not line:
                continue
            if panel is not None and line.startswith(panel.prefix):
                try:
                    request = panel.request(line[len(panel.prefix):])
                    asyncio.run_coroutine_threadsafe(request, loop).result()
                except Exception as exc:
                    log.error("Verdant request failed: %s", exc)
                continue
            if managed:
                action = line.removeprefix("/").lower()
                if action == "stop":
                    loop.call_soon_threadsafe(lambda: asyncio.create_task(server.shutdown(), name="verdant-stop"))
                    return
                if commands is None:
                    log.warning("Commands disabled")
                    continue
                if action == "save-all":
                    line = "save"
            try:
                # Serialize requests, including saves that take several seconds.
                future = asyncio.run_coroutine_threadsafe(commands.execute_console(line), loop)
                for msg in future.result():
                    log.info("%s", msg)
                    if managed and server.cfg.log_level.upper() in ("WARNING", "ERROR"):
                        print(msg, flush=True)
            except Exception as exc:
                log.error("Console command failed: %s", exc)

    def run_reader():
        try:
            console_reader()
        finally:
            if private_pipe:
                os.dup2(stream.fileno(), 0)
                stream.close()

    threading.Thread(target=run_reader, name="voidmc-console", daemon=True).start()


def main(argv=None):
    a = parse_args(argv)
    try:
        if a.init_config is not None:
            path = write_default_config(a.init_config)
            print(f"Wrote default configuration to {path}")
            return 0
        app_cfg = _resolve_app_config(argv)
        limit_kind = None
        if a.verdant:
            from . import verdant
            explicit = vars(_build_parser(use_defaults=False).parse_args(argv))
            app_cfg, difficulty = verdant.configure(app_cfg, explicit, a.allocated_mem)
            if a.allocated_mem:
                from .process_limit import limit_process_memory
                limit_kind = limit_process_memory(int(a.allocated_mem[:-1]) << 30)
        elif a.allocated_mem is not None:
            raise ValueError("--allocated-mem requires --verdant")
        cfg = app_cfg.server
        setup_logging(cfg.log_level, cfg.log_dir, cfg.file_log_level)
        server = Server(cfg)
        runtime = install_vanilla_preset(
            server,
            world=app_cfg.world,
            gameplay=app_cfg.gameplay,
            permissions=app_cfg.permissions,
            build_demo_portals=bool(a.demo_portals),
            rule_editor_authorize=_local_rule_editor if app_cfg.gameplay.local_rule_editor else None,
        )

        async def run_demo():
            panel = verdant.attach(server, difficulty, limit_kind) if a.verdant else None
            await runtime.prepare()
            await server.start()
            try:
                _start_console(server, managed=a.verdant, panel=panel)
                await server.wait_closed()
            finally:
                await server.shutdown()

        asyncio.run(run_demo())
    except KeyboardInterrupt:
        get_logger("main").info("Server stopped")
    except (ValueError, FileNotFoundError, FileExistsError, OSError) as exc:
        get_logger("main").error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
