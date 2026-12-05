"""Opt-in Pet Taming & Mounts: Wolf (tame, sit, follow, defend), Cat, and Saddled Horse/Donkey/Mule riding."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import random
import time

from ..events import (
    EntityDeathEvent,
    PlayerAttackEvent,
    PlayerDamageEvent,
    PlayerEntityInteractEvent,
    PlayerLeaveEvent,
    PlayerWorldResetEvent,
)
from ..protocol.packets.gameplay import ItemStack
from ..protocol.packets.protocol_extra import SetPassengers
from ..protocol.packets.vitals import EntityStatus

_WOLF_MEATS = frozenset((
    "beef", "cooked_beef", "porkchop", "cooked_porkchop",
    "chicken", "cooked_chicken", "mutton", "cooked_mutton",
    "rabbit", "cooked_rabbit", "rotten_flesh",
))
_CAT_FISH = frozenset(("cod", "salmon"))
_HORSE_KINDS = frozenset(("horse", "donkey", "mule"))
_HORSE_FOODS = frozenset(("sugar", "wheat", "apple", "golden_carrot", "golden_apple", "hay_block"))


@dataclass(slots=True)
class _PetState:
    entity: object
    owner_uuid: object
    species: str
    sitting: bool = False
    saddled: bool = False
    target: object = None
    next_bite_at: float = 0.0


class TamingModule:
    """Lazy 10 Hz companion pets: Wolf, Cat, and Saddled Horse/Donkey/Mule."""

    def __init__(
        self,
        inventory,
        entities,
        *,
        motion=None,
        vitals=None,
        items=None,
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
        self.max_pets = max_pets
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng

        self._context = None
        self.server = None
        self._active = False
        self._pets: dict[object, _PetState] = {}
        self._owners: dict[object, set[object]] = {}
        self._saddle_id = -1
        self._bone_id = -1
        self._wolf_food_ids: frozenset[int] = frozenset()
        self._cat_food_ids: frozenset[int] = frozenset()
        self._horse_food_ids: frozenset[int] = frozenset()
        self._worker = None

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
        self._wolf_food_ids = frozenset(i for n in _WOLF_MEATS if (i := _try(n)) >= 0)
        self._cat_food_ids = frozenset(i for n in _CAT_FISH if (i := _try(n)) >= 0)
        self._horse_food_ids = frozenset(i for n in _HORSE_FOODS if (i := _try(n)) >= 0)

        server._taming = self
        context.provide("taming", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.inventory._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget_entity))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        context.on(PlayerEntityInteractEvent, self.on_interact, priority=10)
        context.on(PlayerAttackEvent, self.on_player_attack, priority=20)
        context.on(PlayerDamageEvent, self.on_player_damage, priority=20)
        context.on(EntityDeathEvent, self.on_entity_death, priority=20)
        context.on(PlayerLeaveEvent, self._on_owner_leave)
        context.on(PlayerWorldResetEvent, self._on_owner_leave)

    def _clear(self) -> None:
        self._active = False
        if self.server is not None and getattr(self.server, "_taming", None) is self:
            delattr(self.server, "_taming")
        self._pets.clear()
        self._owners.clear()
        self.server = None
        self._context = None

    def _forget_entity(self, ent) -> None:
        pet = self._pets.pop(ent, None)
        if pet is not None:
            bucket = self._owners.get(pet.owner_uuid)
            if bucket is not None:
                bucket.discard(ent)
                if not bucket:
                    self._owners.pop(pet.owner_uuid, None)
        for other in self._pets.values():
            if other.target is ent:
                other.target = None

    def _remove_instance(self, inst) -> None:
        for ent in tuple(self._pets):
            if ent.instance is inst:
                self._forget_entity(ent)

    def _on_owner_leave(self, event) -> None:
        for pet in self._pets.values():
            if pet.target is event.player:
                pet.target = None

    def pet_state(self, entity) -> _PetState | None:
        return self._pets.get(entity)

    def _needs_worker(self) -> bool:
        return any(not pet.sitting and pet.species in ("wolf", "cat") for pet in self._pets.values())

    def _ensure_worker(self) -> None:
        if not (self._active and self.auto_tick and self._needs_worker() and self._worker is None):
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
        pet = _PetState(entity=entity, owner_uuid=owner.uuid, species=species, saddled=saddled)
        self._pets[entity] = pet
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

    async def on_interact(self, event: PlayerEntityInteractEvent) -> None:
        if not self._active or event.cancelled or event.handled:
            return
        ent = event.entity
        if ent.dead or not self.entities.contains(ent):
            return
        species = ent.kind.name
        if species not in ("wolf", "cat") and species not in _HORSE_KINDS:
            return

        player = event.player
        item = event.item
        pet = self._pets.get(ent)

        # 1. Wolf taming / healing / sit toggle
        if species == "wolf":
            if pet is None:
                if item is not None and item.item_id == self._bone_id and len(self._pets) < self.max_pets:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    if self.rng.randrange(3) == 0:
                        self._register_pet(ent, player, "wolf")
                        if ent.max_health < 40.0:
                            await self.entities.set_health(ent, 40.0, max_health=40.0)
                        await self._broadcast_status(ent, 7)
                        self._ensure_worker()
                    else:
                        await self._broadcast_status(ent, 6)
                return
            if pet.owner_uuid != player.uuid:
                return
            event.handled = True
            if item is not None and item.item_id in self._wolf_food_ids and ent.health < ent.max_health:
                await self._consume(player, event.hand, item)
                await self.entities.heal(ent, 4.0)
                await self._broadcast_status(ent, 7)
            else:
                pet.sitting = not pet.sitting
                pet.target = None
                self._ensure_worker()
            return

        # 2. Cat taming / healing / sit toggle
        if species == "cat":
            if pet is None:
                if item is not None and item.item_id in self._cat_food_ids and len(self._pets) < self.max_pets:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    if self.rng.randrange(3) == 0:
                        self._register_pet(ent, player, "cat")
                        await self._broadcast_status(ent, 7)
                        self._ensure_worker()
                    else:
                        await self._broadcast_status(ent, 6)
                return
            if pet.owner_uuid != player.uuid:
                return
            event.handled = True
            if item is not None and item.item_id in self._cat_food_ids and ent.health < ent.max_health:
                await self._consume(player, event.hand, item)
                await self.entities.heal(ent, 2.0)
                await self._broadcast_status(ent, 7)
            else:
                pet.sitting = not pet.sitting
                self._ensure_worker()
            return

        # 3. Horse / Donkey / Mule tame, saddle, mount
        if species in _HORSE_KINDS:
            if pet is None and len(self._pets) < self.max_pets:
                if item is not None and item.item_id in self._horse_food_ids:
                    event.handled = True
                    await self._consume(player, event.hand, item)
                    self._register_pet(ent, player, species)
                    await self._broadcast_status(ent, 7)
                    return
                # Bare-hand mount attempt also tames (1/2 chance)
                event.handled = True
                if self.rng.randrange(2) == 0:
                    self._register_pet(ent, player, species)
                    await self._broadcast_status(ent, 7)
                else:
                    await self._broadcast_status(ent, 6)
                return
            if pet is None:
                return
            if item is not None and item.item_id == self._saddle_id and not pet.saddled:
                event.handled = True
                await self._consume(player, event.hand, item)
                pet.saddled = True
                await self._broadcast_status(ent, 7)
                return
            if item is not None and item.item_id in self._horse_food_ids and ent.health < ent.max_health:
                event.handled = True
                await self._consume(player, event.hand, item)
                await self.entities.heal(ent, 4.0)
                await self._broadcast_status(ent, 7)
                return
            if pet.saddled:
                event.handled = True
                vehicles = getattr(self.server, "_vehicles", None)
                if vehicles is not None and vehicles._active:
                    await vehicles.mount_living(player, ent)
                else:
                    pkt = SetPassengers(ent.entity_id, (player.entity_id,))
                    for v in tuple(ent.instance.players):
                        if v.instance is ent.instance and v.connection.play_joined and not v.connection.closing:
                            try:
                                await v.connection.send(pkt)
                            except (ConnectionError, OSError):
                                pass

    def _assign_wolves(self, owner, target) -> None:
        if target is None or getattr(target, "dead", False):
            return
        for ent in tuple(self._owners.get(owner.uuid, ())):
            pet = self._pets.get(ent)
            if pet is not None and pet.species == "wolf" and not pet.sitting and ent.instance is target.instance:
                pet.target = target
                self._ensure_worker()

    async def on_player_attack(self, event: PlayerAttackEvent) -> None:
        if self._active and not event.cancelled and event.target is not event.player:
            self._assign_wolves(event.player, event.target)

    async def on_player_damage(self, event: PlayerDamageEvent) -> None:
        if self._active and not event.cancelled and event.attacker is not None and event.attacker is not event.player:
            self._assign_wolves(event.player, event.attacker)

    async def on_entity_death(self, event: EntityDeathEvent) -> None:
        ent = event.entity
        pet = self._pets.get(ent)
        if pet is not None and pet.saddled and self._saddle_id >= 0 and self.items is not None and self.items._active:
            try:
                await self.items.spawn(ent.instance, ItemStack(self._saddle_id, 1), ent.position, (0.0, 0.1, 0.0))
            except MemoryError:
                pass
        self._forget_entity(ent)

    async def step(self) -> int:
        if not self._active:
            return 0
        now = self.clock()
        owners_by_uuid = {
            p.uuid: p
            for w in self.server.instances.values()
            for p in w.players
            if p.connection.play_joined and not p.connection.closing
        }
        acted = 0
        for ent, pet in tuple(self._pets.items()):
            if not self.entities.contains(ent) or ent.dead:
                self._forget_entity(ent)
                continue
            if pet.sitting or pet.species not in ("wolf", "cat"):
                continue
            owner = owners_by_uuid.get(pet.owner_uuid)
            acted += 1

            # 1. Wolf combat chase & bite
            if pet.species == "wolf" and pet.target is not None:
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
                    if dist <= 1.8 and now >= pet.next_bite_at:
                        pet.next_bite_at = now + 1.0
                        if hasattr(tgt, "kind"):
                            await self.entities.damage(tgt, 4.0, damage_type="minecraft:mob_attack", attacker=ent)
                        elif self.vitals is not None and self.vitals.can_act(tgt):
                            await self.vitals.damage(tgt, 4.0, damage_type="minecraft:mob_attack", attacker=ent)
                    elif dist > 1.8:
                        ex, ey, ez = ent.position
                        tx, ty, tz = tgt.position
                        step_d = min(0.45, dist - 1.2)
                        await self.entities.move(ent, (ex + (tx - ex) / dist * step_d, ty, ez + (tz - ez) / dist * step_d))
                    continue

            # 2. Follow owner or teleport when > 12 blocks away
            if owner is not None and owner.instance is ent.instance:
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
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        self._clear()
