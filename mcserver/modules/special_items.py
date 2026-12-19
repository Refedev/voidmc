"""Opt-in Special Items: Spyglass, Goat Horn, Brush/Archaeology, Bundle, Lead/Leash Knot, Name Tag, Books, Maps & Compasses."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import random
import time
import uuid as uuid_lib

from ..deadlines import DeadlineQueue
from ..events import (
    BlocksChangedEvent,
    EntityDeathEvent,
    InventoryChangeEvent,
    InventoryPacketEvent,
    PacketReceiveEvent,
    PlayerDeathEvent,
    PlayerEntityInteractEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldChangedEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..interaction_data import interaction_data
from ..protocol.packets.effects import NamedSound, SetCooldown
from ..protocol.packets.entities import EntityMetadata, EntityPositionSync, RemoveEntities, SpawnEntity
from ..protocol.packets.gameplay import (
    BlockAck,
    ContainerClick,
    ItemStack,
    PlayerDigging,
    UseItem,
    UseItemOn,
)
from ..protocol.packets.protocol_extra import (
    AttachEntity,
    ClientboundMapItemData,
    EditBook,
    MapIcon,
    OpenBook,
    SelectBundleItem,
)
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from ..world.durability import damage_stack
from ..world.lighting import CooperativeWork
from ..world.weather_climate import WORLD_SURFACE, column_height
from .block_interaction import broadcast_block_sound, broadcast_changes
from .inventory import copy_inventory, prepare_drops, snapshot
from .item_damage import publish_equipment_damage

LEASH_KNOT_TYPE = 76
_BUNDLE_COLORS = (
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
    "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
)
_ARCHAEOLOGY_ITEMS = (
    "emerald", "diamond", "gold_nugget", "iron_nugget", "raw_gold", "coal", "brick",
    "wheat_seeds", "candle", "angler_pottery_sherd", "arms_up_pottery_sherd",
    "brewer_pottery_sherd", "burn_pottery_sherd", "prize_pottery_sherd",
)
_UNLEASHABLE = frozenset(("ender_dragon", "wither", "warden", "elder_guardian", "bat", "phantom"))


@dataclass(slots=True)
class _BrushProgress:
    world: object
    pos: tuple[int, int, int]
    dusted: int = 0
    is_sand: bool = True
    player: object = None


@dataclass(slots=True)
class _LeashLink:
    entity: object
    holder_kind: str  # "player" or "knot"
    holder: object    # Player or _LeashKnot
    viewers: set = field(default_factory=set)


@dataclass(slots=True)
class _LeashKnot:
    entity_id: int
    uuid: uuid_lib.UUID
    instance: object
    pos: tuple[int, int, int]
    viewers: set = field(default_factory=set)


@dataclass(slots=True)
class _MapRecord:
    map_id: int
    dimension: str
    center_x: int
    center_z: int
    scale: int
    colors: bytearray | None
    locked: bool = False
    explored_only: bool = False


def _map_base_color(block_name: str) -> int:
    if block_name in ("water", "kelp", "kelp_plant", "seagrass", "tall_seagrass", "bubble_column"):
        return 12
    if block_name in ("grass_block", "slime_block"):
        return 1
    if block_name in ("sand", "sandstone", "smooth_sandstone", "cut_sandstone", "chiseled_sandstone", "suspicious_sand", "birch_planks", "end_stone"):
        return 2
    if block_name in ("lava", "magma_block", "fire", "soul_fire", "tnt", "redstone_block", "nether_wart_block"):
        return 4
    if block_name in ("ice", "packed_ice", "blue_ice", "frosted_ice"):
        return 5
    if "leaves" in block_name or block_name in ("cactus", "sugar_cane", "vine", "fern", "short_grass", "tall_grass", "bamboo"):
        return 7
    if block_name in ("snow", "snow_block", "powder_snow", "white_wool", "white_concrete", "quartz_block", "calcite"):
        return 8
    if block_name in ("clay", "infested_stone"):
        return 9
    if block_name in ("dirt", "coarse_dirt", "rooted_dirt", "farmland", "dirt_path", "podzol", "mud", "granite"):
        return 10
    if block_name in ("stone", "cobblestone", "andesite", "gravel", "suspicious_gravel", "bedrock", "deepslate", "cobbled_deepslate", "tuff"):
        return 11
    if "oak" in block_name or "spruce" in block_name or "jungle" in block_name or "acacia" in block_name or "wood" in block_name or "log" in block_name or "planks" in block_name:
        return 13
    if block_name in ("netherrack", "nether_bricks", "crimson_nylium"):
        return 35
    if block_name in ("obsidian", "crying_obsidian", "blackstone", "basalt", "black_concrete", "coal_block"):
        return 29
    if block_name in ("terracotta", "red_sand", "red_sandstone"):
        return 15
    if block_name in ("copper_block", "cut_copper", "copper_ore"):
        return 15
    if block_name == "mycelium":
        return 24
    if block_name == "warped_nylium":
        return 56
    return 11


class SpecialItemsModule:
    """Event-driven Spyglass, Goat Horn, Brush, Bundle, Lead, Name Tag, Book, Map & Compass policies."""

    def __init__(
        self,
        inventory,
        *,
        entities=None,
        items=None,
        vitals=None,
        max_maps: int = 256,
        max_leashes: int = 256,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.entities = entities
        self.items = items
        self.vitals = vitals
        self.max_maps = max_maps
        self.max_leashes = max_leashes
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None
        self._unbreaking = -1

        self._spyglass_id = -1
        self._goat_horn_id = -1
        self._brush_id = -1
        self._brush_max = 64
        self._lead_id = -1
        self._name_tag_id = -1
        self._writable_book_id = -1
        self._written_book_id = -1
        self._map_id = -1
        self._filled_map_id = -1
        self._compass_id = -1
        self._recovery_compass_id = -1
        self._bundle_ids: frozenset[int] = frozenset()
        self._shulker_item_ids: frozenset[int] = frozenset()
        self._arch_item_ids: tuple[int, ...] = ()
        self._instruments: tuple[tuple[str, str, float], ...] = ()

        self._scoping: set[object] = set()
        self._horn_cooldown: dict[object, float] = {}
        self._brushes: dict[tuple[object, tuple[int, int, int]], _BrushProgress] = {}
        self._brush_queue = DeadlineQueue(self._decay_brush, capacity=256, fanout=4, auto=auto_tick, clock=clock)
        self._bundle_selected: dict[tuple[object, int], int] = {}

        self._leashes: dict[object, _LeashLink] = {}
        self._knots: dict[tuple[object, tuple[int, int, int]], _LeashKnot] = {}
        self._knot_by_id: dict[int, _LeashKnot] = {}
        self._leash_worker = None

        self._named: dict[object, tuple[str, bool]] = {}
        self._maps: dict[int, _MapRecord] = {}
        self._next_map_id = 0
        self._map_send_at: dict[object, float] = {}
        self._last_death: dict[object, tuple[str, tuple[int, int, int]]] = {}

        self._remove_meta_cb = None
        self._remove_entity_cb = None

    def setup(self, context) -> None:
        server = context.server
        if self._active or hasattr(server, "_special_items"):
            raise ValueError("only one SpecialItemsModule may be installed")
        inv_ctx = getattr(self.inventory, "_context", None)
        if inv_ctx is None or inv_ctx._closed or inv_ctx.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        gd = game_data()

        def _try(name: str) -> int:
            try:
                return gd.item_id(name)
            except ValueError:
                return -1

        self._spyglass_id = _try("spyglass")
        self._goat_horn_id = _try("goat_horn")
        self._brush_id = _try("brush")
        if self._brush_id >= 0:
            self._brush_max = gd.item_info(self._brush_id)[0]
        self._lead_id = _try("lead")
        self._name_tag_id = _try("name_tag")
        self._writable_book_id = _try("writable_book")
        self._written_book_id = _try("written_book")
        self._map_id = _try("map")
        self._filled_map_id = _try("filled_map")
        self._compass_id = _try("compass")
        self._recovery_compass_id = _try("recovery_compass")

        bundles = [i for n in ("bundle", *(f"{c}_bundle" for c in _BUNDLE_COLORS)) if (i := _try(n)) >= 0]
        self._bundle_ids = frozenset(bundles)
        shulkers = [i for n in ("shulker_box", *(f"{c}_shulker_box" for c in _BUNDLE_COLORS)) if (i := _try(n)) >= 0]
        self._shulker_item_ids = frozenset(shulkers)
        self._arch_item_ids = tuple(i for n in _ARCHAEOLOGY_ITEMS if (i := _try(n)) >= 0)
        try:
            self._unbreaking = server.registries.index_of("minecraft:enchantment", "minecraft:unbreaking")
        except KeyError:
            self._unbreaking = -1

        reg_path = Path(__file__).parents[1] / "data/registries.json"
        if reg_path.exists():
            regs = json.loads(reg_path.read_text(encoding="utf-8")).get("registries", ())
            for entry in regs:
                if entry.get("id") == "minecraft:instrument":
                    parsed = []
                    for item in entry.get("entries", ()):
                        val = item.get("value", {}).get("value", {})
                        snd = val.get("sound_event", {}).get("value", "minecraft:item.goat_horn.sound.0")
                        rng = float(val.get("range", {}).get("value", 256.0))
                        parsed.append((item.get("key", ""), snd, rng))
                    self._instruments = tuple(parsed)
                    break

        server._special_items = self
        context.provide("special_items", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(inv_ctx.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        if self.entities is not None and self.entities._active and self.entities.server is server:
            self._remove_meta_cb = self.entities.observe_metadata(self._entity_metadata)
            self._remove_entity_cb = self.entities.observe_removals(self._on_entity_removed)
            context.add_cleanup(self._remove_meta_cb)
            context.add_cleanup(self._remove_entity_cb)

        context.on(PacketReceiveEvent, self.on_raw_packet, priority=-56)
        context.on(InventoryPacketEvent, self.on_bundle_click, priority=-68)
        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-32)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(PlayerEntityInteractEvent, self.on_entity_interact, priority=6)
        context.on(PlayerPositionEvent, self.on_position, priority=25)
        context.on(PlayerViewEvent, self.on_view)
        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(EntityDeathEvent, self.on_entity_death)
        context.on(PlayerDeathEvent, self.on_player_death, priority=-210)
        context.on(PlayerLeaveEvent, self.on_player_leave)
        context.on(PlayerWorldChangedEvent, self.on_world_changed)
        context.on(PlayerWorldResetEvent, self.on_player_leave)

    def _clear(self) -> None:
        self._active = False
        if self.server is not None and getattr(self.server, "_special_items", None) is self:
            delattr(self.server, "_special_items")
        self._scoping.clear()
        self._horn_cooldown.clear()
        self._brushes.clear()
        self._bundle_selected.clear()
        self._leashes.clear()
        self._knots.clear()
        self._knot_by_id.clear()
        self._named.clear()
        self._maps.clear()
        self._map_send_at.clear()
        self._last_death.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, inst) -> None:
        for k in tuple(self._brushes):
            if k[0] is inst:
                self._brushes.pop(k, None)
                self._brush_queue.discard(k)
        for ent, lk in tuple(self._leashes.items()):
            if getattr(ent, "instance", None) is inst:
                self._leashes.pop(ent, None)
        for k, kn in tuple(self._knots.items()):
            if k[0] is inst:
                self._knots.pop(k, None)
                self._knot_by_id.pop(kn.entity_id, None)

    async def _send_to(self, player, pkt) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(pkt), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return False

    async def _broadcast_sound(self, inst, pos, name: str, cat: int = 7, vol: float = 1.0, pitch: float = 1.0, radius: float = 16.0) -> None:
        pkt = NamedSound(name, cat, pos, vol, pitch)
        r2 = radius * radius
        for p in tuple(inst.players):
            if p.connection.play_joined and not p.connection.closing:
                if sum((a - b) ** 2 for a, b in zip(p.position, pos)) <= r2:
                    await self._send_to(p, pkt)

    # ------------------------------------------------------------------ Name Tag API
    def _entity_metadata(self, entity) -> tuple:
        row = self._named.get(entity)
        if row is None:
            return ()
        name, visible = row
        return ((2, 6, name), (3, 8, visible))

    async def set_custom_name(self, entity, name: str | None, *, visible: bool = False) -> bool:
        if not self._active or self.entities is None or not self.entities.contains(entity):
            return False
        if name is None or name == "":
            if self._named.pop(entity, None) is not None:
                await self.entities.refresh_metadata(entity)
            return True
        self._named[entity] = (str(name)[:64], bool(visible))
        await self.entities.refresh_metadata(entity)
        return True

    def get_custom_name(self, entity) -> str | None:
        row = self._named.get(entity)
        return row[0] if row is not None else None

    def _on_entity_removed(self, entity) -> None:
        self._named.pop(entity, None)
        self._leashes.pop(entity, None)

    # ------------------------------------------------------------------ Bundle helpers
    @staticmethod
    def _bundle_item_weight(stack: ItemStack, bundle_ids: frozenset[int], gdata) -> int:
        if stack.item_id in bundle_ids:
            inner = sum(
                SpecialItemsModule._bundle_item_weight(sub, bundle_ids, gdata) * sub.count
                for sub in stack.bundle_contents
            )
            return 4 + inner
        max_st = max(1, int(gdata.item_stacks[stack.item_id]))
        return max(1, 64 // max_st)

    def _bundle_weight_used(self, contents: tuple[ItemStack, ...]) -> int:
        gdata = self.inventory.data
        total = 0
        for sub in contents:
            if sub.item_id in self._bundle_ids:
                inner = sum(self._bundle_item_weight(s, self._bundle_ids, gdata) * s.count for s in sub.bundle_contents)
                total += (4 + inner) * sub.count
            else:
                total += max(1, 64 // max(1, int(gdata.item_stacks[sub.item_id]))) * sub.count
        return total

    def _try_insert_into_bundle(self, bundle_stack: ItemStack, added: ItemStack) -> tuple[ItemStack, ItemStack | None] | None:
        if added.item_id in self._shulker_item_ids:
            return None
        gdata = self.inventory.data
        unit = self._bundle_item_weight(added, self._bundle_ids, gdata)
        contents = list(bundle_stack.bundle_contents)
        used = self._bundle_weight_used(tuple(contents))
        room = 64 - used
        can_take = min(added.count, room // unit)
        if can_take <= 0:
            return None
        # Merge into existing matching stack or prepend
        rem = can_take
        max_st = max(1, int(gdata.item_stacks[added.item_id]))
        for idx, existing in enumerate(contents):
            if existing.same_item(added) and existing.count < max_st:
                put = min(rem, max_st - existing.count)
                contents[idx] = existing.with_count(existing.count + put)
                rem -= put
                if rem == 0:
                    break
        if rem > 0:
            contents.insert(0, added.with_count(rem))
        new_bundle = bundle_stack.with_bundle_contents(tuple(contents))
        leftover = None if can_take >= added.count else added.with_count(added.count - can_take)
        return new_bundle, leftover

    def _try_extract_from_bundle(self, bundle_stack: ItemStack, selected_idx: int) -> tuple[ItemStack, ItemStack] | None:
        contents = list(bundle_stack.bundle_contents)
        if not contents:
            return None
        idx = selected_idx if 0 <= selected_idx < len(contents) else 0
        extracted = contents.pop(idx)
        return bundle_stack.with_bundle_contents(tuple(contents)), extracted

    # ------------------------------------------------------------------ Lead / Leash Knot helpers
    def _ensure_leash_worker(self) -> None:
        if not (self._active and self.auto_tick and self._leashes and self._leash_worker is None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._leash_worker = loop.create_task(self._run_leashes(), name="voidmc-leashes")
        self._leash_worker.add_done_callback(lambda t: setattr(self, "_leash_worker", None) if self._leash_worker is t else None)

    async def _run_leashes(self) -> None:
        try:
            while self._active and self._leashes:
                t0 = self.clock()
                await self.step_leashes()
                if self._active and self._leashes:
                    await asyncio.sleep(max(0.0, 0.1 - (self.clock() - t0)))
        finally:
            if self._leash_worker is asyncio.current_task():
                self._leash_worker = None

    async def _broadcast_attach(self, ent, holder_id: int) -> None:
        pkt = AttachEntity(ent.entity_id, holder_id)
        for p in tuple(ent.instance.players):
            if p.connection.play_joined and not p.connection.closing:
                await self._send_to(p, pkt)

    async def _sync_knot(self, kn: _LeashKnot, *, despawn: bool = False) -> None:
        inst = kn.instance
        if despawn:
            rm = RemoveEntities((kn.entity_id,))
            for p in tuple(kn.viewers):
                await self._send_to(p, rm)
            kn.viewers.clear()
            return
        kx, ky, kz = kn.pos[0] + 0.5, kn.pos[1] + 0.375, kn.pos[2] + 0.5
        cx, cz = kn.pos[0] // 16, kn.pos[2] // 16
        spawn_pkt = SpawnEntity(kn.entity_id, kn.uuid, LEASH_KNOT_TYPE, kx, ky, kz, 0, 0, (0.0, 0.0, 0.0), 0)
        for p in tuple(inst.players):
            if not p.connection.play_joined or p.connection.closing:
                kn.viewers.discard(p)
                continue
            vis = p.has_chunk(cx, cz) and sum((a - b) ** 2 for a, b in zip(p.position, (kx, ky, kz))) <= 64 * 64
            if vis and p not in kn.viewers:
                if await self._send_to(p, spawn_pkt):
                    kn.viewers.add(p)
            elif not vis and p in kn.viewers:
                kn.viewers.discard(p)
                await self._send_to(p, RemoveEntities((kn.entity_id,)))

    async def _release_leash(self, ent, *, drop_lead: bool = True) -> None:
        link = self._leashes.pop(ent, None)
        if link is None:
            return
        await self._broadcast_attach(ent, -1)
        if drop_lead and self.items is not None and self.items._active and self._lead_id >= 0:
            await self.items.spawn(ent.instance, ItemStack(self._lead_id, 1), ent.position)
        if link.holder_kind == "knot":
            kn = link.holder
            if not any(l.holder is kn for l in self._leashes.values()):
                self._knots.pop((kn.instance, kn.pos), None)
                self._knot_by_id.pop(kn.entity_id, None)
                await self._sync_knot(kn, despawn=True)

    async def step_leashes(self) -> int:
        if not self._active:
            return 0
        work = 0
        for ent, lk in tuple(self._leashes.items()):
            work += 1
            if self.entities is None or not self.entities.contains(ent) or ent.dead:
                await self._release_leash(ent, drop_lead=True)
                continue
            if lk.holder_kind == "player":
                holder = lk.holder
                if holder.instance is not ent.instance or holder.connection.closing or (self.vitals is not None and not self.vitals.can_act(holder)):
                    await self._release_leash(ent, drop_lead=True)
                    continue
                hx, hy, hz = holder.position
            else:
                kn = lk.holder
                if kn.instance is not ent.instance or (kn.instance, kn.pos) not in self._knots:
                    await self._release_leash(ent, drop_lead=False)
                    continue
                hx, hy, hz = kn.pos[0] + 0.5, kn.pos[1] + 0.375, kn.pos[2] + 0.5
            ex, ey, ez = ent.position
            dx, dy, dz = hx - ex, hy - ey, hz - ez
            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            if dist > 10.0:
                await self._release_leash(ent, drop_lead=True)
                continue
            if dist > 4.0:
                motion = getattr(self.server, "_living_physics", None) or getattr(self.entities, "_motion", None)
                strength = 0.35 if dist > 6.0 else 0.18
                if motion is not None and motion._active and motion.tracked(ent):
                    motion.push(ent, (dx / dist * strength, max(0.0, dy / dist * 0.2), dz / dist * strength))
                else:
                    nx, ny, nz = ex + dx / dist * 0.3, ey + dy / dist * 0.2, ez + dz / dist * 0.3
                    await self.entities.move(ent, (nx, ny, nz))
        return work

    # ------------------------------------------------------------------ Map Rendering & Data
    def _render_map_strips(self, rec: _MapRecord, inst, viewer=None):
        """Yield between chunk-aligned strips, never halfway through a cache lookup."""
        if rec.colors is None:
            rec.colors = bytearray(128 * 128)
        step = 1 << rec.scale
        enc = inst.encoder
        lo_y, hi_y = enc.min_y, enc.min_y + enc.height - 1
        start_x = rec.center_x - 64 * step
        start_z = rec.center_z - 64 * step
        prev_heights = [None] * 128
        pixels_per_chunk = 16 // step
        columns = range(128)
        for row in range(-1, 128):
            wz = start_z + row * step
            # Map origins are chunk aligned. Reuse each strip of visible columns
            # without generating distant terrain on the movement packet path.
            if row == -1 or row % pixels_per_chunk == 0:
                if row >= 0:
                    yield
                if viewer is not None:
                    cz = wz // 16
                    columns = []
                    for col in range(0, 128, pixels_per_chunk):
                        cx = (start_x + col * step) // 16
                        if viewer.has_chunk(cx, cz) and ((cx, cz) in inst._modified
                                or inst._cached_terrain(cx, cz) is not None):
                            columns.extend(range(col, col + pixels_per_chunk))
                        else:
                            prev_heights[col:col + pixels_per_chunk] = [None] * pixels_per_chunk
            for col in columns:
                wx = start_x + col * step
                y = column_height(inst, wx, wz, WORLD_SURFACE) - 1
                if row == -1:
                    prev_heights[col] = max(lo_y, min(hi_y, y))
                    continue
                if y < lo_y:
                    rec.colors[row * 128 + col] = 0
                    prev_heights[col] = lo_y
                    continue
                y = min(hi_y, y)
                st = inst.get_block(wx, y, wz)
                base = 0 if st == 0 else _map_base_color(self._interactions.block(st).name)
                if base == 0:
                    rec.colors[row * 128 + col] = 0
                else:
                    dy = y - prev_heights[col] if prev_heights[col] is not None else 0
                    shade = 2 if dy > 0 else (0 if dy < 0 else 1)
                    rec.colors[row * 128 + col] = base * 4 + shade
                prev_heights[col] = y

    def _map_icon_for_player(self, rec: _MapRecord, player) -> MapIcon:
        step = 1 << rec.scale
        ix = max(-128, min(127, int(((player.position[0] - rec.center_x) / step) * 2.0)))
        iz = max(-128, min(127, int(((player.position[2] - rec.center_z) / step) * 2.0)))
        yaw_idx = (round((player.rotation[0] % 360.0) / 22.5) & 15)
        return MapIcon(0, ix, iz, yaw_idx, None)

    async def send_map_data(self, player, map_id: int) -> bool:
        rec = self._maps.get(map_id)
        if rec is None:
            return False
        inst = player.instance
        if not rec.locked and inst.encoder.dimension == rec.dimension:
            work = CooperativeWork()
            for _ in self._render_map_strips(rec, inst, player if rec.explored_only else None):
                await work.pause()
                if not self._active or player.instance is not inst or player.connection.closing:
                    return False
        icons = (self._map_icon_for_player(rec, player),) if player.instance.encoder.dimension == rec.dimension else ()
        pkt = ClientboundMapItemData(
            map_id=rec.map_id,
            scale=rec.scale,
            locked=rec.locked,
            icons=icons,
            columns=128,
            rows=128,
            x=0,
            y=0,
            data=bytes(rec.colors) if rec.colors is not None else bytes(128 * 128),
        )
        return await self._send_to(player, pkt)

    def allocate_map(self, inst, x, z, *, scale: int = 0, explored_only=False) -> int | None:
        """Reserve a map ID without sampling terrain during structure population."""
        if type(scale) is not int or not 0 <= scale <= 4:
            raise ValueError("invalid map scale")
        if len(self._maps) >= self.max_maps:
            return None
        span = 128 * (1 << scale)
        cx = ((math.floor(x) + 64) // span) * span - 64 + span // 2
        cz = ((math.floor(z) + 64) // span) * span - 64 + span // 2
        mid = self._next_map_id
        self._next_map_id += 1
        self._maps[mid] = _MapRecord(mid, inst.encoder.dimension, cx, cz, scale, None, explored_only=explored_only)
        return mid

    def create_map(self, inst, pos, *, scale: int = 0) -> _MapRecord | None:
        mid = self.allocate_map(inst, pos[0], pos[2], scale=scale)
        if mid is None:
            return None
        rec = self._maps[mid]
        for _ in self._render_map_strips(rec, inst):
            pass
        return rec

    def allocate_zoomed_map(self, src_map_id: int) -> int | None:
        src = self._maps.get(src_map_id)
        if src is None or src.scale >= 4 or len(self._maps) >= self.max_maps:
            return None
        scale = src.scale + 1
        span = 128 * (1 << scale)
        cx = ((src.center_x + 64) // span) * span - 64 + span // 2
        cz = ((src.center_z + 64) // span) * span - 64 + span // 2
        mid = self._next_map_id
        self._next_map_id += 1
        self._maps[mid] = _MapRecord(mid, src.dimension, cx, cz, scale, None, explored_only=src.explored_only)
        return mid

    # ------------------------------------------------------------------ Brush decay
    async def _decay_brush(self, key) -> None:
        br = self._brushes.pop(key, None)
        if br is None or not self._active:
            return
        bname = "suspicious_sand" if br.is_sand else "suspicious_gravel"
        blk = self._interactions.by_name[bname]
        cur = br.world.get_block(*br.pos)
        if cur in range(blk.minimum, blk.maximum + 1):
            base = blk.default
            if br.world.set_block(*br.pos, base):
                await broadcast_changes(br.world, {br.pos: base}, previous={br.pos: cur})

    # ------------------------------------------------------------------ Packet Handlers
    async def on_raw_packet(self, event: PacketReceiveEvent) -> None:
        if not self._active or event.cancelled:
            return
        conn = event.connection
        if conn.state is not State.PLAY or not getattr(conn, "play_joined", False):
            return
        pkt = event.packet
        player = conn.play.player

        if isinstance(pkt, SelectBundleItem):
            self._bundle_selected[(player, pkt.slot_id)] = pkt.selected_index
            return

        if isinstance(pkt, EditBook):
            inv = self.inventory.inventories.get(player)
            if inv is None or self._writable_book_id < 0:
                return
            slot = 45 if pkt.hand == 40 else (36 + pkt.hand if 0 <= pkt.hand < 9 else 36 + inv.selected)
            item = inv.slots[slot]
            if item is None or item.item_id != self._writable_book_id:
                return
            pages = tuple(p[:1024] for p in pkt.pages[:100])
            if pkt.title is not None and self._written_book_id >= 0:
                new_item = ItemStack(self._written_book_id, 1).with_written_book(
                    pkt.title[:32], player.username, pages, generation=0, resolved=True
                )
            else:
                new_item = item.with_writable_book_pages(pages)
            inv.slots[slot] = new_item
            inv.bump()
            await self.inventory.refresh_inventory(player)
            return

        if isinstance(pkt, Attack):
            kn = self._knot_by_id.get(pkt.entity_id)
            if kn is not None and kn.instance is player.instance:
                event.cancelled = True
                for ent, lk in tuple(self._leashes.items()):
                    if lk.holder is kn:
                        await self._release_leash(ent, drop_lead=(player.game_mode != 1))
                self._knots.pop((kn.instance, kn.pos), None)
                self._knot_by_id.pop(kn.entity_id, None)
                await self._sync_knot(kn, despawn=True)

    async def on_bundle_click(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active or not self._bundle_ids:
            return
        pkt = event.packet
        if not isinstance(pkt, ContainerClick) or pkt.window != 0:
            return
        player, inv = event.player, event.inventory
        if self.inventory.inventories.get(player) is not inv or self.inventory.menu_token(player) is not None:
            return
        if not (0 <= pkt.slot < 46) or pkt.mode != 0 or pkt.button not in (0, 1):
            return
        clicked = inv.slots[pkt.slot]
        cursor = inv.cursor
        clicked_bundle = clicked is not None and clicked.item_id in self._bundle_ids and clicked.count == 1
        cursor_bundle = cursor is not None and cursor.item_id in self._bundle_ids and cursor.count == 1
        if not (clicked_bundle or cursor_bundle):
            return

        if pkt.state != inv.state:
            event.handled = True
            await self.inventory.refresh_inventory(player)
            return

        changed = False
        if pkt.button == 0:
            if clicked_bundle and cursor is not None and cursor is not clicked:
                res = self._try_insert_into_bundle(clicked, cursor)
                if res is not None:
                    inv.slots[pkt.slot], inv.cursor = res
                    changed = True
            elif cursor_bundle and clicked is not None:
                res = self._try_insert_into_bundle(cursor, clicked)
                if res is not None:
                    inv.cursor, inv.slots[pkt.slot] = res
                    changed = True
        elif pkt.button == 1:
            if clicked_bundle and cursor is None:
                sel = self._bundle_selected.pop((player, pkt.slot), 0)
                res = self._try_extract_from_bundle(clicked, sel)
                if res is not None:
                    inv.slots[pkt.slot], inv.cursor = res
                    changed = True
            elif cursor_bundle and clicked is None:
                sel = self._bundle_selected.pop((player, pkt.slot), 0)
                res = self._try_extract_from_bundle(cursor, sel)
                if res is not None:
                    inv.cursor, inv.slots[pkt.slot] = res
                    changed = True

        if changed:
            event.handled = True
            inv.bump()
            await self.inventory.refresh_inventory(player)

    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, p = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return

        if isinstance(p, PlayerDigging) and p.status == 5 and player in self._scoping:
            event.handled = True
            self._scoping.discard(player)
            await self._send_to(player, EntityMetadata(player.entity_id, ((8, 0, 0),)))
            await self._broadcast_sound(player.instance, player.position, "minecraft:item.spyglass.stop_using", 7, 1.0, 1.0)
            if p.sequence >= 0:
                await self._send_to(player, BlockAck(p.sequence))
            return

        if isinstance(p, UseItem) and p.hand in (0, 1):
            slot = 45 if p.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is None:
                return

            if item.item_id == self._spyglass_id:
                event.handled = True
                self._scoping.add(player)
                await self._send_to(player, EntityMetadata(player.entity_id, ((8, 0, 1 | (2 if p.hand else 0)),)))
                await self._broadcast_sound(player.instance, player.position, "minecraft:item.spyglass.use", 7, 1.0, 1.0)
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id == self._goat_horn_id:
                event.handled = True
                now = self.clock()
                if now >= self._horn_cooldown.get(player, 0.0):
                    self._horn_cooldown[player] = now + 7.0
                    await self._send_to(player, SetCooldown("minecraft:goat_horn", 140))
                    inst_id = item.instrument
                    snd, rng_dist = ("minecraft:item.goat_horn.sound.0", 256.0)
                    if isinstance(inst_id, int) and 0 <= inst_id < len(self._instruments):
                        _, snd, rng_dist = self._instruments[inst_id]
                    elif isinstance(inst_id, str):
                        for key, s_ev, r_ev in self._instruments:
                            if key == inst_id or key == f"minecraft:{inst_id}":
                                snd, rng_dist = s_ev, r_ev
                                break
                    await self._broadcast_sound(player.instance, player.position, snd, 2, 16.0, 1.0, rng_dist)
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id in self._bundle_ids and item.bundle_contents:
                event.handled = True
                try:
                    contents = list(item.bundle_contents)
                    if inv.sneaking:
                        drops = tuple(contents)
                        new_bundle = item.with_bundle_contents(())
                    else:
                        drops = (contents.pop(0),)
                        new_bundle = item.with_bundle_contents(tuple(contents))
                    if self.items is not None and self.items._active:
                        ppos = (player.position[0], player.position[1] + 1.2, player.position[2])
                        for drop_st in drops:
                            await self.items.spawn(player.instance, drop_st, ppos, (0.0, 0.1, 0.0))
                    inv.slots[slot] = new_bundle
                    inv.bump()
                    await self.inventory.sync_player_slot(player, slot)
                    await self._broadcast_sound(player.instance, player.position, "minecraft:item.bundle.drop_contents", 7, 0.8, 1.0)
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id in (self._writable_book_id, self._written_book_id):
                event.handled = True
                await self._send_to(player, OpenBook(p.hand))
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id == self._map_id:
                event.handled = True
                try:
                    x, _, z = player.position
                    mid = self.allocate_map(player.instance, x, z) if self._filled_map_id >= 0 else None
                    if mid is not None:
                        filled = ItemStack(self._filled_map_id, 1).with_map_id(mid)
                        plan = copy_inventory(inv)
                        plan.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                        left = plan._merge(filled, range(36, 45), self.inventory.data)
                        if left is not None:
                            left = plan._merge(left, range(9, 36), self.inventory.data)
                        inv.slots[:] = plan.slots
                        inv.bump()
                        await self.inventory.refresh_inventory(player)
                        if left is not None and self.items is not None and self.items._active:
                            await self.items.spawn(player.instance, left, player.position)
                        await self.send_map_data(player, mid)
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id == self._filled_map_id and item.map_id is not None:
                event.handled = True
                await self.send_map_data(player, item.map_id)
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id == self._compass_id and item.lodestone_tracker is not None:
                event.handled = True
                target, _ = item.lodestone_tracker
                if target is not None:
                    dim, lpos = target
                    await player.send_message(f"Lodestone ({dim}): {lpos[0]}, {lpos[1]}, {lpos[2]}", color="aqua")
                else:
                    await player.send_message("Lodestone broken", color="gray")
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
                return

            if item.item_id == self._recovery_compass_id:
                event.handled = True
                last = self._last_death.get(player.uuid)
                if last is not None:
                    dim, dpos = last
                    await player.send_message(f"Last Death ({dim}): {dpos[0]}, {dpos[1]}, {dpos[2]}", color="dark_aqua")
                else:
                    await player.send_message("No recorded death location", color="gray")
                if p.sequence >= 0:
                    await self._send_to(player, BlockAck(p.sequence))
                return

        if isinstance(p, UseItemOn) and p.hand in (0, 1) and self.inventory.reachable(player, p.location):
            slot = 45 if p.hand else 36 + inv.selected
            item = inv.slots[slot]
            world = player.instance
            state = world.get_block(*p.location)
            block = self._interactions.block(state)
            bname = block.name

            # 1. Fence leash tie / knot untie
            if bname.endswith("_fence"):
                kn = self._knots.get((world, p.location))
                player_leashed = [ent for ent, lk in self._leashes.items() if lk.holder_kind == "player" and lk.holder is player and ent.instance is world]
                if player_leashed:
                    event.handled = True
                    try:
                        if kn is None:
                            kn = _LeashKnot(self.server.next_entity_id(), uuid_lib.uuid4(), world, p.location)
                            self._knots[(world, p.location)] = kn
                            self._knot_by_id[kn.entity_id] = kn
                            await self._sync_knot(kn)
                        for ent in player_leashed:
                            self._leashes[ent] = _LeashLink(ent, "knot", kn)
                            await self._broadcast_attach(ent, kn.entity_id)
                        await broadcast_block_sound(world, p.location, ("minecraft:entity.leash_knot.place", 7, 1.0, 1.0, 16.0))
                    finally:
                        if p.sequence >= 0:
                            await self._send_to(player, BlockAck(p.sequence))
                    return
                if kn is not None:
                    event.handled = True
                    try:
                        for ent, lk in tuple(self._leashes.items()):
                            if lk.holder is kn:
                                await self._release_leash(ent, drop_lead=(player.game_mode != 1))
                        self._knots.pop((world, p.location), None)
                        self._knot_by_id.pop(kn.entity_id, None)
                        await self._sync_knot(kn, despawn=True)
                        await broadcast_block_sound(world, p.location, ("minecraft:entity.leash_knot.break", 7, 1.0, 1.0, 16.0))
                    finally:
                        if p.sequence >= 0:
                            await self._send_to(player, BlockAck(p.sequence))
                    return

            if item is None:
                return

            # 2. Brush archaeology
            if item.item_id == self._brush_id and bname in ("suspicious_sand", "suspicious_gravel"):
                event.handled = True
                try:
                    is_sand = bname == "suspicious_sand"
                    key = (world, p.location)
                    br = self._brushes.get(key)
                    if br is None:
                        br = _BrushProgress(world, p.location, 0, is_sand, player)
                        self._brushes[key] = br
                    br.dusted += 1
                    self._brush_queue.set(key, self.clock() + 2.0)
                    snd = "minecraft:item.brush.brushing.sand" if is_sand else "minecraft:item.brush.brushing.gravel"
                    if br.dusted <= 3:
                        new_state = block.state(state, dusted=br.dusted)
                        if world.set_block(*p.location, new_state):
                            await broadcast_changes(world, {p.location: new_state}, previous={p.location: state})
                        await broadcast_block_sound(world, p.location, (snd, 7, 1.0, 1.0, 16.0))
                    else:
                        self._brushes.pop(key, None)
                        self._brush_queue.discard(key)
                        plain = self._interactions.by_name["sand" if is_sand else "gravel"].default
                        if world.set_block(*p.location, plain):
                            await broadcast_changes(world, {p.location: plain}, previous={p.location: state})
                        if self._arch_item_ids and self.items is not None and self.items._active:
                            loot = ItemStack(self.rng.choice(self._arch_item_ids), 1)
                            await self.items.spawn(world, loot, (p.location[0] + 0.5, p.location[1] + 1.0, p.location[2] + 0.5), (0.0, 0.1, 0.0))
                        if player.game_mode != 1:
                            worn = damage_stack(item, 1, self._brush_max, self._unbreaking, self.rng)
                            inv.slots[slot] = worn
                            inv.bump()
                            await self.inventory.sync_player_slot(player, slot)
                            await publish_equipment_damage(self.inventory, player, ((slot, worn is None, 48 if p.hand else 47),))
                        comp_snd = "minecraft:item.brush.brushing.sand.complete" if is_sand else "minecraft:item.brush.brushing.gravel.complete"
                        await broadcast_block_sound(world, p.location, (comp_snd, 7, 1.0, 1.0, 16.0))
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))
                return

            # 3. Lodestone Compass lock
            if item.item_id == self._compass_id and bname == "lodestone":
                event.handled = True
                try:
                    locked = item.with_count(1).with_lodestone_tracker(world.encoder.dimension, p.location, tracked=True)
                    if item.count == 1:
                        inv.slots[slot] = locked
                        inv.bump()
                        await self.inventory.sync_player_slot(player, slot)
                    else:
                        plan = copy_inventory(inv)
                        plan.slots[slot] = item.with_count(item.count - 1)
                        left = plan._merge(locked, range(9, 45), self.inventory.data)
                        inv.slots[:] = plan.slots
                        inv.bump()
                        await self.inventory.refresh_inventory(player)
                        if left is not None and self.items is not None and self.items._active:
                            await self.items.spawn(world, player.position, (left,))
                    await broadcast_block_sound(world, p.location, ("minecraft:item.lodestone_compass.lock", 7, 1.0, 1.0, 16.0))
                finally:
                    if p.sequence >= 0:
                        await self._send_to(player, BlockAck(p.sequence))
                return

    async def on_entity_interact(self, event: PlayerEntityInteractEvent) -> None:
        if event.cancelled or event.handled or not self._active:
            return
        player, ent, item = event.player, event.entity, event.item
        if item is None or self.entities is None or not self.entities.contains(ent) or ent.dead:
            return
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return

        slot = 45 if event.hand else 36 + inv.selected
        # 1. Name Tag
        if item.item_id == self._name_tag_id and item.custom_name and ent.kind.name not in ("ender_dragon", "armor_stand"):
            event.handled = True
            await self.set_custom_name(ent, item.custom_name, visible=False)
            if player.game_mode != 1:
                inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                inv.bump()
                await self.inventory.sync_player_slot(player, slot)
            return

        # 2. Lead
        if item.item_id == self._lead_id and ent.kind.name not in _UNLEASHABLE:
            event.handled = True
            existing = self._leashes.get(ent)
            if existing is not None:
                await self._release_leash(ent, drop_lead=(player.game_mode != 1))
                return
            if len(self._leashes) >= self.max_leashes:
                return
            self._leashes[ent] = _LeashLink(ent, "player", player)
            await self._broadcast_attach(ent, player.entity_id)
            if player.game_mode != 1:
                inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                inv.bump()
                await self.inventory.sync_player_slot(player, slot)
            self._ensure_leash_worker()
            return

    async def on_position(self, event: PlayerPositionEvent) -> None:
        player = event.player
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return
        now = self.clock()
        if now - self._map_send_at.get(player, 0.0) < 0.5:
            return
        for s in (36 + inv.selected, 45):
            st = inv.slots[s]
            if st is not None and st.item_id == self._filled_map_id and st.map_id in self._maps:
                self._map_send_at[player] = now
                await self.send_map_data(player, st.map_id)
                break

    async def on_inventory_change(self, event) -> None:
        if event.player in self._scoping:
            self._scoping.discard(event.player)
            await self._send_to(event.player, EntityMetadata(event.player.entity_id, ((8, 0, 0),)))

    async def on_view(self, event: PlayerViewEvent) -> None:
        player = event.player
        for kn in tuple(self._knots.values()):
            if kn.instance is player.instance:
                await self._sync_knot(kn)
        for ent, lk in tuple(self._leashes.items()):
            if ent.instance is player.instance:
                hid = lk.holder.entity_id
                await self._send_to(player, AttachEntity(ent.entity_id, hid))

    async def on_blocks(self, event: BlocksChangedEvent) -> None:
        world = event.instance
        for pos, _old, new in event.changes:
            kn = self._knots.get((world, pos))
            if kn is not None and not self._interactions.block(new).name.endswith("_fence"):
                for ent, lk in tuple(self._leashes.items()):
                    if lk.holder is kn:
                        await self._release_leash(ent, drop_lead=True)
                self._knots.pop((world, pos), None)
                self._knot_by_id.pop(kn.entity_id, None)
                await self._sync_knot(kn, despawn=True)

    async def on_entity_death(self, event: EntityDeathEvent) -> None:
        self._named.pop(event.entity, None)
        if event.entity in self._leashes:
            await self._release_leash(event.entity, drop_lead=True)

    async def on_player_death(self, event: PlayerDeathEvent) -> None:
        p = event.player
        pos = tuple(math.floor(v) for v in p.position)
        self._last_death[p.uuid] = (p.instance.encoder.dimension, pos)
        await self.on_player_leave(event)

    async def on_world_changed(self, event: PlayerWorldChangedEvent) -> None:
        await self.on_player_leave(event)

    async def on_player_leave(self, event) -> None:
        player = event.player
        self._scoping.discard(player)
        self._map_send_at.pop(player, None)
        self._horn_cooldown.pop(player, None)
        for k in tuple(k for k in self._bundle_selected if k[0] is player):
            self._bundle_selected.pop(k, None)
        for kn in self._knots.values():
            kn.viewers.discard(player)
        for ent, lk in tuple(self._leashes.items()):
            if lk.holder is player:
                await self._release_leash(ent, drop_lead=True)

    async def close(self) -> None:
        self._active = False
        await self._brush_queue.close()
        w = self._leash_worker
        if w is not None and w is not asyncio.current_task():
            w.cancel()
            try:
                await w
            except asyncio.CancelledError:
                pass
        for kn in tuple(self._knots.values()):
            await self._sync_knot(kn, despawn=True)
        self._clear()


__all__ = ["SpecialItemsModule"]
