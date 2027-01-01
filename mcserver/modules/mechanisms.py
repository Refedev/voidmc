"""Redstone & interactive mechanisms: Dispenser, Dropper, Crafter, Observer, Copper Bulb, Target, Daylight Detector, Tripwire, Detector Rail, Bell, Note Block, Composter, Jukebox, Respawn Anchor & Rails."""
from __future__ import annotations

import array
import asyncio
from dataclasses import dataclass, field
import math
from pathlib import Path
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (
    BlocksChangedEvent,
    InstanceTimeEvent,
    InventoryChangeEvent,
    InventoryPacketEvent,
    InventoryScreenEvent,
    PlayerDeathEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerRespawnEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
    WeatherChangedEvent,
    WorldArrival,
)
from ..interaction_data import interaction_data
from ..protocol import nbt
from ..protocol.packets.block_events import BlockAction
from ..protocol.packets.gameplay import (
    BlockAck,
    BlockUpdate,
    CloseContainer,
    CloseScreen,
    ContainerClick,
    ContainerContent,
    ItemStack,
    LevelEvent,
    OpenScreen,
    PlayerDigging,
    UseItemOn,
)
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.play import GameEvent, SystemChat
from ..world.sleep import look_at_bed, sleep_rules
from ..protocol.packets.processing import WindowProperty
from ..protocol.packets.protocol_extra import SetSlotState
from ..world.crops import crop_rules
from ..world.durability import damage_stack
from ..world.recipes import recipe_data
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import DIRECTION, FACES, offset
from .inventory import InventoryClicks, fill_inventory, prepare_drops, snapshot
from .item_damage import publish_equipment_damage
from ..statistics import award_stat

DISPENSER_MENU_ID = 6
CRAFTER_MENU_ID = 7

_COPPER_BULBS = frozenset((
    "copper_bulb",
    "exposed_copper_bulb",
    "weathered_copper_bulb",
    "oxidized_copper_bulb",
    "waxed_copper_bulb",
    "waxed_exposed_copper_bulb",
    "waxed_weathered_copper_bulb",
    "waxed_oxidized_copper_bulb",
))

_MOB_BUCKETS: dict[str, str] = {
    "cod_bucket": "cod",
    "salmon_bucket": "salmon",
    "tropical_fish_bucket": "tropical_fish",
    "pufferfish_bucket": "pufferfish",
    "tadpole_bucket": "tadpole",
    "axolotl_bucket": "axolotl",
}

_FURNACE_NAMES = frozenset(("furnace", "blast_furnace", "smoker"))
_RECEIVER_BLOCKS = (
    "dispenser",
    "dropper",
    "crafter",
    "note_block",
    "powered_rail",
    "activator_rail",
    "bell",
    *_COPPER_BULBS,
)

_NOTE_INSTRUMENTS = {
    "oak_planks": "bass", "spruce_planks": "bass", "birch_planks": "bass",
    "jungle_planks": "bass", "acacia_planks": "bass", "dark_oak_planks": "bass",
    "crimson_planks": "bass", "warped_planks": "bass", "mangrove_planks": "bass",
    "cherry_planks": "bass", "pale_oak_planks": "bass", "bamboo_planks": "bass",
    "oak_log": "bass", "chest": "bass", "trapped_chest": "bass", "crafting_table": "bass",
    "note_block": "bass", "jukebox": "bass", "lectern": "bass", "composter": "bass",
    "barrel": "bass", "bookshelf": "bass", "chiseled_bookshelf": "bass",
    "sand": "snare", "red_sand": "snare", "gravel": "snare", "concrete_powder": "snare",
    "suspicious_sand": "snare", "suspicious_gravel": "snare",
    "glass": "hat", "tinted_glass": "hat", "sea_lantern": "hat", "beacon": "hat",
    "stone": "basedrum", "cobblestone": "basedrum", "mossy_cobblestone": "basedrum",
    "obsidian": "basedrum", "crying_obsidian": "basedrum", "netherrack": "basedrum",
    "bedrock": "basedrum", "deepslate": "basedrum", "cobbled_deepslate": "basedrum",
    "blackstone": "basedrum", "basalt": "basedrum", "end_stone": "basedrum",
    "prismarine": "basedrum", "quartz_block": "basedrum", "terracotta": "basedrum",
    "gold_block": "bell",
    "clay": "flute", "packed_ice": "chime", "white_wool": "guitar",
    "bone_block": "xylophone", "iron_block": "iron_xylophone",
    "soul_sand": "cow_bell", "soul_soil": "cow_bell",
    "pumpkin": "didgeridoo", "emerald_block": "bit", "hay_block": "banjo", "glowstone": "pling",
}

_HEAD_INSTRUMENTS = {
    "skeleton_skull": "skeleton",
    "skeleton_wall_skull": "skeleton",
    "wither_skeleton_skull": "wither_skeleton",
    "wither_skeleton_wall_skull": "wither_skeleton",
    "zombie_head": "zombie",
    "zombie_wall_head": "zombie",
    "creeper_head": "creeper",
    "creeper_wall_head": "creeper",
    "dragon_head": "dragon",
    "dragon_wall_head": "dragon",
    "piglin_head": "piglin",
    "piglin_wall_head": "piglin",
}

_TRUMPET_INSTRUMENTS = {
    "copper_block": "trumpet",
    "exposed_copper": "trumpet_exposed",
    "weathered_copper": "trumpet_weathered",
    "oxidized_copper": "trumpet_oxidized",
}

_COMPOST_CHANCES = {
    "beetroot_seeds": 0.3, "melon_seeds": 0.3, "pumpkin_seeds": 0.3, "wheat_seeds": 0.3,
    "torchflower_seeds": 0.3, "pitcher_pod": 0.3, "sweet_berries": 0.3, "glow_berries": 0.3,
    "short_grass": 0.3, "fern": 0.5, "kelp": 0.3, "dried_kelp": 0.3, "seagrass": 0.3,
    "oak_sapling": 0.3, "spruce_sapling": 0.3, "birch_sapling": 0.3, "jungle_sapling": 0.3,
    "acacia_sapling": 0.3, "dark_oak_sapling": 0.3, "cherry_sapling": 0.3, "mangrove_propagule": 0.3,
    "pale_oak_sapling": 0.3,
    "oak_leaves": 0.3, "spruce_leaves": 0.3, "birch_leaves": 0.3, "jungle_leaves": 0.3,
    "acacia_leaves": 0.3, "dark_oak_leaves": 0.3, "cherry_leaves": 0.3, "azalea_leaves": 0.3,
    "sugar_cane": 0.5, "cactus": 0.5, "vine": 0.5, "tall_grass": 0.5, "large_fern": 0.5,
    "dried_kelp_block": 0.5, "melon_slice": 0.5,
    "apple": 0.65, "beetroot": 0.65, "carrot": 0.65, "potato": 0.65, "wheat": 0.65,
    "pumpkin": 0.65, "carved_pumpkin": 0.65, "melon": 0.65, "moss_block": 0.65,
    "lily_pad": 0.65, "red_mushroom": 0.65, "brown_mushroom": 0.65, "cocoa_beans": 0.65,
    "dandelion": 0.65, "poppy": 0.65, "blue_orchid": 0.65, "allium": 0.65,
    "azure_bluet": 0.65, "oxeye_daisy": 0.65, "cornflower": 0.65, "lily_of_the_valley": 0.65,
    "sunflower": 0.65, "lilac": 0.65, "rose_bush": 0.65, "peony": 0.65,
    "baked_potato": 0.85, "bread": 0.85, "cookie": 0.85, "hay_block": 0.85,
    "flowering_azalea": 0.85, "nether_wart_block": 0.85, "warped_wart_block": 0.85,
    "cake": 1.0, "pumpkin_pie": 1.0,
}

_CARDINAL_DIRS = ("north", "south", "east", "west")


class _DeviceStorage:
    """Lightweight hopper/dropper/crafter container adapter backed by MechanismsModule slots."""

    __slots__ = ("owner", "world", "pos", "block_name", "_slots", "anchor", "revision")

    def __init__(self, owner: "MechanismsModule", world, pos: tuple[int, int, int], block_name: str, slots: list) -> None:
        self.owner = owner
        self.world = world
        self.pos = pos
        self.block_name = block_name
        self._slots = slots
        self.anchor = (world, *pos)
        self.revision = 0

    def input_slots(self):
        if self.block_name != "crafter":
            return range(9)
        disabled = self.owner._crafter_mask(self.world, self.pos)
        enabled = [i for i in range(9) if not disabled[i]]
        if not enabled:
            return ()
        return sorted(enabled, key=lambda i: (1, self._slots[i].count, i) if self._slots[i] is not None else (0, 0, i))

    def _apply_slots(self, changes) -> None:
        updated = False
        for slot, item in changes:
            self._slots[slot] = item
            updated = True
        if updated:
            self.revision += 1
            self.owner._notify_storage_change(self.world, self.pos)


class _JukeboxStorage:
    """Hopper adapter for inserting/extracting a single music disc in a jukebox."""

    __slots__ = ("owner", "world", "pos", "block_name", "_slots", "anchor", "revision", "max_slot_stack")

    def __init__(self, owner: "MechanismsModule", world, pos: tuple[int, int, int]) -> None:
        self.owner = owner
        self.world = world
        self.pos = pos
        self.block_name = "jukebox"
        self._slots: list = [owner._jukeboxes.get((world, pos))]
        self.anchor = (world, *pos)
        self.revision = 0
        self.max_slot_stack = 1

    def accepts(self, stack: ItemStack) -> bool:
        return stack.item_id in self.owner._disc_ids and self._slots[0] is None

    def input_slots_for_face(self, face: int):
        return (0,)

    def _apply_slots(self, changes) -> None:
        if not changes:
            return
        _, item = changes[-1]
        key = (self.world, self.pos)
        st = self.world.get_block(*self.pos)
        blk = self.owner._interactions.block(st)
        if blk.name != "jukebox":
            return
        if item is not None:
            disc = item.with_count(1)
            self._slots[0] = disc
            self.owner._jukeboxes[key] = disc
            new_st = blk.state(st, has_record=True)
            if new_st != st:
                self.world.set_blocks(((*self.pos, new_st, False),), expected={self.pos: st})
            self.owner._schedule("jukebox_play", self.world, self.pos, 0.0)
        else:
            self._slots[0] = None
            self.owner._jukeboxes.pop(key, None)
            new_st = blk.state(st, has_record=False)
            if new_st != st:
                self.world.set_blocks(((*self.pos, new_st, False),), expected={self.pos: st})
            self.owner._schedule("jukebox_stop", self.world, self.pos, 0.0)
        self.revision += 1
        self.owner._notify_storage_change(self.world, self.pos)


