"""Opt-in Decorative & Utility Blocks: Armor Stand, Painting, Flower Pot, Decorated Pot, Chiseled Bookshelf & Lectern."""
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
    BlockLootEvent,
    BlocksChangedEvent,
    InventoryPacketEvent,
    InventoryScreenEvent,
    PacketReceiveEvent,
    PlayerJoinEvent,
    PlayerLeaveEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..interaction_data import interaction_data
from ..protocol import nbt
from ..protocol.state import State
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import EntityEquipment, EntityMetadata, RemoveEntities, SpawnEntity
from ..protocol.packets.gameplay import (
    BlockAck,
    CloseContainer,
    CloseScreen,
    ContainerButtonClick,
    ContainerClick,
    ContainerContent,
    EntityInteract,
    ItemStack,
    OpenScreen,
    UseItemOn,
)
from ..protocol.packets.processing import WindowProperty
from ..protocol.packets.vitals import Attack
from ..world.redstone_diodes import container_signal
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import FACES, offset


ARMOR_STAND_TYPE = 5
PAINTING_TYPE = 93
LECTERN_MENU_ID = 17
_DATA_DIR = Path(__file__).parents[1] / "data"

_WALL_FACINGS = {
    2: ((0, 0, 1), (-1, 0, 0), 180),   # north wall -> faces north (-Z), support +Z, left -X
    3: ((0, 0, -1), (1, 0, 0), 0),     # south wall -> faces south (+Z), support -Z, left +X
    4: ((1, 0, 0), (0, 0, 1), 90),     # west wall -> faces west (-X), support +X, left +Z
    5: ((-1, 0, 0), (0, 0, -1), 270),  # east wall -> faces east (+X), support -X, left -Z
}

_BOOKSHELF_BOOK_NAMES = frozenset((
    "book",
    "writable_book",
    "written_book",
    "enchanted_book",
    "knowledge_book",
))


def _load_painting_variants():
    raw = json.loads((_DATA_DIR / "registries.json").read_bytes())["registries"]
    for entry in raw:
        if entry.get("id") == "minecraft:painting_variant":
            variants = []
            for idx, item in enumerate(entry["entries"]):
                val = item["value"]["value"]
                w = int(val["width"]["value"])
                h = int(val["height"]["value"])
                variants.append((idx, item["key"].removeprefix("minecraft:"), w, h))
            return tuple(variants)
    return ()


def _yaw_byte(deg: float) -> int:
    return int((deg % 360.0) * 256.0 / 360.0) & 255


def _book_total_pages(item: ItemStack) -> int:
    wb = item.written_book
    if wb is not None:
        return max(1, len(wb[2]))
    pages = item.writable_book_pages
    return max(1, len(pages))


def _lectern_signal(page: int, total_pages: int) -> int:
    if total_pages <= 1:
        return 15
    return math.floor(page / (total_pages - 1) * 14.0) + 1


@dataclass(slots=True)
class _ArmorStand:
    entity_id: int
    uuid: uuid_lib.UUID
    world: object
    x: float
    y: float
    z: float
    yaw: float
    slots: list = field(default_factory=lambda: [None] * 6)  # 0=main, 1=off, 2=boots, 3=legs, 4=chest, 5=head
    show_arms: bool = False
    small: bool = False
    no_base_plate: bool = False
    hits: int = 0
    last_hit: float = 0.0
    removed: bool = False


@dataclass(slots=True)
class _Painting:
    entity_id: int
    uuid: uuid_lib.UUID
    world: object
    anchor: tuple[int, int, int]
    face: int
    variant_idx: int
    width: int
    height: int
    x: float
    y: float
    z: float
    yaw: int
    removed: bool = False


@dataclass(slots=True)
class _LecternRecord:
    world: object
    pos: tuple[int, int, int]
    book: ItemStack
    page: int = 0
    total_pages: int = 1
    pulse_seq: int = 0


@dataclass(slots=True)
class _LecternSession:
    player: object
    window: int
    world: object
    pos: tuple[int, int, int]
    state_id: int = 0


class _PotStorage:
    __slots__ = ("owner", "world", "pos", "anchor", "block_name", "_slots", "max_slot_stack", "_pair", "_viewers", "revision")

    def __init__(self, owner, world, pos, item: ItemStack | None):
        self.owner = owner
        self.world = world
        self.pos = pos
        self.anchor = (world, *pos)
        self.block_name = "decorated_pot"
        self._slots = [item]
        self.max_slot_stack = 64
        self._pair = None
        self._viewers = ()
        self.revision = 0

    def accepts(self, stack: ItemStack) -> bool:
        cur = self._slots[0]
        return cur is None or cur.same_item(stack)

    def _apply_slots(self, changes):
        for slot, item in changes:
            if slot == 0:
                self._slots[0] = item
                if item is None:
                    self.owner._pots.pop((self.world, self.pos), None)
                else:
                    self.owner._pots[(self.world, self.pos)] = item
                self.revision += 1
                self.owner._notify_storage(self.world, self.pos)


