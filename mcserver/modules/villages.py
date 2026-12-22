"""Event-driven villager, guardian, livestock, loot chest & spawner population for Overworld & Nether structures."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import math
import random

from ..events import (
    EntityDeathEvent, PlayerGameModeChangedEvent, PlayerLeaveEvent, PlayerPositionEvent,
    PlayerViewEvent, PlayerWorldChangedEvent,
)
from ..interaction_data import interaction_data
from ..protocol.packets.gameplay import ItemStack
from ..world import nether_fortress, structures
from ..world.item_physics import ItemPhysics
from ..world.landscape import LandscapeGenerator
from ..world.nether import NetherGenerator
from .entities import living_entity_types

_BLACKSMITH_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("iron_ingot", 1, 5, 45),
    ("emerald", 1, 3, 25),
    ("bread", 1, 3, 55),
    ("apple", 1, 3, 55),
    ("oak_sapling", 2, 5, 35),
    ("obsidian", 2, 6, 20),
    ("gold_ingot", 1, 3, 25),
    ("coal", 3, 8, 50),
    ("iron_pickaxe", 1, 1, 20),
    ("iron_chestplate", 1, 1, 15),
    ("saddle", 1, 1, 15),
)

_HOUSE_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("bread", 2, 5, 65),
    ("wheat", 2, 6, 55),
    ("apple", 1, 4, 50),
    ("potato", 2, 5, 45),
    ("emerald", 1, 2, 20),
    ("book", 1, 2, 35),
    ("oak_sapling", 1, 3, 40),
)

_STRONGHOLD_LIBRARY_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("book", 2, 6, 80),
    ("paper", 3, 8, 75),
    ("compass", 1, 1, 30),
    ("emerald", 1, 3, 30),
    ("iron_ingot", 1, 4, 35),
)

_STRONGHOLD_CORRIDOR_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("ender_pearl", 1, 2, 40),
    ("iron_ingot", 2, 6, 65),
    ("gold_ingot", 1, 4, 40),
    ("bread", 2, 5, 70),
    ("apple", 1, 4, 55),
    ("redstone", 4, 9, 45),
    ("iron_sword", 1, 1, 25),
    ("iron_pickaxe", 1, 1, 20),
)

_FORTRESS_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("diamond", 1, 3, 35),
    ("gold_ingot", 2, 5, 60),
    ("iron_ingot", 2, 5, 50),
    ("nether_wart", 3, 7, 55),
    ("blaze_rod", 1, 2, 30),
    ("saddle", 1, 1, 35),
    ("flint_and_steel", 1, 1, 40),
    ("obsidian", 2, 4, 35),
    ("golden_sword", 1, 1, 25),
)

_LIBRARY_BOOKS = (
    ("minecraft:sharpness", 3),
    ("minecraft:protection", 3),
    ("minecraft:efficiency", 3),
    ("minecraft:unbreaking", 3),
    ("minecraft:power", 3),
    ("minecraft:mending", 1),
)

_DESERT_PYRAMID_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("diamond", 1, 3, 20),
    ("iron_ingot", 1, 5, 50),
    ("gold_ingot", 2, 7, 50),
    ("emerald", 1, 3, 30),
    ("saddle", 1, 1, 25),
    ("golden_apple", 1, 1, 18),
    ("gunpowder", 1, 8, 55),
    ("bone", 2, 8, 65),
    ("rotten_flesh", 3, 7, 65),
    ("spider_eye", 1, 3, 45),
    ("sand", 4, 8, 45),
)

_JUNGLE_TEMPLE_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("diamond", 1, 3, 25),
    ("emerald", 1, 3, 35),
    ("iron_ingot", 1, 5, 55),
    ("gold_ingot", 2, 7, 50),
    ("bamboo", 1, 3, 45),
    ("saddle", 1, 1, 20),
    ("bone", 4, 6, 70),
    ("rotten_flesh", 3, 7, 65),
)

_WOODLAND_MANSION_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("diamond", 1, 2, 25),
    ("emerald", 1, 3, 40),
    ("totem_of_undying", 1, 1, 15),
    ("name_tag", 1, 1, 35),
    ("redstone", 1, 4, 55),
    ("bone", 1, 8, 60),
    ("gunpowder", 1, 8, 55),
    ("golden_apple", 1, 1, 15),
    ("iron_ingot", 1, 4, 45),
)

_PILLAGER_OUTPOST_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("dark_oak_log", 2, 5, 65),
    ("iron_ingot", 1, 3, 40),
    ("carrot", 3, 5, 60),
    ("potato", 2, 5, 60),
    ("wheat", 3, 5, 60),
    ("arrow", 4, 12, 70),
    ("experience_bottle", 1, 2, 35),
    ("tripwire_hook", 1, 3, 30),
)

_SHIPWRECK_MAP_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("paper", 2, 10, 80),
    ("feather", 1, 5, 50),
    ("clock", 1, 1, 25),
)

_SHIPWRECK_SUPPLY_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("paper", 1, 12, 70),
    ("wheat", 8, 21, 70),
    ("potato", 2, 6, 65),
    ("coal", 2, 8, 65),
    ("rotten_flesh", 5, 16, 60),
    ("moss_block", 1, 4, 30),
)

_SHIPWRECK_TREASURE_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("iron_ingot", 2, 6, 75),
    ("gold_ingot", 1, 5, 60),
    ("emerald", 1, 5, 45),
    ("diamond", 1, 2, 20),
    ("lapis_lazuli", 1, 10, 50),
    ("experience_bottle", 1, 2, 25),
)

_OCEAN_RUIN_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("coal", 1, 4, 65),
    ("wheat", 2, 3, 55),
    ("gold_nugget", 1, 3, 45),
    ("emerald", 1, 2, 25),
    ("fishing_rod", 1, 1, 30),
    ("trident", 1, 1, 8),
)

_BURIED_TREASURE_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("iron_ingot", 2, 6, 80),
    ("gold_ingot", 2, 5, 70),
    ("emerald", 4, 8, 65),
    ("diamond", 1, 2, 45),
    ("prismarine_crystals", 1, 5, 45),
    ("tnt", 1, 2, 35),
    ("cooked_cod", 2, 4, 65),
)

_IGLOO_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("gold_nugget", 1, 3, 60),
    ("coal", 1, 4, 65),
    ("apple", 1, 3, 65),
    ("emerald", 1, 1, 25),
    ("wheat", 2, 3, 50),
)

_DUNGEON_LOOT: tuple[tuple[str, int, int, int], ...] = (
    ("saddle", 1, 1, 28),
    ("name_tag", 1, 1, 28),
    ("golden_apple", 1, 1, 18),
    ("iron_ingot", 1, 4, 55),
    ("gold_ingot", 1, 4, 35),
    ("redstone", 1, 4, 50),
    ("bread", 1, 2, 60),
    ("gunpowder", 1, 8, 55),
    ("string", 1, 8, 55),
    ("bucket", 1, 1, 30),
    ("music_disc_13", 1, 1, 12),
    ("music_disc_cat", 1, 1, 12),
)


class VillagePopulationModule:
    """Zero-idle-task spawner populating confirmed Villages, Strongholds, Witch Huts & Nether Fortresses."""

    def __init__(
        self,
        entities,
        *instances,
        trading=None,
        containers=None,
        activate=None,
        max_chunks: int = 4096,
        max_spawners: int = 256,
        rng=None,
    ) -> None:
        if type(max_chunks) is not int or not 16 <= max_chunks <= 65536:
            raise ValueError("max_chunks must be 16..65536")
        if type(max_spawners) is not int or max_spawners < 0:
            raise ValueError("max_spawners must be a nonnegative integer")
        if activate is not None and not callable(activate):
            raise ValueError("activate must be callable")
        self.entities = entities
        self.trading = trading
        self.containers = containers
        self.activate = activate
        self.max_chunks = max_chunks
        self.max_spawners = max_spawners
        self.rng = random.Random() if rng is None else rng
        self._requested = instances
        self._instances: set[str] = set()
        # Only one-time population is tracked. The flag records spawner presence.
        self._populated: OrderedDict[tuple[str, int, int], bool] = OrderedDict()
        self._spawners: OrderedDict[tuple[str, int, int], tuple] = OrderedDict()
        self._spawner_count = 0
        self._owned: set[object] = set()
        self._active = False
        self._context = None
        self._chest_names: frozenset[str] = frozenset(("chest", "trapped_chest"))
        self._spawner_id = -1
        self._worker = None

    @staticmethod
    def _supported_world(world) -> bool:
        gen = getattr(world, "generator", None)
        return isinstance(gen, (LandscapeGenerator, NetherGenerator)) and bool(getattr(gen, "structures", False))

    def setup(self, context) -> None:
        if self._active or not self.entities._active or self.entities.server is not context.server:
            raise ValueError("install matching LivingEntitiesModule first")
        self._context = context
        self._active = True
        self._spawner_id = interaction_data().by_name["spawner"].default
        self._collision = ItemPhysics()
        worlds = self._requested or tuple(w for w in context.server.instances.values() if self._supported_world(w))
        for world in worlds:
            inst = context.server.instances[world] if isinstance(world, str) else world
            if self._supported_world(inst):
                self._instances.add(inst.name)
        self._requested = ()
        context.provide("villages", self)
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.add_cleanup(context.server.observe_instance_removals(self._on_instance_removed))
        context.on(EntityDeathEvent, lambda event: self._forget(event.entity))
        context.on(PlayerViewEvent, self.on_view)
        context.on(PlayerPositionEvent, self._on_position)
        context.on(PlayerWorldChangedEvent, self._on_player_change)
        context.on(PlayerGameModeChangedEvent, self._on_player_change)
        context.on(PlayerLeaveEvent, lambda e: self._maybe_stop_worker())

    def attach(self, world) -> None:
        if self._active and self._supported_world(world):
            self._instances.add(world.name)

    def _release(self) -> None:
        self._active = False
        self._populated.clear()
        self._spawners.clear()
        self._spawner_count = 0
        self._instances.clear()
        self._context = None

    def _forget(self, entity) -> None:
        self._owned.discard(entity)

    def _on_instance_removed(self, world) -> None:
        self._instances.discard(world.name)
        for key in tuple(self._populated):
            if key[0] == world.name:
                self._populated.pop(key, None)
        for key in tuple(self._spawners):
            if key[0] == world.name:
                self._spawner_count -= len(self._spawners.pop(key))
        self._maybe_stop_worker()
        for ent in tuple(self._owned):
            if ent.instance is world:
                self.entities._retire(ent)

    def _remember_spawners(self, key, rows):
        if not rows or not self.max_spawners:
            return
        rows = rows[:self.max_spawners]
        self._spawner_count -= len(self._spawners.pop(key, ()))
        self._spawners[key] = rows
        self._spawner_count += len(rows)
        while self._spawner_count > self.max_spawners:
            self._spawner_count -= len(self._spawners.popitem(last=False)[1])

    def _nearby_spawners(self, player):
        world = player.instance
        if (world is None or world.name not in self._instances or player.game_mode == 3
                or player.connection.closing or not player.connection.play_joined):
            return
        x, y, z = player.position
        cx, cz = math.floor(x) // 16, math.floor(z) // 16
        for ax in range(cx - 1, cx + 2):
            for az in range(cz - 1, cz + 2):
                key = (world.name, ax, az)
                rows = self._spawners.get(key)
                if not rows or not player.has_chunk(ax, az):
                    continue
                for row in rows:
                    sx, sy, sz, _ = row
                    if (x - sx - 0.5) ** 2 + (y - sy) ** 2 + (z - sz - 0.5) ** 2 <= 256.0:
                        yield key, row

    def _active_spawners(self):
        if not self._active or self._context is None or not self._spawners:
            return
        server = self._context.server
        for name in self._instances:
            world = server.instances.get(name)
            if world is not None:
                for player in world.players:
                    yield from self._nearby_spawners(player)

    def _on_position(self, event):
        if self._spawners and self._worker is None:
            self._ensure_spawner_worker(event.player)

    def _on_player_change(self, event):
        self._maybe_stop_worker()
        self._on_position(event)

    def _maybe_stop_worker(self) -> None:
        if self._worker is not None and not any(self._active_spawners()):
            self._worker.cancel()

    def _ensure_spawner_worker(self, player=None) -> None:
        if self._worker is not None or not self._active or not self._spawners:
            return
        if not any(self._active_spawners() if player is None else self._nearby_spawners(player)):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._spawner_loop(), name="voidmc-spawners")
        self._worker.add_done_callback(self._worker_done)

    def _worker_done(self, task):
        if self._worker is task:
            self._worker = None
            if not task.cancelled() and (error := task.exception()) is not None:
                from ..log import get_logger
                get_logger("villages").error("Spawner task failed", exc_info=error)
                return
            # A player may have returned between cancellation and this callback.
            self._ensure_spawner_worker()

    async def _spawner_loop(self) -> None:
        while any(self._active_spawners()):
            await asyncio.sleep(12.0)
            await self.tick_spawners()

    async def tick_spawners(self) -> int:
        if not self._active or not self.entities._active or not self._spawners:
            return 0
        server = self._context.server
        spawned_worlds = set()
        spawned = 0
        # Deduplicate overlapping player views before reading any terrain.
        for key, row in dict.fromkeys(self._active_spawners()):
            sx, sy, sz, species = row
            world = server.instances.get(key[0])
            if world is None or world.get_block(sx, sy, sz) != self._spawner_id:
                remaining = tuple(r for r in self._spawners.pop(key) if r != row)
                self._spawner_count -= 1
                if remaining:
                    self._spawners[key] = remaining
                continue
            kind = living_entity_types().get(species)
            if kind is None:
                continue
            room = 6
            for _ in self.entities._nearby_species(world, (sx, sy, sz), 12, species):
                room -= 1
                if not room:
                    break
            if not room:
                continue
            cache = {}
            for _ in range(min(room, self.rng.randint(1, 2))):
                if len(self.entities._entities) >= self.entities.max_entities:
                    break
                px = sx + 0.5 + self.rng.uniform(-2.2, 2.2)
                pz = sz + 0.5 + self.rng.uniform(-2.2, 2.2)
                bx, bz = math.floor(px), math.floor(pz)
                py = sy if self._collision.state(world, bx, sy, bz, cache) == 0 else sy + 1
                radius = kind.width * 0.5
                body = (px - radius, py, pz - radius, px + radius, py + kind.height, pz + radius)
                if (py + kind.height > world.encoder.min_y + world.encoder.height
                        or self._collision.state(world, bx, py, bz, cache) != 0
                        or self.entities._intersects_body(world, body)
                        or not self._collision.clear(world, body, cache)):
                    continue
                try:
                    ent = self.entities.create(world, species, (px, py, pz), max_health=20.0)
                except (MemoryError, ValueError):
                    break
                if self.activate is not None:
                    try:
                        self.activate(ent)
                    except MemoryError:
                        pass
                if self.entities.contains(ent):
                    self._owned.add(ent)
                    spawned += 1
                    spawned_worlds.add(world)
        for world in spawned_worlds:
            await self.entities.refresh(instance=world)
        return spawned

    def _populate_chest(self, world, x: int, y: int, z: int, loot_kind: str) -> None:
        containers = self.containers or getattr(world.server, "_chest_containers", None)
        if containers is None or not containers._active:
            return
        if not world.encoder.min_y <= y < world.encoder.min_y + world.encoder.height:
            return
        bname = interaction_data().block(world.get_block(x, y, z)).name
        if bname not in self._chest_names:
            return
        if (world, x, y, z) in containers._blocks:
            return
        menu = containers._anchored_menu(world, ((x, y, z),))
        if menu is None or any(menu._slots):
            return
        tables = {
            "blacksmith": _BLACKSMITH_LOOT,
            "stronghold_library": _STRONGHOLD_LIBRARY_LOOT,
            "stronghold_corridor": _STRONGHOLD_CORRIDOR_LOOT,
            "fortress": _FORTRESS_LOOT,
            "desert_pyramid": _DESERT_PYRAMID_LOOT,
            "jungle_temple": _JUNGLE_TEMPLE_LOOT,
            "woodland_mansion": _WOODLAND_MANSION_LOOT,
            "pillager_outpost": _PILLAGER_OUTPOST_LOOT,
            "shipwreck_map": _SHIPWRECK_MAP_LOOT,
            "shipwreck_supply": _SHIPWRECK_SUPPLY_LOOT,
            "shipwreck_treasure": _SHIPWRECK_TREASURE_LOOT,
            "ocean_ruin": _OCEAN_RUIN_LOOT,
            "buried_treasure": _BURIED_TREASURE_LOOT,
            "igloo_chest": _IGLOO_LOOT,
            "simple_dungeon": _DUNGEON_LOOT,
        }
        table = tables.get(loot_kind, _HOUSE_LOOT)
        gdata = containers.inventory.data
        seed = (x * 73856093) ^ (y * 19349663) ^ (z * 83492791) ^ world.generator.seed
        local_rng = random.Random(seed)
        slots = list(range(27))
        local_rng.shuffle(slots)
        changes = []
        slot_cursor = 0

        def _put_special(stack: ItemStack) -> None:
            nonlocal slot_cursor
            if slot_cursor < 27:
                changes.append((slots[slot_cursor], stack))
                slot_cursor += 1

        if loot_kind == "buried_treasure":
            try:
                _put_special(ItemStack(gdata.item_id("heart_of_the_sea"), 1))
                _put_special(ItemStack(gdata.item_id("potion"), 1).with_potion("water_breathing"))
            except ValueError:
                pass
        elif loot_kind == "igloo_chest":
            try:
                _put_special(ItemStack(gdata.item_id("golden_apple"), 1))
                _put_special(ItemStack(gdata.item_id("splash_potion"), 1).with_potion("weakness"))
            except ValueError:
                pass
        elif loot_kind == "shipwreck_map":
            try:
                si = world.server.service("special_items")
                mid = None
                if si is not None and si._active:
                    mid = si.allocate_map(world, x, z, scale=1, explored_only=True)
                if mid is None:
                    # No backing record: keep the loot usable without inventing an ID.
                    _put_special(ItemStack(gdata.item_id("map"), 1))
                else:
                    _put_special(ItemStack(gdata.item_id("filled_map"), 1).with_map_id(mid))
                _put_special(ItemStack(gdata.item_id("compass"), 1))
            except ValueError:
                pass
        elif loot_kind == "pillager_outpost":
            try:
                _put_special(ItemStack(gdata.item_id("crossbow"), 1))
                if local_rng.randrange(100) < 35:
                    _put_special(ItemStack(gdata.item_id("goat_horn"), 1).with_instrument(local_rng.randrange(8)))
                if local_rng.randrange(100) < 35:
                    _put_special(ItemStack(gdata.item_id("ominous_bottle"), 1).with_ominous_amplifier(local_rng.randrange(5)))
            except ValueError:
                pass

        for item_name, lo, hi, pct in table:
            if slot_cursor >= 12:
                break
            if local_rng.randrange(100) >= pct:
                continue
            try:
                iid = gdata.item_id(item_name)
            except ValueError:
                continue
            cnt = local_rng.randint(lo, hi)
            changes.append((slots[slot_cursor], ItemStack(iid, cnt)))
            slot_cursor += 1
        if loot_kind in ("stronghold_library", "desert_pyramid", "woodland_mansion") and slot_cursor < 26:
            if loot_kind == "stronghold_library" or local_rng.randrange(100) < 30:
                try:
                    book_id = gdata.item_id("enchanted_book")
                    ench_name, ench_lvl = local_rng.choice(_LIBRARY_BOOKS)
                    changes.append((slots[slot_cursor], ItemStack(book_id, 1).with_stored_enchantments({ench_name: ench_lvl})))
                except (ValueError, KeyError):
                    pass
        if changes:
            menu._apply_slots(changes)

    async def populate_chunk(self, world, cx: int, cz: int) -> int:
        """Populate structure spawns, spawners, and chests in confirmed chunk `(cx, cz)`."""
        if not self._active or not self.entities._active or world.name not in self._instances:
            return 0
        gen = world.generator
        if not self._supported_world(world):
            return 0
        key = (world.name, cx, cz)
        mod = structures if isinstance(gen, LandscapeGenerator) else nether_fortress
        if key in self._populated:
            self._populated.move_to_end(key)
            # The active spawner budget can be smaller than the one-time loot history.
            if key in self._spawners:
                self._spawners.move_to_end(key)
            elif self._populated[key] and self.max_spawners:
                self._remember_spawners(key, mod.spawners_in_chunk(gen, cx, cz))
            return 0
        chests, spawners, rows = mod.population_in_chunk(gen, cx, cz)
        if spawners:
            self._remember_spawners(key, spawners)
        if not chests and not rows:
            return 0
        self._populated[key] = bool(spawners)
        while len(self._populated) > self.max_chunks:
            self._populated.popitem(last=False)

        for x, y, z, loot_kind in chests:
            self._populate_chest(world, x, y, z, loot_kind)
            if loot_kind == "jungle_temple":
                mech = getattr(world.server, "_mechanisms", None)
                if mech is not None and mech._active:
                    try:
                        arrow_id = mech.inventory.data.item_id("arrow")
                    except ValueError:
                        arrow_id = -1
                    if arrow_id >= 0:
                        disp_pos = (x + 1, y, z - 4)
                        if interaction_data().block(world.get_block(*disp_pos)).name == "dispenser":
                            st = mech.hopper_storage(world, disp_pos, "dispenser", create=True)
                            if st is not None and not any(st._slots):
                                st._apply_slots(((0, ItemStack(arrow_id, 16)),))

        if not rows:
            return 0

        spawned = 0
        trading = self.trading or (self._context.server.service("trading") if self._context is not None else None)
        hp_table = {
            "iron_golem": 100.0, "elder_guardian": 80.0, "camel": 32.0, "guardian": 30.0,
            "witch": 26.0, "evoker": 24.0, "vindicator": 24.0, "pillager": 24.0,
            "cat": 10.0, "cow": 10.0, "pig": 10.0, "sheep": 8.0, "silverfish": 8.0,
        }
        for wx, wy, wz, kind, profession in rows:
            if len(self.entities._entities) >= self.entities.max_entities:
                break
            max_hp = hp_table.get(kind, 20.0)
            try:
                entity = self.entities.create(
                    world,
                    kind,
                    (wx + 0.5, float(wy), wz + 0.5),
                    max_health=max_hp,
                    rotation=(self.rng.random() * 360.0, 0.0),
                )
            except (MemoryError, ValueError):
                continue
            if trading is not None and trading._active and kind == "villager" and profession is not None:
                try:
                    trading.set_profession(entity, profession)
                except ValueError:
                    pass
            if self.activate is not None:
                try:
                    self.activate(entity)
                except MemoryError:
                    pass
            if self.entities.contains(entity):
                self._owned.add(entity)
                spawned += 1
        if spawned:
            await self.entities.refresh(instance=world)
        return spawned

    async def on_view(self, event: PlayerViewEvent) -> None:
        if not self._active or not event.confirmed:
            return
        world = event.player.instance
        if world is None or world.name not in self._instances:
            return
        for cx, cz in event.confirmed:
            if not self._active or event.player.instance is not world:
                break
            await self.populate_chunk(world, cx, cz)
        self._on_position(event)

    async def close(self) -> None:
        worker = self._worker
        self._release()
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        worlds = set()
        for ent in tuple(self._owned):
            if self.entities._retire(ent):
                worlds.add(ent.instance)
        self._owned.clear()
        for world in worlds:
            if self.entities._active:
                await self.entities.refresh(instance=world)
