"""Extensible workstation foundations: Campfire cooking, Anvil, Stonecutter, and custom stations."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import time
from typing import Callable, Iterable

from ..deadlines import DeadlineQueue
from ..events import (
    BlocksChangedEvent,
    InventoryChangeEvent,
    InventoryPacketEvent,
    InventoryScreenEvent,
    PacketReceiveEvent,
    PlayerDeathEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
)
from ..interaction_data import interaction_data
from ..protocol import nbt
from ..protocol.buffer import PacketWriter
from ..protocol.packets.gameplay import (
    BlockAck,
    CloseContainer,
    CloseScreen,
    ContainerButtonClick,
    ContainerClick,
    ContainerContent,
    ItemStack,
    NameItem,
    OpenScreen,
    UseItemOn,
)
from ..protocol.packets.processing import WindowProperty
from .inventory import InventoryClicks, prepare_drops, snapshot

ANVIL_MENU_ID = 8
GRINDSTONE_MENU_ID = 15
SMITHING_MENU_ID = 21
STONECUTTER_MENU_ID = 24

_ANVIL_BLOCKS = frozenset(("anvil", "chipped_anvil", "damaged_anvil"))
_CAMPFIRE_BLOCKS = frozenset(("campfire", "soul_campfire"))
_GRINDSTONE_BLOCK = "grindstone"
_SMITHING_BLOCK = "smithing_table"

_DEFAULT_CAMPFIRE_RECIPES: tuple[tuple[str, str], ...] = (
    ("beef", "cooked_beef"),
    ("porkchop", "cooked_porkchop"),
    ("chicken", "cooked_chicken"),
    ("mutton", "cooked_mutton"),
    ("rabbit", "cooked_rabbit"),
    ("cod", "cooked_cod"),
    ("salmon", "cooked_salmon"),
    ("potato", "baked_potato"),
    ("kelp", "dried_kelp"),
)

_DEFAULT_STONECUTTER_RECIPES: tuple[tuple[str, str, int], ...] = (
    ("stone", "stone_slab", 2),
    ("stone", "stone_stairs", 1),
    ("stone", "stone_bricks", 1),
    ("stone", "stone_brick_slab", 2),
    ("stone", "stone_brick_stairs", 1),
    ("stone", "stone_brick_wall", 1),
    ("stone", "chiseled_stone_bricks", 1),
    ("cobblestone", "cobblestone_slab", 2),
    ("cobblestone", "cobblestone_stairs", 1),
    ("cobblestone", "cobblestone_wall", 1),
    ("stone_bricks", "stone_brick_slab", 2),
    ("stone_bricks", "stone_brick_stairs", 1),
    ("stone_bricks", "stone_brick_wall", 1),
    ("stone_bricks", "chiseled_stone_bricks", 1),
    ("cobbled_deepslate", "cobbled_deepslate_slab", 2),
    ("cobbled_deepslate", "cobbled_deepslate_stairs", 1),
    ("cobbled_deepslate", "cobbled_deepslate_wall", 1),
    ("cobbled_deepslate", "polished_deepslate", 1),
    ("cobbled_deepslate", "deepslate_bricks", 1),
    ("cobbled_deepslate", "deepslate_tiles", 1),
    ("cobbled_deepslate", "chiseled_deepslate", 1),
    ("polished_deepslate", "polished_deepslate_slab", 2),
    ("polished_deepslate", "polished_deepslate_stairs", 1),
    ("polished_deepslate", "polished_deepslate_wall", 1),
    ("deepslate_bricks", "deepslate_brick_slab", 2),
    ("deepslate_bricks", "deepslate_brick_stairs", 1),
    ("deepslate_bricks", "deepslate_brick_wall", 1),
    ("deepslate_tiles", "deepslate_tile_slab", 2),
    ("deepslate_tiles", "deepslate_tile_stairs", 1),
    ("deepslate_tiles", "deepslate_tile_wall", 1),
    ("bricks", "brick_slab", 2),
    ("bricks", "brick_stairs", 1),
    ("bricks", "brick_wall", 1),
    ("sandstone", "sandstone_slab", 2),
    ("sandstone", "sandstone_stairs", 1),
    ("sandstone", "sandstone_wall", 1),
    ("sandstone", "cut_sandstone", 1),
    ("sandstone", "cut_sandstone_slab", 2),
    ("sandstone", "chiseled_sandstone", 1),
    ("red_sandstone", "red_sandstone_slab", 2),
    ("red_sandstone", "red_sandstone_stairs", 1),
    ("red_sandstone", "red_sandstone_wall", 1),
    ("red_sandstone", "cut_red_sandstone", 1),
    ("red_sandstone", "cut_red_sandstone_slab", 2),
    ("red_sandstone", "chiseled_red_sandstone", 1),
    ("quartz_block", "quartz_slab", 2),
    ("quartz_block", "quartz_stairs", 1),
    ("quartz_block", "chiseled_quartz_block", 1),
    ("quartz_block", "quartz_pillar", 1),
    ("blackstone", "blackstone_slab", 2),
    ("blackstone", "blackstone_stairs", 1),
    ("blackstone", "blackstone_wall", 1),
    ("blackstone", "polished_blackstone", 1),
    ("blackstone", "polished_blackstone_bricks", 1),
    ("polished_blackstone", "polished_blackstone_slab", 2),
    ("polished_blackstone", "polished_blackstone_stairs", 1),
    ("polished_blackstone", "polished_blackstone_wall", 1),
    ("polished_blackstone", "chiseled_polished_blackstone", 1),
    ("granite", "granite_slab", 2),
    ("granite", "granite_stairs", 1),
    ("granite", "granite_wall", 1),
    ("granite", "polished_granite", 1),
    ("polished_granite", "polished_granite_slab", 2),
    ("polished_granite", "polished_granite_stairs", 1),
    ("diorite", "diorite_slab", 2),
    ("diorite", "diorite_stairs", 1),
    ("diorite", "diorite_wall", 1),
    ("diorite", "polished_diorite", 1),
    ("polished_diorite", "polished_diorite_slab", 2),
    ("polished_diorite", "polished_diorite_stairs", 1),
    ("andesite", "andesite_slab", 2),
    ("andesite", "andesite_stairs", 1),
    ("andesite", "andesite_wall", 1),
    ("andesite", "polished_andesite", 1),
    ("polished_andesite", "polished_andesite_slab", 2),
    ("polished_andesite", "polished_andesite_stairs", 1),
    ("tuff", "tuff_slab", 2),
    ("tuff", "tuff_stairs", 1),
    ("tuff", "tuff_wall", 1),
    ("tuff", "polished_tuff", 1),
    ("tuff", "tuff_bricks", 1),
    ("tuff", "chiseled_tuff", 1),
    ("prismarine", "prismarine_slab", 2),
    ("prismarine", "prismarine_stairs", 1),
    ("prismarine", "prismarine_wall", 1),
    ("mud_bricks", "mud_brick_slab", 2),
    ("mud_bricks", "mud_brick_stairs", 1),
    ("mud_bricks", "mud_brick_wall", 1),
    ("end_stone_bricks", "end_stone_brick_slab", 2),
    ("end_stone_bricks", "end_stone_brick_stairs", 1),
    ("end_stone_bricks", "end_stone_brick_wall", 1),
    ("purpur_block", "purpur_slab", 2),
    ("purpur_block", "purpur_stairs", 1),
    ("purpur_block", "purpur_pillar", 1),
    ("copper_block", "cut_copper", 4),
    ("copper_block", "cut_copper_slab", 8),
    ("copper_block", "cut_copper_stairs", 4),
    ("cut_copper", "cut_copper_slab", 2),
    ("cut_copper", "cut_copper_stairs", 1),
)

_DEFAULT_SMITHING_RECIPES: tuple[tuple[str, str, str, str], ...] = (
    ("netherite_upgrade_smithing_template", "diamond_helmet", "netherite_ingot", "netherite_helmet"),
    ("netherite_upgrade_smithing_template", "diamond_chestplate", "netherite_ingot", "netherite_chestplate"),
    ("netherite_upgrade_smithing_template", "diamond_leggings", "netherite_ingot", "netherite_leggings"),
    ("netherite_upgrade_smithing_template", "diamond_boots", "netherite_ingot", "netherite_boots"),
    ("netherite_upgrade_smithing_template", "diamond_sword", "netherite_ingot", "netherite_sword"),
    ("netherite_upgrade_smithing_template", "diamond_pickaxe", "netherite_ingot", "netherite_pickaxe"),
    ("netherite_upgrade_smithing_template", "diamond_axe", "netherite_ingot", "netherite_axe"),
    ("netherite_upgrade_smithing_template", "diamond_shovel", "netherite_ingot", "netherite_shovel"),
    ("netherite_upgrade_smithing_template", "diamond_hoe", "netherite_ingot", "netherite_hoe"),
)


@dataclass(slots=True)
class CampfireItem:
    raw: ItemStack
    cooked: ItemStack
    due_at: float


@dataclass(slots=True, eq=False)
class _WorkstationSession:
    kind: str  # "anvil", "stonecutter", "grindstone", or "smithing"
    player: object
    inventory: object
    window: int
    instance: object
    position: tuple[int, int, int]
    slots: list
    rename_text: str = ""
    cost: int = 0
    xp_reward: int = 0
    used_second: bool = False
    selected: int = 0
    state: int = 0
    drag: int = -1
    drag_slots: int = 0
    closed: bool = False


class _WorkstationPlan(InventoryClicks):
    __slots__ = ("station_size", "output_slot", "slots", "cursor", "state", "drag", "drag_slots", "creative")

    def __init__(self, session: _WorkstationSession) -> None:
        self.station_size = len(session.slots)
        self.output_slot = self.station_size - 1
        inv = session.inventory
        self.creative = session.player.game_mode == 1 if hasattr(session, "player") else inv.creative
        self.slots = [*session.slots, *inv.slots[9:45], inv.slots[45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag = session.drag
        self.drag_slots = session.drag_slots

    def slot_range(self):
        return range(self.station_size + 36)

    def quick_move_targets(self, slot: int):
        if slot < self.station_size:
            return range(self.station_size + 35, self.station_size - 1, -1)
        return range(self.output_slot)

    def hotbar_slot(self, button: int) -> int:
        return self.station_size + 36 if button == 40 else self.station_size + 27 + button

    def capacity(self, slot: int, item: ItemStack, data) -> int:
        if slot == self.output_slot:
            return 0
        return data.item_stacks[item.item_id]

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF


class WorkstationsModule:
    """Extensible registry and baseline logic for Campfire, Anvil, Stonecutter & custom stations."""

    def __init__(
        self,
        inventory,
        *,
        items=None,
        experience=None,
        campfire_cook_seconds: float = 30.0,
        max_campfires: int = 256,
        max_screens: int = 256,
        auto_tick: bool = True,
        clock=time.monotonic,
        write_timeout: float = 0.25,
    ) -> None:
        if not math.isfinite(campfire_cook_seconds) or campfire_cook_seconds <= 0:
            raise ValueError("campfire_cook_seconds must be positive")
        if type(max_campfires) is not int or not 1 <= max_campfires <= 4096:
            raise ValueError("max_campfires must be 1..4096")
        if type(max_screens) is not int or not 1 <= max_screens <= 4096:
            raise ValueError("max_screens must be 1..4096")
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.items = items
        self.experience = experience
        self.campfire_cook_seconds = float(campfire_cook_seconds)
        self.max_campfires = max_campfires
        self.max_screens = max_screens
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.write_timeout = float(write_timeout)

        self._context = None
        self._active = False
        self._interactions = None
        self.queue = DeadlineQueue(
            self._on_campfire_deadline,
            capacity=max_campfires,
            fanout=4,
            auto=auto_tick,
            clock=clock,
        )
        self._campfires: dict[tuple[object, tuple[int, int, int]], list[CampfireItem]] = {}
        self._campfire_recipes: dict[int, int] = {}
        self._stonecutter_recipes: dict[int, list[tuple[int, int]]] = {}
        self._smithing_recipes: dict[tuple[int, int, int], int] = {}
        self._custom_handlers: dict[str, Callable] = {}
        self._sessions: dict[object, _WorkstationSession] = {}
        self._watchers: list = []
        self._curses: frozenset[int] = frozenset()
        self._book_id: int = 0
        self._enchanted_book_id: int = 0

    def setup(self, context) -> None:
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not context.server:
            raise ValueError("install matching PlayerInventoryModule first")
        self._context = context
        self._active = True
        self._interactions = interaction_data()
        reg = context.server.registries
        curses = []
        for cname in ("minecraft:binding_curse", "minecraft:vanishing_curse"):
            try:
                curses.append(reg.index_of("minecraft:enchantment", cname))
            except (KeyError, ValueError):
                pass
        self._curses = frozenset(curses)
        self._book_id = self.inventory.data.item_id("book")
        self._enchanted_book_id = self.inventory.data.item_id("enchanted_book")
        context.provide("workstations", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))

        if not self._campfire_recipes:
            for raw_name, cooked_name in _DEFAULT_CAMPFIRE_RECIPES:
                self._try_register_campfire(raw_name, cooked_name)
        if not self._stonecutter_recipes:
            for in_name, out_name, count in _DEFAULT_STONECUTTER_RECIPES:
                self._try_register_stonecutter(in_name, out_name, count)
        if not self._smithing_recipes:
            for tmpl, base, add, res in _DEFAULT_SMITHING_RECIPES:
                self._try_register_smithing(tmpl, base, add, res)

        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-50)
        context.on(PacketReceiveEvent, self.on_packet_receive, priority=-20)
        context.on(InventoryScreenEvent, self.on_screen)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(PlayerLeaveEvent, self.on_leave, priority=-10)
        context.on(PlayerWorldResetEvent, self.on_reset, priority=-50)
        context.on(PlayerDeathEvent, self.on_reset, priority=-50)
        context.on(BlocksChangedEvent, self.on_blocks)

    def _try_register_campfire(self, raw_name: str, cooked_name: str) -> None:
        try:
            self.register_campfire_recipe(raw_name, cooked_name)
        except ValueError:
            pass

    def _try_register_stonecutter(self, in_name: str, out_name: str, count: int) -> None:
        try:
            self.register_stonecutter_recipe(in_name, out_name, count)
        except ValueError:
            pass

    def _try_register_smithing(self, template_name: str, base_name: str, addition_name: str, result_name: str) -> None:
        try:
            self.register_smithing_recipe(template_name, base_name, addition_name, result_name)
        except ValueError:
            pass

    def register_campfire_recipe(self, raw_item_name: str, cooked_item_name: str) -> None:
        data = self.inventory.data
        raw_id = data.item_id(raw_item_name)
        cooked_id = data.item_id(cooked_item_name)
        self._campfire_recipes[raw_id] = cooked_id

    def register_stonecutter_recipe(self, input_item_name: str, output_item_name: str, count: int = 1) -> None:
        data = self.inventory.data
        in_id = data.item_id(input_item_name)
        out_id = data.item_id(output_item_name)
        if type(count) is not int or count < 1:
            raise ValueError("stonecutter output count must be >= 1")
        bucket = self._stonecutter_recipes.setdefault(in_id, [])
        entry = (out_id, count)
        if entry not in bucket:
            bucket.append(entry)

    def register_smithing_recipe(self, template_name: str, base_name: str, addition_name: str, result_name: str) -> None:
        data = self.inventory.data
        tid = data.item_id(template_name)
        bid = data.item_id(base_name)
        aid = data.item_id(addition_name)
        rid = data.item_id(result_name)
        self._smithing_recipes[(tid, bid, aid)] = rid

    def stonecutter_wire_bytes(self) -> bytes:
        """Encode Stonecutter SingleInputSet entries for 26.1 declare_recipes."""
        entries = [
            (in_id, out_id, count)
            for in_id, options in self._stonecutter_recipes.items()
            for out_id, count in options
        ]
        w = PacketWriter().write_varint(len(entries))
        for in_id, out_id, count in entries:
            w.write_varint(2).write_varint(in_id).write_varint(5).write_varint(out_id).write_varint(count).write_bytes(b"\x00\x00")
        return w.getvalue()

    def register_block_handler(self, block_names: str | Iterable[str], handler: Callable) -> None:
        names = (block_names,) if isinstance(block_names, str) else tuple(block_names)
        for name in names:
            self._custom_handlers[name.removeprefix("minecraft:")] = handler

    def campfire_items(self, instance, pos: tuple[int, int, int]) -> tuple[CampfireItem, ...]:
        return tuple(self._campfires.get((instance, pos), ()))

    def _clear(self) -> None:
        self._active = False
        self._unwatch()
        self._campfires.clear()
        self._sessions.clear()
        self._context = None

    def _watch(self) -> None:
        if self._sessions and not self._watchers and self._context is not None and not self._context._closed:
            events = self._context.server.events
            for kind, cb in ((PlayerPositionEvent, self.on_view), (PlayerViewEvent, self.on_view)):
                self._watchers.append(events.on(kind, cb))
        elif not self._sessions:
            self._unwatch()

    def _unwatch(self) -> None:
        for remove in self._watchers:
            remove()
        self._watchers.clear()

    def _live(self, player) -> bool:
        return (
            self._active
            and self._context is not None
            and not self._context._closed
            and self.inventory.inventories.get(player) is not None
            and player.game_mode in (0, 1, 2)
            and player.can_interact
        )

    def _valid_session(self, session: _WorkstationSession) -> bool:
        p = session.player
        if (
            session.closed
            or self._sessions.get(p) is not session
            or not self._live(p)
            or self.inventory.menu_token(p) != (self, session.window)
            or p.instance is not session.instance
            or not self.inventory.reachable(p, session.position)
        ):
            return False
        block_name = self._interactions.block(p.instance.get_block(*session.position)).name
        if session.kind == "anvil":
            return block_name in _ANVIL_BLOCKS
        if session.kind == "stonecutter":
            return block_name == "stonecutter"
        if session.kind == "grindstone":
            return block_name == _GRINDSTONE_BLOCK
        if session.kind == "smithing":
            return block_name == _SMITHING_BLOCK
        return False

    async def _send(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    # ------------------------------------------------------------------ Campfire
    async def _drop_items(self, instance, pos: tuple[int, int, int], stacks: tuple[ItemStack, ...]) -> None:
        if self.items is None or not self.items._active or not stacks:
            return
        if self._context is None or self._context.server.instances.get(instance.name) is not instance:
            return
        center = (pos[0] + 0.5, pos[1] + 0.7, pos[2] + 0.5)
        specs = tuple((stack, center, (0.0, 0.15, 0.0)) for stack in stacks)
        try:
            with self.items.reserve(instance, specs, pickup_delay=0.0) as batch:
                batch.commit()
                await batch.publish()
        except (MemoryError, RuntimeError, ValueError):
            pass

    async def _on_campfire_deadline(self, key: tuple[object, tuple[int, int, int]]) -> None:
        if not self._active:
            return
        entries = self._campfires.get(key)
        if not entries:
            self._campfires.pop(key, None)
            return
        now = self.clock()
        ready = [item for item in entries if item.due_at <= now + 1e-6]
        remaining = [item for item in entries if item.due_at > now + 1e-6]
        if remaining:
            self._campfires[key] = remaining
            self.queue.set(key, min(item.due_at for item in remaining))
        else:
            self._campfires.pop(key, None)
        if ready:
            instance, pos = key
            await self._drop_items(instance, pos, tuple(item.cooked for item in ready))

    async def _handle_campfire_interact(self, player, inv, instance, pos: tuple[int, int, int], state: int, packet: UseItemOn) -> bool:
        props = self._interactions.properties(state)
        if props.get("lit") is not True:
            return False
        hand_slot = 45 if packet.hand else 36 + inv.selected
        held = inv.slots[hand_slot]
        if held is None:
            return False
        cooked_id = self._campfire_recipes.get(held.item_id)
        if cooked_id is None:
            return False
        key = (instance, pos)
        entries = self._campfires.get(key)
        if entries is not None and len(entries) >= 4:
            return False
        if entries is None and len(self._campfires) >= self.max_campfires:
            return False

        due = self.clock() + self.campfire_cook_seconds
        self.queue.set(key, min([*(item.due_at for item in (entries or ())), due]))
        if entries is None:
            entries = self._campfires[key] = []
        entries.append(CampfireItem(ItemStack(held.item_id, 1), ItemStack(cooked_id, 1), due))

        if player.game_mode != 1:
            inv.slots[hand_slot] = held.with_count(held.count - 1) if held.count > 1 else None
            inv.bump()
            await self.inventory.refresh_inventory(player)
        return True

    # ------------------------------------------------------------------ Anvil & Stonecutter Calculations
    def _anvil_output(self, slot0: ItemStack | None, slot1: ItemStack | None, rename_text: str):
        if slot0 is None:
            return None, 0, False
        result = slot0
        cost = 0
        used_second = False
        data = self.inventory.data

        if slot1 is not None:
            max_dur = data.item_info(slot0.item_id)[0]
            if slot1.item_id == slot0.item_id and max_dur > 0 and slot0.damage > 0:
                rem0 = max_dur - slot0.damage
                rem1 = max_dur - slot1.damage
                new_rem = min(max_dur, rem0 + rem1 + (max_dur * 12) // 100)
                result = result.with_damage(max(0, max_dur - new_rem))
                cost += 2
                used_second = True
            elif slot1.stored_enchantments:
                merged = dict(result.enchantments)
                changed = False
                for ench_id, level in slot1.stored_enchantments:
                    cur = merged.get(ench_id, 0)
                    if cur == level and level < 5:
                        merged[ench_id] = level + 1
                        changed = True
                    elif level > cur:
                        merged[ench_id] = level
                        changed = True
                if changed:
                    result = result.with_enchantments(merged.items())
                    cost += 2
                    used_second = True

        clean_name = rename_text.strip()[:64]
        current_name = slot0.custom_name or ""
        if clean_name and clean_name != current_name:
            result = result.with_custom_name(clean_name)
            cost += 1

        if cost == 0:
            return None, 0, False
        return result, cost, used_second

    def _strip_curses(self, item: ItemStack) -> tuple[ItemStack, int]:
        kept_ench = []
        removed = 0
        for eid, lvl in item.enchantments:
            if eid in self._curses:
                kept_ench.append((eid, lvl))
            else:
                removed += lvl
        kept_stored = []
        for eid, lvl in item.stored_enchantments:
            if eid in self._curses:
                kept_stored.append((eid, lvl))
            else:
                removed += lvl
        if item.item_id == self._enchanted_book_id and not kept_stored and removed > 0:
            return ItemStack(self._book_id, 1), removed
        out = item.with_count(1)
        if item.enchantments:
            out = out.with_enchantments(kept_ench)
        if item.stored_enchantments:
            out = out.with_stored_enchantments(kept_stored)
        return out, removed

    def _grindstone_output(self, slot0: ItemStack | None, slot1: ItemStack | None) -> tuple[ItemStack | None, int]:
        if slot0 is None and slot1 is None:
            return None, 0
        data = self.inventory.data
        if slot0 is not None and slot1 is not None:
            max_dur = data.item_info(slot0.item_id)[0]
            if slot1.item_id != slot0.item_id or max_dur <= 0:
                return None, 0
            rem0 = max_dur - slot0.damage
            rem1 = max_dur - slot1.damage
            new_rem = min(max_dur, rem0 + rem1 + (max_dur * 5) // 100)
            out0, rem_a = self._strip_curses(slot0)
            out1, rem_b = self._strip_curses(slot1)
            merged_curses = dict(out0.enchantments)
            merged_curses.update(out1.enchantments)
            result = out0.with_damage(max(0, max_dur - new_rem))
            if merged_curses:
                result = result.with_enchantments(merged_curses.items())
            removed_total = rem_a + rem_b
            xp = max(1, removed_total * 2) if removed_total > 0 else 0
            return result, xp
        src = slot0 if slot0 is not None else slot1
        stripped, removed = self._strip_curses(src)
        if removed == 0:
            return None, 0
        return stripped, max(1, removed * 2)

    def _smithing_output(
        self, slot0: ItemStack | None, slot1: ItemStack | None, slot2: ItemStack | None
    ) -> ItemStack | None:
        if slot0 is None or slot1 is None or slot2 is None:
            return None
        out_id = self._smithing_recipes.get((slot0.item_id, slot1.item_id, slot2.item_id))
        if out_id is None:
            return None
        return ItemStack(out_id, 1, slot1.components)

    def _stonecutter_options(self, item: ItemStack | None) -> list[tuple[int, int]]:
        if item is None:
            return []
        return self._stonecutter_recipes.get(item.item_id, [])

    def _recompute_session(self, session: _WorkstationSession) -> None:
        if session.kind == "anvil":
            output, cost, used_second = self._anvil_output(
                session.slots[0], session.slots[1], session.rename_text
            )
            session.slots[2] = output
            session.cost = cost
            session.used_second = used_second
        elif session.kind == "grindstone":
            output, xp_reward = self._grindstone_output(session.slots[0], session.slots[1])
            session.slots[2] = output
            session.xp_reward = xp_reward
        elif session.kind == "smithing":
            session.slots[3] = self._smithing_output(session.slots[0], session.slots[1], session.slots[2])
        else:
            options = self._stonecutter_options(session.slots[0])
            if not options:
                session.selected = -1
                session.slots[1] = None
            else:
                if not 0 <= session.selected < len(options):
                    session.selected = 0
                out_id, count = options[session.selected]
                session.slots[1] = ItemStack(out_id, count)

    async def _sync_session(self, session: _WorkstationSession) -> None:
        if not self._valid_session(session):
            return
        self._recompute_session(session)
        inv = session.inventory
        session.state = (session.state + 1) & 0x7FFFFFFF
        wire_slots = (*session.slots, *inv.slots[9:45])
        if session.kind == "anvil":
            await self._send(session.player, WindowProperty(session.window, 0, session.cost))
        elif session.kind == "stonecutter":
            await self._send(session.player, WindowProperty(session.window, 0, session.selected))
        await self._send(
            session.player,
            ContainerContent(session.state, wire_slots, inv.cursor, session.window),
        )

    async def open_station(self, player, kind: str, position: tuple[int, int, int]) -> bool:
        station_meta = {
            "anvil": (3, ANVIL_MENU_ID, "Repair & Name"),
            "stonecutter": (2, STONECUTTER_MENU_ID, "Stonecutter"),
            "grindstone": (3, GRINDSTONE_MENU_ID, "Repair & Disenchant"),
            "smithing": (4, SMITHING_MENU_ID, "Upgrade Gear"),
        }
        meta = station_meta.get(kind)
        if meta is None:
            raise ValueError(f"unknown workstation kind: {kind}")
        if not self._live(player) or len(self._sessions) >= self.max_screens:
            return False
        await self.inventory.flush_returns(player)
        if self.inventory.pending_items(player):
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        slot_count, menu_type, title = meta
        session = _WorkstationSession(
            kind=kind,
            player=player,
            inventory=self.inventory.inventories[player],
            window=window,
            instance=player.instance,
            position=position,
            slots=[None] * slot_count,
            selected=-1 if kind == "stonecutter" else 0,
        )
        self._sessions[player] = session
        self._watch()
        sent = await self._send(player, OpenScreen(window, menu_type, nbt.text_component(title)))
        if not sent:
            await self.close_player(player, send=False)
            return False
        await self._sync_session(session)
        return self._valid_session(session)

    async def close_player(self, player, *, send: bool = True) -> None:
        session = self._sessions.pop(player, None)
        if session is None:
            return
        session.closed = True
        input_end = len(session.slots) - 1
        leftover = tuple(item for item in session.slots[:input_end] if item is not None)
        session.slots[:] = [None] * len(session.slots)
        self.inventory.release_menu(player, self, session.window)
        self._watch()
        if leftover:
            self.inventory.hold_returns(player, leftover)
        await self.inventory.flush_returns(player)
        inv = self.inventory.inventories.get(player)
        if inv is not None:
            if inv.cursor is not None:
                await self.inventory.return_cursor(player, inv, "inventory_close")
            if send and not player.connection.closing:
                await self._send(player, CloseScreen(session.window))
                await self.inventory.refresh_inventory(player)

    def _vitals_for(self, player):
        if self.experience is not None:
            return self.experience.vitals
        if self._context is not None:
            return self._context.server.service("vitals")
        return None

    async def _take_output(self, session: _WorkstationSession, packet: ContainerClick) -> bool:
        self._recompute_session(session)
        output = session.slots[len(session.slots) - 1]
        if output is None:
            return False
        player, inv = session.player, session.inventory
        creative = player.game_mode == 1

        if session.kind == "anvil":
            vitals = self._vitals_for(player)
            if not creative and vitals is not None and session.cost > 0:
                vstate = vitals.get(player)
                if vstate is not None and vstate.level < session.cost:
                    return False

        plan = _WorkstationPlan(session)
        drops: list[ItemStack] = []
        data = self.inventory.data

        if packet.mode == 0 and packet.button in (0, 1):
            cursor = plan.cursor
            if cursor is not None and (
                not output.same_item(cursor)
                or cursor.count + output.count > data.item_stacks[output.item_id]
            ):
                return False
            plan.cursor = (
                output.with_count(cursor.count + output.count) if cursor is not None else output
            )
            if session.kind == "anvil":
                plan.slots[0] = None
                if session.used_second and plan.slots[1] is not None:
                    plan.slots[1] = (
                        plan.slots[1].with_count(plan.slots[1].count - 1)
                        if plan.slots[1].count > 1
                        else None
                    )
            elif session.kind == "grindstone":
                plan.slots[0] = None
                plan.slots[1] = None
            elif session.kind == "smithing":
                for idx in range(3):
                    s_item = plan.slots[idx]
                    if s_item is not None:
                        plan.slots[idx] = s_item.with_count(s_item.count - 1) if s_item.count > 1 else None
            else:
                plan.slots[0] = (
                    plan.slots[0].with_count(plan.slots[0].count - 1)
                    if plan.slots[0].count > 1
                    else None
                )
            charges = 1
        elif packet.mode == 1:
            targets = range(plan.station_size, plan.station_size + 36)
            if session.kind == "anvil":
                rem = plan._merge(output, targets, data)
                if rem is not None:
                    return False
                plan.slots[0] = None
                if session.used_second and plan.slots[1] is not None:
                    plan.slots[1] = (
                        plan.slots[1].with_count(plan.slots[1].count - 1)
                        if plan.slots[1].count > 1
                        else None
                    )
                charges = 1
            elif session.kind == "grindstone":
                rem = plan._merge(output, targets, data)
                if rem is not None:
                    return False
                plan.slots[0] = None
                plan.slots[1] = None
                charges = 1
            elif session.kind == "smithing":
                rem = plan._merge(output, targets, data)
                if rem is not None:
                    return False
                for idx in range(3):
                    s_item = plan.slots[idx]
                    if s_item is not None:
                        plan.slots[idx] = s_item.with_count(s_item.count - 1) if s_item.count > 1 else None
                charges = 1
            else:
                in_stack = plan.slots[0]
                if in_stack is None:
                    return False
                charges = 0
                for _ in range(in_stack.count):
                    saved = list(plan.slots)
                    rem = plan._merge(output, targets, data)
                    if rem is not None:
                        plan.slots = saved
                        break
                    charges += 1
                if not charges:
                    return False
                left = in_stack.count - charges
                plan.slots[0] = in_stack.with_count(left) if left > 0 else None
        else:
            return False

        if session.kind == "anvil" and not creative and session.cost > 0:
            vitals = self._vitals_for(player)
            if vitals is not None:
                vstate = vitals.get(player)
                if vstate is not None:
                    if vstate.level < session.cost:
                        return False
                    await vitals.set_experience(
                        player,
                        vstate.progress,
                        level=vstate.level - session.cost,
                        total=vstate.experience,
                    )
            session.rename_text = ""

        xp_to_award = session.xp_reward if session.kind == "grindstone" else 0
        session.slots[:] = plan.slots[: plan.station_size]
        inv.slots[9:45] = plan.slots[plan.station_size : plan.station_size + 36]
        inv.slots[45] = plan.slots[plan.station_size + 36]
        inv.cursor = plan.cursor
        inv.bump()
        await self._sync_session(session)
        await self.inventory._notify_changes(player)
        if xp_to_award > 0 and self.experience is not None and self.experience._active:
            pos = (session.position[0] + 0.5, session.position[1] + 0.8, session.position[2] + 0.5)
            await self.experience.award(session.instance, xp_to_award, pos)
        return True

    async def _handle_click(self, session: _WorkstationSession, packet: ContainerClick) -> None:
        output_slot = len(session.slots) - 1
        if packet.slot == output_slot:
            ok = await self._take_output(session, packet)
            if not ok:
                await self._sync_session(session)
            return

        player, inv = session.player, session.inventory
        plan = _WorkstationPlan(session)
        drops: list[ItemStack] = []
        before = snapshot(inv)
        prev_in = tuple(session.slots[:output_slot])

        if not plan.click(packet.slot, packet.button, packet.mode, self.inventory.data, drops=drops):
            session.drag, session.drag_slots = plan.drag, plan.drag_slots
            return

        if drops:
            batch = await prepare_drops(player, inv, tuple(drops), "workstation_drop")
            if batch is None or not self._valid_session(session) or snapshot(inv) != before:
                await self._sync_session(session)
                return
            batch.commit()
            try:
                await self._commit_click(session, plan, prev_in)
            finally:
                await batch.publish()
        else:
            await self._commit_click(session, plan, prev_in)

    async def _commit_click(self, session: _WorkstationSession, plan: _WorkstationPlan, prev_in) -> None:
        inv = session.inventory
        session.slots[:] = plan.slots[: plan.station_size]
        session.drag, session.drag_slots = plan.drag, plan.drag_slots
        inv.slots[9:45] = plan.slots[plan.station_size : plan.station_size + 36]
        inv.slots[45] = plan.slots[plan.station_size + 36]
        inv.cursor = plan.cursor
        inv.bump()
        if session.kind == "stonecutter" and tuple(session.slots[:1]) != prev_in:
            session.selected = 0
        await self._sync_session(session)
        await self.inventory._notify_changes(session.player)

    # ------------------------------------------------------------------ Events
    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled:
            return
        player, inv, packet = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return
        session = self._sessions.get(player)
        menu = self.inventory.menu_token(player)

        if isinstance(packet, UseItemOn):
            if (
                inv.sneaking
                or not self._live(player)
                or not self.inventory.in_view(player, packet.location)
                or packet.sequence < 0
                or packet.hand not in (0, 1)
                or not 0 <= packet.face < 6
                or packet.border_hit
                or not all(math.isfinite(v) and 0 <= v <= 1 for v in packet.cursor)
            ):
                return
            state = player.instance.get_block(*packet.location)
            block_name = self._interactions.block(state).name

            custom = self._custom_handlers.get(block_name)
            if custom is not None:
                event.handled = True
                try:
                    res = custom(player, inv, player.instance, packet.location, state, packet)
                    if asyncio.iscoroutine(res):
                        await res
                finally:
                    await self._send(player, BlockAck(packet.sequence))
                return

            if block_name in _CAMPFIRE_BLOCKS:
                cooked = await self._handle_campfire_interact(
                    player, inv, player.instance, packet.location, state, packet
                )
                if cooked:
                    event.handled = True
                    await self._send(player, BlockAck(packet.sequence))
                return

            if block_name in _ANVIL_BLOCKS or block_name in ("stonecutter", _GRINDSTONE_BLOCK, _SMITHING_BLOCK):
                event.handled = True
                try:
                    if self.inventory.reachable(player, packet.location):
                        if block_name in _ANVIL_BLOCKS:
                            kind = "anvil"
                        elif block_name == _GRINDSTONE_BLOCK:
                            kind = "grindstone"
                        elif block_name == _SMITHING_BLOCK:
                            kind = "smithing"
                        else:
                            kind = "stonecutter"
                        await self.open_station(player, kind, packet.location)
                finally:
                    await self._send(player, BlockAck(packet.sequence))
                return
            return

        if not isinstance(packet, (ContainerClick, CloseContainer)):
            return
        if menu is not None and menu[0] is not self:
            return
        if session is None:
            return
        event.handled = True
        if not self._valid_session(session):
            await self.close_player(player)
            return
        if isinstance(packet, CloseContainer):
            if packet.window == session.window:
                await self.close_player(player)
        elif isinstance(packet, ContainerClick) and packet.window == session.window:
            await self._handle_click(session, packet)

    async def on_packet_receive(self, event: PacketReceiveEvent) -> None:
        if event.cancelled or not self._active:
            return
        packet = event.packet
        if not isinstance(packet, (NameItem, ContainerButtonClick)):
            return
        conn = event.connection
        if not conn.play_joined or conn.play is None:
            return
        player = conn.play.player
        session = self._sessions.get(player)
        if session is None:
            return
        if not self._valid_session(session):
            await self.close_player(player)
            return
        if isinstance(packet, NameItem) and session.kind == "anvil":
            session.rename_text = packet.name[:64]
            await self._sync_session(session)
        elif isinstance(packet, ContainerButtonClick) and session.kind == "stonecutter":
            if packet.window == session.window:
                options = self._stonecutter_options(session.slots[0])
                if 0 <= packet.button < len(options):
                    session.selected = packet.button
                    await self._sync_session(session)

    async def on_screen(self, event: InventoryScreenEvent) -> None:
        if event.owner is not self:
            await self.close_player(event.player)

    async def on_inventory_change(self, event: InventoryChangeEvent) -> None:
        session = self._sessions.get(event.player)
        if session is not None and self._valid_session(session):
            await self._sync_session(session)

    async def on_reset(self, event) -> None:
        await self.close_player(event.player)

    async def on_leave(self, event: PlayerLeaveEvent) -> None:
        await self.close_player(event.player, send=False)

    async def on_view(self, event) -> None:
        session = self._sessions.get(event.player)
        if session is not None and not self._valid_session(session):
            await self.close_player(event.player)

    async def on_blocks(self, event: BlocksChangedEvent) -> None:
        changed = {pos for pos, _, _ in event.changes}
        for session in tuple(self._sessions.values()):
            if session.instance is event.instance and session.position in changed:
                if not self._valid_session(session):
                    await self.close_player(session.player)

        for pos, _old, new in event.changes:
            key = (event.instance, pos)
            if key not in self._campfires:
                continue
            block = self._interactions.block(new)
            still_lit = block.name in _CAMPFIRE_BLOCKS and block.properties(new).get("lit") is True
            if not still_lit:
                self.queue.discard(key)
                entries = self._campfires.pop(key, ())
                if entries:
                    await self._drop_items(event.instance, pos, tuple(item.raw for item in entries))

    async def close(self) -> None:
        self._active = False
        self._unwatch()
        await self.queue.close()
        for player in tuple(self._sessions):
            await self.close_player(player, send=False)
        self._campfires.clear()
        self._sessions.clear()
