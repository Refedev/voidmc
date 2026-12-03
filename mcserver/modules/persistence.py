"""Opt-in, extensible disk persistence for worlds, block entities, and players."""
from __future__ import annotations

import asyncio
from inspect import isawaitable
import math
from pathlib import Path
from typing import Callable

from ..events import PlayerJoinEvent, PlayerLeaveEvent, PlayerLoginEvent
from ..interaction_data import interaction_data
from ..log import get_logger
from ..persistence import (
    DirectoryStorage,
    decode_chunk_blocks,
    decode_item_stack,
    encode_chunk_blocks,
    encode_item_stack,
)
from ..protocol.packets.gameplay import ContainerContent, SetHotbar
from ..world.chests import same_storage
from ..world.signs import Sign, SignText
from .containers import _EnderStorage, _slot_bytes

log = get_logger("persistence")


def _loop_running() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class PersistenceModule:
    """Save and restore worlds, block entities, and player state without idle ticks."""

    def __init__(
        self,
        save_dir: str | Path,
        *,
        autosave_interval: float = 300.0,
        load_on_setup: bool = True,
        save_on_shutdown: bool = True,
    ) -> None:
        if isinstance(autosave_interval, bool) or not isinstance(autosave_interval, (int, float)):
            raise ValueError("autosave_interval must be a non-negative number")
        if not math.isfinite(autosave_interval) or autosave_interval < 0:
            raise ValueError("autosave_interval must be >= 0")
        self.storage = DirectoryStorage(save_dir)
        self.autosave_interval = float(autosave_interval)
        self.load_on_setup = bool(load_on_setup)
        self.save_on_shutdown = bool(save_on_shutdown)

        self.server = None
        self._context = None
        self._active = False
        self._autosave_task: asyncio.Task | None = None
        self._shutdown_saved = False
        self._pending_players: dict = {}
        self._world_stores: dict[str, tuple[Callable, Callable]] = {}
        self._player_stores: dict[str, tuple[Callable, Callable]] = {}
        self._block_entity_stores: dict[str, tuple[Callable, Callable]] = {}

    # ------------------------------------------------------------------ extension hooks
    def _register_store(self, target: dict, name: str, saver: Callable, loader: Callable) -> Callable[[], None]:
        if not isinstance(name, str) or not name:
            raise ValueError("store name must be a non-empty string")
        if not callable(saver) or not callable(loader):
            raise TypeError("saver and loader must be callable")
        if name in target:
            raise ValueError(f"store {name!r} is already registered")
        entry = (saver, loader)
        target[name] = entry

        def remove() -> None:
            if target.get(name) is entry:
                target.pop(name, None)

        return remove

    def register_world_store(self, name: str, saver: Callable, loader: Callable) -> Callable[[], None]:
        """Register a custom per-world JSON saver(instance) and loader(instance, data)."""
        return self._register_store(self._world_stores, name, saver, loader)

    def register_player_store(self, name: str, saver: Callable, loader: Callable) -> Callable[[], None]:
        """Register a custom per-player JSON saver(player) and loader(player, data)."""
        return self._register_store(self._player_stores, name, saver, loader)

    def register_block_entity_store(self, name: str, saver: Callable, loader: Callable) -> Callable[[], None]:
        """Register a custom per-world block entity JSON saver(instance) and loader(instance, items)."""
        return self._register_store(self._block_entity_stores, name, saver, loader)

    # ------------------------------------------------------------------ lifecycle
    def setup(self, context) -> None:
        if self._active or context.server.has_service("persistence"):
            raise ValueError("only one persistence module may be installed")
        self.server = context.server
        self._context = context
        self._active = True
        self._shutdown_saved = False
        context.provide("persistence", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        for mod_ctx in tuple(context.server._modules):
            if mod_ctx is not context and not mod_ctx._closed:
                context.add_cleanup(mod_ctx.add_async_cleanup(self._flush_on_shutdown))
        context.on(PlayerLoginEvent, self._on_login, priority=-50)
        context.on(PlayerJoinEvent, self._on_join, priority=50)
        context.on(PlayerLeaveEvent, self._on_leave, priority=-50)
        if self.load_on_setup:
            self.load_all_sync()

    def _clear(self) -> None:
        self._active = False
        self._pending_players.clear()
        self.server = None
        self._context = None

    def start_autosave(self) -> None:
        """Start the periodic autosave task when autosave_interval > 0 and loop is running."""
        if not self._active or self.autosave_interval <= 0 or self._autosave_task is not None:
            return
        if not _loop_running():
            return
        self._wake_pending_machines()
        self._autosave_task = asyncio.create_task(self._autosave_loop(), name="voidmc-autosave")

    async def _autosave_loop(self) -> None:
        try:
            while self._active:
                await asyncio.sleep(self.autosave_interval)
                if not self._active:
                    break
                await self.save_all()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Periodic autosave failed")

    async def _flush_on_shutdown(self) -> None:
        if (
            self._active
            and self.save_on_shutdown
            and self.server is not None
            and self.server._closing
            and not self._shutdown_saved
        ):
            self._shutdown_saved = True
            await self.save_all()

    async def close(self) -> None:
        task, self._autosave_task = self._autosave_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._active and self.save_on_shutdown and not self._shutdown_saved:
            self._shutdown_saved = True
            await self.save_all()

    # ------------------------------------------------------------------ service lookups
    def _inventory_service(self):
        return self.server.service("inventory")

    def _containers_service(self):
        svc = self.server.service("containers")
        return svc if svc is not None else getattr(self.server, "_chest_containers", None)

    def _hoppers_service(self):
        svc = self.server.service("hoppers")
        if svc is not None:
            return svc
        inv = self._inventory_service()
        return getattr(inv, "_hopper_service", None) if inv is not None else None

    def _processing_service(self):
        svc = self.server.service("processing")
        if svc is not None:
            return svc
        inv = self._inventory_service()
        return getattr(inv, "_processing_service", None) if inv is not None else None

    def _signs_service(self):
        svc = self.server.service("signs")
        return svc if svc is not None else getattr(self.server, "_signs", None)

    def _vitals_service(self):
        return self.server.service("vitals")

    def _gamerules_service(self):
        svc = self.server.service("gamerules")
        return svc if svc is not None else getattr(self.server, "_game_rules", None)

    def _statistics_service(self):
        svc = self.server.service("statistics")
        return svc if svc is not None else getattr(self.server, "_statistics_service", None)

    # ------------------------------------------------------------------ world save / load
    def _save_world_sync(self, instance) -> None:
        for (cx, cz), chunk in tuple(instance._modified.items()):
            self.storage.save_chunk(instance.name, cx, cz, encode_chunk_blocks(chunk))

        meta: dict = {
            "spawn": list(instance.spawn),
            "time_of_day": int(instance.time_of_day),
            "time_rate": float(instance.time_rate),
            "game_mode": int(instance.game_mode),
        }
        gamerules = self._gamerules_service()
        if gamerules is not None and getattr(gamerules, "_active", False):
            overrides = gamerules._worlds.get(instance)
            if overrides:
                meta["gamerules"] = dict(overrides)
        if self._world_stores:
            stores: dict = {}
            for name, (saver, _) in self._world_stores.items():
                value = saver(instance)
                if value is not None:
                    stores[name] = value
            if stores:
                meta["stores"] = stores
        self.storage.save_world_meta(instance.name, meta)

        block_entities: dict = {}
        containers = self._containers_service()
        if containers is not None and getattr(containers, "_active", False):
            rows = []
            for anchor, container in tuple(containers._blocks.items()):
                if anchor[0] is instance and any(container._slots):
                    rows.append({
                        "pos": [anchor[1], anchor[2], anchor[3]],
                        "block_name": container.block_name,
                        "rows": container.rows,
                        "title": container.title,
                        "slots": [encode_item_stack(item) for item in container._slots],
                    })
            if rows:
                block_entities["containers"] = rows

        hoppers = self._hoppers_service()
        if hoppers is not None and getattr(hoppers, "_active", False):
            rows = []
            for anchor, hopper in tuple(hoppers._blocks.items()):
                if anchor[0] is instance and any(hopper._slots):
                    rows.append({
                        "pos": [anchor[1], anchor[2], anchor[3]],
                        "slots": [encode_item_stack(item) for item in hopper._slots],
                    })
            if rows:
                block_entities["hoppers"] = rows

        processing = self._processing_service()
        if processing is not None and getattr(processing, "_active", False):
            rows = []
            for anchor, machine in tuple(processing._blocks.items()):
                if anchor[0] is instance and (
                    any(machine._slots) or machine.state.burn or machine.state.progress or machine.used_recipes
                ):
                    rows.append({
                        "pos": [anchor[1], anchor[2], anchor[3]],
                        "kind": machine.kind,
                        "block_name": machine.block_name,
                        "slots": [encode_item_stack(item) for item in machine._slots],
                        "burn": int(machine.state.burn),
                        "burn_total": int(machine.state.burn_total),
                        "progress": int(machine.state.progress),
                        "total": int(machine.state.total),
                        "used_recipes": {str(k): int(v) for k, v in machine.used_recipes.items()},
                    })
            if rows:
                block_entities["processing"] = rows

        signs = self._signs_service()
        if signs is not None and signs.server is self.server:
            rows = []
            for key, column in tuple(signs._columns.items()):
                if key[0] is instance:
                    for pos, (_, sign, _) in column.records.items():
                        rows.append({
                            "pos": [pos[0], pos[1], pos[2]],
                            "waxed": bool(sign.waxed),
                            "front": {
                                "lines": list(sign.front.lines),
                                "color": sign.front.color,
                                "glowing": bool(sign.front.glowing),
                            },
                            "back": {
                                "lines": list(sign.back.lines),
                                "color": sign.back.color,
                                "glowing": bool(sign.back.glowing),
                            },
                        })
            if rows:
                block_entities["signs"] = rows

        if self._block_entity_stores:
            custom_be: dict = {}
            for name, (saver, _) in self._block_entity_stores.items():
                value = saver(instance)
                if value is not None:
                    custom_be[name] = value
            if custom_be:
                block_entities["stores"] = custom_be

        self.storage.save_block_entities(instance.name, block_entities)

    def load_world(self, instance) -> list:
        """Synchronously load saved chunks, metadata, and block entities into an Instance."""
        if self.server is None or self.server.instances.get(instance.name) is not instance:
            raise ValueError("instance does not belong to this server")
        pending_awaitables: list = []

        for cx, cz, raw in self.storage.load_chunks(instance.name):
            chunk = decode_chunk_blocks(raw)
            if (chunk.min_y, chunk.height) != (instance.encoder.min_y, instance.encoder.height):
                log.warning("Skipping saved chunk (%d, %d) in %s: dimension height mismatch", cx, cz, instance.name)
                continue
            instance._modified[(cx, cz)] = chunk
            instance.invalidate(cx, cz)

        meta = self.storage.load_world_meta(instance.name)
        if meta is not None:
            spawn = meta.get("spawn")
            if isinstance(spawn, list) and len(spawn) == 3:
                instance.spawn = tuple(float(v) for v in spawn)
            if "time_of_day" in meta:
                instance.time_of_day = int(meta["time_of_day"])
            if "time_rate" in meta:
                instance.time_rate = float(meta["time_rate"])
            gamerules = self._gamerules_service()
            if gamerules is not None and getattr(gamerules, "_active", False) and isinstance(meta.get("gamerules"), dict):
                valid_rules = {}
                for rname, rval in meta["gamerules"].items():
                    if rname in gamerules._rules:
                        try:
                            valid_rules[rname] = gamerules._rules[rname].validate(rval)
                        except ValueError:
                            pass
                if valid_rules:
                    gamerules._worlds[instance] = valid_rules
            stores = meta.get("stores")
            if isinstance(stores, dict):
                for name, (_, loader) in self._world_stores.items():
                    if name in stores:
                        res = loader(instance, stores[name])
                        if isawaitable(res):
                            pending_awaitables.append(res)

        be = self.storage.load_block_entities(instance.name)
        if be is not None:
            self._load_block_entities(instance, be, pending_awaitables)
        return pending_awaitables

    def _load_block_entities(self, instance, be: dict, pending_awaitables: list) -> None:
        containers = self._containers_service()
        if containers is not None and getattr(containers, "_active", False) and isinstance(be.get("containers"), list):
            if containers.data is None:
                containers.data = interaction_data()
            item_data = containers.inventory.data
            for row in be["containers"]:
                pos = tuple(int(v) for v in row["pos"])
                block = containers.data.block(instance.get_block(*pos))
                if not same_storage(row["block_name"], block.name):
                    continue
                anchor = (instance, *pos)
                container = containers._blocks.get(anchor)
                if container is None:
                    container = containers.create(int(row["rows"]), str(row["title"]))
                    container.anchor = anchor
                    container.block_name = block.name
                    containers._blocks[anchor] = container
                slots = [decode_item_stack(s, data=item_data) for s in row.get("slots", ())]
                if len(slots) == len(container._slots):
                    container._slots[:] = slots
                    container.revision += 1
            containers._refresh_watchers()

        hoppers = self._hoppers_service()
        if hoppers is not None and getattr(hoppers, "_active", False) and isinstance(be.get("hoppers"), list):
            item_data = hoppers.inventory.data
            loop_up = _loop_running()
            for row in be["hoppers"]:
                pos = tuple(int(v) for v in row["pos"])
                if hoppers._read(instance, pos) not in hoppers._states:
                    continue
                anchor = (instance, *pos)
                hopper = hoppers._storage(anchor, create=True)
                if hopper is None:
                    continue
                changes = []
                for idx, raw_item in enumerate(row.get("slots", ())):
                    if 0 <= idx < len(hopper._slots):
                        item = decode_item_stack(raw_item, data=item_data)
                        if item is not None:
                            changes.append((idx, item))
                if changes:
                    hopper._apply_slots(changes)
                if loop_up:
                    hoppers._wake(anchor)

        processing = self._processing_service()
        if processing is not None and getattr(processing, "_active", False) and isinstance(be.get("processing"), list):
            item_data = processing.inventory.data
            loop_up = _loop_running()
            for row in be["processing"]:
                pos = tuple(int(v) for v in row["pos"])
                block_name = processing.data.block(instance.get_block(*pos)).name
                if block_name != row.get("block_name"):
                    continue
                machine = processing._machine_at(instance, pos, block_name, create=True)
                if machine is None:
                    continue
                slots = [decode_item_stack(s, data=item_data) for s in row.get("slots", ())]
                if len(slots) == len(machine._slots):
                    machine._slots[:] = slots
                machine.state.burn = int(row.get("burn", 0))
                machine.state.burn_total = int(row.get("burn_total", 0))
                machine.state.progress = int(row.get("progress", 0))
                machine.state.total = max(1, int(row.get("total", 200)))
                machine.used_recipes = {int(k): int(v) for k, v in row.get("used_recipes", {}).items()}
                machine.revision += 1
                if loop_up:
                    processing.wake(machine)

        signs = self._signs_service()
        if signs is not None and signs.server is self.server and isinstance(be.get("signs"), list):
            for row in be["signs"]:
                pos = tuple(int(v) for v in row["pos"])
                block = signs._block_at(instance, pos)
                if block is None:
                    continue
                f = row.get("front", {})
                b = row.get("back", {})
                front = SignText(
                    tuple(f.get("lines", ("", "", "", ""))),
                    str(f.get("color", "black")),
                    bool(f.get("glowing", False)),
                )
                back = SignText(
                    tuple(b.get("lines", ("", "", "", ""))),
                    str(b.get("color", "black")),
                    bool(b.get("glowing", False)),
                )
                signs._store(instance, pos, block, Sign(front, back, bool(row.get("waxed", False))))

        stores = be.get("stores")
        if isinstance(stores, dict):
            for name, (_, loader) in self._block_entity_stores.items():
                if name in stores:
                    res = loader(instance, stores[name])
                    if isawaitable(res):
                        pending_awaitables.append(res)

    def _wake_pending_machines(self) -> None:
        if not _loop_running():
            return
        hoppers = self._hoppers_service()
        if hoppers is not None and getattr(hoppers, "_active", False):
            for anchor in tuple(hoppers._blocks):
                hoppers._wake(anchor)
        processing = self._processing_service()
        if processing is not None and getattr(processing, "_active", False):
            for machine in tuple(processing._blocks.values()):
                if machine in processing._containers:
                    processing.wake(machine)

    def load_all_sync(self) -> list:
        pending: list = []
        for instance in tuple(self.server.instances.values()):
            pending.extend(self.load_world(instance))
        return pending

    async def load_all(self) -> None:
        pending = self.load_all_sync()
        for awaitable in pending:
            await awaitable
        self._wake_pending_machines()

    # ------------------------------------------------------------------ player save / load
    def _build_player_payload(self, player) -> dict:
        payload: dict = {
            "username": player.username,
            "instance": player.instance.name if player.instance is not None else None,
            "position": list(player.position),
            "rotation": list(player.rotation),
            "game_mode": int(player.game_mode),
            "spawn": list(player.spawn),
            "spawn_instance": player.spawn_instance.name if player.spawn_instance is not None else None,
        }
        inventory = self._inventory_service()
        if inventory is not None and (inv := inventory.inventories.get(player)) is not None:
            payload["inventory"] = {
                "selected": int(inv.selected),
                "slots": [encode_item_stack(item) for item in inv.slots],
            }
        containers = self._containers_service()
        if containers is not None and getattr(containers, "_active", False):
            ender = containers.ender_items(player.uuid)
            if any(ender):
                payload["ender_chest"] = [encode_item_stack(item) for item in ender]
        vitals = self._vitals_service()
        if vitals is not None and getattr(vitals, "_active", False) and (state := vitals.get(player)) is not None:
            payload["vitals"] = {
                "health": float(state.health),
                "max_health": float(state.max_health),
                "food": int(state.food),
                "saturation": float(state.saturation),
                "absorption": float(state.absorption),
                "progress": float(state.progress),
                "level": int(state.level),
                "experience": int(state.experience),
            }
        stats = self._statistics_service()
        if stats is not None and (session := stats._session(player)) is not None:
            stats._settle(session)
            if session.counts:
                payload["statistics"] = {str(k): int(v) for k, v in session.counts.items()}
        if self._player_stores:
            stores: dict = {}
            for name, (saver, _) in self._player_stores.items():
                value = saver(player)
                if value is not None:
                    stores[name] = value
            if stores:
                payload["stores"] = stores
        return payload

    def save_player(self, player) -> None:
        if self.server is None or player.connection.closing and player.instance is None:
            return
        if player.instance is None:
            return
        self.storage.save_player(player.uuid, self._build_player_payload(player))

    async def save_all(self) -> None:
        if self.server is None:
            return
        for instance in tuple(self.server.instances.values()):
            self._save_world_sync(instance)
        online_uuids = set()
        for instance in tuple(self.server.instances.values()):
            for player in tuple(instance.players):
                if player.connection.play_joined:
                    online_uuids.add(player.uuid)
                    self.save_player(player)
        containers = self._containers_service()
        if containers is not None and getattr(containers, "_active", False):
            for identity, storage in tuple(containers._ender_profiles.items()):
                if identity in online_uuids:
                    continue
                existing = self.storage.load_player(identity) or {}
                items = storage.items
                if any(items):
                    existing["ender_chest"] = [encode_item_stack(item) for item in items]
                    self.storage.save_player(identity, existing)
                elif "ender_chest" in existing:
                    existing.pop("ender_chest", None)
                    self.storage.save_player(identity, existing)

    # ------------------------------------------------------------------ player events
    def _on_login(self, event: PlayerLoginEvent) -> None:
        if not self._active:
            return
        data = self.storage.load_player(event.player.uuid)
        if data is None:
            return
        self._pending_players[event.player] = data
        inst_name = data.get("instance")
        if isinstance(inst_name, str) and inst_name in self.server.instances:
            event.instance = self.server.instances[inst_name]
        pos = data.get("position")
        if isinstance(pos, list) and len(pos) == 3:
            event.spawn = tuple(float(v) for v in pos)
        gm = data.get("game_mode")
        if type(gm) is int and gm in (0, 1, 2, 3):
            event.game_mode = gm

    async def _on_join(self, event: PlayerJoinEvent) -> None:
        if not self._active:
            return
        self.start_autosave()
        player = event.player
        data = self._pending_players.pop(player, None)
        if data is None:
            data = self.storage.load_player(player.uuid)
        if data is None or player.connection.closing or not player.connection.play_joined:
            return

        spawn = data.get("spawn")
        if isinstance(spawn, list) and len(spawn) == 3:
            player.spawn = tuple(float(v) for v in spawn)
        spawn_inst = data.get("spawn_instance")
        if isinstance(spawn_inst, str) and spawn_inst in self.server.instances:
            player.spawn_instance = self.server.instances[spawn_inst]

        rot = data.get("rotation")
        if isinstance(rot, list) and len(rot) == 2:
            yaw, pitch = float(rot[0]), float(rot[1])
            if yaw or pitch:
                await player.teleport(*player.position, yaw, pitch)

        inventory = self._inventory_service()
        inv_data = data.get("inventory")
        if inventory is not None and isinstance(inv_data, dict) and (inv := inventory.inventories.get(player)) is not None:
            slots = inv_data.get("slots", ())
            for idx in range(min(len(inv.slots), len(slots))):
                inv.slots[idx] = decode_item_stack(slots[idx], data=inventory.data)
            selected = int(inv_data.get("selected", 0))
            inv.selected = selected if 0 <= selected < 9 else 0
            inv.bump()
            await player.connection.send(ContainerContent(inv.state, tuple(inv.slots), inv.cursor))
            await player.connection.send(SetHotbar(inv.selected))
            await inventory._notify_changes(player)
            await inventory._notify_equipment(player)

        containers = self._containers_service()
        ender_raw = data.get("ender_chest")
        if containers is not None and getattr(containers, "_active", False) and isinstance(ender_raw, list):
            item_data = containers.inventory.data
            decoded = [decode_item_stack(item, data=item_data) for item in ender_raw[:27]]
            if any(decoded):
                storage = containers._ender_profiles.get(player.uuid)
                if storage is None:
                    storage = containers._ender_profiles[player.uuid] = _EnderStorage(containers, player.uuid)
                old_bytes = sum(_slot_bytes(item) for item in storage._slots)
                changes = [(idx, item) for idx, item in enumerate(decoded) if item is not None]
                storage._apply_slots(changes)
                new_bytes = sum(_slot_bytes(item) for item in storage._slots)
                containers._ender_bytes = max(0, containers._ender_bytes + new_bytes - old_bytes)

        vitals = self._vitals_service()
        v_data = data.get("vitals")
        if vitals is not None and getattr(vitals, "_active", False) and isinstance(v_data, dict):
            state = vitals.get(player)
            if state is not None:
                max_h = float(v_data.get("max_health", state.max_health))
                if math.isfinite(max_h) and 0 < max_h <= 1024:
                    state.max_health = max_h
                health = float(v_data.get("health", state.health))
                state.health = max(1.0, min(state.max_health, health)) if math.isfinite(health) else state.max_health
                food = int(v_data.get("food", state.food))
                state.food = max(0, min(20, food))
                sat = float(v_data.get("saturation", state.saturation))
                state.saturation = max(0.0, min(float(state.food), sat)) if math.isfinite(sat) else 0.0
                abs_val = float(v_data.get("absorption", state.absorption))
                state.absorption = max(0.0, min(1024.0, abs_val)) if math.isfinite(abs_val) else 0.0
                prog = float(v_data.get("progress", state.progress))
                state.progress = max(0.0, min(1.0, prog)) if math.isfinite(prog) else 0.0
                state.level = max(0, min(0x7FFFFFFF, int(v_data.get("level", state.level))))
                state.experience = max(0, min(0x7FFFFFFF, int(v_data.get("experience", state.experience))))
                state.revision += 1
                await vitals.sync(player)

        stats = self._statistics_service()
        s_data = data.get("statistics")
        if stats is not None and isinstance(s_data, dict) and (session := stats._session(player)) is not None:
            for key_str, val in s_data.items():
                if len(session.counts) >= stats.max_entries:
                    break
                key = int(key_str)
                session.counts[key] = int(val)
                session.dirty.add(key)

        stores = data.get("stores")
        if isinstance(stores, dict):
            for name, (_, loader) in self._player_stores.items():
                if name in stores:
                    res = loader(player, stores[name])
                    if isawaitable(res):
                        await res

    def _on_leave(self, event: PlayerLeaveEvent) -> None:
        self._pending_players.pop(event.player, None)
        if self._active:
            self.save_player(event.player)