class _BookshelfStorage:
    __slots__ = ("owner", "world", "pos", "anchor", "block_name", "_slots", "max_slot_stack", "_pair", "_viewers", "revision")

    def __init__(self, owner, world, pos, slots: list):
        self.owner = owner
        self.world = world
        self.pos = pos
        self.anchor = (world, *pos)
        self.block_name = "chiseled_bookshelf"
        self._slots = slots
        self.max_slot_stack = 1
        self._pair = None
        self._viewers = ()
        self.revision = 0

    def accepts(self, stack: ItemStack) -> bool:
        return stack.item_id in self.owner._bookshelf_items

    def _apply_slots(self, changes):
        changed = False
        last_touched = None
        for slot, item in changes:
            if 0 <= slot < 6:
                self._slots[slot] = item
                last_touched = slot + 1
                changed = True
        if changed:
            self.revision += 1
            if last_touched is not None:
                self.owner._bookshelf_last[(self.world, self.pos)] = last_touched
            self.owner._sync_bookshelf_state_sync(self.world, self.pos, self._slots)
            self.owner._notify_storage(self.world, self.pos)


class DecorBlocksModule:
    """Armor Stands, Paintings, Flower Pots, Decorated Pots, Chiseled Bookshelves & Lecterns."""

    def __init__(self, inventory, items=None, *, max_entities: int = 512, max_blocks: int = 2048, auto_tick: bool = True):
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self._items_explicit = items
        self.max_entities = max_entities
        self.max_blocks = max_blocks
        self.auto_tick = bool(auto_tick)
        self.server = None
        self._active = False
        self._gd = None
        self._idata = None
        self._stands: dict[int, _ArmorStand] = {}
        self._paintings: dict[int, _Painting] = {}
        self._pots: dict[tuple[object, tuple[int, int, int]], ItemStack] = {}
        self._bookshelves: dict[tuple[object, tuple[int, int, int]], list] = {}
        self._bookshelf_last: dict[tuple[object, tuple[int, int, int]], int] = {}
        self._lecterns: dict[tuple[object, tuple[int, int, int]], _LecternRecord] = {}
        self._lectern_sessions: dict[object, _LecternSession] = {}
        self._viewers: dict[tuple[object, int], set[object]] = {}
        self._pottable: dict[int, int] = {}
        self._potted_drops: dict[int, int] = {}
        self._bookshelf_items: frozenset[int] = frozenset()
        self._painting_variants = ()
        self._queue: DeadlineQueue | None = None
        self._pending_bookshelf_sync: set[tuple[object, tuple[int, int, int]]] = set()

    def setup(self, context):
        self.server = context.server
        self._gd = game_data()
        self._idata = interaction_data()
        self._active = True
        self._queue = DeadlineQueue(self._handle_due, capacity=self.max_blocks, fanout=4, auto=self.auto_tick, clock=time.monotonic)
        self._painting_variants = _load_painting_variants()

        # Map all potted_<plant> blocks cleanly.
        def _try_item(name: str) -> int | None:
            try:
                return self._gd.item_id(name)
            except ValueError:
                return None

        self._pottable.clear()
        self._potted_drops.clear()
        self._flower_pot_state = self._idata.by_name["flower_pot"].default
        for bname, bt in self._idata.by_name.items():
            if not bname.startswith("potted_"):
                continue
            plant = bname.removeprefix("potted_")
            item_id = _try_item(plant)
            if item_id is not None:
                self._pottable[item_id] = bt.default
                for st in range(bt.minimum, bt.maximum + 1):
                    self._potted_drops[st] = item_id

        self._bookshelf_items = frozenset(
            iid for n in _BOOKSHELF_BOOK_NAMES if (iid := _try_item(n)) is not None
        )
        self._armor_stand_item = _try_item("armor_stand")
        self._painting_item = _try_item("painting")
        self._elytra_item = _try_item("elytra")
        self._carved_pumpkin_item = _try_item("carved_pumpkin")
        self._writable_book_item = _try_item("writable_book")
        self._written_book_item = _try_item("written_book")

        context.provide("decor_blocks", self)
        self.server._decor_blocks = self
        context.add_cleanup(self._cleanup)
        context.add_cleanup(self.server.observe_instance_removals(self._remove_instance))
        context.add_async_cleanup(self.close)

        context.on(InventoryPacketEvent, self._on_inventory_packet, priority=-63)
        context.on(InventoryScreenEvent, self._on_screen)
        context.on(PacketReceiveEvent, self._on_packet_receive, priority=-51)
        context.on(BlocksChangedEvent, self._on_blocks_changed)
        context.on(BlockLootEvent, self._on_block_loot)
        context.on(PlayerJoinEvent, self._on_join)
        context.on(PlayerLeaveEvent, self._on_leave)
        context.on(PlayerViewEvent, self._on_view)
        context.on(PlayerWorldResetEvent, self._on_world_reset)

    def _remove_instance(self, world):
        for records in (self._pots, self._bookshelves, self._bookshelf_last, self._lecterns, self._viewers):
            for key in tuple(records):
                if key[0] is world:
                    del records[key]
        for entities in (self._paintings, self._stands):
            for eid, entity in tuple(entities.items()):
                if entity.world is world:
                    entity.removed = True
                    del entities[eid]
        for key in tuple(self._queue.pending):
            if key[0] is world:
                self._queue.discard(key)

    def _cleanup(self):
        self._active = False
        if getattr(self.server, "_decor_blocks", None) is self:
            delattr(self.server, "_decor_blocks")
        self._stands.clear()
        self._paintings.clear()
        self._pots.clear()
        self._bookshelves.clear()
        self._bookshelf_last.clear()
        self._lecterns.clear()
        for player, session in self._lectern_sessions.items():
            self.inventory.release_menu(player, self, session.window)
        self._lectern_sessions.clear()
        self._viewers.clear()
        self._pending_bookshelf_sync.clear()
        self.server = None

    async def close(self):
        self._active = False
        if self._queue is not None:
            await self._queue.close()

    def _items(self):
        return self._items_explicit or getattr(self.inventory, "_item_service", None)

    def _notify_storage(self, world, pos: tuple[int, int, int]):
        if (hoppers := getattr(self.inventory, "_hopper_service", None)) is not None:
            hoppers.storage_changed((world, *pos))
        redstone = getattr(self.server, "_redstone", None)
        if redstone is not None and redstone.diodes.has_comparators:
            redstone.diodes.source_changed(world, pos)

    def _emit_vibration(self, world, pos, freq: int, *, player=None):
        sculk = getattr(self.server, "_sculk_conduit", None)
        if sculk is not None and sculk._active:
            sculk.emit_vibration(world, pos, freq, player=player)

    async def _handle_due(self, key):
        world, pos = key
        if not self._active:
            return
        state = world.get_block(*pos)
        bt = self._idata.block(state)
        if bt.name == "lectern" and bt.properties(state).get("powered") is True:
            new_state = bt.state(state, powered=False)
            if new_state != state:
                world.set_block(*pos, new_state)
                await broadcast_changes(world, {pos: new_state}, previous={pos: state})
                redstone = getattr(self.server, "_redstone", None)
                if redstone is not None:
                    below = (pos[0], pos[1] - 1, pos[2])
                    redstone._neighbors(world, pos)
                    redstone._neighbors(world, below)
                    redstone._kick_wires()
                    if redstone.diodes.has_comparators:
                        redstone.diodes.source_changed(world, pos)

    # ------------------------------------------------------------------ Hopper / Comparator Hooks
    def analog_at(self, world, position: tuple[int, int, int], state: int, name: str):
        if name == "decorated_pot":
            item = self._pots.get((world, position))
            return container_signal((item,), 1, self._gd.item_stacks)
        if name == "chiseled_bookshelf":
            return self._bookshelf_last.get((world, position), 0)
        if name == "lectern":
            bt = self._idata.block(state)
            if not bt.properties(state).get("has_book"):
                return 0
            rec = self._lecterns.get((world, position))
            if rec is None:
                return None
            return _lectern_signal(rec.page, rec.total_pages)
        return None

    def hopper_storage(self, world, position: tuple[int, int, int], name: str, *, create: bool = False):
        key = (world, position)
        if name == "decorated_pot":
            item = self._pots.get(key)
            if item is None and not create:
                return None
            if item is None and len(self._pots) >= self.max_blocks:
                return None
            return _PotStorage(self, world, position, item)
        if name == "chiseled_bookshelf":
            slots = self._bookshelves.get(key)
            if slots is None:
                if not create or len(self._bookshelves) >= self.max_blocks:
                    return None
                slots = [None] * 6
                self._bookshelves[key] = slots
            return _BookshelfStorage(self, world, position, slots)
        return None

    def _sync_bookshelf_state_sync(self, world, pos: tuple[int, int, int], slots: list):
        state = world.get_block(*pos)
        bt = self._idata.block(state)
        if bt.name != "chiseled_bookshelf":
            return
        updates = {f"slot_{i}_occupied": slots[i] is not None for i in range(6)}
        new_state = bt.state(state, **updates)
        if new_state != state:
            world.set_block(*pos, new_state)
            self._pending_bookshelf_sync.add((world, pos))
            asyncio.create_task(self._flush_bookshelf_sync(world, pos, state, new_state))

    async def _flush_bookshelf_sync(self, world, pos, old_state, new_state):
        self._pending_bookshelf_sync.discard((world, pos))
        if self._active and self.server.instances.get(world.name) is world and world.get_block(*pos) == new_state:
            await broadcast_changes(world, {pos: new_state}, previous={pos: old_state})

    # ------------------------------------------------------------------ Entity Visibility Helpers
    def _stand_packets(self, stand: _ArmorStand):
        flags = (
            (0x01 if stand.small else 0)
            | (0x04 if stand.show_arms else 0)
            | (0x08 if stand.no_base_plate else 0)
        )
        pkts = [
            SpawnEntity(
                stand.entity_id, stand.uuid, ARMOR_STAND_TYPE,
                stand.x, stand.y, stand.z, _yaw_byte(stand.yaw), 0, head_yaw=_yaw_byte(stand.yaw),
            ),
            EntityMetadata(stand.entity_id, ((0, 0, 0), (15, 0, flags))),
        ]
        entries = tuple((slot, item) for slot, item in enumerate(stand.slots) if item is not None)
        if entries:
            pkts.append(EntityEquipment(stand.entity_id, entries))
        return pkts

    def _painting_packets(self, p: _Painting):
        return [
            SpawnEntity(
                p.entity_id, p.uuid, PAINTING_TYPE,
                p.x, p.y, p.z, _yaw_byte(p.yaw), 0, object_data=p.face,
            ),
            EntityMetadata(p.entity_id, ((8, 34, p.variant_idx),)),
        ]

    async def _sync_entity_to_world(self, world, eid: int, cx: int, cz: int, packets):
        for player in tuple(world.players):
            if player.connection.play_joined and not player.connection.closing and player.has_chunk(cx, cz):
                view = self._viewers.setdefault((world, eid), set())
                view.add(player)
                for pkt in packets:
                    await player.connection.send(pkt)

    async def _remove_entity_from_world(self, world, eid: int):
        viewers = self._viewers.pop((world, eid), ())
        for player in tuple(viewers):
            if player.connection.play_joined and not player.connection.closing:
                await player.connection.send(RemoveEntities((eid,)))

    async def _on_join(self, event):
        await self._sync_player_entities(event.player)

    async def _on_view(self, event):
        await self._sync_player_entities(event.player)

    async def _on_leave(self, event):
        player = event.player
        await self._close_lectern(player, send=False)
        for s in self._viewers.values():
            s.discard(player)

    async def _on_world_reset(self, event):
        player = event.player
        await self._close_lectern(player, send=False)
        for (_, _), s in tuple(self._viewers.items()):
            s.discard(player)

    async def _sync_player_entities(self, player):
        if not self._active or player.connection.closing or not player.connection.play_joined:
            return
        world = player.instance
        for eid, stand in tuple(self._stands.items()):
            if stand.world is not world or stand.removed:
                continue
            cx, cz = math.floor(stand.x) // 16, math.floor(stand.z) // 16
            key = (world, eid)
            view = self._viewers.setdefault(key, set())
            if player.has_chunk(cx, cz):
                if player not in view:
                    view.add(player)
                    for pkt in self._stand_packets(stand):
                        await player.connection.send(pkt)
            elif player in view:
                view.discard(player)
                await player.connection.send(RemoveEntities((eid,)))
        for eid, p in tuple(self._paintings.items()):
            if p.world is not world or p.removed:
                continue
            cx, cz = p.anchor[0] // 16, p.anchor[2] // 16
            key = (world, eid)
            view = self._viewers.setdefault(key, set())
            if player.has_chunk(cx, cz):
                if player not in view:
                    view.add(player)
                    for pkt in self._painting_packets(p):
                        await player.connection.send(pkt)
            elif player in view:
                view.discard(player)
                await player.connection.send(RemoveEntities((eid,)))

    # ------------------------------------------------------------------ Drops / Item Helper
    async def _give_or_drop(self, player, inv, item: ItemStack, pos):
        overflow = await self.inventory.give(player, item) if self.inventory.inventories.get(player) is inv else item
        if overflow is not None:
            await self._drop_stacks(player.instance, pos, (overflow,))
        return True

    async def _drop_stacks(self, world, pos, stacks):
        items_svc = self._items()
        if items_svc is None or not stacks:
            return
        x, y, z = pos
        for st in stacks:
            if st is None:
                continue
            try:
                await items_svc.spawn(world, st, (x + 0.5, y + 0.5, z + 0.5), (0.0, 0.15, 0.0))
            except Exception:
                pass

    # ------------------------------------------------------------------ Armor Stand & Painting Interaction
    def _stand_target_slot(self, item: ItemStack, hand: int) -> int:
        _, armor_slot, _, _, _ = self._gd.item_info(item.item_id)
        if armor_slot in (1, 2, 3, 4):
            return {1: 5, 2: 4, 3: 3, 4: 2}[armor_slot]
        if item.item_id == self._elytra_item:
            return 4
        if item.item_id == self._carved_pumpkin_item:
            return 5
        return 1 if hand == 1 else 0

    async def _on_packet_receive(self, event):
        if event.cancelled or not self._active:
            return
        conn = event.connection
        if conn.state is not State.PLAY or not getattr(conn, "play_joined", False):
            return
        player = conn.play.player
        pkt = event.packet

        if isinstance(pkt, ContainerButtonClick):
            session = self._lectern_sessions.get(player)
            if session is not None and pkt.window == session.window:
                event.cancelled = True
                await self._handle_lectern_button(player, session, pkt.button)
            return

        if isinstance(pkt, EntityInteract):
            stand = self._stands.get(pkt.entity_id)
            if stand is not None and stand.world is player.instance and not stand.removed:
                event.cancelled = True
                await self._interact_armor_stand(player, stand, pkt.hand)
            return

        if isinstance(pkt, Attack):
            stand = self._stands.get(pkt.entity_id)
            if stand is not None and stand.world is player.instance and not stand.removed:
                event.cancelled = True
                await self._attack_armor_stand(player, stand)
                return
            painting = self._paintings.get(pkt.entity_id)
            if painting is not None and painting.world is player.instance and not painting.removed:
                event.cancelled = True
                await self._break_painting(painting, drop=(player.game_mode != 1))

    async def _interact_armor_stand(self, player, stand: _ArmorStand, hand: int):
        inv = self.inventory.inventories.get(player)
        if inv is None or hand not in (0, 1) or not player.can_interact:
            return
        slot_idx = 36 + inv.selected if hand == 0 else 45
        held = inv.slots[slot_idx]
        if held is not None:
            target = self._stand_target_slot(held, hand)
            prev = stand.slots[target]
            if player.game_mode == 1:
                stand.slots[target] = held.with_count(1)
            else:
                if prev is not None and held.count > 1:
                    return
                stand.slots[target] = held.with_count(1)
                inv.slots[slot_idx] = prev if prev is not None else (held.with_count(held.count - 1) if held.count > 1 else None)
                inv.bump()
                await self.inventory.refresh_inventory(player)
            if target in (0, 1) and not stand.show_arms:
                stand.show_arms = True
            await self._broadcast_stand_state(stand, (target,))
            await self._broadcast_sound(stand.world, (stand.x, stand.y, stand.z), "minecraft:entity.armor_stand.place")
        else:
            for idx in (5, 4, 3, 2, 0, 1):
                if stand.slots[idx] is not None:
                    taken = stand.slots[idx]
                    stand.slots[idx] = None
                    if player.game_mode != 1:
                        inv.slots[slot_idx] = taken
                        inv.bump()
                        await self.inventory.refresh_inventory(player)
                    await self._broadcast_stand_state(stand, (idx,))
                    return

    async def _broadcast_stand_state(self, stand: _ArmorStand, updated_slots):
        flags = (
            (0x01 if stand.small else 0)
            | (0x04 if stand.show_arms else 0)
            | (0x08 if stand.no_base_plate else 0)
        )
        meta = EntityMetadata(stand.entity_id, ((15, 0, flags),))
        equip = EntityEquipment(stand.entity_id, tuple((s, stand.slots[s]) for s in updated_slots))
        for viewer in tuple(self._viewers.get((stand.world, stand.entity_id), ())):
            if viewer.connection.play_joined and not viewer.connection.closing:
                await viewer.connection.send(meta)
                await viewer.connection.send(equip)

    async def _attack_armor_stand(self, player, stand: _ArmorStand):
        if stand.removed:
            return
        now = time.monotonic()
        if player.game_mode == 1:
            await self._break_armor_stand(stand, drop=False)
            return
        if now - stand.last_hit > 0.5:
            stand.hits = 0
        stand.last_hit = now
        stand.hits += 1
        if stand.hits < 2:
            await self._broadcast_sound(stand.world, (stand.x, stand.y, stand.z), "minecraft:entity.armor_stand.hit")
            return
        await self._break_armor_stand(stand, drop=True)

    async def _break_armor_stand(self, stand: _ArmorStand, *, drop: bool):
        if stand.removed:
            return
        stand.removed = True
        self._stands.pop(stand.entity_id, None)
        await self._remove_entity_from_world(stand.world, stand.entity_id)
        await self._broadcast_sound(stand.world, (stand.x, stand.y, stand.z), "minecraft:entity.armor_stand.break")
        if drop:
            stacks = [s for s in stand.slots if s is not None]
            if self._armor_stand_item is not None:
                stacks.append(ItemStack(self._armor_stand_item, 1))
            await self._drop_stacks(stand.world, (stand.x - 0.5, stand.y, stand.z - 0.5), stacks)

    async def _break_painting(self, p: _Painting, *, drop: bool):
        if p.removed:
            return
        p.removed = True
        self._paintings.pop(p.entity_id, None)
        await self._remove_entity_from_world(p.world, p.entity_id)
        await self._broadcast_sound(p.world, (p.x, p.y, p.z), "minecraft:entity.painting.break")
        if drop and self._painting_item is not None:
            await self._drop_stacks(p.world, p.anchor, (ItemStack(self._painting_item, 1),))

    def _painting_fits(self, world, anchor: tuple[int, int, int], face: int, w: int, h: int) -> bool:
        support_off, right_off, _ = _WALL_FACINGS[face]
        ax, ay, az = anchor
        occupied = {p.anchor for p in self._paintings.values() if p.world is world and not p.removed}
        for du in range(w):
            for dv in range(h):
                fx = ax + right_off[0] * du
                fy = ay + dv
                fz = az + right_off[2] * du
                if world.get_block(fx, fy, fz) != 0 and not self._gd.replaceable(world.get_block(fx, fy, fz)):
                    return False
                if (fx, fy, fz) in occupied:
                    return False
                bx = fx + support_off[0]
                bz = fz + support_off[2]
                bstate = world.get_block(bx, fy, bz)
                if not self._gd.solid(bstate):
                    return False
        return True

    # ------------------------------------------------------------------ InventoryPacketEvent (UseItemOn + CloseContainer)
    async def _on_inventory_packet(self, event):
        if event.handled or not self._active:
            return
        player, inv, p = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return

        if isinstance(p, CloseContainer):
            session = self._lectern_sessions.get(player)
            if session is not None and p.window == session.window:
                event.handled = True
                await self._close_lectern(player, send=True)
            return

        if isinstance(p, ContainerClick):
            session = self._lectern_sessions.get(player)
            if session is not None and p.window == session.window:
                event.handled = True
                rec = self._lecterns.get((session.world, session.pos))
                if rec is not None and player.connection.play_joined and not player.connection.closing:
                    await player.connection.send(ContainerContent(session.state_id, (rec.book,), inv.cursor, session.window))
            return

        if not isinstance(p, UseItemOn):
            return
        if (p.sequence < 0 or p.hand not in (0, 1) or not 0 <= p.face < 6 or p.border_hit
                or not all(math.isfinite(v) and 0 <= v <= 1 for v in p.cursor)
                or not self.inventory.reachable(player, p.location)):
            return

        world = player.instance
        slot_idx = 36 + inv.selected if p.hand == 0 else 45
        item = inv.slots[slot_idx]
        pos = p.location
        state = world.get_block(*pos)
        block = self._idata.block(state)

        # 1. Lectern (when not sneaking with block item, or empty-hand interact)
        if block.name == "lectern":
            event.handled = True
            try:
                if player.can_interact:
                    await self._interact_lectern(player, inv, slot_idx, item, world, pos, state, block)
            finally:
                await player.connection.send(BlockAck(p.sequence))
            return

        # 2. Flower Pot & Potted Plants
        if block.name == "flower_pot":
            if item is not None and item.item_id in self._pottable:
                event.handled = True
                try:
                    if player.can_interact:
                        new_state = self._pottable[item.item_id]
                        world.set_block(*pos, new_state)
                        await broadcast_changes(world, {pos: new_state}, previous={pos: state})
                        await self._consume_one(player, inv, slot_idx, item)
                        self._emit_vibration(world, pos, 11, player=player)
                finally:
                    await player.connection.send(BlockAck(p.sequence))
            return

        if state in self._potted_drops:
            if not inv.sneaking:
                event.handled = True
                try:
                    if player.can_interact:
                        plant_id = self._potted_drops[state]
                        world.set_block(*pos, self._flower_pot_state)
                        await broadcast_changes(world, {pos: self._flower_pot_state}, previous={pos: state})
                        if player.game_mode != 1:
                            await self._give_or_drop(player, inv, ItemStack(plant_id, 1), pos)
                        self._emit_vibration(world, pos, 11, player=player)
                finally:
                    await player.connection.send(BlockAck(p.sequence))
            return

        # 3. Decorated Pot (single-stack insertion)
        if block.name == "decorated_pot" and not inv.sneaking and item is not None:
            event.handled = True
            try:
                if player.can_interact:
                    await self._interact_decorated_pot(player, inv, slot_idx, item, world, pos)
            finally:
                await player.connection.send(BlockAck(p.sequence))
            return

        # 4. Chiseled Bookshelf (front-face 6-slot insert / take)
        if block.name == "chiseled_bookshelf" and not inv.sneaking:
            props = block.properties(state)
            face_names = ("down", "up", "north", "south", "west", "east")
            if face_names[p.face] == props.get("facing"):
                event.handled = True
                try:
                    if player.can_interact:
                        await self._interact_bookshelf(player, inv, slot_idx, item, world, pos, state, block, p.face, p.cursor)
                finally:
                    await player.connection.send(BlockAck(p.sequence))
                return

        # 5. Armor Stand placement
        if item is not None and item.item_id == self._armor_stand_item:
            if len(self._stands) >= self.max_entities:
                return
            event.handled = True
            try:
                if player.can_interact:
                    dx, dy, dz = FACES[p.face]
                    target = pos if self._gd.replaceable(state) else (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                    cur_t = world.get_block(*target)
                    cur_up = world.get_block(target[0], target[1] + 1, target[2])
                    if (cur_t == 0 or self._gd.replaceable(cur_t)) and (cur_up == 0 or self._gd.replaceable(cur_up)):
                        yaw = round(((player.rotation[0] + 180.0) % 360.0) / 45.0) * 45.0
                        stand = _ArmorStand(
                            entity_id=self.server.next_entity_id(),
                            uuid=uuid_lib.uuid4(),
                            world=world,
                            x=target[0] + 0.5,
                            y=float(target[1]),
                            z=target[2] + 0.5,
                            yaw=yaw,
                        )
                        self._stands[stand.entity_id] = stand
                        await self._consume_one(player, inv, slot_idx, item)
                        await self._sync_entity_to_world(world, stand.entity_id, target[0] // 16, target[2] // 16, self._stand_packets(stand))
                        await self._broadcast_sound(world, (stand.x, stand.y, stand.z), "minecraft:entity.armor_stand.place")
                        self._emit_vibration(world, target, 13, player=player)
            finally:
                await player.connection.send(BlockAck(p.sequence))
            return

        # 6. Painting placement
        if item is not None and item.item_id == self._painting_item and p.face in _WALL_FACINGS:
            if len(self._paintings) >= self.max_entities or not self._painting_variants:
                return
            event.handled = True
            try:
                if player.can_interact:
                    dx, dy, dz = FACES[p.face]
                    anchor = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                    _, right_off, yaw = _WALL_FACINGS[p.face]
                    req_idx = item.painting_variant
                    chosen = None
                    if req_idx is not None and 0 <= req_idx < len(self._painting_variants):
                        cand = self._painting_variants[req_idx]
                        if self._painting_fits(world, anchor, p.face, cand[2], cand[3]):
                            chosen = cand
                    else:
                        fitting = [v for v in self._painting_variants if self._painting_fits(world, anchor, p.face, v[2], v[3])]
                        if fitting:
                            best_area = max(v[2] * v[3] for v in fitting)
                            chosen = random.choice([v for v in fitting if v[2] * v[3] == best_area])
                    if chosen is not None:
                        vidx, _, w, h = chosen
                        # Center entity pos along painting area
                        px = anchor[0] + 0.5 + right_off[0] * (w - 1) * 0.5
                        py = anchor[1] + 0.5 + (h - 1) * 0.5
                        pz = anchor[2] + 0.5 + right_off[2] * (w - 1) * 0.5
                        pt = _Painting(
                            entity_id=self.server.next_entity_id(),
                            uuid=uuid_lib.uuid4(),
                            world=world,
                            anchor=anchor,
                            face=p.face,
                            variant_idx=vidx,
                            width=w,
                            height=h,
                            x=px,
                            y=py,
                            z=pz,
                            yaw=yaw,
                        )
                        self._paintings[pt.entity_id] = pt
                        await self._consume_one(player, inv, slot_idx, item)
                        await self._sync_entity_to_world(world, pt.entity_id, anchor[0] // 16, anchor[2] // 16, self._painting_packets(pt))
                        await self._broadcast_sound(world, (px, py, pz), "minecraft:entity.painting.place")
                        self._emit_vibration(world, anchor, 13, player=player)
            finally:
                await player.connection.send(BlockAck(p.sequence))

    async def _consume_one(self, player, inv, slot_idx: int, item: ItemStack):
        if player.game_mode == 1:
            return
        inv.slots[slot_idx] = item.with_count(item.count - 1) if item.count > 1 else None
        inv.bump()
        await self.inventory.refresh_inventory(player)

    async def _interact_decorated_pot(self, player, inv, slot_idx: int, item: ItemStack, world, pos):
        key = (world, pos)
        cur = self._pots.get(key)
        max_stack = max(1, self._gd.item_stacks[item.item_id])
        if cur is None:
            if len(self._pots) >= self.max_blocks:
                return
            self._pots[key] = item.with_count(1)
        elif cur.same_item(item) and cur.count < max_stack:
            self._pots[key] = cur.with_count(cur.count + 1)
        else:
            await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:block.decorated_pot.insert_fail")
            return
        await self._consume_one(player, inv, slot_idx, item)
        await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:block.decorated_pot.insert")
        self._notify_storage(world, pos)
        self._emit_vibration(world, pos, 6, player=player)

    async def shatter(self, world, pos: tuple[int, int, int]):
        """Projectile smash helper for decorated_pot."""
        state = world.get_block(*pos)
        if self._idata.block(state).name != "decorated_pot":
            return False
        stored = self._pots.pop((world, pos), None)
        world.set_block(*pos, 0)
        await broadcast_changes(world, {pos: 0}, previous={pos: state})
        await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:block.decorated_pot.shatter")
        try:
            brick_id = self._gd.item_id("brick")
        except ValueError:
            brick_id = None
        drops = [stored] if stored is not None else []
        if brick_id is not None:
            drops.append(ItemStack(brick_id, 4))
        await self._drop_stacks(world, pos, drops)
        self._notify_storage(world, pos)
        return True

    async def _interact_bookshelf(self, player, inv, slot_idx: int, item: ItemStack | None, world, pos, state, block, face: int, cursor):
        cx, cy, cz = cursor
        if face == 2:      # north (-Z): viewer looks +Z, left is +X -> 1-cx
            u = 1.0 - cx
        elif face == 3:    # south (+Z)
            u = cx
        elif face == 4:    # west (-X)
            u = cz
        else:              # east (+X)
            u = 1.0 - cz
        row = 0 if cy >= 0.5 else 1
        col = max(0, min(2, int(u * 3.0)))
        bs_slot = row * 3 + col

        key = (world, pos)
        slots = self._bookshelves.get(key)
        if slots is None:
            if len(self._bookshelves) >= self.max_blocks:
                return
            slots = [None] * 6
            self._bookshelves[key] = slots

        existing = slots[bs_slot]
        if existing is not None:
            slots[bs_slot] = None
            if player.game_mode != 1:
                await self._give_or_drop(player, inv, existing, pos)
            self._bookshelf_last[key] = bs_slot + 1
            new_state = block.state(state, **{f"slot_{bs_slot}_occupied": False})
            if new_state != state:
                world.set_block(*pos, new_state)
                await broadcast_changes(world, {pos: new_state}, previous={pos: state})
            await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:block.chiseled_bookshelf.pickup")
            self._notify_storage(world, pos)
            self._emit_vibration(world, pos, 6, player=player)
        elif item is not None and item.item_id in self._bookshelf_items:
            slots[bs_slot] = item.with_count(1)
            await self._consume_one(player, inv, slot_idx, item)
            self._bookshelf_last[key] = bs_slot + 1
            new_state = block.state(state, **{f"slot_{bs_slot}_occupied": True})
            if new_state != state:
                world.set_block(*pos, new_state)
                await broadcast_changes(world, {pos: new_state}, previous={pos: state})
            await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:block.chiseled_bookshelf.insert")
            self._notify_storage(world, pos)
            self._emit_vibration(world, pos, 6, player=player)

    # ------------------------------------------------------------------ Lectern Interaction
    async def _interact_lectern(self, player, inv, slot_idx: int, item: ItemStack | None, world, pos, state, block):
        props = block.properties(state)
        has_book = bool(props.get("has_book"))
        key = (world, pos)
        if not has_book:
            if item is not None and item.item_id in (self._writable_book_item, self._written_book_item):
                if len(self._lecterns) >= self.max_blocks:
                    return
                book = item.with_count(1)
                self._lecterns[key] = _LecternRecord(world, pos, book, 0, _book_total_pages(book))
                await self._consume_one(player, inv, slot_idx, item)
                new_state = block.state(state, has_book=True)
                if new_state != state:
                    world.set_block(*pos, new_state)
                    await broadcast_changes(world, {pos: new_state}, previous={pos: state})
                await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:item.book.put")
                self._notify_storage(world, pos)
                self._emit_vibration(world, pos, 11, player=player)
            return

        rec = self._lecterns.get(key)
        if rec is None and self._written_book_item is not None:
            if len(self._lecterns) >= self.max_blocks:
                return
            rec = _LecternRecord(world, pos, ItemStack(self._written_book_item, 1), 0, 1)
            self._lecterns[key] = rec
        if rec is None:
            return
        await self._open_lectern(player, world, pos, rec)

    async def _on_screen(self, event: InventoryScreenEvent):
        if event.owner is not self and event.player in self._lectern_sessions:
            await self._close_lectern(event.player, send=True)

    async def _open_lectern(self, player, world, pos, rec: _LecternRecord):
        await self._close_lectern(player, send=True)
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return
        if not self._active or player.instance is not world or self._lecterns.get((world, pos)) is not rec:
            self.inventory.release_menu(player, self, window)
            return
        session = _LecternSession(player, window, world, pos, state_id=1)
        self._lectern_sessions[player] = session
        try:
            await player.connection.send(OpenScreen(window, LECTERN_MENU_ID, nbt.translated_component("container.lectern")))
            await player.connection.send(ContainerContent(session.state_id, (rec.book,), None, window))
            await player.connection.send(WindowProperty(window, 0, rec.page))
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await self._close_lectern(player, send=False)

    async def _close_lectern(self, player, *, send: bool):
        session = self._lectern_sessions.pop(player, None)
        if session is None:
            return
        self.inventory.release_menu(player, self, session.window)
        if send and player.connection.play_joined and not player.connection.closing:
            inv = self.inventory.inventories.get(player)
            await player.connection.send(CloseScreen(session.window))
            if inv is not None:
                await player.connection.send(ContainerContent(inv.state, tuple(inv.slots), inv.cursor))

    async def _handle_lectern_button(self, player, session: _LecternSession, button: int):
        world, pos = session.world, session.pos
        rec = self._lecterns.get((world, pos))
        if rec is None:
            await self._close_lectern(player, send=True)
            return
        if button == 3:
            # Take book
            inv = self.inventory.inventories.get(player)
            book = rec.book
            self._lecterns.pop((world, pos), None)
            if self._queue is not None:
                self._queue.discard((world, pos))
            state = world.get_block(*pos)
            bt = self._idata.block(state)
            if bt.name == "lectern":
                new_state = bt.state(state, has_book=False, powered=False)
                if new_state != state:
                    world.set_block(*pos, new_state)
                    await broadcast_changes(world, {pos: new_state}, previous={pos: state})
            for p, s in tuple(self._lectern_sessions.items()):
                if s.world is world and s.pos == pos:
                    await self._close_lectern(p, send=True)
            if inv is not None and player.game_mode != 1:
                await self._give_or_drop(player, inv, book, pos)
            self._notify_storage(world, pos)
            return

        if button == 1:
            new_page = max(0, rec.page - 1)
        elif button == 2:
            new_page = min(rec.total_pages - 1, rec.page + 1)
        elif button >= 100:
            new_page = min(rec.total_pages - 1, max(0, button - 100))
        else:
            return

        rec.page = new_page
        for s in tuple(self._lectern_sessions.values()):
            if s.world is world and s.pos == pos and s.player.connection.play_joined:
                await s.player.connection.send(WindowProperty(s.window, 0, new_page))
        await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:item.book.page_turn")

        # 2-tick (0.1s) redstone pulse on lectern
        state = world.get_block(*pos)
        bt = self._idata.block(state)
        if bt.name == "lectern":
            new_state = bt.state(state, powered=True)
            if new_state != state:
                world.set_block(*pos, new_state)
                await broadcast_changes(world, {pos: new_state}, previous={pos: state})
            redstone = getattr(self.server, "_redstone", None)
            if redstone is not None:
                redstone._neighbors(world, pos)
                redstone._neighbors(world, (pos[0], pos[1] - 1, pos[2]))
                redstone._kick_wires()
                if redstone.diodes.has_comparators:
                    redstone.diodes.source_changed(world, pos)
            rec.pulse_seq += 1
            if self._queue is not None:
                self._queue.set((world, pos), time.monotonic() + 0.1)

    # ------------------------------------------------------------------ Block Break / Loot Cleanup
    async def _on_block_loot(self, event):
        if event.cancelled or not self._active:
            return
        world = event.player.instance
        pos = event.position
        key = (world, pos)
        # Loot is prepared before commit. Only BlocksChangedEvent may clear storage.
        bname = self._idata.block(event.previous_state).name
        if bname == "decorated_pot" and key in self._pots:
            event.stacks = (*event.stacks, self._pots[key])
        elif bname == "chiseled_bookshelf" and key in self._bookshelves:
            slots = self._bookshelves[key]
            books = tuple(s for s in slots if s is not None)
            if books:
                event.stacks = (*event.stacks, *books)
        elif bname == "lectern" and key in self._lecterns:
            rec = self._lecterns[key]
            event.stacks = (*event.stacks, rec.book)

    async def _on_blocks_changed(self, event):
        if not self._active:
            return
        world = event.instance
        changed_positions = {pos for pos, _, _ in event.changes}
        for pos, old, new in event.changes:
            old_name = self._idata.block(old).name
            new_name = self._idata.block(new).name
            if old_name != new_name:
                key = (world, pos)
                if old_name == "decorated_pot":
                    self._pots.pop(key, None)
                elif old_name == "chiseled_bookshelf":
                    self._bookshelves.pop(key, None)
                    self._bookshelf_last.pop(key, None)
                elif old_name == "lectern":
                    self._lecterns.pop(key, None)
                    if self._queue is not None:
                        self._queue.discard((world, pos))
                    for p, s in tuple(self._lectern_sessions.items()):
                        if s.world is world and s.pos == pos:
                            await self._close_lectern(p, send=True)

        # Pop paintings whose supporting wall changed
        if self._paintings:
            for p in tuple(self._paintings.values()):
                if p.world is world and not p.removed:
                    support_off, right_off, _ = _WALL_FACINGS[p.face]
                    for du in range(p.width):
                        for dv in range(p.height):
                            fx = p.anchor[0] + right_off[0] * du
                            fy = p.anchor[1] + dv
                            fz = p.anchor[2] + right_off[2] * du
                            bx, bz = fx + support_off[0], fz + support_off[2]
                            if (fx, fy, fz) in changed_positions or (bx, fy, bz) in changed_positions:
                                if not self._painting_fits(world, p.anchor, p.face, p.width, p.height):
                                    await self._break_painting(p, drop=True)
                                    break
                        if p.removed:
                            break

    async def _broadcast_sound(self, world, pos, sound: str):
        await broadcast_block_sound(world, pos, (sound, 5, 1.0, 1.0, 16.0))