class _ComposterStorage:
    """Hopper adapter: top face accepts compostables; bottom pull extracts bone_meal at level 8."""

    __slots__ = ("owner", "world", "pos", "block_name", "_slots", "anchor", "revision")

    def __init__(self, owner: "MechanismsModule", world, pos: tuple[int, int, int]) -> None:
        self.owner = owner
        self.world = world
        self.pos = pos
        self.block_name = "composter"
        self.anchor = (world, *pos)
        self.revision = 0
        lvl = self._level()
        bm = owner._bonemeal_id
        self._slots: list = [ItemStack(bm, 1) if (lvl == 8 and bm >= 0) else None]

    def _level(self) -> int:
        st = self.world.get_block(*self.pos)
        blk = self.owner._interactions.block(st)
        return blk.properties(st).get("level", 0) if blk.name == "composter" else 0

    def accepts(self, stack: ItemStack) -> bool:
        return self._level() < 7 and self._slots[0] is None and self.owner._compost_chance(stack) is not None

    def input_slots_for_face(self, face: int):
        # Hoppers pointing downward from above enter face=1 (TOP) of composter
        return (0,) if face == 1 and self._level() < 7 else ()

    def _apply_slots(self, changes) -> None:
        if not changes:
            return
        _, item = changes[-1]
        st = self.world.get_block(*self.pos)
        blk = self.owner._interactions.block(st)
        if blk.name != "composter":
            return
        lvl = blk.properties(st).get("level", 0)
        if item is not None:
            self._slots[0] = None
            chance = self.owner._compost_chance(item)
            if chance is None or lvl >= 7:
                return
            if self.owner.rng.random() < chance:
                new_lvl = lvl + 1
                new_st = blk.state(st, level=new_lvl)
                self.world.set_blocks(((*self.pos, new_st, False),), expected={self.pos: st})
                self.owner._schedule("compost_fill_ok", self.world, self.pos, 0.0)
                if new_lvl == 7:
                    self.owner._schedule("compost_ready", self.world, self.pos, 0.5)
            else:
                self.owner._schedule("compost_fill_miss", self.world, self.pos, 0.0)
            self.revision += 1
            self.owner._notify_storage_change(self.world, self.pos)
        elif lvl == 8:
            self._slots[0] = None
            new_st = blk.state(st, level=0)
            self.world.set_blocks(((*self.pos, new_st, False),), expected={self.pos: st})
            self.owner._schedule("compost_empty", self.world, self.pos, 0.0)
            self.revision += 1
            self.owner._notify_storage_change(self.world, self.pos)


@dataclass(slots=True, eq=False)
class _DispenserSession:
    player: object
    inventory: object
    window: int
    instance: object
    position: tuple[int, int, int]
    slots: list
    kind: str = "dispenser"
    disabled: list[bool] = field(default_factory=lambda: [False] * 9)
    state: int = 0
    drag: int = -1
    drag_slots: int = 0
    closed: bool = False


