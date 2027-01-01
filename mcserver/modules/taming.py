"""Opt-in Pet Taming & Mounts: Wolf, Cat, Parrot, Fox, Axolotl, Allay, and Horse/Donkey/Mule/Llama inventory UI."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time

from ..events import (
    EntityDeathEvent,
    InventoryPacketEvent,
    PacketReceiveEvent,
    PlayerAttackEvent,
    PlayerDamageEvent,
    PlayerEntityInteractEvent,
    PlayerFlightEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..player import Player
from ..potions import POTION_CONTENTS
from ..world.navigation import flight_clear, flight_detour
from ..world.block_ray import BlockRay
from ..interaction_data import interaction_data
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import EntityMetadata
from ..protocol.packets.gameplay import (
    BlockAck,
    CloseContainer,
    CloseScreen,
    ContainerClick,
    ContainerContent,
    ItemStack,
    PlayerAction,
    UseItemOn,
)
from ..protocol.packets.protocol_extra import OpenHorseWindow, SetPassengers
from ..protocol.packets.vitals import EntityStatus
from ..protocol.state import State
from ..world.durability import damage_stack
from .block_interaction import publish_changes
from .inventory import InventoryClicks, copy_inventory, snapshot

_WOLF_MEATS = frozenset((
    "beef", "cooked_beef", "porkchop", "cooked_porkchop",
    "chicken", "cooked_chicken", "mutton", "cooked_mutton",
    "rabbit", "cooked_rabbit", "rotten_flesh",
))
_CAT_FISH = frozenset(("cod", "salmon"))
_PARROT_SEEDS = frozenset((
    "wheat_seeds", "melon_seeds", "pumpkin_seeds",
    "beetroot_seeds", "torchflower_seeds", "pitcher_pod",
))
_FOX_BERRIES = frozenset(("sweet_berries", "glow_berries"))
_HORSE_KINDS = frozenset(("horse", "donkey", "mule", "llama", "camel"))
_HORSE_FOODS = frozenset(("sugar", "wheat", "apple", "golden_carrot", "golden_apple", "hay_block"))
_CAMEL_FOODS = frozenset(("cactus",))
# 26.1 gameplay/cat_morning_gift: six weights of 10, then 2 for membrane.
_MORNING_GIFTS = (
    "rabbit_hide", "rabbit_foot", "chicken", "feather",
    "rotten_flesh", "string", "phantom_membrane",
)
_AQUATIC_HOSTILES = frozenset((
    "drowned", "guardian", "elder_guardian", "squid", "glow_squid",
    "cod", "salmon", "pufferfish", "tropical_fish",
))
_DYE_COLORS = (
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
    "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black",
)
_HORSE_ARMOR_POINTS = {
    "leather_horse_armor": 3.0,
    "copper_horse_armor": 4.0,
    "iron_horse_armor": 5.0,
    "golden_horse_armor": 7.0,
    "diamond_horse_armor": 11.0,
}


@dataclass(slots=True)
class _PetState:
    entity: object
    owner_uuid: object
    species: str
    sitting: bool = False
    saddled: bool = False
    target: object = None
    next_action_at: float = 0.0
    collar_color: int = 14
    variant: int = 0
    armor: ItemStack | None = None
    saddle: ItemStack | None = None
    chested: bool = False
    chest_slots: list = field(default_factory=list)
    strength: int = 3
    held_item: ItemStack | None = None
    trusted: list = field(default_factory=list)


@dataclass(slots=True)
class _AllayState(_PetState):
    note_block_pos: tuple | None = None
    note_block_until: float = 0.0
    cargo: object = None
    waypoints: tuple = ()
    blocked: int = 0
    ignored_item: int = 0
    ignore_until: float = 0.

    def drop(self, destination=None):
        if self.cargo is None:
            return False
        cargo, self.cargo = self.cargo, None
        self.waypoints = ()
        self.blocked = 0
        if self.entity.instance is not cargo.item.instance:
            destination = cargo.item.position
        return cargo.release(self.entity.position if destination is None else destination)


@dataclass(slots=True)
class _MountSession:
    player: object
    inventory: object
    pet: _PetState
    window: int
    columns: int
    state: int = 0
    drag: int = -1
    drag_slots: int = 0


class _MountClickPlan(InventoryClicks):
    __slots__ = ("slots", "cursor", "state", "drag", "drag_slots", "pet", "inv_mod", "cols")

    def __init__(self, session: _MountSession, inv_mod) -> None:
        self.pet = session.pet
        self.inv_mod = inv_mod
        self.cols = session.columns
        chest_len = 3 * session.columns if session.pet.chested else 0
        while len(session.pet.chest_slots) < chest_len:
            session.pet.chest_slots.append(None)
        inv = session.inventory
        self.slots = [session.pet.saddle, session.pet.armor, *session.pet.chest_slots[:chest_len], *inv.slots[9:45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag, self.drag_slots = session.drag, session.drag_slots

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF

    def slot_range(self):
        return range(len(self.slots))

    def quick_move_targets(self, slot: int):
        base = 2 + (3 * self.cols if self.pet.chested else 0)
        return range(base + 35, base - 1, -1) if slot < base else range(base)

    def hotbar_slot(self, button: int) -> int:
        base = 2 + (3 * self.cols if self.pet.chested else 0)
        return base + 27 + button

    def accepts(self, slot: int, item: ItemStack, data=None) -> bool:
        if slot == 0:
            if self.pet.species == "llama":
                return False
            return data.item_name(item.item_id).removeprefix("minecraft:") == "saddle"
        if slot == 1:
            name = data.item_name(item.item_id).removeprefix("minecraft:")
            if self.pet.species == "horse":
                return name in _HORSE_ARMOR_POINTS
            if self.pet.species == "llama":
                return name.endswith("_carpet")
            return False
        return True


class TamingModule:
    """Lazy 10 Hz companion pets, shoulders, Axolotls, Allays, Foxes, and Mount Inventory UI."""

    def __init__(
        self,
        inventory,
        entities,
        *,
        motion=None,
        vitals=None,
        items=None,
        effects=None,
        max_pets: int = 256,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.entities = entities
        self.motion = motion
        self.vitals = vitals
        self.items = items
        self.effects = effects
        self.max_pets = max_pets
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng

        self._context = None
        self.server = None
        self._active = False
        self._pets: dict[object, _PetState] = {}
        self._detours_left = 0
        self._owners: dict[object, set[object]] = {}
        self._shoulders: dict[object, list[tuple[int, object]]] = {}  # player -> [(variant, name/None)]
        self._mount_sessions: dict[object, _MountSession] = {}

        self._saddle_id = -1
        self._bone_id = -1
        self._chest_id = -1
        self._wolf_armor_id = -1
        self._scute_id = -1
        self._shears_id = -1
        self._bucket_id = -1
        self._water_bucket_id = -1
        self._axolotl_bucket_id = -1
        self._unbreaking = -1
        self._dye_ids: dict[int, int] = {}
        self._wolf_food_ids: frozenset[int] = frozenset()
        self._cat_food_ids: frozenset[int] = frozenset()
        self._parrot_seed_ids: frozenset[int] = frozenset()
        self._fox_berry_ids: frozenset[int] = frozenset()
        self._horse_food_ids: frozenset[int] = frozenset()
        self._worker = None
        self._removers: list = []

    def setup(self, context) -> None:
        server = context.server
        if self._active or hasattr(server, "_taming"):
            raise ValueError("only one TamingModule may be installed")
        inv_ctx = getattr(self.inventory, "_context", None)
        if inv_ctx is None or inv_ctx._closed or inv_ctx.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if not self.entities._active or self.entities.server is not server:
            raise ValueError("install matching LivingEntitiesModule first")
        self._context = context
        self.server = server
        self._active = True

        gdata = self.inventory.data

        def _try(name: str) -> int:
            try:
                return gdata.item_id(name)
            except ValueError:
                return -1

        self._saddle_id = _try("saddle")
        self._bone_id = _try("bone")
        self._chest_id = _try("chest")
        self._wolf_armor_id = _try("wolf_armor")
        self._scute_id = _try("armadillo_scute")
        self._shears_id = _try("shears")
        self._bucket_id = _try("bucket")
        self._water_bucket_id = _try("water_bucket")
        self._axolotl_bucket_id = _try("axolotl_bucket")
        self._dye_ids = {idx: iid for idx, col in enumerate(_DYE_COLORS) if (iid := _try(f"{col}_dye")) >= 0}
        # invert for lookup item_id -> dye index 0..15
        self._dye_by_item = {iid: idx for idx, iid in self._dye_ids.items()}
        self._wolf_food_ids = frozenset(i for n in _WOLF_MEATS if (i := _try(n)) >= 0)
        self._cat_food_ids = frozenset(i for n in _CAT_FISH if (i := _try(n)) >= 0)
        self._parrot_seed_ids = frozenset(i for n in _PARROT_SEEDS if (i := _try(n)) >= 0)
        self._fox_berry_ids = frozenset(i for n in _FOX_BERRIES if (i := _try(n)) >= 0)
        self._horse_food_ids = frozenset(i for n in _HORSE_FOODS if (i := _try(n)) >= 0)
        self._camel_food_ids = frozenset(i for n in _CAMEL_FOODS if (i := _try(n)) >= 0)
        try:
            self._unbreaking = server.registries.index_of("minecraft:enchantment", "minecraft:unbreaking")
        except KeyError:
            self._unbreaking = -1

        server._taming = self
        context.provide("taming", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(inv_ctx.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget_entity))
        context.add_cleanup(self.entities.observe_metadata(self._metadata))
        context.add_cleanup(self.entities.observe_damage_commits(self._on_pet_damage_commit))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        existing_eq = getattr(self.entities, "_equipment_providers", {})
        for sp in ("wolf", "horse", "donkey", "mule", "llama", "camel", "fox", "allay"):
            if sp not in existing_eq:
                self._removers.append(self.entities.observe_equipment(sp, self._equipment_pairs))

        context.on(InventoryPacketEvent, self.on_mount_packet, priority=-64)
        context.on(PacketReceiveEvent, self.on_raw_packet, priority=-58)
        context.on(PlayerEntityInteractEvent, self.on_interact, priority=10)
        context.on(PlayerAttackEvent, self.on_player_attack, priority=20)
        context.on(PlayerDamageEvent, self.on_player_damage, priority=20)
        context.on(PlayerPositionEvent, self.on_player_position, priority=30)
        context.on(PlayerViewEvent, self._on_view)
        context.on(PlayerFlightEvent, self.on_player_flight)
        context.on(EntityDeathEvent, self.on_entity_death, priority=20)
        context.on(PlayerLeaveEvent, self._on_owner_leave)
        context.on(PlayerWorldResetEvent, self._on_owner_leave)

    def _clear(self) -> None:
        self._active = False
        for r in self._removers:
            r()
        self._removers.clear()
        if self.server is not None and getattr(self.server, "_taming", None) is self:
            delattr(self.server, "_taming")
        for pet in self._pets.values():
            if isinstance(pet, _AllayState):
                pet.drop()
        self._pets.clear()
        self._owners.clear()
        self._shoulders.clear()
        self._mount_sessions.clear()
        self.server = None
        self._context = None

    def _forget_entity(self, ent) -> None:
        pet = self._pets.pop(ent, None)
        if pet is not None:
            if isinstance(pet, _AllayState):
                pet.drop()
            bucket = self._owners.get(pet.owner_uuid)
            if bucket is not None:
                bucket.discard(ent)
                if not bucket:
                    self._owners.pop(pet.owner_uuid, None)
            for p, sess in tuple(self._mount_sessions.items()):
                if sess.pet is pet:
                    self._mount_sessions.pop(p, None)
        for other in self._pets.values():
            if other.target is ent:
                other.target = None

    def _remove_instance(self, inst) -> None:
        for ent in tuple(self._pets):
            if ent.instance is inst:
                self._forget_entity(ent)

    def _on_owner_leave(self, event) -> None:
        p = event.player
        self._mount_sessions.pop(p, None)
        self._shoulders.pop(p, None)
        for pet in self._pets.values():
            if isinstance(pet, _AllayState) and pet.owner_uuid == p.uuid:
                pet.drop()
            if pet.target is p:
                pet.target = None

    def pet_state(self, entity) -> _PetState | None:
        return self._pets.get(entity)

    def mount_armor_points(self, entity) -> float:
        pet = self._pets.get(entity)
        if pet is None or pet.armor is None:
            return 0.0
        name = self.inventory.data.item_name(pet.armor.item_id).removeprefix("minecraft:")
        return _HORSE_ARMOR_POINTS.get(name, 0.0)

    def repel_vector(self, entity) -> tuple[float, float] | None:
        """Local 26.1 cat, ocelot and wolf avoidance. Wild animals count too."""
        kind = entity.kind.name
        flying = kind == "phantom"
        if flying:
            threats = ("cat",)
        elif kind == "creeper":
            threats = ("cat", "ocelot")
        elif kind == "skeleton":
            threats = ("wolf",)
        else:
            return None
        world = entity.instance
        x, y, z = entity.position
        # PhantomSweepAttackGoal uses the body expanded by 16 on each axis.
        radius = 16. + entity.width * .5 + .5 if flying else 6.
        nearest = None
        best = math.inf
        for cx in range(math.floor(x-radius)//16, math.floor(x+radius)//16+1):
            for cz in range(math.floor(z-radius)//16, math.floor(z+radius)//16+1):
                for identity in self.entities._cells.get((world, cx, cz), ()):
                    actor = self.entities.get(identity)
                    if actor is None or actor.kind.name not in threats or actor.dead:
                        continue
                    ax, ay, az = actor.position
                    dx, dy, dz = x-ax, y-ay, z-az
                    squared = dx*dx + dy*dy + dz*dz
                    if squared > best or (squared == best and identity > nearest.entity_id):
                        continue
                    if flying:
                        extent = 16. + (entity.width + actor.width)*.5
                        if (abs(dx) >= extent or abs(dz) >= extent or dy >= 16. + actor.height
                                or -dy >= 16. + entity.height):
                            continue
                    else:
                        if squared > 36. or dy >= 3. + actor.height or -dy >= 3. + entity.height:
                            continue
                        origin = (x, y + entity.height*.85, z)
                        ray = (-dx, ay + actor.height*.85 - origin[1], -dz)
                        if BlockRay.projectile_block(world, origin, ray) is not None:
                            continue
                    nearest, best = actor, squared
        if nearest is None:
            return None
        dx, dz = x-nearest.position[0], z-nearest.position[2]
        length = math.hypot(dx, dz)
        return (dx/length, dz/length) if length > 1e-8 else (1., 0.)

    async def on_player_wake_dawn(self, player) -> None:
        """Cats near sleeping owners drop morning gifts on dawn wake."""
        if not self._active or self.items is None or not self.items._active:
            return
        for ent in tuple(self._owners.get(player.uuid, ())):
            pet = self._pets.get(ent)
            if pet is not None and pet.species == "cat" and not pet.sitting and not ent.dead and ent.instance is player.instance:
                if math.dist(ent.position, player.position) <= 10.0 and self.rng.random() < 0.7:
                    gname = _MORNING_GIFTS[self.rng.randrange(62) // 10]
                    try:
                        gid = self.inventory.data.item_id(gname)
                        gift = self.items.reserve(ent.instance, ((ItemStack(gid), ent.position, (0., .15, 0.)),))
                    except ValueError:
                        continue
                    except MemoryError:
                        return
                    with gift:
                        gift.commit()
                        await gift.publish()

    async def on_note_block_played(self, world, pos: tuple[int, int, int]) -> None:
        now = self.clock()
        center = (pos[0] + .5, pos[1] + .5, pos[2] + .5)
        for ent, pet in self._pets.items():
            if (pet.species == "allay" and ent.instance is world and math.dist(ent.position, center) <= 16.
                    and (now >= pet.note_block_until or pet.note_block_pos == pos)):
                pet.note_block_pos = pos
                pet.note_block_until = now + 30.
                pet.next_action_at = now

    def _metadata(self, entity) -> tuple:
        pet = self._pets.get(entity)
        if pet is None:
            return ()
        sp = pet.species
        if sp == "wolf":
            fl = (0x01 if pet.sitting else 0) | (0x04 if pet.owner_uuid is not None else 0)
            return ((18, 0, fl), (19, 13, pet.owner_uuid), (21, 1, pet.collar_color))
        if sp == "cat":
            fl = (0x01 if pet.sitting else 0) | (0x04 if pet.owner_uuid is not None else 0)
            return ((18, 0, fl), (19, 13, pet.owner_uuid), (23, 1, pet.collar_color))
        if sp == "parrot":
            fl = (0x01 if pet.sitting else 0) | (0x04 if pet.owner_uuid is not None else 0)
            return ((18, 0, fl), (19, 13, pet.owner_uuid), (20, 1, pet.variant))
        if sp == "horse":
            return ((18, 0, 0x02 if pet.owner_uuid is not None else 0), (19, 1, pet.variant))
        if sp in ("donkey", "mule"):
            return ((18, 0, 0x02 if pet.owner_uuid is not None else 0), (19, 8, pet.chested))
        if sp == "llama":
            return ((18, 0, 0x02 if pet.owner_uuid is not None else 0), (19, 8, pet.chested), (20, 1, pet.strength), (21, 1, pet.variant))
        if sp == "fox":
            t0 = pet.trusted[0] if len(pet.trusted) >= 1 else None
            t1 = pet.trusted[1] if len(pet.trusted) >= 2 else None
            return ((18, 1, pet.variant), (19, 0, 1 if pet.sitting else 0), (20, 13, t0), (21, 13, t1))
        if sp == "axolotl":
            return ((18, 1, pet.variant), (19, 8, False), (20, 8, True))
        return ()

    def _equipment_pairs(self, entity) -> tuple:
        pet = self._pets.get(entity)
        if pet is None:
            return ()
        out = []
        if pet.held_item is not None:
            out.append((0, pet.held_item))
        if pet.armor is not None:
            out.append((6, pet.armor))
        if pet.saddle is not None:
            out.append((7, pet.saddle))
        return tuple(out)

    def _on_pet_damage_commit(self, entity, attacker, amount: float) -> None:
        pet = self._pets.get(entity)
        if pet is None:
            return
        if pet.species == "wolf" and pet.armor is not None:
            # Wolf armor absorbs damage to itself until broken
            absorb = max(1, int(math.ceil(amount)))
            mx = self.inventory.data.item_info(pet.armor.item_id)[0]
            worn = damage_stack(pet.armor, absorb, mx, self._unbreaking, self.rng)
            pet.armor = worn
            if amount > 0 and entity.health > 0:
                entity._health = min(entity._max_health, entity._health + amount * 0.85)

    def _on_view(self, event: PlayerViewEvent) -> None:
        if self._pets and self._worker is None:
            self._ensure_worker()

    def _needs_worker(self) -> bool:
        for pet in self._pets.values():
            if not pet.sitting and pet.entity.instance.players and pet.species in (
                    "wolf", "cat", "parrot", "fox", "allay", "axolotl"):
                return True
        return False

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._worker is None and self._needs_worker()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="voidmc-taming")
        self._worker.add_done_callback(lambda t: setattr(self, "_worker", None) if self._worker is t else None)

    async def _run(self) -> None:
        try:
            while self._active and self._needs_worker():
                start = self.clock()
                await self.step()
                if self._active and self._needs_worker():
                    await asyncio.sleep(max(0.0, 0.1 - (self.clock() - start)))
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None

    async def _mount(self, player, entity) -> None:
        vehicles = getattr(self.server, "_vehicles", None)
        if vehicles is not None and vehicles._active:
            await vehicles.mount_living(player, entity)
            return
        packet = SetPassengers(entity.entity_id, (player.entity_id,))
        for viewer in tuple(entity.instance.players):
            if viewer.instance is entity.instance and viewer.connection.play_joined and not viewer.connection.closing:
                try:
                    await viewer.connection.send(packet)
                except (ConnectionError, OSError):
                    pass

    async def _broadcast_status(self, entity, status: int) -> None:
        world = entity.instance
        pkt = EntityStatus(entity.entity_id, status)
        for viewer in tuple(world.players):
            if viewer.instance is world and viewer.connection.play_joined and not viewer.connection.closing:
                if self.entities.visible_to(viewer, entity):
                    try:
                        await viewer.connection.send(pkt)
                    except (ConnectionError, OSError):
                        pass

    def _register_pet(self, entity, owner, species: str, *, saddled: bool = False) -> _PetState:
        pet = self._pets.get(entity)
        if pet is None:
            state = _AllayState if species == "allay" else _PetState
            pet = state(entity=entity, owner_uuid=owner.uuid if owner is not None else None, species=species, saddled=saddled)
            self._pets[entity] = pet
        else:
            pet.owner_uuid = owner.uuid if owner is not None else pet.owner_uuid
            pet.species = species
            pet.saddled = saddled or pet.saddled
        if owner is not None:
            self._owners.setdefault(owner.uuid, set()).add(entity)
        return pet

    async def _consume(self, player, hand: int, item: ItemStack) -> None:
        if player.game_mode != 0:
            return
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return
        slot = 45 if hand else 36 + inv.selected
        if inv.slots[slot] is None:
            return
        inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
        inv.bump()
        await self.inventory.refresh_inventory(player)

    # ------------------------------------------------------------------ Shoulder Parrot Helpers
    async def _sync_shoulder_meta(self, player) -> None:
        sh = self._shoulders.get(player, ())
        left = sh[0][0] if len(sh) >= 1 else None
        right = sh[1][0] if len(sh) >= 2 else None
        pkt = EntityMetadata(player.entity_id, ((19, 19, left), (20, 19, right)))
        for viewer in tuple(player.instance.players):
            if viewer.connection.play_joined and not viewer.connection.closing:
                try:
                    await viewer.connection.send(pkt)
                except (ConnectionError, OSError):
                    pass

    async def dismount_shoulders(self, player) -> int:
        sh = self._shoulders.pop(player, None)
        if not sh:
            return 0
        await self._sync_shoulder_meta(player)
        count = 0
        for variant, _ in sh:
            ent = await self.entities.spawn(player.instance, "parrot", player.position)
            pet = self._register_pet(ent, player, "parrot")
            pet.variant = variant
            await self.entities.refresh_metadata(ent)
            self._ensure_worker()
            count += 1
        return count

    # ------------------------------------------------------------------ Mount Inventory UI (OpenHorseWindow)
    async def open_mount_window(self, player, pet: _PetState) -> bool:
        if not self._active or player in self._mount_sessions:
            return False
        inv = self.inventory.inventories.get(player)
        if inv is None or not self.entities.contains(pet.entity):
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        cols = (3 if pet.species == "llama" else 5) if pet.chested else 0
        if pet.species == "llama" and pet.chested:
            cols = pet.strength
        sess = _MountSession(player, inv, pet, window, cols)
        self._mount_sessions[player] = sess
        plan = _MountClickPlan(sess, self.inventory)
        try:
            await player.connection.send(OpenHorseWindow(window, cols, pet.entity.entity_id))
            await player.connection.send(ContainerContent(sess.state, tuple(plan.slots), inv.cursor, window))
        except (ConnectionError, OSError):
            await self.close_mount_window(player, send=False)
            return False
        return True

    async def close_mount_window(self, player, *, send: bool = True) -> None:
        sess = self._mount_sessions.pop(player, None)
        if sess is None:
            return
        self.inventory.release_menu(player, self, sess.window)
        if send and not player.connection.closing:
            try:
                await player.connection.send(CloseScreen(sess.window))
                await self.inventory.refresh_inventory(player)
            except (ConnectionError, OSError):
                pass

    def _release_axolotl(self, player, inv, slot, item, pos):
        """Commit the animal, water and bucket together before publishing any of them."""
        world = player.instance
        if (player.game_mode not in (0, 1) or not self.inventory._active_in(player, world)
                or self.inventory.inventories.get(player) is not inv or self._bucket_id < 0
                or len(self._pets) >= self.max_pets or not self.inventory.in_view(player, pos)):
            return False, None
        old = world.get_block(*pos)
        water = interaction_data().by_name["water"].default
        if old not in (0, water):
            return False, None
        x, y, z = pos
        try:
            ent = self.entities.create(world, "axolotl", (x + .5, float(y), z + .5))
        except MemoryError:
            return False, None
        if old == 0:
            try:
                changed = world.set_block(*pos, water, fluid=True)
            except MemoryError:
                changed = False
            if not changed:
                self.entities._retire(ent)
                return False, None
        pet = self._register_pet(ent, player, "axolotl")
        pet.variant = item.axolotl_variant or 0
        if player.game_mode == 0:
            inv.slots[slot] = ItemStack(self._bucket_id)
            inv.bump()
        self._ensure_worker()
        return True, water if old == 0 else None

    async def on_mount_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled or not self._active:
            return
        player, inv, pkt = event.player, event.inventory, event.packet

        # Axolotl Bucket placement on block
        if isinstance(pkt, UseItemOn) and pkt.hand in (0, 1) and self._axolotl_bucket_id >= 0:
            slot = 45 if pkt.hand else 36 + inv.selected
            item = inv.slots[slot]
            if item is not None and item.item_id == self._axolotl_bucket_id:
                event.handled = True
                world = player.instance
                faces = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))
                if 0 <= pkt.face < len(faces) and pkt.sequence >= 0 and self.inventory.reachable(player, pkt.location):
                    dx, dy, dz = faces[pkt.face]
                    x, y, z = pkt.location
                    pos = (x + dx, y + dy, z + dz)
                    released, water = self._release_axolotl(player, inv, slot, item, pos)
                    if not released:
                        await self.inventory.correct(player, pos)
                    else:
                        if water is not None:
                            await publish_changes(world, {pos: water}, {pos: 0})
                        await self.entities.refresh(instance=world)
                await self.inventory.sync_player_slot(player, slot)
                if pkt.sequence >= 0:
                    await player.connection.send(BlockAck(pkt.sequence))
                return

        sess = self._mount_sessions.get(player)
        if sess is None:
            return
        if isinstance(pkt, CloseContainer) and pkt.window == sess.window:
            event.handled = True
            await self.close_mount_window(player, send=False)
            return
        if isinstance(pkt, ContainerClick) and pkt.window == sess.window:
            event.handled = True
            if pkt.state != sess.state:
                plan = _MountClickPlan(sess, self.inventory)
                await player.connection.send(ContainerContent(sess.state, tuple(plan.slots), inv.cursor, sess.window))
                return
            plan = _MountClickPlan(sess, self.inventory)
            chest_len = 3 * sess.columns if sess.pet.chested else 0
            base = 2 + chest_len
            if 0 <= pkt.slot < 2 and pkt.mode == 0 and inv.cursor is not None:
                if not plan.accepts(pkt.slot, inv.cursor, self.inventory.data):
                    await player.connection.send(ContainerContent(sess.state, tuple(plan.slots), inv.cursor, sess.window))
                    return
            if plan.click(pkt.slot, pkt.button, pkt.mode, self.inventory.data):
                # Enforce slot 0 saddle & slot 1 armor/carpet constraints
                if (plan.slots[0] is not None and not plan.accepts(0, plan.slots[0], self.inventory.data)) or (
                    plan.slots[1] is not None and not plan.accepts(1, plan.slots[1], self.inventory.data)
                ):
                    plan2 = _MountClickPlan(sess, self.inventory)
                    await player.connection.send(ContainerContent(sess.state, tuple(plan2.slots), inv.cursor, sess.window))
                    return
                sess.pet.saddle = plan.slots[0]
                sess.pet.saddled = plan.slots[0] is not None
                sess.pet.armor = plan.slots[1]
                if chest_len > 0:
                    sess.pet.chest_slots[:] = plan.slots[2:base]
                inv.slots[9:45] = plan.slots[base:base + 36]
                inv.cursor = plan.cursor
                sess.state = (sess.state + 1) & 0x7FFFFFFF
                sess.drag, sess.drag_slots = plan.drag, plan.drag_slots
                inv.bump()
                await self.entities.refresh(instance=sess.pet.entity.instance)
                await player.connection.send(ContainerContent(sess.state, tuple(plan.slots), inv.cursor, sess.window))

    async def on_raw_packet(self, event: PacketReceiveEvent) -> None:
        if not self._active or event.cancelled:
            return
        conn = event.connection
        if conn.state is not State.PLAY or not getattr(conn, "play_joined", False):
            return
        pkt = event.packet
        if isinstance(pkt, PlayerAction) and pkt.action == PlayerAction.OPEN_INVENTORY:
            player = conn.play.player
            vehicles = getattr(self.server, "_vehicles", None)
            if vehicles is not None and (entry := vehicles._riders.get(player)) is not None and entry[0] == "living":
                ent = entry[1]
                pet = self._pets.get(ent)
                if pet is not None and pet.species in _HORSE_KINDS:
                    await self.open_mount_window(player, pet)

    # ------------------------------------------------------------------ Entity Interaction
    async def on_interact(self, event: PlayerEntityInteractEvent) -> None:
        if not self._active or event.cancelled or event.handled:
            return
        ent = event.entity
        if not self.entities.contains(ent) or ent.dead:
            return
        species = ent.kind.name
        player = event.player
        item = event.item
        pet = self._pets.get(ent)

        # 1. Wolf: tame, heal, 16-color dye, wolf_armor, armadillo_scute repair, shears remove, sit
        if species == "wolf":
            if pet is None:
                if item is not None and item.item_id == self._bone_id and len(self._pets) < self.max_pets:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    if self.rng.randrange(3) == 0:
                        self._register_pet(ent, player, "wolf")
                        if ent.max_health < 40.0:
                            ent._max_health = 40.0
                            ent._health = 40.0
                            ent._revision += 1
                            await self.entities.refresh(instance=ent.instance)
                        await self.entities.refresh_metadata(ent)
                        await self._broadcast_status(ent, 7)
                        self._ensure_worker()
                    else:
                        await self._broadcast_status(ent, 6)
                return
            if pet.owner_uuid != player.uuid:
                return
            event.handled = True
            if item is not None and item.item_id in self._dye_by_item:
                col = self._dye_by_item[item.item_id]
                if col != pet.collar_color:
                    await self._consume(player, event.hand, item)
                    pet.collar_color = col
                    await self.entities.refresh_metadata(ent)
                return
            if item is not None and item.item_id == self._wolf_armor_id and pet.armor is None:
                await self._consume(player, event.hand, item)
                pet.armor = item.with_count(1)
                await self.entities.refresh(instance=ent.instance)
                return
            if item is not None and item.item_id == self._scute_id and pet.armor is not None and pet.armor.damage > 0:
                await self._consume(player, event.hand, item)
                pet.armor = pet.armor.with_damage(max(0, pet.armor.damage - 8))
                return
            if item is not None and item.item_id == self._shears_id and pet.armor is not None:
                returned = pet.armor
                pet.armor = None
                await self.entities.refresh(instance=ent.instance)
                if self.items is not None and self.items._active:
                    await self.items.spawn(ent.instance, returned, ent.position, (0.0, 0.1, 0.0))
                return
            if item is not None and item.item_id in self._wolf_food_ids and ent.health < ent.max_health:
                await self._consume(player, event.hand, item)
                await self.entities.heal(ent, 4.0)
                await self._broadcast_status(ent, 7)
            else:
                pet.sitting = not pet.sitting
                pet.target = None
                await self.entities.refresh_metadata(ent)
                self._ensure_worker()
            return

        # 2. Cat: tame, heal, 16-color collar dye, sit
        if species == "cat":
            if pet is None:
                if item is not None and item.item_id in self._cat_food_ids and len(self._pets) < self.max_pets:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    if self.rng.randrange(3) == 0:
                        self._register_pet(ent, player, "cat")
                        await self.entities.refresh_metadata(ent)
                        await self._broadcast_status(ent, 7)
                        self._ensure_worker()
                    else:
                        await self._broadcast_status(ent, 6)
                return
            if pet.owner_uuid != player.uuid:
                return
            event.handled = True
            if item is not None and item.item_id in self._dye_by_item:
                col = self._dye_by_item[item.item_id]
                if col != pet.collar_color:
                    await self._consume(player, event.hand, item)
                    pet.collar_color = col
                    await self.entities.refresh_metadata(ent)
                return
            if item is not None and item.item_id in self._cat_food_ids and ent.health < ent.max_health:
                await self._consume(player, event.hand, item)
                await self.entities.heal(ent, 2.0)
                await self._broadcast_status(ent, 7)
            else:
                pet.sitting = not pet.sitting
                await self.entities.refresh_metadata(ent)
                self._ensure_worker()
            return

        # 3. Parrot: tame with seeds, sit or perch on shoulder when sneaking
        if species == "parrot":
            if pet is None:
                if item is not None and item.item_id in self._parrot_seed_ids and len(self._pets) < self.max_pets:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    if self.rng.randrange(3) == 0:
                        p = self._register_pet(ent, player, "parrot")
                        p.variant = self.rng.randrange(5)
                        await self.entities.refresh_metadata(ent)
                        await self._broadcast_status(ent, 7)
                        self._ensure_worker()
                    else:
                        await self._broadcast_status(ent, 6)
                return
            if pet.owner_uuid != player.uuid:
                return
            event.handled = True
            if event.sneaking and len(self._shoulders.get(player, ())) < 2:
                sh = self._shoulders.setdefault(player, [])
                sh.append((pet.variant, None))
                await self.entities.remove(ent)
                await self._sync_shoulder_meta(player)
                return
            pet.sitting = not pet.sitting
            await self.entities.refresh_metadata(ent)
            self._ensure_worker()
            return

        # 4. Fox: sweet_berries / glow_berries trust
        if species == "fox":
            if item is not None and item.item_id in self._fox_berry_ids and len(self._pets) < self.max_pets:
                event.handled = True
                await self._consume(player, event.hand, item)
                if pet is None:
                    pet = self._register_pet(ent, player, "fox")
                if player.uuid not in pet.trusted:
                    if len(pet.trusted) >= 2:
                        pet.trusted.pop(0)
                    pet.trusted.append(player.uuid)
                await self.entities.refresh_metadata(ent)
                await self._broadcast_status(ent, 7)
                self._ensure_worker()
            return

        # 5. Axolotl: water_bucket scoop -> axolotl_bucket
        if species == "axolotl":
            if item is not None and item.item_id == self._water_bucket_id and self._axolotl_bucket_id >= 0:
                event.handled = True
                variant = pet.variant if pet is not None else 0
                bucket = ItemStack(self._axolotl_bucket_id, 1).with_axolotl_variant(variant)
                inv = self.inventory.inventories.get(player)
                if inv is None or ent.instance is not player.instance or event.hand not in (0, 1):
                    return
                slot = 45 if event.hand else 36 + inv.selected
                if inv.slots[slot] != item or not self.entities._retire(ent):
                    return
                inv.slots[slot] = bucket
                inv.bump()
                await self.inventory.sync_player_slot(player, slot)
                await self.entities.refresh(instance=ent.instance)
            elif item is not None and pet is None and len(self._pets) < self.max_pets:
                self._register_pet(ent, player, "axolotl")
                self._ensure_worker()
            return

        # Giving and returning the sample never needs a free ground-item slot.
        if species == "allay":
            inv = self.inventory.inventories.get(player)
            if (inv is None or event.hand not in (0, 1) or ent.instance is not player.instance
                    or player.game_mode not in (0, 1) or not player.can_interact):
                return
            slot = 45 if event.hand else 36 + inv.selected
            if inv.slots[slot] != item:
                return
            if item is not None:
                if pet is not None or len(self._pets) >= self.max_pets:
                    return
                pet = self._register_pet(ent, player, "allay")
                pet.held_item = item.with_count(1)
                event.handled = True
                self._ensure_worker()
                await self._consume(player, event.hand, item)
            elif pet is not None and pet.held_item is not None and pet.owner_uuid == player.uuid:
                event.handled = True
                inv.slots[slot] = pet.held_item
                inv.bump()
                released = pet.drop()
                self._forget_entity(ent)
                if released:
                    await self.items.refresh(instance=ent.instance)
                await self.inventory.refresh_inventory(player)
            else:
                return
            await self.entities.refresh(instance=ent.instance)
            return

        # 7. Horse / Donkey / Mule / Llama / Camel: tame, saddle, chest, shift-UI, mount
        if species in _HORSE_KINDS:
            if species == "camel":
                if pet is None:
                    if len(self._pets) >= self.max_pets:
                        return
                    pet = self._register_pet(ent, player, "camel")
                if item is not None and item.item_id in self._camel_food_ids:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    if ent.health < ent.max_health:
                        await self.entities.heal(ent, 2.0)
                    await self._broadcast_status(ent, 7)
                    return
                if item is not None and item.item_id == self._saddle_id and not pet.saddled:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    pet.saddled = True
                    pet.saddle = ItemStack(self._saddle_id, 1)
                    await self.entities.refresh(instance=ent.instance)
                    await self._broadcast_status(ent, 7)
                    return
                if event.sneaking:
                    return
                if pet.saddled:
                    event.handled = True
                    await self._mount(player, ent)
                return
            if pet is None and len(self._pets) < self.max_pets:
                if item is not None and item.item_id in self._horse_food_ids:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    self._register_pet(ent, player, species)
                    await self.entities.refresh_metadata(ent)
                    await self._broadcast_status(ent, 7)
                    return
                event.handled = True
                if self.rng.randrange(2) == 0:
                    self._register_pet(ent, player, species)
                    await self.entities.refresh_metadata(ent)
                    await self._broadcast_status(ent, 7)
                else:
                    await self._broadcast_status(ent, 6)
                return
            if pet is None:
                return
            if event.sneaking:
                event.handled = True
                await self.open_mount_window(player, pet)
                return
            if species in ("donkey", "mule", "llama") and not pet.chested and item is not None and item.item_id == self._chest_id:
                event.handled = True
                await self._consume(player, event.hand, item)
                pet.chested = True
                cols = pet.strength if species == "llama" else 5
                pet.chest_slots = [None] * (3 * cols)
                await self.entities.refresh_metadata(ent)
                await self._broadcast_status(ent, 7)
                return
            if item is not None and item.item_id == self._saddle_id and species != "llama" and not pet.saddled:
                event.handled = True
                await self._consume(player, event.hand, item)
                pet.saddled = True
                pet.saddle = ItemStack(self._saddle_id, 1)
                await self.entities.refresh(instance=ent.instance)
                await self._broadcast_status(ent, 7)
                return
            if item is not None and item.item_id in self._horse_food_ids and ent.health < ent.max_health:
                event.handled = True
                await self._consume(player, event.hand, item)
                await self.entities.heal(ent, 4.0)
                await self._broadcast_status(ent, 7)
                return
            if pet.saddled or species == "llama":
                event.handled = True
                await self._mount(player, ent)

    def _assign_defenders(self, owner, target) -> None:
        if target is None or getattr(target, "dead", False):
            return
        for pet in tuple(self._pets.values()):
            if pet.sitting or pet.entity.instance is not target.instance:
                continue
            if pet.species == "wolf" and pet.owner_uuid == owner.uuid:
                pet.target = target
                self._ensure_worker()
            elif pet.species == "fox" and owner.uuid in pet.trusted:
                pet.target = target
                self._ensure_worker()

    async def on_player_attack(self, event: PlayerAttackEvent) -> None:
        if self._active and not event.cancelled and event.target is not event.player:
            self._assign_defenders(event.player, event.target)

    async def on_player_damage(self, event: PlayerDamageEvent) -> None:
        if self._active and not event.cancelled and event.attacker is not None and event.attacker is not event.player:
            await self.dismount_shoulders(event.player)
            self._assign_defenders(event.player, event.attacker)

    async def on_player_position(self, event: PlayerPositionEvent) -> None:
        p = event.player
        if p in self._shoulders:
            mot = getattr(self.server, "_player_motion", None)
            if (mot is not None and mot.fall_distance(p) > 0.5) or p.game_mode == 3:
                await self.dismount_shoulders(p)

    async def on_player_flight(self, event: PlayerFlightEvent) -> None:
        if event.flying and event.player in self._shoulders:
            await self.dismount_shoulders(event.player)

    async def _axolotl_support(self, target, player):
        # 26.1 Axolotl.onStopAttacking checks the current target and a 20-block
        # expansion of the axolotl's bounding box. No hit history is required.
        effects = self.effects
        if (effects is None or not effects._active or not isinstance(player, Player)
                or player.instance is not target.instance or not effects.vitals.can_act(player)):
            return
        x, y, z = player.position
        data = effects.vitals._data
        helpers = 0
        for pet in self._pets.values():
            if pet.species != "axolotl" or pet.target is not target:
                continue
            ent = pet.entity
            if ent.dead or ent.instance is not target.instance or not self.entities.contains(ent):
                continue
            ax, ay, az = ent.position
            reach = 20. + (ent.width + data["player_width"]) * .5
            if (abs(x-ax) < reach and abs(z-az) < reach
                    and y + data["player_height"] > ay - 20. and y < ay + ent.height + 20.):
                helpers += 1
        if not helpers:
            return
        current = effects.get(player, "regeneration")
        remaining = 0
        if current is not None:
            remaining = (math.ceil((current.expires - effects.vitals.clock()) * 20 - 1e-6)
                         if math.isfinite(current.expires) else 2400)
        additions = ()
        if remaining < 2400:
            duration = min(2400, max(0, remaining) + 100 * helpers)
            additions = (("regeneration", 0, duration, 6),)
        await effects.try_update(player, additions, remove=("mining_fatigue",))

    async def on_entity_death(self, event: EntityDeathEvent) -> None:
        ent = event.entity
        if ent.kind.name in _AQUATIC_HOSTILES and self._pets:
            await self._axolotl_support(ent, event.attacker)

        pet = self._pets.get(ent)
        if isinstance(pet, _AllayState) and pet.drop():
            await self.items.refresh(instance=ent.instance)
        if pet is not None and self.items is not None and self.items._active:
            drops: list[ItemStack] = []
            if pet.saddle is not None:
                drops.append(pet.saddle)
            elif pet.saddled and self._saddle_id >= 0:
                drops.append(ItemStack(self._saddle_id, 1))
            if pet.armor is not None:
                drops.append(pet.armor)
            if pet.held_item is not None:
                drops.append(pet.held_item)
            if pet.chested and self._chest_id >= 0:
                drops.append(ItemStack(self._chest_id, 1))
            for st in pet.chest_slots:
                if st is not None:
                    drops.append(st)
            for d_st in drops:
                try:
                    await self.items.spawn(ent.instance, d_st, ent.position, (0.0, 0.1, 0.0))
                except MemoryError:
                    break
        self._forget_entity(ent)

    async def _step_allay(self, pet, owner, now):
        ent = pet.entity
        world = ent.instance
        note = pet.note_block_pos
        if note is not None and (now >= pet.note_block_until or
                interaction_data().block(world.get_block(*note)).name != "note_block"):
            pet.note_block_pos = note = None
            pet.note_block_until = 0.
        if note is not None:
            destination = (note[0] + .5, note[1] + 1., note[2] + .5)
        elif owner is not None and owner.instance is world and not owner.connection.closing:
            destination = owner.position
        else:
            if pet.drop():
                await self.items.refresh()
            pet.next_action_at = now + .5
            return

        if pet.cargo is not None:
            cargo = pet.cargo
            distance = math.dist(ent.position, destination)
            if (cargo.item.instance is not world or not self.items._active
                    or self.items.clock() >= cargo.item.expires_at or distance > 64.
                    or not world.encoder.min_y <= destination[1] < world.encoder.min_y + world.encoder.height):
                if pet.drop():
                    await self.items.refresh()
            elif distance <= 1.5 and flight_clear(ent, destination):
                pet.next_action_at = now + .5
                if pet.drop(destination):
                    await self.items.refresh(instance=world)
            else:
                await self._fly_allay(pet, destination, now)
            return

        match = None
        distance = 16.
        sample = pet.held_item
        if (self.items is not None and self.items._active and sample is not None
                and math.dist(ent.position, destination) <= 64.):
            potion = sample._component(POTION_CONTENTS)
            for item, dist in self.items._local_drops(world, ent.position, 16.):
                if (item.stack.item_id != sample.item_id or dist > distance
                        or (item.entity_id == pet.ignored_item and now < pet.ignore_until)
                        or item.stack._component(POTION_CONTENTS) != potion
                        or math.dist(item.position, destination) <= 1.5):
                    continue
                if match is None or dist < distance or item.entity_id < match.entity_id:
                    match, distance = item, dist
        if match is not None:
            if distance <= 1.5 and flight_clear(ent, match.position):
                pet.waypoints = ()
                pet.blocked = 0
                pet.cargo = self.items._carry(match, ent.entity_id)
                if pet.cargo is not None:
                    await self.items.refresh(instance=world)
                return
            goal = match.position
        else:
            distance = math.dist(ent.position, destination)
            if distance <= 6.:
                pet.waypoints = ()
                pet.next_action_at = now + .5
                return
            goal = destination
        await self._fly_allay(pet, goal, now, match)

    async def _fly_allay(self, pet, goal, now, match=None):
        ent = pet.entity
        start = ent.position
        if pet.waypoints and math.dist(start, pet.waypoints[0]) > 2.5:
            pet.waypoints = ()
        target = pet.waypoints[0] if pet.waypoints else goal
        distance = math.dist(start, target)
        if distance <= .4:
            pos = target
        else:
            scale = .4 / distance
            pos = tuple(a + (b-a)*scale for a, b in zip(start, target))
        if flight_clear(ent, pos):
            if pet.waypoints and distance <= .4:
                pet.waypoints = pet.waypoints[1:]
            pet.blocked = 0
            await self.entities.move(ent, pos)
            return
        pet.waypoints = ()
        if self._detours_left <= 0:
            return
        self._detours_left -= 1
        pet.waypoints = flight_detour(ent, goal)
        if pet.waypoints:
            return
        pet.blocked += 1
        pet.next_action_at = now + .5
        if pet.blocked >= 3:
            failed = pet.cargo.item if pet.cargo is not None else match
            if failed is not None:
                # Keep only one ID. An unreachable stack must not monopolize the search.
                pet.ignored_item = failed.entity_id
                pet.ignore_until = now + 5.
            pet.blocked = 0
            if pet.drop():
                await self.items.refresh(instance=ent.instance)

    async def step(self) -> int:
        if not self._active:
            return 0
        now = self.clock()
        owners_by_uuid = None
        self._detours_left = 2
        acted = 0
        for ent, pet in tuple(self._pets.items()):
            if not self.entities.contains(ent) or ent.dead:
                self._forget_entity(ent)
                continue
            if pet.sitting or (self.auto_tick and not ent.instance.players):
                continue
            acted += 1

            # Axolotl hunts aquatic hostiles
            if pet.species == "axolotl":
                if (pet.target is None or pet.target.instance is not ent.instance
                        or not self.entities.contains(pet.target) or pet.target.dead
                        or math.dist(ent.position, pet.target.position) > 12.):
                    candidates = self.entities._nearby_species(ent.instance, ent.position, 12.)
                    pet.target = min(
                        (e for e in candidates if e.kind.name in _AQUATIC_HOSTILES),
                        key=lambda e: (math.dist(e.position, ent.position), e.entity_id),
                        default=None,
                    )
                if pet.target is not None:
                    d = math.dist(ent.position, pet.target.position)
                    if d <= 1.6 and now >= pet.next_action_at:
                        pet.next_action_at = now + 1.0
                        await self.entities.damage(pet.target, 2.0, damage_type="minecraft:mob_attack", attacker=ent)
                    elif d > 1.6:
                        ex, ey, ez = ent.position
                        tx, ty, tz = pet.target.position
                        sd = min(0.35, d - 1.1)
                        await self.entities.move(ent, (ex + (tx - ex) / d * sd, ty, ez + (tz - ez) / d * sd))
                continue

            if pet.species == "allay" and now < pet.next_action_at:
                continue
            if owners_by_uuid is None and pet.owner_uuid is not None:
                owners_by_uuid = {
                    p.uuid: p for w in self.server.instances.values() for p in w.players
                    if p.connection.play_joined and not p.connection.closing
                }
            owner = owners_by_uuid.get(pet.owner_uuid) if pet.owner_uuid is not None else None

            if pet.species == "allay":
                await self._step_allay(pet, owner, now)
                continue

            # Wolf & Fox combat chase & bite
            if pet.species in ("wolf", "fox") and pet.target is not None:
                tgt = pet.target
                alive_tgt = (
                    tgt.instance is ent.instance
                    and not getattr(tgt, "dead", True)
                    and (self.entities.contains(tgt) if hasattr(tgt, "kind") else True)
                )
                if not alive_tgt:
                    pet.target = None
                else:
                    dist = math.dist(ent.position, tgt.position)
                    if dist <= 1.8 and now >= pet.next_action_at:
                        pet.next_action_at = now + 1.0
                        dmg = 4.0 if pet.species == "wolf" else 2.0
                        if hasattr(tgt, "kind"):
                            await self.entities.damage(tgt, dmg, damage_type="minecraft:mob_attack", attacker=ent)
                        elif self.vitals is not None and self.vitals.can_act(tgt):
                            await self.vitals.damage(tgt, dmg, damage_type="minecraft:mob_attack", attacker=ent)
                    elif dist > 1.8:
                        ex, ey, ez = ent.position
                        tx, ty, tz = tgt.position
                        step_d = min(0.45, dist - 1.2)
                        await self.entities.move(ent, (ex + (tx - ex) / dist * step_d, ty, ez + (tz - ez) / dist * step_d))
                    continue

            # Wolf / Cat / Parrot follow owner & teleport when > 12 blocks
            if pet.species in ("wolf", "cat", "parrot") and owner is not None and owner.instance is ent.instance:
                dist = math.dist(ent.position, owner.position)
                if dist > 12.0:
                    ox, oy, oz = owner.position
                    tx = ox + self.rng.uniform(-1.5, 1.5)
                    tz = oz + self.rng.uniform(-1.5, 1.5)
                    await self.entities.move(ent, (tx, oy, tz))
                elif dist > 4.0:
                    ex, ey, ez = ent.position
                    ox, oy, oz = owner.position
                    step_d = min(0.35, dist - 2.5)
                    await self.entities.move(ent, (ex + (ox - ex) / dist * step_d, oy, ez + (oz - ez) / dist * step_d))
        return acted

    async def close(self) -> None:
        self._active = False
        for p in tuple(self._mount_sessions):
            await self.close_mount_window(p, send=False)
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        self._clear()