class _DispenserPlan(InventoryClicks):
    __slots__ = ("slots", "cursor", "state", "drag", "drag_slots", "creative", "disabled", "is_crafter")

    def __init__(self, session: _DispenserSession) -> None:
        inv = session.inventory
        self.creative = session.player.game_mode == 1 if hasattr(session, "player") else inv.creative
        self.is_crafter = session.kind == "crafter"
        self.disabled = session.disabled
        self.slots = [*session.slots, *inv.slots[9:45], inv.slots[45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag = session.drag
        self.drag_slots = session.drag_slots

    def slot_range(self):
        return range(45)

    def quick_move_targets(self, slot: int):
        if slot < 9:
            return range(44, 8, -1)
        if self.is_crafter:
            return tuple(i for i in range(9) if not self.disabled[i])
        return range(9)

    def hotbar_slot(self, button: int) -> int:
        return 45 if button == 40 else 36 + button

    def capacity(self, slot: int, item: ItemStack, data) -> int:
        if self.is_crafter and slot < 9 and self.disabled[slot]:
            return 0
        return data.item_stacks[item.item_id]

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF


class MechanismsModule:
    """Lazy DeadlineQueue-driven Dispenser, Dropper, Crafter, Observer, Copper Bulb, Target, Daylight Detector, Tripwire, Rail, Bell & Workstation mechanisms."""

    def __init__(
        self,
        inventory,
        *,
        items=None,
        entities=None,
        activators=None,
        max_devices: int = 512,
        max_screens: int = 256,
        max_spawn_points: int = 1024,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.items = items
        self.entities = entities
        self.activators = activators
        self.max_devices = max_devices
        self.max_screens = max_screens
        if type(max_spawn_points) is not int or not 1 <= max_spawn_points <= 16384:
            raise ValueError("max_spawn_points must be between 1 and 16384")
        self.max_spawn_points = max_spawn_points
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)
        self.queue = DeadlineQueue(self._tick, capacity=max_devices + 256, fanout=4, auto=auto_tick, clock=clock)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None
        self._crops = None
        self._recipes = None
        self._block_rules = None
        self.receiver_states: frozenset[int] = frozenset()
        self.qc_states: frozenset[int] = frozenset()
        self.contact_chunks: set[tuple[object, int, int]] = set()
        self._dispensers: dict[tuple[object, tuple[int, int, int]], list] = {}
        self._crafter_disabled: dict[tuple[object, tuple[int, int, int]], list[bool]] = {}
        self._jukeboxes: dict[tuple[object, tuple[int, int, int]], ItemStack] = {}
        self._anchor_spawns: dict[object, tuple[object, tuple[int, int, int]]] = {}
        self._daylight_detectors: set[tuple[object, tuple[int, int, int]]] = set()
        self._sessions: dict[object, _DispenserSession] = {}
        self._watchers: list = []

        self._egg_map: dict[int, str] = {}
        self._mob_bucket_map: dict[int, str] = {}
        self._disc_ids: frozenset[int] = frozenset()
        self._jukebox_songs: dict[str, int] = {}
        self._glowstone_id = -1
        self._bonemeal_id = -1
        self._flint_id = -1
        self._charge_id = -1
        self._tnt_id = -1
        self._bucket_id = -1
        self._water_bucket_id = -1
        self._lava_bucket_id = -1
        self._powder_snow_bucket_id = -1
        self._glass_bottle_id = -1
        self._potion_id = -1
        self._honey_bottle_id = -1
        self._honeycomb_id = -1
        self._shears_id = -1
        self._arrow_id = -1
        self._unbreaking = -1
        self._note_block_id = 0
        self._bell_block_id = 0

    def setup(self, context) -> None:
        server = context.server
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if server.has_service("mechanisms") or hasattr(server, "_mechanisms"):
            raise ValueError("only one mechanisms module may be installed")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        self._crops = crop_rules()
        self._recipes = recipe_data()
        self._spawn_rules = sleep_rules()
        data = self.inventory.data

        def _try_item(name: str) -> int:
            try:
                return data.item_id(name)
            except ValueError:
                return -1

        recv: list[int] = []
        for bname in _RECEIVER_BLOCKS:
            blk = self._interactions.by_name.get(bname)
            if blk is not None:
                recv.extend(range(blk.minimum, blk.maximum + 1))
        self.receiver_states = frozenset(recv)

        qc: list[int] = []
        for bname in ("dispenser", "dropper"):
            blk = self._interactions.by_name.get(bname)
            if blk is not None:
                qc.extend(range(blk.minimum, blk.maximum + 1))
        self.qc_states = frozenset(qc)

        self._glowstone_id = _try_item("glowstone")
        self._bonemeal_id = _try_item("bone_meal")
        self._flint_id = _try_item("flint_and_steel")
        self._charge_id = _try_item("fire_charge")
        self._tnt_id = _try_item("tnt")
        self._bucket_id = _try_item("bucket")
        self._water_bucket_id = _try_item("water_bucket")
        self._lava_bucket_id = _try_item("lava_bucket")
        self._powder_snow_bucket_id = _try_item("powder_snow_bucket")
        self._glass_bottle_id = _try_item("glass_bottle")
        self._potion_id = _try_item("potion")
        self._honey_bottle_id = _try_item("honey_bottle")
        self._honeycomb_id = _try_item("honeycomb")
        self._shears_id = _try_item("shears")
        self._arrow_id = _try_item("arrow")
        self._unbreaking = server.registries.index_of("minecraft:enchantment", "minecraft:unbreaking")

        self._mob_bucket_map.clear()
        for item_name, species in _MOB_BUCKETS.items():
            iid = _try_item(item_name)
            if iid >= 0:
                self._mob_bucket_map[iid] = species

        discs = []
        self._egg_map.clear()
        for iid in range(len(data.item_stacks)):
            iname = data.item_name(iid).removeprefix("minecraft:")
            if iname.startswith("music_disc_"):
                discs.append(iid)
            elif iname.endswith("_spawn_egg"):
                self._egg_map[iid] = iname.removesuffix("_spawn_egg")
        self._disc_ids = frozenset(discs)
        try:
            self._jukebox_songs = {
                k.removeprefix("minecraft:"): idx
                for k, idx in server.registries.indices("minecraft:jukebox_song").items()
            }
        except KeyError:
            self._jukebox_songs = {}
        sb = array.array("H")
        sb.frombytes((Path(__file__).resolve().parent.parent / "data" / "state_blocks.bin").read_bytes())
        nb = self._interactions.by_name.get("note_block")
        bl = self._interactions.by_name.get("bell")
        self._note_block_id = int(sb[nb.default]) if nb is not None else 0
        self._bell_block_id = int(sb[bl.default]) if bl is not None else 0

        server._mechanisms = self
        context.provide("mechanisms", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))
        context.add_cleanup(server.observe_block_commits(self._on_world_commits))

        context.on(BlocksChangedEvent, self.on_blocks)
        context.on(InstanceTimeEvent, self.on_time_event)
        context.on(WeatherChangedEvent, self.on_weather_event)
        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-41)
        context.on(InventoryScreenEvent, self.on_screen)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(PlayerRespawnEvent, self.on_respawn, priority=90)
        context.on(PlayerLeaveEvent, self.on_leave, priority=-10)
        context.on(PlayerWorldResetEvent, self.on_reset, priority=-50)
        context.on(PlayerDeathEvent, self.on_reset, priority=-50)

    def _clear(self) -> None:
        self._active = False
        self._unwatch()
        if self.server is not None and getattr(self.server, "_mechanisms", None) is self:
            delattr(self.server, "_mechanisms")
        self._dispensers.clear()
        self._crafter_disabled.clear()
        self._jukeboxes.clear()
        self._anchor_spawns.clear()
        self._daylight_detectors.clear()
        self.contact_chunks.clear()
        self._sessions.clear()
        self._block_rules = None
        self.server = None
        self._context = None

    def _remove_instance(self, instance) -> None:
        for key in tuple(self.queue.pending):
            if len(key) >= 2 and key[1] is instance:
                self.queue.discard(key)
        for mapping in (self._dispensers, self._crafter_disabled, self._jukeboxes):
            for key in tuple(mapping):
                if key[0] is instance:
                    mapping.pop(key, None)
        for key in tuple(self._daylight_detectors):
            if key[0] is instance:
                self._daylight_detectors.discard(key)
        for key in tuple(self.contact_chunks):
            if key[0] is instance:
                self.contact_chunks.discard(key)
        for pid, (inst, _) in tuple(self._anchor_spawns.items()):
            if inst is instance:
                self._anchor_spawns.pop(pid, None)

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

    @staticmethod
    def _inside(world, pos: tuple[int, int, int]) -> bool:
        e = world.encoder
        x, y, z = pos
        return abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height

    async def _apply_block(self, world, pos: tuple[int, int, int], expected: int, new_state: int) -> bool:
        if new_state == expected:
            return True
        if not world.set_blocks(((*pos, new_state, False),), expected={pos: expected}):
            return False
        await self._publish_block(world, pos, expected, new_state)
        return True

    async def _publish_block(self, world, pos, expected, new_state):
        if self.server is not None and self.server.events.has(BlocksChangedEvent):
            await self.server.events.emit(BlocksChangedEvent(world, ((pos, expected, new_state),)))
        if world.get_block(*pos) == new_state:
            await broadcast_changes(world, {pos: new_state}, previous={pos: expected})

    def _schedule(self, kind: str, world, pos: tuple[int, int, int], delay: float = 0.05) -> None:
        if not self._active:
            return
        try:
            self.queue.set((kind, world, pos), self.clock() + delay)
        except RuntimeError:
            pass

    def _get_block_rules(self):
        if self._block_rules is None:
            from .block_rules import BlockInteractionRules

            self._block_rules = BlockInteractionRules()
        return self._block_rules

    def _notify_analog(self, world, pos: tuple[int, int, int]) -> None:
        redstone = getattr(self.server, "_redstone", None)
        if redstone is not None and redstone._active:
            redstone.diodes.source_changed(world, pos)

    def _notify_hoppers(self, world, pos: tuple[int, int, int]) -> None:
        for mod in getattr(self.server, "_container_modules", ()):
            if mod._active and mod.inventory is self.inventory and mod.service_kind == "hopper":
                mod.storage_changed((world, *pos))

    def _notify_storage_change(self, world, pos: tuple[int, int, int]) -> None:
        self._notify_analog(world, pos)
        self._notify_hoppers(world, pos)
        if any(s.instance is world and s.position == pos for s in self._sessions.values()):
            self._schedule("sync_screen", world, pos, 0.01)

    def _on_world_commits(self, world, changes, reset) -> None:
        if not self._active:
            return
        if changes is None:
            for key in tuple(self.contact_chunks):
                if key[0] is world and (reset is None or key[1:] == reset):
                    self.contact_chunks.discard(key)
            for key in tuple(self._daylight_detectors):
                if key[0] is world and (reset is None or (key[1][0] // 16, key[1][2] // 16) == reset):
                    self._daylight_detectors.discard(key)
            return
        for x, y, z, st in changes:
            bname = self._interactions.block(st).name
            if bname in ("tripwire", "tripwire_hook", "detector_rail"):
                self.contact_chunks.add((world, x // 16, z // 16))
            elif bname == "daylight_detector":
                self._daylight_detectors.add((world, (x, y, z)))
                self._schedule("daylight", world, (x, y, z), 0.01)

    # ------------------------------------------------------------------ Hopper / Comparator Integration
    def analog_at(self, world, position: tuple[int, int, int], state: int, name: str) -> int:
        if name.endswith("copper_bulb"):
            return 15 if self._interactions.block(state).properties(state).get("lit") else 0
        if name == "detector_rail":
            return 15 if self._interactions.block(state).properties(state).get("powered") else 0
        if name == "jukebox":
            disc = self._jukeboxes.get((world, position))
            if disc is not None:
                return 1 + (disc.item_id % 15)
            return 1 if self._interactions.block(state).properties(state).get("has_record") else 0
        if name == "composter":
            return int(self._interactions.block(state).properties(state).get("level", 0))
        if name == "lectern":
            return 15 if self._interactions.block(state).properties(state).get("has_book") else 0
        if name == "crafter":
            slots = self._dispensers.get((world, position))
            disabled = self._crafter_disabled.get((world, position))
            score = 0
            for i in range(9):
                if (slots is not None and slots[i] is not None) or (disabled is not None and disabled[i]):
                    score += 1
            return score
        if name in ("dispenser", "dropper"):
            slots = self._dispensers.get((world, position))
            if not slots:
                return 0
            total = 0.0
            has_any = False
            stacks = self.inventory.data.item_stacks
            for item in slots:
                if item is not None:
                    has_any = True
                    max_stack = max(1, stacks[item.item_id])
                    total += min(item.count, max_stack) / max_stack
            if not has_any:
                return 0
            return min(15, 1 + math.floor(14.0 * total / 9.0))
        return 0

    def hopper_storage(self, world, position: tuple[int, int, int], name: str, *, create: bool = False):
        if name == "jukebox":
            return _JukeboxStorage(self, world, position)
        if name == "composter":
            return _ComposterStorage(self, world, position)
        if name not in ("dispenser", "dropper", "crafter"):
            return None
        key = (world, position)
        slots = self._dispensers.get(key)
        if slots is None:
            if not create or len(self._dispensers) >= self.max_devices:
                return None
            slots = [None] * 9
            self._dispensers[key] = slots
        return _DeviceStorage(self, world, position, name, slots)

    def _compost_chance(self, item: ItemStack) -> float | None:
        iname = self.inventory.data.item_name(item.item_id).removeprefix("minecraft:")
        return _COMPOST_CHANCES.get(iname)

    def _song_index(self, disc: ItemStack | None) -> int:
        if disc is None:
            return 0
        iname = self.inventory.data.item_name(disc.item_id).removeprefix("minecraft:")
        song = iname.removeprefix("music_disc_")
        return self._jukebox_songs.get(song, 0)

    def _crafter_mask(self, world, pos: tuple[int, int, int], *, create: bool = False) -> list[bool]:
        key = (world, pos)
        mask = self._crafter_disabled.get(key)
        if mask is None:
            if not create or len(self._crafter_disabled) >= self.max_devices:
                return [False] * 9
            mask = [False] * 9
            self._crafter_disabled[key] = mask
        return mask

    # ------------------------------------------------------------------ Power Check
    def power_check(self, world, pos: tuple[int, int, int]) -> None:
        """Called by RedstoneModule when a registered receiver or QC device sees a signal change."""
        if not self._active or not self._inside(world, pos):
            return
        st = world.get_block(*pos)
        bname = self._interactions.block(st).name
        if bname in ("dispenser", "dropper", "crafter", "note_block", "powered_rail", "activator_rail", "bell") or bname in _COPPER_BULBS:
            self._schedule("redstone", world, pos, 0.05)

    def _is_powered_device(self, world, pos: tuple[int, int, int], bname: str) -> bool:
        redstone = getattr(self.server, "_redstone", None)
        if redstone is None or not redstone._active:
            return False
        if redstone.powered_at(world, pos):
            return True
        if bname in ("dispenser", "dropper"):
            above = (pos[0], pos[1] + 1, pos[2])
            if self._inside(world, above) and redstone.powered_at(world, above):
                return True
        return False

    # ------------------------------------------------------------------ Target Block & Entity Contacts
    async def hit_target(
        self,
        world,
        pos: tuple[int, int, int],
        hit_pos: tuple[float, float, float],
        *,
        is_arrow: bool = True,
    ) -> None:
        """Activate a Target block from projectile impact, computing vanilla 1..15 accuracy."""
        if not self._active or not self._inside(world, pos):
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        if blk.name != "target":
            return
        bx, by, bz = pos
        hx, hy, hz = hit_pos
        dx = abs((hx - bx) - 0.5)
        dy = abs((hy - by) - 0.5)
        dz = abs((hz - bz) - 0.5)
        # Measure offset parallel to whichever block face was struck.
        if dx >= dy and dx >= dz:
            dist = max(dy, dz)
        elif dy >= dx and dy >= dz:
            dist = max(dx, dz)
        else:
            dist = max(dx, dy)
        strength = max(1, min(15, math.ceil(15.0 * max(0.0, 1.0 - dist / 0.5))))
        if await self._apply_block(world, pos, st, blk.state(st, power=strength)):
            self._schedule("target_off", world, pos, 1.0 if is_arrow else 0.4)

    def on_entity_contact(self, actor, kind: str) -> None:
        """React to player/mob/item/arrow movement in chunks containing tripwires or detector rails."""
        if not self._active or not self.contact_chunks:
            return
        world = actor.instance
        if world is None or self.server is None or self.server.instances.get(world.name) is not world:
            return
        if kind == "player":
            px, py, pz = actor.position
            half, height = 0.3, 1.8
        elif kind == "entities":
            if getattr(actor, "dead", True):
                return
            px, py, pz = actor.position
            half = max(0.2, actor.kind.width * 0.5)
            height = max(0.3, actor.kind.height)
        else:
            if not getattr(actor, "alive", False):
                return
            px, py, pz = actor.position
            half, height = 0.2, 0.3

        min_x, max_x = math.floor(px - half), math.floor(px + half)
        min_y, max_y = math.floor(py), math.floor(py + height)
        min_z, max_z = math.floor(pz - half), math.floor(pz + half)

        has_chunk = False
        for cx in range(min_x // 16, max_x // 16 + 1):
            for cz in range(min_z // 16, max_z // 16 + 1):
                if (world, cx, cz) in self.contact_chunks:
                    has_chunk = True
                    break
            if has_chunk:
                break
        if not has_chunk:
            return

        for bx in range(min_x, max_x + 1):
            for by in range(min_y, max_y + 1):
                for bz in range(min_z, max_z + 1):
                    pos = (bx, by, bz)
                    if not self._inside(world, pos):
                        continue
                    st = world.get_block(*pos)
                    bname = self._interactions.block(st).name
                    if bname == "detector_rail":
                        self._schedule("detector_on", world, pos, 0.01)
                    elif bname == "tripwire":
                        self._schedule("tripwire_on", world, pos, 0.01)

    # ------------------------------------------------------------------ Tripwire Scanning
    async def _set_tripwire_line(self, world, pos: tuple[int, int, int], *, powered: bool | None = None) -> None:
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        if blk.name not in ("tripwire", "tripwire_hook"):
            return
        for dname in _CARDINAL_DIRS:
            dx, dy, dz = FACES[DIRECTION[dname]]
            opp_name = FACES[DIRECTION[dname] ^ 1]
            # Search backwards from pos along -dir for first hook, and forwards along +dir for second hook.
            hook_a = None
            hook_b = None
            if blk.name == "tripwire_hook":
                facing = blk.properties(st)["facing"]
                if facing != dname:
                    continue
                hook_a = pos
                span_start = 1
            else:
                for step in range(1, 41):
                    probe = (pos[0] - dx * step, pos[1], pos[2] - dz * step)
                    if not self._inside(world, probe):
                        break
                    pst = world.get_block(*probe)
                    pblk = self._interactions.block(pst)
                    if pblk.name == "tripwire_hook" and pblk.properties(pst)["facing"] == dname:
                        hook_a = probe
                        break
                    if pblk.name != "tripwire":
                        break
                span_start = 1
            if hook_a is None:
                continue

            wire_positions: list[tuple[int, int, int]] = []
            for step in range(span_start, 42):
                probe = (hook_a[0] + dx * step, hook_a[1], hook_a[2] + dz * step)
                if not self._inside(world, probe):
                    break
                pst = world.get_block(*probe)
                pblk = self._interactions.block(pst)
                if pblk.name == "tripwire":
                    wire_positions.append(probe)
                elif pblk.name == "tripwire_hook" and DIRECTION[pblk.properties(pst)["facing"]] == (DIRECTION[dname] ^ 1):
                    hook_b = probe
                    break
                else:
                    break

            attached = hook_b is not None and len(wire_positions) >= 1
            pwr = bool(attached and powered) if powered is not None else False
            hooks = (hook_a, hook_b) if hook_b is not None else (hook_a,)
            for hp in hooks:
                hst = world.get_block(*hp)
                hblk = self._interactions.block(hst)
                if hblk.name == "tripwire_hook":
                    want_st = hblk.state(hst, attached=attached, powered=pwr)
                    await self._apply_block(world, hp, hst, want_st)
            for wp in wire_positions:
                wst = world.get_block(*wp)
                wblk = self._interactions.block(wst)
                if wblk.name == "tripwire":
                    await self._apply_block(world, wp, wst, wblk.state(wst, attached=attached, powered=pwr))
            if attached:
                return

    # ------------------------------------------------------------------ Daylight Detector
    def _compute_daylight(self, world, pos: tuple[int, int, int], inverted: bool) -> int:
        x, y, z = pos
        top = world.encoder.min_y + world.encoder.height
        # Simple sky-access check directly above the sensor.
        for cy in range(y + 1, top):
            if world.get_block(x, cy, z) != 0:
                return 15 if inverted else 0
        tod = int(world.time_of_day) % 24000
        # Peaks near noon (6000); 0 during night (13500..22500).
        angle = ((tod - 6000) / 12000.0) * math.pi
        raw = math.cos(angle) * 15.0
        weather_mod = self.server.service("weather") if self.server is not None else None
        if weather_mod is not None and hasattr(weather_mod, "snapshot"):
            snap = weather_mod.snapshot(world)
            if snap.thundering:
                raw -= 5.0
            elif snap.raining:
                raw -= 3.0
        signal = max(0, min(15, round(raw)))
        return (15 - signal) if inverted else signal

    async def _update_daylight_detector(self, world, pos: tuple[int, int, int]) -> None:
        if not self._inside(world, pos):
            self._daylight_detectors.discard((world, pos))
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        if blk.name != "daylight_detector":
            self._daylight_detectors.discard((world, pos))
            return
        props = blk.properties(st)
        target_power = self._compute_daylight(world, pos, bool(props["inverted"]))
        if props["power"] != target_power:
            await self._apply_block(world, pos, st, blk.state(st, power=target_power))

    def on_time_event(self, event: InstanceTimeEvent) -> None:
        if not self._active or not self._daylight_detectors:
            return
        world = event.instance
        for inst, pos in tuple(self._daylight_detectors):
            if inst is world:
                self._schedule("daylight", world, pos, 0.05)

    def on_weather_event(self, event: WeatherChangedEvent) -> None:
        if not self._active or not self._daylight_detectors:
            return
        world = event.instance
        for inst, pos in tuple(self._daylight_detectors):
            if inst is world:
                self._schedule("daylight", world, pos, 0.05)

    # ------------------------------------------------------------------ Bell
    async def _ring_bell(self, world, pos: tuple[int, int, int], st: int, dir_idx: int) -> None:
        await broadcast_block_sound(world, pos, ("minecraft:block.bell.use", 8, 2.0, 1.0, 48.0))
        pkt = BlockAction(pos, 1, max(2, min(5, dir_idx)), self._bell_block_id)
        for peer in tuple(world.players):
            if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                await self._send(peer, pkt)

    # ------------------------------------------------------------------ Note Block
    def _note_instrument(self, world, pos: tuple[int, int, int]) -> str:
        x, y, z = pos
        if y + 1 < world.encoder.min_y + world.encoder.height:
            above = self._interactions.block(world.get_block(x, y + 1, z)).name
            if above in _HEAD_INSTRUMENTS:
                return _HEAD_INSTRUMENTS[above]
        if y - 1 < world.encoder.min_y:
            return "harp"
        below = world.get_block(x, y - 1, z)
        bname = self._interactions.block(below).name
        if bname in _NOTE_INSTRUMENTS:
            return _NOTE_INSTRUMENTS[bname]
        bare = bname.removeprefix("waxed_")
        if "copper" in bare and not bare.startswith("raw_"):
            if "oxidized" in bare:
                return "trumpet_oxidized"
            if "weathered" in bare:
                return "trumpet_weathered"
            if "exposed" in bare:
                return "trumpet_exposed"
            return "trumpet"
        if bname.endswith(("_planks", "_log", "_wood", "_slab", "_stairs", "_fence", "_fence_gate", "_sign", "_door", "_stem", "_hyphae")):
            if not any(t in bname for t in ("stone", "brick", "iron", "copper", "cobble", "quartz", "purpur", "prismarine", "deepslate", "tuff", "mud", "sandstone")):
                return "bass"
        if any(t in bname for t in ("stone", "brick", "cobble", "deepslate", "blackstone", "tuff", "basalt", "prismarine", "quartz", "terracotta", "andesite", "diorite", "granite", "concrete", "end_stone", "purpur")):
            if not bname.endswith("_concrete_powder"):
                return "basedrum"
        if bname.endswith(("_sand", "_concrete_powder")):
            return "snare"
        if bname.endswith(("_glass", "_glass_pane")):
            return "hat"
        if bname.endswith("_wool"):
            return "guitar"
        return "harp"

    async def _play_note(self, world, pos: tuple[int, int, int], note: int, inst_name: str) -> None:
        x, y, z = pos
        if y + 1 < world.encoder.min_y + world.encoder.height:
            above_st = world.get_block(x, y + 1, z)
            if above_st != 0 and self._interactions.block(above_st).name not in _HEAD_INSTRUMENTS:
                return
        pitch = 2.0 ** ((note - 12) / 12.0)
        if inst_name in _HEAD_INSTRUMENTS.values():
            sound_name = f"minecraft:block.note_block.imitate.{inst_name}"
            pitch = 1.0
        else:
            sound_name = f"minecraft:block.note_block.{inst_name}"
        taming = getattr(self.server, "_taming", None)
        if taming is not None:
            await taming.on_note_block_played(world, pos)
        await broadcast_block_sound(world, pos, (sound_name, 3, 3.0, pitch, 48.0))
        pkt = BlockAction(pos, 0, note, self._note_block_id)
        for peer in tuple(world.players):
            if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                await self._send(peer, pkt)

    # ------------------------------------------------------------------ Container Push Helper (Dropper & Crafter)
    def _push_target_storage(self, world, pos: tuple[int, int, int], name: str):
        if name == "hopper":
            for mod in getattr(self.server, "_container_modules", ()):
                if mod._active and mod.inventory is self.inventory and mod.service_kind == "hopper":
                    return mod._storage((world, *pos), create=True)
            return None
        if name in _FURNACE_NAMES:
            service = getattr(self.inventory, "_processing_service", None)
            if service is not None and service._active:
                return service._machine_at(world, pos, name, create=True)
            return None
        if (name == "barrel" or (name.endswith("chest") and name != "ender_chest")) and (
            service := getattr(self.server, "_chest_containers", None)
        ):
            if service._active and service.inventory is self.inventory:
                positions = (pos,) if name == "barrel" else service._chest_positions(world, pos)
                if positions is not None:
                    return service._anchored_menu(world, positions)
        if name in ("dispenser", "dropper", "crafter"):
            return self.hopper_storage(world, pos, name, create=True)
        return None

    def _insert_stack(self, storage, stack: ItemStack, target_slots) -> tuple[list[tuple[int, ItemStack]], int]:
        changes: list[tuple[int, ItemStack]] = []
        left = stack.count
        maximum = self.inventory.data.item_stacks[stack.item_id]
        for slot in target_slots:
            existing = storage._slots[slot]
            if existing is not None and not existing.same_item(stack):
                continue
            before = existing.count if existing is not None else 0
            add = min(left, maximum - before)
            if add <= 0:
                continue
            changes.append((slot, stack.with_count(before + add)))
            left -= add
            if not left:
                break
        return changes, left

    async def _push_to_front(
        self, world, front: tuple[int, int, int], front_dir_idx: int, stack: ItemStack
    ) -> tuple[bool, bool]:
        """Try pushing `stack` into a container at `front`. Returns (is_container, all_inserted)."""
        if not self._inside(world, front):
            return False, False
        fname = self._interactions.block(world.get_block(*front)).name
        storage = self._push_target_storage(world, front, fname)
        if storage is None:
            return False, False

        is_furnace = hasattr(storage, "used_recipes") and hasattr(storage, "kind")
        if is_furnace:
            if not storage.owner._automation_ready(storage):
                return True, False
            into_face = front_dir_idx ^ 1
            if into_face == 1:
                slots = (0,)
            elif into_face == 0:
                slots = ()
            else:
                fuel = storage._slots[1]
                if (
                    stack.item_id == self._bucket_id and (fuel is None or fuel.item_id != self._bucket_id)
                ) or storage.owner.processing.fuel(stack, storage.kind):
                    slots = (1,)
                else:
                    slots = ()
        elif hasattr(storage, "input_slots"):
            slots = storage.input_slots()
        else:
            slots = range(len(storage._slots))

        changes, left = self._insert_stack(storage, stack, slots)
        if not changes:
            return True, False
        if is_furnace:
            for slot, new_item in changes:
                storage.owner._automation_set(storage, slot, new_item)
        else:
            storage._apply_slots(changes)
        if hasattr(storage, "owner") and hasattr(storage.owner, "_publish"):
            try:
                await storage.owner._publish(storage)
            except Exception:
                pass
        return True, left == 0

    # ------------------------------------------------------------------ Dispenser / Dropper / Crafter
    def _device_slots(self, world, pos: tuple[int, int, int]) -> list:
        key = (world, pos)
        slots = self._dispensers.get(key)
        if slots is None:
            slots = [None] * 9
            if len(self._dispensers) < self.max_devices:
                self._dispensers[key] = slots
        return slots

    async def _eject_item(self, world, pos: tuple[int, int, int], front_dir: tuple[int, int, int], stack: ItemStack) -> None:
        if self.items is None or not self.items._active:
            return
        dx, dy, dz = front_dir
        origin = (pos[0] + 0.5 + dx * 0.65, pos[1] + 0.5 + dy * 0.65, pos[2] + 0.5 + dz * 0.65)
        vel = (dx * 0.2, max(0.1, dy * 0.2), dz * 0.2)
        try:
            await self.items.spawn(world, stack, origin, vel)
        except MemoryError:
            pass

    def _return_or_eject(self, slots: list, idx: int, item: ItemStack, returned: ItemStack) -> ItemStack | None:
        """Consume 1 unit of `item` at `slots[idx]` and merge or return `returned` for ejection."""
        if item.count == 1:
            slots[idx] = returned
            return None
        slots[idx] = item.with_count(item.count - 1)
        for j, existing in enumerate(slots):
            if existing is None:
                slots[j] = returned
                return None
            if existing.same_item(returned) and existing.count < self.inventory.data.item_stacks[returned.item_id]:
                slots[j] = existing.with_count(existing.count + 1)
                return None
        return returned

    async def _finish_dispenser(
        self, world, pos: tuple[int, int, int], *, sound: str = "minecraft:block.dispenser.dispense"
    ) -> None:
        await broadcast_block_sound(world, pos, (sound, 8, 1.0, 1.0, 16.0))
        await self._sync_open_screens(world, pos)
        self._notify_analog(world, pos)
        self._notify_hoppers(world, pos)

    async def _fire_dispenser(self, world, pos: tuple[int, int, int], state: int) -> None:
        blk = self._interactions.block(state)
        facing = blk.properties(state)["facing"]
        dir_idx = DIRECTION[facing]
        dx, dy, dz = FACES[dir_idx]
        front = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
        slots = self._device_slots(world, pos)
        non_empty = [i for i, s in enumerate(slots) if s is not None]
        if not non_empty:
            await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.fail", 8, 1.0, 1.0, 16.0))
            return
        idx = self.rng.choice(non_empty)
        item = slots[idx]
        is_dropper = blk.name == "dropper"

        if is_dropper:
            is_container, pushed = await self._push_to_front(world, front, dir_idx, item.with_count(1))
            if is_container:
                if pushed:
                    slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                    await self._finish_dispenser(world, pos)
                else:
                    await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.fail", 8, 1.0, 1.0, 16.0))
                return
            slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
            await self._eject_item(world, pos, (dx, dy, dz), item.with_count(1))
            await self._finish_dispenser(world, pos)
            return

        # Dispenser behaviors
        origin = (pos[0] + 0.5 + dx * 0.7, pos[1] + 0.5 + dy * 0.7, pos[2] + 0.5 + dz * 0.7)
        vel = (dx * 1.1, dy * 1.1 + 0.05, dz * 1.1)

        # 1. Ordinary Arrows
        if item.item_id == self._arrow_id and self._arrow_id >= 0:
            arrows = getattr(self.inventory, "_arrow_service", None)
            if arrows is not None and arrows._active:
                try:
                    await arrows.spawn(world, origin, vel, stack=item.with_count(1), base_damage=2.0)
                    slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                    await self._finish_dispenser(world, pos)
                    return
                except (MemoryError, ValueError):
                    pass

        # 2. Throwables (snowball, egg, ender_pearl, exp bottle, splash/lingering potion, wind_charge)
        throwables = self.server.service("throwables") if self.server is not None else None
        if throwables is not None and throwables._active and item.item_id in throwables._item_kinds:
            kind_name = throwables._item_kinds[item.item_id][0]
            payload = item._component(51) if kind_name in ("splash_potion", "lingering_potion") else None
            proj = await throwables.spawn_from(world, kind_name, origin, vel, potion_payload=payload)
            if proj is not None:
                slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                await self._finish_dispenser(world, pos)
                return

        if self._inside(world, front):
            front_state = world.get_block(*front)
            front_blk = self._interactions.block(front_state)
            front_name = front_blk.name

            if item.item_id == self._glowstone_id and front_name == "respawn_anchor":
                if await self._charge_anchor(world, front, front_state, slots, idx):
                    await self._finish_dispenser(world, pos)
                else:
                    await broadcast_block_sound(world, pos, ("minecraft:block.dispenser.fail", 4, 1., 1., 16.))
                return

            # 3. Flint & Steel / Fire Charge (ignite TNT, portal, unlit campfire, or fire)
            if item.item_id in (self._flint_id, self._charge_id):
                is_flint = item.item_id == self._flint_id
                tnt = getattr(self.server, "_tnt", None)
                portals = getattr(self.server, "_nether_portals", None)
                fire_phys = self.server.service("fire_physics")
                acted = False
                if front_name == "tnt" and tnt is not None and tnt._active:
                    await tnt.prime(world, front)
                    acted = True
                elif front_name in ("campfire", "soul_campfire") and not front_blk.properties(front_state).get("lit", True):
                    await self._apply_block(world, front, front_state, front_blk.state(front_state, lit=True))
                    acted = True
                elif portals is not None and await portals.activate(world, front) is not None:
                    acted = True
                elif front_state == 0:
                    fstate = (
                        fire_phys.compute_fire_state(world, front, age=0)
                        if fire_phys is not None and fire_phys._active
                        else self._interactions.by_name["fire"].default
                    )
                    if fstate != 0:
                        await self._apply_block(world, front, 0, fstate)
                        acted = True
                if acted:
                    if is_flint:
                        maximum = self.inventory.data.item_info(item.item_id)[0]
                        slots[idx] = damage_stack(item, 1, maximum, self._unbreaking, self.rng)
                    else:
                        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                    await self._finish_dispenser(world, pos)
                    return

            # 4. TNT placement + prime
            if item.item_id == self._tnt_id:
                tnt = getattr(self.server, "_tnt", None)
                if tnt is not None and tnt._active and front_state == 0:
                    tnt_st = self._interactions.by_name["tnt"].default
                    if await self._apply_block(world, front, 0, tnt_st):
                        await tnt.prime(world, front)
                        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                        await self._finish_dispenser(world, pos)
                        return

            # 5. Water / Lava / Powder Snow / Mob buckets
            if item.item_id in (self._water_bucket_id, self._lava_bucket_id, self._powder_snow_bucket_id) and front_state == 0:
                b_target = (
                    "water"
                    if item.item_id == self._water_bucket_id
                    else "lava"
                    if item.item_id == self._lava_bucket_id
                    else "powder_snow"
                )
                await self._apply_block(world, front, 0, self._interactions.by_name[b_target].default)
                extra = self._return_or_eject(slots, idx, item, ItemStack(self._bucket_id, 1))
                if extra is not None:
                    await self._eject_item(world, pos, (dx, dy, dz), extra)
                await self._finish_dispenser(world, pos)
                return

            if (species := self._mob_bucket_map.get(item.item_id)) is not None:
                if front_state == 0 or front_name == "water":
                    if front_state == 0:
                        await self._apply_block(world, front, 0, self._interactions.by_name["water"].default)
                    if self.entities is not None and self.entities._active:
                        try:
                            mob = self.entities.create(world, species, (front[0] + 0.5, float(front[1]), front[2] + 0.5))
                        except (MemoryError, ValueError):
                            mob = None
                        if mob is not None:
                            if self.activators is not None:
                                self.activators.activate(mob)
                            await self.entities.refresh(instance=world)
                    slots[idx] = ItemStack(self._bucket_id, 1)
                    await self._finish_dispenser(world, pos)
                    return

            # 6. Empty Bucket scoop
            if item.item_id == self._bucket_id:
                filled_id = -1
                if front_name in ("water", "lava"):
                    props = front_blk.properties(front_state)
                    if props.get("level") == 0:
                        filled_id = self._water_bucket_id if front_name == "water" else self._lava_bucket_id
                elif front_name == "powder_snow":
                    filled_id = self._powder_snow_bucket_id
                if filled_id >= 0:
                    await self._apply_block(world, front, front_state, 0)
                    extra = self._return_or_eject(slots, idx, item, ItemStack(filled_id, 1))
                    if extra is not None:
                        await self._eject_item(world, pos, (dx, dy, dz), extra)
                    await self._finish_dispenser(world, pos)
                    return

            # Honey and inventory must change together before listeners see either.
            if (item.item_id in (self._glass_bottle_id, self._shears_id)
                    and front_name in ("bee_nest", "beehive")
                    and front_blk.properties(front_state)["honey_level"] == 5):
                await self._dispense_hive(world, pos, state, front, front_state, slots, idx)
                return

            if (item.item_id == self._glass_bottle_id and front_name == "water"
                    and front_blk.properties(front_state).get("level") == 0 and self._potion_id >= 0):
                result_item = ItemStack(self._potion_id, 1).with_potion("water")
                extra = self._return_or_eject(slots, idx, item, result_item)
                if extra is not None:
                    await self._eject_item(world, pos, (dx, dy, dz), extra)
                await self._finish_dispenser(world, pos)
                return

            if item.item_id == self._shears_id and self._shears_id >= 0:
                sheared = False
                if (ap := self.server.service("animal_products")) is not None and ap._active and self.entities is not None:
                    cx, cy, cz = front[0] + 0.5, front[1] + 0.5, front[2] + 0.5
                    for mob in tuple(self.entities.entities):
                        if mob.instance is not world or not ap.ready_for_shearing(mob):
                            continue
                        mx, my, mz = mob.position
                        if abs(mx - cx) <= 1.2 and abs(my + 0.5 - cy) <= 1.2 and abs(mz - cz) <= 1.2:
                            wool_drop = ap.wool_drop(mob)
                            await ap.set_sheared(mob, True)
                            if wool_drop is not None:
                                wool_id = self.inventory.data.item_id(wool_drop) if isinstance(wool_drop, str) else wool_drop
                                await self._eject_item(world, pos, (dx, dy, dz), ItemStack(wool_id, self.rng.randint(1, 3)))
                            sheared = True
                            break
                if sheared:
                    maximum = self.inventory.data.item_info(item.item_id)[0]
                    slots[idx] = damage_stack(item, 1, maximum, self._unbreaking, self.rng)
                    await self._finish_dispenser(world, pos)
                    return

            # 9. Bone Meal (crops / saplings)
            if item.item_id == self._bonemeal_id and self._bonemeal_id >= 0 and self._crops is not None:
                from .block_rules import PlanRejected

                rules_mod = self._get_block_rules()
                try:
                    plan = self._crops.meal_plan(rules_mod, world, front, self.rng, light=15)
                except PlanRejected:
                    plan = None
                if plan is not None and plan.changes:
                    entries = tuple((x, y, z, st, False) for (x, y, z), st in plan.changes.items())
                    if world.set_blocks(entries, expected=plan.expected):
                        await broadcast_changes(world, plan.changes)
                        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                        await self._finish_dispenser(world, pos)
                        return

            # 10. Spawn Egg
            if (species := self._egg_map.get(item.item_id)) is not None and self.entities is not None and self.entities._active:
                try:
                    mob = self.entities.create(world, species, (front[0] + 0.5, float(front[1]), front[2] + 0.5))
                except (MemoryError, ValueError):
                    mob = None
                if mob is not None:
                    if self.activators is not None:
                        self.activators.activate(mob)
                    await self.entities.refresh(instance=world)
                    slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
                    await self._finish_dispenser(world, pos)
                    return

        # Default: eject 1 item
        slots[idx] = item.with_count(item.count - 1) if item.count > 1 else None
        await self._eject_item(world, pos, (dx, dy, dz), item.with_count(1))
        await self._finish_dispenser(world, pos)

    async def _fire_crafter(self, world, pos: tuple[int, int, int], state: int) -> None:
        slots = self._device_slots(world, pos)
        match = self._recipes.match(tuple(slots), 3)
        if match is None:
            await broadcast_block_sound(world, pos, ("minecraft:block.crafter.fail", 8, 1.0, 1.0, 16.0))
            return
        after, overflow = self._recipes.consume(tuple(slots), match)
        slots[:] = after
        result = match.recipe.result

        blk = self._interactions.block(state)
        orient = blk.properties(state).get("orientation", "north_up")
        front_name = orient.split("_", 1)[0]
        dir_idx = DIRECTION.get(front_name, 2)
        dvec = FACES[dir_idx]
        front = (pos[0] + dvec[0], pos[1] + dvec[1], pos[2] + dvec[2])

        _, pushed = await self._push_to_front(world, front, dir_idx, result)
        if not pushed:
            await self._eject_item(world, pos, dvec, result)
        for rem in overflow:
            _, rem_pushed = await self._push_to_front(world, front, dir_idx, rem)
            if not rem_pushed:
                await self._eject_item(world, pos, dvec, rem)

        cur = world.get_block(*pos)
        cblk = self._interactions.block(cur)
        if cblk.name == "crafter":
            await self._apply_block(world, pos, cur, cblk.state(cur, crafting=True, triggered=True))
            self._schedule("crafter_idle", world, pos, 0.20)
        await broadcast_block_sound(world, pos, ("minecraft:block.crafter.craft", 8, 1.0, 1.0, 16.0))
        await self._sync_open_screens(world, pos)
        self._notify_analog(world, pos)
        self._notify_hoppers(world, pos)

    async def _sync_open_screens(self, world, pos: tuple[int, int, int]) -> None:
        for sess in tuple(self._sessions.values()):
            if sess.instance is world and sess.position == pos and self._valid_session(sess):
                await self._sync_session(sess)

    # ------------------------------------------------------------------ Powered Rails propagation
    async def _update_rail_power(self, world, pos: tuple[int, int, int]) -> None:
        redstone = getattr(self.server, "_redstone", None)
        if redstone is None or not redstone._active:
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        if blk.name not in ("powered_rail", "activator_rail"):
            return
        want = bool(redstone.powered_at(world, pos))
        if blk.properties(st)["powered"] != want:
            new_st = blk.state(st, powered=want)
            if await self._apply_block(world, pos, st, new_st):
                for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    for dist in range(1, 9):
                        for dy in (0, 1, -1):
                            npos = (pos[0] + dx * dist, pos[1] + dy, pos[2] + dz * dist)
                            if not self._inside(world, npos):
                                continue
                            nst = world.get_block(*npos)
                            nblk = self._interactions.block(nst)
                            if nblk is blk:
                                if nblk.properties(nst)["powered"] != want:
                                    await self._apply_block(world, npos, nst, nblk.state(nst, powered=want))
                                break

    # ------------------------------------------------------------------ Scheduler Tick
    async def _tick(self, key: tuple) -> None:
        if not self._active:
            return
        kind, world, pos = key
        if self.server is None or self.server.instances.get(world.name) is not world or not self._inside(world, pos):
            return
        st = world.get_block(*pos)
        blk = self._interactions.block(st)
        bname = blk.name

        if kind == "sync_screen":
            await self._sync_open_screens(world, pos)
            return
        if kind == "obs_on" and bname == "observer":
            if not blk.properties(st)["powered"]:
                new_st = blk.state(st, powered=True)
                await self._apply_block(world, pos, st, new_st)
                self._schedule("obs_off", world, pos, 0.10)
        elif kind == "obs_off" and bname == "observer":
            if blk.properties(st)["powered"]:
                await self._apply_block(world, pos, st, blk.state(st, powered=False))
        elif kind == "target_off" and bname == "target":
            if blk.properties(st)["power"] != 0:
                await self._apply_block(world, pos, st, blk.state(st, power=0))
        elif kind == "daylight" and bname == "daylight_detector":
            await self._update_daylight_detector(world, pos)
        elif kind == "crafter_idle" and bname == "crafter":
            if blk.properties(st).get("crafting"):
                await self._apply_block(world, pos, st, blk.state(st, crafting=False))
        elif kind == "detector_on" and bname == "detector_rail":
            if not blk.properties(st)["powered"]:
                await self._apply_block(world, pos, st, blk.state(st, powered=True))
                self._notify_analog(world, pos)
            self._schedule("detector_off", world, pos, 1.0)
        elif kind == "detector_off" and bname == "detector_rail":
            if blk.properties(st)["powered"]:
                await self._apply_block(world, pos, st, blk.state(st, powered=False))
                self._notify_analog(world, pos)
        elif kind == "tripwire_on" and bname == "tripwire":
            await self._set_tripwire_line(world, pos, powered=True)
            self._schedule("tripwire_off", world, pos, 0.5)
        elif kind == "tripwire_off" and bname == "tripwire":
            await self._set_tripwire_line(world, pos, powered=False)
        elif kind == "compost_ready" and bname == "composter":
            if blk.properties(st)["level"] == 7:
                await self._apply_block(world, pos, st, blk.state(st, level=8))
                await broadcast_block_sound(world, pos, ("minecraft:block.composter.ready", 8, 1.0, 1.0, 16.0))
        elif kind == "compost_fill_ok":
            await broadcast_changes(world, {pos: st})
            await broadcast_block_sound(world, pos, ("minecraft:block.composter.fill_success", 8, 1.0, 1.0, 16.0))
        elif kind == "compost_fill_miss":
            await broadcast_block_sound(world, pos, ("minecraft:block.composter.fill", 8, 1.0, 1.0, 16.0))
        elif kind == "compost_empty":
            await broadcast_changes(world, {pos: st})
            await broadcast_block_sound(world, pos, ("minecraft:block.composter.empty", 8, 1.0, 1.0, 16.0))
        elif kind == "jukebox_play" and bname == "jukebox":
            await broadcast_changes(world, {pos: st})
            song_idx = self._song_index(self._jukeboxes.get((world, pos)))
            for peer in tuple(world.players):
                if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                    await self._send(peer, LevelEvent(1010, pos, song_idx))
        elif kind == "jukebox_stop":
            await broadcast_changes(world, {pos: st})
            for peer in tuple(world.players):
                if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                    await self._send(peer, LevelEvent(1011, pos, 0))
        elif kind == "redstone":
            powered = self._is_powered_device(world, pos, bname)
            if bname in ("dispenser", "dropper"):
                props = blk.properties(st)
                if powered and not props["triggered"]:
                    new_st = blk.state(st, triggered=True)
                    if (await self._apply_block(world, pos, st, new_st)
                            and self._active and world.get_block(*pos) == new_st):
                        await self._fire_dispenser(world, pos, new_st)
                elif not powered and props["triggered"]:
                    await self._apply_block(world, pos, st, blk.state(st, triggered=False))
            elif bname == "crafter":
                props = blk.properties(st)
                if powered and not props["triggered"]:
                    new_st = blk.state(st, triggered=True)
                    await self._apply_block(world, pos, st, new_st)
                    await self._fire_crafter(world, pos, new_st)
                    await self._sync_open_screens(world, pos)
                elif not powered and props["triggered"]:
                    await self._apply_block(world, pos, st, blk.state(st, triggered=False, crafting=False))
                    await self._sync_open_screens(world, pos)
            elif bname in _COPPER_BULBS:
                props = blk.properties(st)
                if powered and not props["powered"]:
                    new_lit = not props["lit"]
                    if await self._apply_block(world, pos, st, blk.state(st, lit=new_lit, powered=True)):
                        sound = "minecraft:block.copper_bulb.turn_on" if new_lit else "minecraft:block.copper_bulb.turn_off"
                        await broadcast_block_sound(world, pos, (sound, 8, 1.0, 1.0, 16.0))
                        self._notify_analog(world, pos)
                elif not powered and props["powered"]:
                    await self._apply_block(world, pos, st, blk.state(st, powered=False))
            elif bname == "bell":
                props = blk.properties(st)
                if powered and not props["powered"]:
                    new_st = blk.state(st, powered=True)
                    await self._apply_block(world, pos, st, new_st)
                    await self._ring_bell(world, pos, new_st, DIRECTION.get(props["facing"], 2))
                elif not powered and props["powered"]:
                    await self._apply_block(world, pos, st, blk.state(st, powered=False))
            elif bname == "note_block":
                props = blk.properties(st)
                if powered and not props["powered"]:
                    inst_name = self._note_instrument(world, pos)
                    note = props["note"]
                    await self._apply_block(world, pos, st, blk.state(st, powered=True, instrument=inst_name))
                    await self._play_note(world, pos, note, inst_name)
                elif not powered and props["powered"]:
                    await self._apply_block(world, pos, st, blk.state(st, powered=False))
            elif bname in ("powered_rail", "activator_rail"):
                await self._update_rail_power(world, pos)

    # ------------------------------------------------------------------ Bee Nest Helpers
    async def _dispense_hive(self, world, pos, device, front, state, slots, idx):
        item = slots[idx]
        plan = slots.copy()
        if item.item_id == self._shears_id:
            drop = ItemStack(self._honeycomb_id, 3)
            maximum = self.inventory.data.item_info(item.item_id)[0]
            plan[idx] = damage_stack(item, 1, maximum, self._unbreaking, self.rng)
        else:
            drop = self._return_or_eject(plan, idx, item, ItemStack(self._honey_bottle_id))
        batch = None
        try:
            if drop is not None:
                if self.items is None or not self.items._active:
                    return
                origin = tuple(c + .5 for c in front)
                batch = self.items.reserve(world, ((drop, origin, (0., .15, 0.)),))
                batch.prepare()
            new = self._interactions.block(state).state(state, honey_level=0)
            if not world.set_blocks(((*front, new, False),), expected={pos: device, front: state}):
                return
        except MemoryError:
            return
        else:
            slots[:] = plan
            if batch is not None:
                batch.commit()
        finally:
            if batch is not None:
                batch.abort()
        try:
            await self._publish_block(world, front, state, new)
            await self._finish_dispenser(world, pos)
        finally:
            if batch is not None:
                await batch.publish()

    def _has_campfire_below(self, world, pos: tuple[int, int, int]) -> bool:
        # 26.1 CampfireBlock.isSmokeyPos checks a central 4/16-wide column.
        # Once it intersects a collision shape, only the cell directly below
        # that shape can supply smoke (e.g. a carpet above a campfire).
        x, y, z = pos
        blocked = False
        for dy in range(1, 7):
            if y - dy < world.encoder.min_y or (dy > 5 and not blocked):
                break
            st = world.get_block(x, y - dy, z)
            blk = self._interactions.block(st)
            if blk.name in ("campfire", "soul_campfire") and blk.properties(st)["lit"]:
                return True
            if blocked:
                break
            blocked = any(x1 < 10/16 and x2 > 6/16 and z1 < 10/16 and z2 > 6/16 and y1 < 1 and y2 > 0
                          for x1, y1, z1, x2, y2, z2 in self._interactions.boxes(st))
        return False

    def _alert_bees_if_unsmoked(self, world, pos: tuple[int, int, int], player) -> None:
        if self.entities is None or not self.entities._active:
            return
        mob_reg = self.server.service("mob_registry") if self.server is not None else None
        if mob_reg is None or not mob_reg._active or self._has_campfire_below(world, pos):
            return
        bx, by, bz = pos
        center = (bx + 0.5, by + 0.5, bz + 0.5)
        for mob in self.entities._nearby_species(world, center, 16.0, "bee"):
            mob_reg.provoke(mob, player)

    # ------------------------------------------------------------------ Container Screens
    def _live(self, player) -> bool:
        return (
            self._active
            and self._context is not None
            and not self._context._closed
            and self.inventory.inventories.get(player) is not None
            and player.game_mode in (0, 1, 2)
            and player.can_interact
        )

    def _valid_session(self, session: _DispenserSession) -> bool:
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
        bname = self._interactions.block(p.instance.get_block(*session.position)).name
        return bname == session.kind

    async def _send(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    async def _sync_session(self, session: _DispenserSession) -> None:
        if not self._valid_session(session):
            return
        inv = session.inventory
        session.state = (session.state + 1) & 0x7FFFFFFF
        if session.kind == "crafter":
            match = self._recipes.match(tuple(session.slots), 3)
            preview = match.recipe.result if match is not None else None
            st = session.instance.get_block(*session.position)
            triggered = 1 if self._interactions.block(st).properties(st).get("triggered") else 0
            for slot_idx in range(9):
                await self._send(session.player, WindowProperty(session.window, slot_idx, 1 if session.disabled[slot_idx] else 0))
            await self._send(session.player, WindowProperty(session.window, 9, triggered))
            wire_slots = (*session.slots, *inv.slots[9:45], preview)
        else:
            wire_slots = (*session.slots, *inv.slots[9:45])
        await self._send(session.player, ContainerContent(session.state, wire_slots, inv.cursor, session.window))

    async def open_dispenser(self, player, pos: tuple[int, int, int], title: str) -> bool:
        bname = self._interactions.block(player.instance.get_block(*pos)).name
        kind = bname if bname in ("dispenser", "dropper", "crafter") else "dispenser"
        if not self._live(player) or len(self._sessions) >= self.max_screens:
            return False
        await self.inventory.flush_returns(player)
        if self.inventory.pending_items(player):
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        slots = self._device_slots(player.instance, pos)
        disabled = self._crafter_mask(player.instance, pos, create=True) if kind == "crafter" else [False] * 9
        session = _DispenserSession(player, self.inventory.inventories[player], window, player.instance, pos, slots, kind=kind, disabled=disabled)
        self._sessions[player] = session
        self._watch()
        menu_id = CRAFTER_MENU_ID if kind == "crafter" else DISPENSER_MENU_ID
        sent = await self._send(player, OpenScreen(window, menu_id, nbt.text_component(title)))
        if not sent:
            await self.close_player(player, send=False)
            return False
        await self._sync_session(session)
        return self._valid_session(session)

    async def open_crafter(self, player, pos: tuple[int, int, int], title: str = "Crafter") -> bool:
        return await self.open_dispenser(player, pos, title)

    async def close_player(self, player, *, send: bool = True) -> None:
        session = self._sessions.pop(player, None)
        if session is None:
            return
        session.closed = True
        self.inventory.release_menu(player, self, session.window)
        self._watch()
        await self.inventory.flush_returns(player)
        inv = self.inventory.inventories.get(player)
        if inv is not None:
            if inv.cursor is not None:
                await self.inventory.return_cursor(player, inv, "inventory_close")
            if send and not player.connection.closing:
                await self._send(player, CloseScreen(session.window))
                await self.inventory.refresh_inventory(player)

    async def _handle_click(self, session: _DispenserSession, packet: ContainerClick) -> None:
        player, inv = session.player, session.inventory
        plan = _DispenserPlan(session)
        drops: list[ItemStack] = []
        before = snapshot(inv)
        if not plan.click(packet.slot, packet.button, packet.mode, self.inventory.data, drops=drops):
            session.drag, session.drag_slots = plan.drag, plan.drag_slots
            return
        if drops:
            batch = await prepare_drops(player, inv, tuple(drops), "dispenser_drop")
            if batch is None or not self._valid_session(session) or snapshot(inv) != before:
                await self._sync_session(session)
                return
            batch.commit()
            try:
                await self._commit_click(session, plan)
            finally:
                await batch.publish()
        else:
            await self._commit_click(session, plan)

    async def _commit_click(self, session: _DispenserSession, plan: _DispenserPlan) -> None:
        inv = session.inventory
        session.slots[:] = plan.slots[:9]
        session.drag, session.drag_slots = plan.drag, plan.drag_slots
        inv.slots[9:45] = plan.slots[9:45]
        inv.slots[45] = plan.slots[45]
        inv.cursor = plan.cursor
        inv.bump()
        await self._sync_session(session)
        await self.inventory._notify_changes(session.player)
        self._notify_analog(session.instance, session.position)
        self._notify_hoppers(session.instance, session.position)

    # ------------------------------------------------------------------ Interactive Block Use
    async def _consume_held(self, player, inv, slot: int, item: ItemStack) -> None:
        if player.game_mode == 1:
            return
        inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
        inv.bump()
        await self.inventory.refresh_inventory(player)

    async def _harvest_hive(self, player, inv, slot, held, world, pos, state, block):
        """Commit the hive, the hand and any reserved output before publishing."""
        mode, selected = player.game_mode, inv.selected
        before = snapshot(inv)
        shearing = held.item_id == self._shears_id
        batch = None
        broken = False
        if shearing:
            sound = "minecraft:block.beehive.shear"
            # 26.1 loot_table/harvest/beehive.json
            product = ItemStack(self._honeycomb_id, 3)
            origin = tuple(c + .5 for c in pos)
            batch = await prepare_drops(player, inv, (product,), "hive_shear",
                                        origin=origin, velocity=(0., .15, 0.))
            if batch is None:
                return False
        else:
            sound = "minecraft:item.bottle.fill"
            # BeehiveBlock.useItemOn shrinks the bottle directly, even in
            # creative. The last bottle is replaced in the actual used hand.
            plan, overflow = fill_inventory(inv, slot, held, ItemStack(self._honey_bottle_id),
                                            False, self.inventory.data)
            if overflow is not None:
                batch = await prepare_drops(player, inv, (overflow,), "hive_bottle_overflow")
                if batch is None:
                    return False
        try:
            if (not self._live(player) or player.instance is not world or player.game_mode != mode
                    or self.inventory.inventories.get(player) is not inv or inv.selected != selected
                    or inv.sneaking or snapshot(inv) != before or self.inventory.menu_token(player) is not None
                    or not self.inventory.in_view(player, pos) or not self.inventory.reachable(player, pos)
                    or (batch is not None and not batch.valid())):
                return False
            if shearing:
                maximum = self.inventory.data.item_info(held.item_id)[0]
                after = held if mode == 1 else damage_stack(held, 1, maximum, self._unbreaking, self.rng)
                broken = after is None
            new = block.state(state, honey_level=0)
            try:
                if not world.set_blocks(((*pos, new, False),), expected={pos: state}):
                    return False
            except MemoryError:
                return False
            if shearing:
                if after != held:
                    inv.slots[slot] = after
                    inv.bump()
            else:
                inv.slots[:] = plan.slots
                inv.bump()
            if batch is not None:
                batch.commit()
            award_stat(player, "used", held.item_id)
            if broken:
                award_stat(player, "broken", held.item_id)
            self._alert_bees_if_unsmoked(world, pos, player)
            source = player.position
            try:
                await self._publish_block(world, pos, state, new)
                if self.inventory.inventories.get(player) is inv and not player.connection.closing:
                    if broken:
                        await publish_equipment_damage(self.inventory, player, ((slot, True, 48 if slot == 45 else 47),))
                    else:
                        await self.inventory.refresh_inventory(player)
                await broadcast_block_sound(world, pos, (sound, 4, 1., 1., 16.), position=source)
            finally:
                if batch is not None:
                    await batch.publish()
            return True
        finally:
            if batch is not None:
                batch.abort()

    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled:
            return
        player, inv, packet = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return
        menu = self.inventory.menu_token(player)
        session = self._sessions.get(player)

        if isinstance(packet, PlayerDigging) and packet.status == 0 and player.game_mode == 0:
            if (
                self._live(player)
                and self._inside(player.instance, packet.location)
                and self.inventory.in_view(player, packet.location)
                and self.inventory.reachable(player, packet.location)
            ):
                pos = packet.location
                world = player.instance
                state = world.get_block(*pos)
                blk = self._interactions.block(state)
                if blk.name == "note_block":
                    props = blk.properties(state)
                    inst_name = self._note_instrument(world, pos)
                    await self._apply_block(world, pos, state, blk.state(state, instrument=inst_name))
                    await self._play_note(world, pos, props["note"], inst_name)
            return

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
            pos = packet.location
            world = player.instance
            state = world.get_block(*pos)
            blk = self._interactions.block(state)
            bname = blk.name
            if bname not in (
                "dispenser",
                "dropper",
                "crafter",
                "note_block",
                "composter",
                "jukebox",
                "respawn_anchor",
                "daylight_detector",
                "bell",
                "bee_nest",
                "beehive",
            ):
                return
            slot = 36 + inv.selected if packet.hand == 0 else 45
            held = inv.slots[slot]
            if bname in ("bee_nest", "beehive"):
                if (menu is not None or held is None or blk.properties(state)["honey_level"] != 5
                        or not ((held.item_id == self._shears_id and self._honeycomb_id >= 0)
                                or (held.item_id == self._glass_bottle_id and self._honey_bottle_id >= 0))):
                    return  # PASS so ordinary placement and other modules still work.
            if bname == "respawn_anchor":
                charges = blk.properties(state)["charges"]
                fuel = held is not None and held.item_id == self._glowstone_id
                if not charges and not fuel:
                    return  # PASS allows normal placement against an empty anchor.
                if (not fuel and charges < 4 and packet.hand == 0 and inv.slots[45] is not None
                        and inv.slots[45].item_id == self._glowstone_id):
                    return
            event.handled = True
            try:
                if not self.inventory.reachable(player, pos):
                    return
                if bname == "dispenser":
                    await self.open_dispenser(player, pos, "Dispenser")
                elif bname == "dropper":
                    await self.open_dispenser(player, pos, "Dropper")
                elif bname == "crafter":
                    await self.open_crafter(player, pos, "Crafter")
                elif bname == "daylight_detector":
                    inv_flag = not blk.properties(state)["inverted"]
                    pwr = self._compute_daylight(world, pos, inv_flag)
                    await self._apply_block(world, pos, state, blk.state(state, inverted=inv_flag, power=pwr))
                elif bname == "bell":
                    await self._ring_bell(world, pos, state, packet.face)
                elif bname in ("bee_nest", "beehive"):
                    if not await self._harvest_hive(player, inv, slot, held, world, pos, state, blk):
                        if self._live(player) and player.instance is world:
                            await self._send(player, BlockUpdate(pos, world.get_block(*pos)))
                            await self.inventory.refresh_inventory(player)
                elif bname == "note_block":
                    props = blk.properties(state)
                    next_note = (props["note"] + 1) % 25
                    inst_name = self._note_instrument(world, pos)
                    await self._apply_block(world, pos, state, blk.state(state, note=next_note, instrument=inst_name))
                    await self._play_note(world, pos, next_note, inst_name)
                elif bname == "composter":
                    lvl = blk.properties(state)["level"]
                    if lvl == 8:
                        await self._apply_block(world, pos, state, blk.state(state, level=0))
                        if self._bonemeal_id >= 0 and self.items is not None and self.items._active:
                            try:
                                await self.items.spawn(world, ItemStack(self._bonemeal_id, 1), (pos[0] + 0.5, pos[1] + 1.0, pos[2] + 0.5), (0.0, 0.1, 0.0))
                            except MemoryError:
                                pass
                        await broadcast_block_sound(world, pos, ("minecraft:block.composter.empty", 8, 1.0, 1.0, 16.0))
                    elif lvl < 7 and held is not None:
                        iname = self.inventory.data.item_name(held.item_id).removeprefix("minecraft:")
                        chance = _COMPOST_CHANCES.get(iname)
                        if chance is not None:
                            await self._consume_held(player, inv, slot, held)
                            if self.rng.random() < chance:
                                new_lvl = lvl + 1
                                await self._apply_block(world, pos, state, blk.state(state, level=new_lvl))
                                await broadcast_block_sound(world, pos, ("minecraft:block.composter.fill_success", 8, 1.0, 1.0, 16.0))
                                if new_lvl == 7:
                                    self._schedule("compost_ready", world, pos, 0.5)
                            else:
                                await broadcast_block_sound(world, pos, ("minecraft:block.composter.fill", 8, 1.0, 1.0, 16.0))
                elif bname == "jukebox":
                    props = blk.properties(state)
                    if props["has_record"]:
                        disc = self._jukeboxes.pop((world, pos), None)
                        await self._apply_block(world, pos, state, blk.state(state, has_record=False))
                        self._notify_analog(world, pos)
                        for peer in tuple(world.players):
                            if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                                await self._send(peer, LevelEvent(1011, pos, 0))
                        if disc is not None and self.items is not None and self.items._active:
                            try:
                                await self.items.spawn(world, disc.with_count(1), (pos[0] + 0.5, pos[1] + 1.1, pos[2] + 0.5), (0.0, 0.15, 0.0))
                            except MemoryError:
                                pass
                    elif held is not None and held.item_id in self._disc_ids:
                        disc = held.with_count(1)
                        self._jukeboxes[(world, pos)] = disc
                        await self._consume_held(player, inv, slot, held)
                        await self._apply_block(world, pos, state, blk.state(state, has_record=True))
                        self._notify_analog(world, pos)
                        song_idx = self._song_index(disc)
                        for peer in tuple(world.players):
                            if peer.instance is world and peer.connection.play_joined and not peer.connection.closing:
                                await self._send(peer, LevelEvent(1010, pos, song_idx))
                elif bname == "respawn_anchor":
                    if fuel and charges < 4:
                        await self._charge_anchor(world, pos, state, inv.slots, slot, player=player, inventory=inv)
                    elif charges > 0:
                        if self._spawn_rules.anchor_works(world):
                            if self._save_anchor(player, world, pos):
                                await self._send(player, SystemChat(nbt.translated_component("block.minecraft.set_spawn")))
                                await broadcast_block_sound(world, pos, ("minecraft:block.respawn_anchor.set_spawn", 4, 1., 1., 16.))
                        else:
                            if not await self._apply_block(world, pos, state, 0):
                                return
                            explosions = getattr(self.server, "_explosions", None)
                            if explosions is not None and explosions._active:
                                await explosions.explode(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), radius=5.0)
                            fire_phys = self.server.service("fire_physics")
                            if fire_phys is not None and fire_phys._active:
                                await fire_phys.ignite_radius(world, pos, radius=3, chance=0.33)
            finally:
                await self._send(player, BlockAck(packet.sequence))
            return

        if isinstance(packet, SetSlotState):
            if session is None or not self._valid_session(session):
                return
            if session.kind != "crafter" or packet.window_id != session.window or not 0 <= packet.slot_id < 9:
                return
            event.handled = True
            if session.slots[packet.slot_id] is None:
                session.disabled[packet.slot_id] = not bool(packet.state)
                await self._send(player, WindowProperty(session.window, packet.slot_id, 1 if session.disabled[packet.slot_id] else 0))
                self._notify_analog(session.instance, session.position)
                self._notify_hoppers(session.instance, session.position)
            await self._sync_session(session)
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

    async def on_blocks(self, event: BlocksChangedEvent) -> None:
        if not self._active:
            return
        world = event.instance
        changed = {pos for pos, _, _ in event.changes}
        for session in tuple(self._sessions.values()):
            if session.instance is world and session.position in changed:
                if not self._valid_session(session):
                    await self.close_player(session.player)

        for pos, old, new in event.changes:
            if old == new:
                continue
            old_blk = self._interactions.block(old)
            new_blk = self._interactions.block(new)
            old_name, bname = old_blk.name, new_blk.name

            if bname in ("tripwire", "tripwire_hook", "detector_rail"):
                self.contact_chunks.add((world, pos[0] // 16, pos[2] // 16))
            if bname == "daylight_detector":
                self._daylight_detectors.add((world, pos))
                if old_name != "daylight_detector":
                    self._schedule("daylight", world, pos, 0.01)
            elif old_name == "daylight_detector":
                self._daylight_detectors.discard((world, pos))

            if bname in ("tripwire", "tripwire_hook") or old_name in ("tripwire", "tripwire_hook"):
                if old_name != bname or old_name == "tripwire_hook" and old_blk.properties(old)["facing"] != new_blk.properties(new)["facing"]:
                    await self._set_tripwire_line(world, pos)

            if (world, pos) in self._dispensers and bname not in ("dispenser", "dropper", "crafter"):
                slots = self._dispensers.pop((world, pos))
                self._crafter_disabled.pop((world, pos), None)
                if self.items is not None and self.items._active:
                    drops = tuple((it, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), (0.0, 0.1, 0.0)) for it in slots if it is not None)
                    if drops:
                        try:
                            with self.items.reserve(world, drops) as batch:
                                batch.commit()
                                await batch.publish()
                        except MemoryError:
                            pass
            if (world, pos) in self._jukeboxes and bname != "jukebox":
                disc = self._jukeboxes.pop((world, pos))
                if self.items is not None and self.items._active:
                    try:
                        await self.items.spawn(world, disc, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), (0.0, 0.1, 0.0))
                    except MemoryError:
                        pass

            # Do not let an observer's own powered toggle trigger itself
            if old_name == "observer" and bname == "observer":
                continue
            for dx, dy, dz in FACES:
                npos = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                if not self._inside(world, npos):
                    continue
                nst = world.get_block(*npos)
                nblk = self._interactions.block(nst)
                if nblk.name == "observer":
                    nprops = nblk.properties(nst)
                    if not nprops["powered"] and offset(npos, FACES[DIRECTION[nprops["facing"]]]) == pos:
                        self._schedule("obs_on", world, npos, 0.05)

    async def _charge_anchor(self, world, pos, state, slots, slot, *, player=None, inventory=None):
        block = self._interactions.block(state)
        charges = block.properties(state)["charges"]
        if charges >= 4:
            return False
        new = block.state(state, charges=charges + 1)
        # Both mutations must precede the first yield to another player.
        if not world.set_blocks(((*pos, new, False),), expected={pos: state}):
            return False
        if player is None or player.game_mode != 1:
            item = slots[slot]
            slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
            if inventory is not None:
                inventory.bump()
        await self._publish_block(world, pos, state, new)
        if player is not None and self.inventory.inventories.get(player) is inventory:
            await self.inventory.refresh_inventory(player)
        await broadcast_block_sound(world, pos, ("minecraft:block.respawn_anchor.charge", 4, 1., 1., 16.))
        return True

    def forget_anchor(self, player):
        self._anchor_spawns.pop(player.uuid, None)

    def _save_anchor(self, player, world, pos):
        previous = self._anchor_spawns.get(player.uuid)
        if previous == (world, pos) or previous is None and len(self._anchor_spawns) >= self.max_spawn_points:
            return False
        sleep = getattr(self.server, "_sleep_service", None)
        if sleep is not None:
            sleep.forget_bed(player)
        self._anchor_spawns[player.uuid] = (world, pos)
        return True

    def anchor_arrival(self, player, *, consume):
        """Resolve and optionally debit the current anchor without yielding."""
        entry = self._anchor_spawns.get(player.uuid)
        if entry is None or not self._active:
            return None
        world, pos = entry
        if (self.server.instances.get(world.name) is not world
                or not self._spawn_rules.anchor_works(world) or not self._inside(world, pos)):
            return None
        state = world.get_block(*pos)
        block = self._interactions.block(state)
        if block.name != "respawn_anchor" or not (charges := block.properties(state)["charges"]):
            return None
        point = self._spawn_rules.stand_at_anchor(world, pos)
        if point is None:
            return None
        rotation = look_at_bed(pos, point)
        if not consume:
            return WorldArrival(world, point, rotation)
        new = block.state(state, charges=charges - 1)
        if not world.set_blocks(((*pos, new, False),), expected={pos: state}):
            return None

        async def publish():
            await self._publish_block(world, pos, state, new)

        # Keep the empty anchor registered so that another player can recharge it.
        notice = NamedSound("minecraft:block.respawn_anchor.deplete", 4, pos, 1., 1.,
                            random.getrandbits(64) - (1 << 63))
        return WorldArrival(world, point, rotation, notice, publish)

    def on_respawn(self, event: PlayerRespawnEvent) -> None:
        player = event.player
        entry = self._anchor_spawns.get(player.uuid)
        home = event.instance
        if (not self._active or entry is None or event.cancelled or event.resolve is not None
                or not event.uses_default_spawn or home is not player.spawn_instance
                or event.position != player.spawn or event.rotation != (0., 0.)):
            return
        original = tuple(event.position), tuple(event.rotation)

        def resolve(point, rotation):
            if (not self._active or not event.uses_default_spawn or self._anchor_spawns.get(player.uuid) is not entry
                    or event.instance is not home or (point, rotation) != original):
                return point, rotation, None
            arrival = self.anchor_arrival(player, consume=True)
            if arrival is not None:
                return arrival
            self.forget_anchor(player)
            return point, rotation, GameEvent(self._spawn_rules.data["missing_reason"], 0.)

        event.resolve = resolve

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

    async def close(self) -> None:
        self._active = False
        self._unwatch()
        await self.queue.close()
        for player in tuple(self._sessions):
            await self.close_player(player, send=False)
        self._dispensers.clear()
        self._crafter_disabled.clear()
        self._jukeboxes.clear()
        self._anchor_spawns.clear()
        self._daylight_detectors.clear()
        self.contact_chunks.clear()
        self._sessions.clear()
