"""Opt-in 26.1 Mob Special Abilities, Equipment, Piglin Bartering & Lightning Conversions."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
import math
import random
import time
import uuid as uuid_lib

from ..events import (
    EntityDeathEvent,
    PacketReceiveEvent,
    PlayerAttackEvent,
    PlayerEntityInteractEvent,
    PlayerJoinEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerWorldResetEvent,
)
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..interaction_data import interaction_data
from ..player import Player
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.entities import (
    EntityEquipment,
    EntityPositionSync,
    RemoveEntities,
    SpawnEntity,
    angle_byte,
)
from ..protocol.packets.gameplay import ItemStack
from ..protocol.packets.play import GameEvent
from ..protocol.packets.vitals import Attack
from ..protocol.state import State
from .combat import equipment_armor
from .entities import EntityKind, LivingEntity

BREEZE_WIND_CHARGE_TYPE = 18
EVOKER_FANGS_TYPE = 47
SPLASH_POTION_TYPE = 105
SHULKER_BULLET_TYPE = 113

_PICKUP_BLOCKS = frozenset((
    "grass_block", "dirt", "sand", "red_sand", "gravel",
    "poppy", "dandelion", "clay", "pumpkin", "melon",
))
# Weights and inclusive ranges from 26.1 gameplay/piglin_bartering.
_BARTER_TABLE: tuple[tuple[int, str, int, int, str | None], ...] = (
    (10, "ender_pearl", 2, 4, None),
    (10, "dried_ghast", 1, 1, None),
    (40, "obsidian", 1, 1, None),
    (40, "crying_obsidian", 1, 3, None),
    (40, "fire_charge", 1, 1, None),
    (40, "leather", 2, 4, None),
    (40, "nether_brick", 2, 8, None),
    (20, "quartz", 5, 12, None),
    (40, "spectral_arrow", 6, 12, None),
    (20, "string", 3, 9, None),
    (40, "gravel", 8, 16, None),
    (40, "soul_sand", 2, 8, None),
    (40, "blackstone", 8, 16, None),
    (10, "iron_nugget", 10, 36, None),
    (10, "potion", 1, 1, "minecraft:water"),
    (8, "potion", 1, 1, "minecraft:fire_resistance"),
    (8, "splash_potion", 1, 1, "minecraft:fire_resistance"),
    (5, "enchanted_book", 1, 1, "soul_speed"),
    (8, "iron_boots", 1, 1, "soul_speed"),
)
_BARTER_TOTAL_WEIGHT = sum(row[0] for row in _BARTER_TABLE)


@dataclass(slots=True)
class _AbilityState:
    entity: object
    species: str
    slime_size: int = 1
    creepy: bool = False
    carry_state: int | None = None
    anger: dict | None = None
    sonic_charge_at: float = 0.0
    sonic_target: object = None
    darkness_at: float = 0.0
    cooldown_at: float = 0.0
    cooldown2_at: float = 0.0
    laser_target: object = None
    laser_started_at: float = 0.0
    guardian_fatigue_at: float = 0.0
    mooshroom_variant: int = 0
    bee_nectar: bool = False
    bee_stung: bool = False
    bee_die_at: float = 0.0
    barter_until: float = 0.0
    climbing: bool = False
    summoned_vex: list | None = None


@dataclass(slots=True)
class _AbilityProjectile:
    entity_id: int
    uuid: uuid_lib.UUID
    kind: str  # "shulker_bullet", "evoker_fangs", "breeze_wind_charge", "witch_potion"
    entity_type: int
    instance: object
    x: float
    y: float
    z: float
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    shooter: object = None
    target: object = None
    age: int = 0
    max_age: int = 200
    potion_effect: tuple[int, int, int] | None = None  # (effect_id, amp, ticks)
    viewers: set = field(default_factory=set)


class MobAbilitiesModule:
    """Full 26.1 mob signature abilities, equipment, piglin bartering & lightning transformations."""

    def __init__(
        self,
        entities,
        *,
        motion=None,
        vitals=None,
        items=None,
        effects=None,
        arrows=None,
        activators=None,
        barter_seconds: float = 6.0,
        max_projectiles: int = 128,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.entities = entities
        self.motion = motion
        self.vitals = vitals
        self.items = items
        self.effects = effects
        self.arrows = arrows
        self.activators = activators
        self.barter_seconds = float(barter_seconds)
        self.max_projectiles = max_projectiles
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)

        self._context = None
        self.server = None
        self._active = False
        self._interactions = None

        self._states: dict[object, _AbilityState] = {}
        # Only Wardens listen for vibrations. The entity limit bounds this index.
        self._wardens: dict[object, _AbilityState] = {}
        self._equipment: dict[object, list[ItemStack | None]] = {}
        self._projectiles: dict[int, _AbilityProjectile] = {}
        self._slime_split_ids: set[int] = set()
        self._gold_ingot_id = -1
        self._pumpkin_id = -1
        self._soul_speed_id = -1
        self._worker = None
        self._timer = None
        self.worker_error: str | None = None
        self._removers: list = []

    def setup(self, context) -> None:
        server = context.server
        if self._active or hasattr(server, "_mob_abilities"):
            raise ValueError("only one MobAbilitiesModule may be installed")
        if not self.entities._active or self.entities.server is not server:
            raise ValueError("install matching LivingEntitiesModule first")
        self._context = context
        self.server = server
        self._active = True
        self._interactions = interaction_data()
        gd = game_data()
        try:
            self._gold_ingot_id = gd.item_id("gold_ingot")
        except ValueError:
            self._gold_ingot_id = -1
        try:
            self._pumpkin_id = gd.item_id("carved_pumpkin")
        except ValueError:
            self._pumpkin_id = -1
        try:
            self._soul_speed_id = server.registries.index_of("minecraft:enchantment", "minecraft:soul_speed")
        except KeyError:
            self._soul_speed_id = -1

        server._mob_abilities = self
        context.provide("mob_abilities", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_metadata(self._metadata))
        context.add_cleanup(self.entities.observe_removals(self._on_entity_removed))
        context.add_cleanup(self.entities.observe_cell_changes(self._on_cell_change))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        equip_species = (
            "zombie", "husk", "drowned", "skeleton", "stray", "bogged",
            "wither_skeleton", "piglin", "pillager", "vindicator", "zombified_piglin",
        )
        existing = getattr(self.entities, "_equipment_providers", {})
        for sp in equip_species:
            if sp not in existing:
                self._removers.append(
                    self.entities.observe_equipment(sp, self._equipment_pairs)
                )

        if self.activators is not None:
            context.add_cleanup(self.activators.register_always(self.on_spawn))

        context.on(PacketReceiveEvent, self.on_raw_packet, priority=-57)
        context.on(PlayerEntityInteractEvent, self.on_interact, priority=8)
        context.on(PlayerAttackEvent, self.on_player_attack, priority=25)
        context.on(EntityDeathEvent, self.on_entity_death, priority=12)
        context.on(PlayerJoinEvent, self._on_position)
        context.on(PlayerPositionEvent, self._on_position)
        context.on(PlayerViewEvent, self.on_view)
        context.on(PlayerLeaveEvent, self.on_player_leave)
        context.on(PlayerWorldResetEvent, self.on_player_leave)

    def _clear(self) -> None:
        self._active = False
        self._cancel_timer()
        for rem in self._removers:
            rem()
        self._removers.clear()
        if self.server is not None and getattr(self.server, "_mob_abilities", None) is self:
            delattr(self.server, "_mob_abilities")
        self._states.clear()
        self._wardens.clear()
        self._equipment.clear()
        self._projectiles.clear()
        self._slime_split_ids.clear()
        self.server = None
        self._context = None

    def _remove_instance(self, inst) -> None:
        for ent in tuple(self._states):
            if ent.instance is inst:
                self._on_entity_removed(ent)
        for pid, pr in tuple(self._projectiles.items()):
            if pr.instance is inst:
                self._projectiles.pop(pid, None)

    def _on_entity_removed(self, entity) -> None:
        self._states.pop(entity, None)
        self._wardens.pop(entity, None)
        self._equipment.pop(entity, None)
        if not self._states:
            self._cancel_timer()

    @staticmethod
    def _near_player(entity) -> bool:
        for player in entity.instance.players:
            if player.connection.play_joined and not player.connection.closing and math.dist(
                    player.position, entity.position) <= 64.0:
                return True
        return False

    def _on_position(self, event) -> None:
        if self._worker is not None or not self._states or not self.auto_tick:
            return
        if self.entities._has_nearby_tracked(event.player, self._states, 64.0):
            self._ensure_worker()

    def _needs_tick(self, state):
        if state.species == "piglin":
            return self.items is not None and self.items._active
        return state.species != "mooshroom"

    def _on_cell_change(self, entity, old, new) -> None:
        if self._worker is None and entity in self._states and self._near_player(entity):
            self._ensure_worker()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _ensure_worker(self) -> None:
        if not self._active or not self.auto_tick or self._worker is not None or self.worker_error is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._cancel_timer()
        if not self._projectiles:
            deadline = math.inf
            for entity, state in self._states.items():
                if not self._needs_tick(state):
                    continue
                if self._near_player(entity):
                    break
                if state.barter_until:
                    deadline = min(deadline, state.barter_until)
                if state.bee_die_at:
                    deadline = min(deadline, state.bee_die_at)
            else:
                if deadline == math.inf:
                    return
                delay = deadline - self.clock()
                if delay > 0:
                    # A single alarm preserves outstanding trades and post-sting deaths.
                    self._timer = loop.call_later(delay, self._ensure_worker)
                    return
        self._worker = loop.create_task(self._run(), name="voidmc-mob-abilities")

    def resume(self) -> None:
        self.worker_error = None
        self._ensure_worker()

    async def _run(self) -> None:
        try:
            while self._active and self.auto_tick:
                t0 = self.clock()
                if not await self.step():
                    break
                dt = 0.05 if self._projectiles else 0.1
                await asyncio.sleep(max(0.0, dt - (self.clock() - t0)))
        except Exception as error:
            from ..log import get_logger
            self.worker_error = f"{type(error).__name__}: {error}"
            get_logger("mob_abilities").exception("Mob abilities worker stopped; call resume()")
        finally:
            if self._worker is asyncio.current_task():
                self._worker = None
        self._ensure_worker()

    async def _send_to(self, player, pkt) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(pkt), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return False

    async def _broadcast_sound(self, inst, pos, name: str, cat: int = 6, vol: float = 1.0, pitch: float = 1.0, radius: float = 24.0) -> None:
        pkt = NamedSound(name, cat, pos, vol, pitch)
        r2 = radius * radius
        for p in tuple(inst.players):
            if p.connection.play_joined and not p.connection.closing:
                if sum((a - b) ** 2 for a, b in zip(p.position, pos)) <= r2:
                    await self._send_to(p, pkt)

    # ------------------------------------------------------------------ Equipment & Combat Hooks
    def _equipment_pairs(self, entity) -> tuple:
        slots = self._equipment.get(entity)
        if not slots:
            return ()
        return tuple((idx, st) for idx, st in enumerate(slots) if st is not None)

    def equipment_of(self, entity) -> tuple[ItemStack | None, ...]:
        slots = self._equipment.get(entity)
        return tuple(slots) if slots is not None else (None,) * 6

    def armor_of(self, entity) -> tuple[float, float]:
        slots = self._equipment.get(entity)
        if not slots:
            return (0.0, 0.0)
        return equipment_armor(slots)

    def weapon_bonus(self, entity) -> float:
        slots = self._equipment.get(entity)
        if not slots or slots[0] is None:
            return 0.0
        gd = game_data()
        name = gd.item_name(slots[0].item_id).removeprefix("minecraft:")
        return {
            "wooden_sword": 3.0, "golden_sword": 3.0, "stone_sword": 4.0,
            "iron_sword": 5.0, "diamond_sword": 6.0, "netherite_sword": 7.0,
            "wooden_axe": 6.0, "stone_axe": 8.0, "iron_axe": 8.0,
            "diamond_axe": 8.0, "netherite_axe": 9.0, "trident": 8.0,
        }.get(name, 1.0)

    def _roll_mob_equipment(self, entity) -> None:
        gd = game_data()
        sp = entity.kind.name
        slots = [None] * 6

        def _mk(n: str) -> ItemStack | None:
            try:
                return ItemStack(gd.item_id(n), 1)
            except ValueError:
                return None

        if sp == "wither_skeleton":
            slots[0] = _mk("stone_sword")
        elif sp == "pillager":
            slots[0] = _mk("crossbow")
        elif sp == "vindicator":
            slots[0] = _mk("iron_axe")
        elif sp == "zombified_piglin":
            slots[0] = _mk("golden_sword")
        elif sp == "piglin":
            slots[0] = _mk("crossbow" if self.rng.random() < 0.5 else "golden_sword")
            for idx, aname in ((5, "golden_helmet"), (4, "golden_chestplate"), (3, "golden_leggings"), (2, "golden_boots")):
                if self.rng.random() < 0.25:
                    slots[idx] = _mk(aname)
        elif sp == "drowned":
            if self.rng.random() < 0.0625:
                slots[0] = _mk("trident")
            elif self.rng.random() < 0.03:
                slots[1] = _mk("nautilus_shell")
        elif sp in ("skeleton", "stray", "bogged"):
            slots[0] = _mk("bow")
        elif sp in ("zombie", "husk"):
            if self.rng.random() < 0.05:
                slots[0] = _mk("iron_shovel" if self.rng.random() < 0.67 else "iron_sword")

        if sp in ("zombie", "husk", "drowned", "skeleton", "stray"):
            diff = self.vitals.difficulty if self.vitals is not None else 2
            if diff > 0 and self.rng.random() < (0.05 * diff):
                mat = self.rng.choice(("leather", "golden", "chainmail", "iron"))
                for idx, part in ((5, "helmet"), (4, "chestplate"), (3, "leggings"), (2, "boots")):
                    if self.rng.random() < 0.5:
                        slots[idx] = _mk(f"{mat}_{part}")
        if any(slots):
            self._equipment[entity] = slots

    def set_slime_size(self, entity, size: int) -> bool:
        if entity.kind.name not in ("slime", "magma_cube") or size not in (1, 2, 4):
            return False
        st = self._states.get(entity)
        if st is None:
            st = self._states[entity] = _AbilityState(entity, entity.kind.name)
        st.slime_size = size
        dim = 0.52 * size
        entity.kind = replace(entity.kind, width=dim, height=dim)
        entity._max_health = float(size * size)
        entity._health = float(size * size)
        entity._revision += 1
        if self.motion is not None and self.motion._active and self.motion.tracked(entity):
            self.motion.resize(entity, dim, dim)
        return True

    def slime_damage(self, entity) -> float | None:
        st = self._states.get(entity)
        if st is None or st.species not in ("slime", "magma_cube"):
            return None
        if st.species == "slime" and st.slime_size <= 1:
            return 0.0
        return float(st.slime_size)

    def wearing_gold(self, player) -> bool:
        inv = getattr(self.server, "_special_items", None)
        inventory_mod = inv.inventory if inv is not None else self.server.service("inventory")
        if inventory_mod is None:
            return False
        pinv = inventory_mod.inventories.get(player)
        if pinv is None:
            return False
        gd = game_data()
        for idx in range(5, 9):
            item = pinv.slots[idx]
            if item is not None and gd.item_name(item.item_id).removeprefix("minecraft:").startswith("golden_"):
                return True
        return False

    def should_target_player(self, entity, player) -> bool:
        sp = entity.kind.name
        st = self._states.get(entity)
        if sp == "piglin":
            if st is not None and st.barter_until > self.clock():
                return False
            return not self.wearing_gold(player)
        if sp == "warden":
            return st is not None and st.anger.get(player, 0) >= 80
        if sp == "bee":
            return st is None or not st.bee_stung
        return True

    # ------------------------------------------------------------------ Spawn & Metadata
    def on_spawn(self, entity) -> None:
        if not self._active or not self.entities.contains(entity):
            return
        sp = entity.kind.name
        if sp in (
            "slime", "magma_cube", "enderman", "warden", "shulker", "evoker", "witch",
            "guardian", "elder_guardian", "breeze", "pillager", "spider", "cave_spider",
            "bee", "piglin", "mooshroom",
        ):
            st = self._states.get(entity)
            if st is None:
                st = self._states[entity] = _AbilityState(entity, sp)
            if sp == "warden":
                if st.anger is None:
                    st.anger = {}
                self._wardens[entity] = st
            if sp in ("slime", "magma_cube") and entity.entity_id not in self._slime_split_ids:
                self.set_slime_size(entity, self.rng.choice((1, 2, 4)))
            if self._worker is None and self._near_player(entity):
                self._ensure_worker()
        if sp in (
            "zombie", "husk", "drowned", "skeleton", "stray", "bogged",
            "wither_skeleton", "piglin", "pillager", "vindicator", "zombified_piglin",
        ):
            self._roll_mob_equipment(entity)

    def _metadata(self, entity) -> tuple:
        st = self._states.get(entity)
        if st is None:
            return ()
        sp = st.species
        if sp in ("slime", "magma_cube"):
            return ((16, 1, st.slime_size),)
        if sp == "enderman":
            return ((16, 15, st.carry_state), (17, 8, st.creepy), (18, 8, st.creepy))
        if sp == "warden":
            max_ang = max(st.anger.values(), default=0)
            return ((16, 1, max_ang),)
        if sp == "shulker":
            return ((16, 12, 0), (17, 0, 30 if st.cooldown2_at > 0 else 0))
        if sp == "witch":
            return ((17, 8, st.cooldown2_at > self.clock()),)
        if sp in ("guardian", "elder_guardian"):
            tid = st.laser_target.entity_id if st.laser_target is not None else 0
            return ((17, 1, tid),)
        if sp == "pillager":
            return ((17, 8, st.cooldown2_at > 0),)
        if sp in ("spider", "cave_spider"):
            return ((16, 0, 1 if st.climbing else 0),)
        if sp == "bee":
            fl = (0x04 if st.bee_stung else 0) | (0x08 if st.bee_nectar else 0)
            return ((18, 0, fl),)
        if sp == "mooshroom":
            return ((18, 1, st.mooshroom_variant),)
        return ()

    # ------------------------------------------------------------------ Hooks: Arrows, Melee, Vibrations, Lightning
    async def arrow_evaded(self, entity, arrow) -> bool:
        if not self._active or entity.dead:
            return False
        sp = entity.kind.name
        if sp == "enderman":
            await self.teleport_random(entity)
            return True
        if sp == "breeze":
            await self._broadcast_sound(entity.instance, entity.position, "minecraft:entity.breeze.deflect", 6, 1.0, 1.0)
            return True
        return False

    async def apply_mob_effect(self, entity, effect_id: int, amp: int, ticks: int) -> None:
        if effect_id == 5:
            await self.entities.heal(entity, 4.0 * (1 << amp))
        elif effect_id == 6:
            await self.entities.damage(entity, 6.0 * (1 << amp), damage_type="minecraft:magic")

    def anger_bee(self, entity, target=None) -> bool:
        """Mark a bee angry toward target and activate worker."""
        if not self._active or entity is None or entity.dead or entity.kind.name != "bee":
            return False
        st = self._states.get(entity)
        if st is None:
            st = self._states[entity] = _AbilityState(entity, "bee")
        if st.bee_stung:
            return False
        if target is not None:
            mob_reg = self.server.service("mob_registry") if self.server is not None else None
            if mob_reg is not None:
                mob_reg.provoke(entity, target)
        self._ensure_worker()
        return True

    async def on_melee_hit(self, entity, target) -> None:
        if not self._active or not isinstance(target, Player):
            return
        sp = entity.kind.name
        diff = self.vitals.difficulty if self.vitals is not None else 2
        poison = diff >= 2 and self.effects is not None and self.effects._active
        if sp == "cave_spider" and poison:
            ticks = 140 if diff == 2 else 300
            await self.effects.try_update(target, ((18, 0, ticks, 6),))
        elif sp == "bee":
            st = self._states.get(entity)
            if st is not None and not st.bee_stung:
                st.bee_stung = True
                st.bee_die_at = self.clock() + self.rng.uniform(50.0, 60.0)
                self._ensure_worker()
                mob_reg = self.server.service("mob_registry")
                if mob_reg is not None:
                    br = mob_reg._brains.get(entity)
                    if br is not None:
                        br.target = br.provoked_by = None
                        mob_reg._targeted.discard(entity)
                    for other in self.entities._nearby_species(entity.instance, entity.position, 22.0, "bee"):
                        if other is not entity:
                            mob_reg.provoke(other, target)
                if poison:
                    await self.effects.try_update(target, ((18, 0, 200 if diff == 2 else 360, 6),))
                await self.entities.refresh_metadata(entity)

    def _wool_occluded(self, inst, a: tuple[float, float, float], b: tuple[float, float, float]) -> bool:
        dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        steps = max(1, int(dist * 3))
        enc = inst.encoder
        for i in range(1, steps):
            t = i / steps
            bx = math.floor(a[0] + dx * t)
            by = math.floor(a[1] + dy * t)
            bz = math.floor(a[2] + dz * t)
            if enc.min_y <= by < enc.min_y + enc.height:
                name = self._interactions.block(inst.get_block(bx, by, bz)).name
                if name.endswith("_wool") or name.endswith("_carpet"):
                    return True
        return False

    def has_vibration_listener(self, world, pos, source) -> bool:
        if not self._wardens or not self._active or not isinstance(source, Player):
            return False
        if source.instance is not world or source.game_mode not in (0, 2):
            return False
        for ent in self._wardens:
            if ent.instance is world and not ent.dead and math.dist(ent.position, pos) <= 16.0:
                return True
        return False

    async def on_vibration(self, world, pos: tuple[float, float, float], frequency: int, source=None) -> None:
        if not self._active or not isinstance(source, Player) or source.game_mode not in (0, 2):
            return
        for ent, st in tuple(self._wardens.items()):
            if source.instance is not world or source not in world.players:
                return
            if ent.instance is not world or ent.dead or self._wardens.get(ent) is not st:
                continue
            if math.dist(ent.position, pos) > 16.0:
                continue
            if self._wool_occluded(world, pos, (ent.position[0], ent.position[1] + 1.5, ent.position[2])):
                continue
            cur = st.anger.get(source, 0)
            new_ang = min(150, cur + 35)
            st.anger[source] = new_ang
            if new_ang >= 80:
                mob_reg = self.server.service("mob_registry")
                if mob_reg is not None and (br := mob_reg._brains.get(ent)) is not None:
                    br.target = source
                if st.sonic_target is None and st.sonic_charge_at <= self.clock():
                    st.sonic_target = source
            if new_ang != cur:
                await self.entities.refresh_metadata(ent)

    async def on_lightning_strike(self, world, entity) -> bool:
        if not self._active or not self.entities.contains(entity) or entity.dead:
            return False
        sp = entity.kind.name
        if sp == "mooshroom":
            st = self._states.get(entity)
            if st is None:
                st = self._states[entity] = _AbilityState(entity, "mooshroom")
            st.mooshroom_variant = 1 - st.mooshroom_variant
            await self.entities.refresh_metadata(entity)
            return True
        if sp in ("pig", "villager"):
            pos, rot = entity.position, entity.rotation
            target_kind = "zombified_piglin" if sp == "pig" else "witch"
            await self.entities.remove(entity)
            new_ent = await self.entities.spawn(world, target_kind, pos, rotation=rot)
            if self.activators is not None:
                self.activators.activate(new_ent)
            return True
        return False

    async def teleport_random(self, entity) -> bool:
        if not self.entities.contains(entity) or entity.dead:
            return False
        inst = entity.instance
        enc = inst.encoder
        gd = game_data()
        ox, oy, oz = entity.position
        for _ in range(16):
            tx = ox + (self.rng.random() - 0.5) * 64.0
            ty = oy + self.rng.uniform(-16.0, 16.0)
            tz = oz + (self.rng.random() - 0.5) * 64.0
            bx, by, bz = math.floor(tx), math.floor(ty), math.floor(tz)
            if not (enc.min_y + 1 <= by < enc.min_y + enc.height - 4):
                continue
            ground = inst.get_block(bx, by - 1, bz)
            if not gd.solid(ground):
                continue
            if any(gd.solid(inst.get_block(bx, by + dy, bz)) or gd.fluid(inst.get_block(bx, by + dy, bz)) for dy in range(3)):
                continue
            await self._broadcast_sound(inst, entity.position, "minecraft:entity.enderman.teleport", 6, 1.0, 1.0)
            await self.entities.move(entity, (bx + 0.5, float(by), bz + 0.5))
            await self._broadcast_sound(inst, entity.position, "minecraft:entity.enderman.teleport", 6, 1.0, 1.0)
            return True
        return False

    # ------------------------------------------------------------------ Bartering
    def _roll_barter_item(self) -> ItemStack | None:
        gd = game_data()
        roll = self.rng.randrange(_BARTER_TOTAL_WEIGHT)
        acc = 0
        for w, name, mn, mx, extra in _BARTER_TABLE:
            acc += w
            if roll < acc:
                try:
                    iid = gd.item_id(name)
                except ValueError:
                    return None
                stack = ItemStack(iid, self.rng.randint(mn, mx))
                if extra and name in ("potion", "splash_potion"):
                    stack = stack.with_potion(extra)
                elif extra == "soul_speed" and self._soul_speed_id >= 0:
                    lvl = self.rng.randint(1, 3)
                    if name == "enchanted_book":
                        stack = stack.with_stored_enchantments({self._soul_speed_id: lvl})
                    else:
                        stack = stack.with_enchantments({self._soul_speed_id: lvl})
                return stack
        return None

    def _begin_barter(self, entity, st, ingot, now):
        slots = self._equipment.get(entity)
        if slots is None:
            slots = self._equipment[entity] = [None] * 6
        slots[1] = ingot.with_count(1)
        st.barter_until = now + self.barter_seconds
        self._ensure_worker()

    async def _finish_barter(self, entity, st: _AbilityState) -> None:
        items = self.items
        if items is None or not items._active:
            return
        # Keep the payment in the offhand until the reward can be committed.
        # No await or second loot roll between the capacity check and commit.
        if len(items._items) + items.reserved_count >= items.max_items:
            st.barter_until = self.clock() + 1.0
            return
        slots = self._equipment[entity]
        drop = self._roll_barter_item() or slots[1]
        ex, ey, ez = entity.position
        with items.reserve(entity.instance, ((drop, (ex, ey + 1.1, ez), (0.0, 0.1, 0.0)),)) as batch:
            batch.commit()
            slots[1] = None
            st.barter_until = 0.0
            await batch.publish()
        await self.entities.refresh(instance=entity.instance)

    # ------------------------------------------------------------------ Projectile Helpers
    async def _spawn_proj(self, pr: _AbilityProjectile) -> None:
        if len(self._projectiles) >= self.max_projectiles:
            return
        self._projectiles[pr.entity_id] = pr
        await self._sync_proj(pr)
        self._ensure_worker()

    async def _sync_proj(self, pr: _AbilityProjectile, *, despawn: bool = False) -> None:
        inst = pr.instance
        if despawn:
            rm = RemoveEntities((pr.entity_id,))
            for p in tuple(pr.viewers):
                await self._send_to(p, rm)
            pr.viewers.clear()
            return
        cx, cz = math.floor(pr.x) // 16, math.floor(pr.z) // 16
        spawn_pkt = SpawnEntity(pr.entity_id, pr.uuid, pr.entity_type, pr.x, pr.y, pr.z, 0, 0, (pr.vx, pr.vy, pr.vz), 0)
        sync_pkt = EntityPositionSync(pr.entity_id, pr.x, pr.y, pr.z, 0.0, 0.0, False, pr.vx, pr.vy, pr.vz)
        for p in tuple(inst.players):
            if not p.connection.play_joined or p.connection.closing:
                pr.viewers.discard(p)
                continue
            vis = p.has_chunk(cx, cz) and sum((a - b) ** 2 for a, b in zip(p.position, (pr.x, pr.y, pr.z))) <= 64 * 64
            if vis and p not in pr.viewers:
                if await self._send_to(p, spawn_pkt):
                    pr.viewers.add(p)
            elif vis and p in pr.viewers and pr.kind != "evoker_fangs":
                await self._send_to(p, sync_pkt)
            elif not vis and p in pr.viewers:
                pr.viewers.discard(p)
                await self._send_to(p, RemoveEntities((pr.entity_id,)))

    @staticmethod
    async def _publish_blocks(inst, changes, previous):
        from .block_interaction import publish_changes
        await publish_changes(inst, changes, previous)

    @staticmethod
    def _edit_block(inst, pos, state):
        # The caller has just read the block, with no intervening await.
        try:
            return inst.set_block(*pos, state)
        except MemoryError:
            # A full edit store must not stop the AI for every other mob.
            return False

    async def _toggle_breeze_blocks(self, inst, pos: tuple[float, float, float]) -> None:
        cx, cy, cz = math.floor(pos[0]), math.floor(pos[1]), math.floor(pos[2])
        enc = inst.encoder
        changes = {}
        prev = {}
        for dy in range(-2, 3):
            y = cy + dy
            if not enc.min_y <= y < enc.min_y + enc.height:
                continue
            for dz in range(-3, 4):
                for dx in range(-3, 4):
                    if dx * dx + dy * dy + dz * dz > 9:
                        continue
                    bx, bz = cx + dx, cz + dz
                    if len(changes) >= 64 or (bx, y, bz) in changes:
                        continue
                    st = inst.get_block(bx, y, bz)
                    blk = self._interactions.block(st)
                    bname = blk.name
                    if bname == "lever" or bname.endswith("_button"):
                        props = blk.properties(st)
                        new_st = blk.state(st, powered=not props.get("powered", False))
                        changes[(bx, y, bz)] = new_st
                        prev[(bx, y, bz)] = st
                    elif bname.endswith("_door") or bname.endswith("_trapdoor") or bname.endswith("_fence_gate"):
                        if "iron" in bname:
                            continue
                        props = blk.properties(st)
                        new_st = blk.state(st, open=not props.get("open", False))
                        if bname.endswith("_door"):
                            # A door can straddle the scan radius or batch boundary.
                            other_y = y + (1 if props["half"] == "lower" else -1)
                            if len(changes) > 62 or not enc.min_y <= other_y < enc.min_y + enc.height:
                                continue
                            other = (bx, other_y, bz)
                            paired = inst.get_block(*other)
                            if (self._interactions.block(paired) is not blk
                                    or blk.properties(paired)["half"] == props["half"]):
                                continue
                            changes[other] = blk.state(paired, open=not props["open"])
                            prev[other] = paired
                        changes[(bx, y, bz)] = new_st
                        prev[(bx, y, bz)] = st
        if changes:
            gd = game_data()
            edits = ((*p, state, gd.fluid(state)) for p, state in changes.items())
            try:
                committed = inst.set_blocks(edits, expected=prev)
            except MemoryError:
                return
            if committed:
                await self._publish_blocks(inst, changes, prev)

    # ------------------------------------------------------------------ 10 Hz / 20 Hz Step
    async def step(self) -> int:
        if not self._active:
            return 0
        now = self.clock()
        work = 0
        gd = game_data()

        # 1. Active ability mobs
        for ent, st in tuple(self._states.items()):
            if not self.entities.contains(ent) or ent.dead:
                self._states.pop(ent, None)
                self._wardens.pop(ent, None)
                continue
            if not self._needs_tick(st):
                continue
            sp = st.species
            inst = ent.instance
            ex, ey, ez = ent.position
            due = (0 < st.barter_until <= now or 0 < st.bee_die_at <= now)
            if not due and not self._near_player(ent):
                continue
            work += 1

            # Piglin barter finish
            if sp == "piglin":
                items = self.items
                if st.barter_until > 0:
                    if now >= st.barter_until:
                        await self._finish_barter(ent, st)
                    continue
                if ent.baby or not items._items or self._gold_ingot_id < 0:
                    continue
                item_time = items.clock()
                for it in items._near(inst, ex, ey, ez):
                    stack = it.stack
                    if (stack.item_id != self._gold_ingot_id or it.picking or not it.ready_at <= item_time < it.expires_at
                            or math.dist(it.position, ent.position) > 4.0):
                        continue
                    remaining = stack.with_count(stack.count - 1) if stack.count > 1 else None
                    if items._automation_take(it, remaining):
                        self._begin_barter(ent, st, stack, now)
                        await items.refresh(instance=inst)
                        await self.entities.refresh(instance=inst)
                        break
                continue

            # Slime / Magma Cube hop & size sync
            if sp in ("slime", "magma_cube"):
                if now >= st.cooldown_at and ent.on_ground:
                    st.cooldown_at = now + self.rng.uniform(0.8, 1.8)
                    nearest = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2)),
                                  key=lambda p: math.dist(p.position, ent.position), default=None)
                    if nearest is not None and math.dist(nearest.position, ent.position) <= 16.0:
                        d = max(0.5, math.dist(nearest.position, ent.position))
                        dx, dz = (nearest.position[0] - ex) / d * 0.35, (nearest.position[2] - ez) / d * 0.35
                        if self.motion is not None and self.motion.tracked(ent):
                            self.motion.push(ent, (dx, 0.42, dz))
                continue

            # Enderman gaze, water aversion & block carry
            if sp == "enderman":
                bx, by, bz = math.floor(ex), math.floor(ey), math.floor(ez)
                bottom = inst.encoder.min_y
                top = bottom + inst.encoder.height
                if not bottom <= by < top:
                    continue
                rain_wet = False
                if getattr(self.server, "_precipitation", None) is not None:
                    rain_wet = self.server._precipitation.raining_at(inst, ent.position)
                b_st = inst.get_block(bx, by, bz)
                in_water = gd.fluid(b_st) and self._interactions.block(b_st).name != "lava"
                if in_water or rain_wet:
                    await self.entities.damage(ent, 1.0, damage_type="minecraft:drown")
                    if not ent.dead:
                        await self.teleport_random(ent)
                    continue
                stared = False
                mob_reg = self.server.service("mob_registry")
                inv_mod = self.server.service("inventory")
                for p in tuple(inst.players):
                    if not p.connection.play_joined or p.game_mode not in (0, 2) or math.dist(p.position, ent.position) > 64.0:
                        continue
                    wearing_pumpkin = False
                    if inv_mod is not None and (pinv := inv_mod.inventories.get(p)) is not None:
                        h = pinv.slots[5]
                        wearing_pumpkin = h is not None and h.item_id == self._pumpkin_id
                    if wearing_pumpkin:
                        continue
                    yr, pr = math.radians(p.rotation[0]), math.radians(p.rotation[1])
                    lx, ly, lz = -math.sin(yr) * math.cos(pr), -math.sin(pr), math.cos(yr) * math.cos(pr)
                    dx, dy, dz = ex - p.position[0], (ey + 2.55) - (p.position[1] + 1.62), ez - p.position[2]
                    d = math.sqrt(dx * dx + dy * dy + dz * dz)
                    if d > 0.5 and (lx * dx + ly * dy + lz * dz) / d > 1.0 - 0.025 / d:
                        stared = True
                        if mob_reg is not None:
                            mob_reg.provoke(ent, p)
                        break
                if stared != st.creepy:
                    st.creepy = stared
                    await self.entities.refresh_metadata(ent)
                if now >= st.cooldown_at:
                    st.cooldown_at = now + 8.0
                    if (st.carry_state is None and world_game_rule(inst, "mob_griefing", True)
                            and self.rng.random() < 0.25):
                        px, py, pz = bx + self.rng.randint(-2, 2), by + self.rng.randint(-1, 1), bz + self.rng.randint(-2, 2)
                        if not bottom <= py < top:
                            continue
                        cst = inst.get_block(px, py, pz)
                        pos = (px, py, pz)
                        if self._interactions.block(cst).name in _PICKUP_BLOCKS and self._edit_block(inst, pos, 0):
                            st.carry_state = cst
                            await self._publish_blocks(inst, {pos: 0}, {pos: cst})
                            await self.entities.refresh_metadata(ent)
                continue

            # Warden darkness & sonic boom
            if sp == "warden":
                if now >= st.darkness_at and self.effects is not None and self.effects._active:
                    st.darkness_at = now + 6.0
                    for p in tuple(inst.players):
                        if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 20.0:
                            await self.effects.try_update(p, ((32, 0, 260, 6),))
                if now >= st.cooldown_at:
                    st.cooldown_at = now + 1.0
                    for tgt in tuple(st.anger):
                        if st.anger[tgt] > 0:
                            st.anger[tgt] = max(0, st.anger[tgt] - 1)
                tgt = st.sonic_target
                if tgt is None:
                    best = max(st.anger.items(), key=lambda kv: kv[1], default=None)
                    if best is not None and best[1] >= 80:
                        tgt = best[0]
                if tgt is not None and tgt.instance is inst and not getattr(tgt, "dead", False) and getattr(tgt, "game_mode", 0) in (0, 2):
                    dist = math.dist(ent.position, tgt.position)
                    if 3.0 <= dist <= 15.0 and abs(tgt.position[1] - ey) <= 20.0:
                        if st.sonic_charge_at == 0.0 and now >= st.cooldown2_at:
                            st.sonic_charge_at = now + 1.7
                            st.sonic_target = tgt
                            await self._broadcast_sound(inst, ent.position, "minecraft:entity.warden.sonic_charge", 6, 3.0, 1.0, 32.0)
                        elif st.sonic_charge_at > 0 and now >= st.sonic_charge_at:
                            st.sonic_charge_at = 0.0
                            st.cooldown2_at = now + 3.0
                            await self._broadcast_sound(inst, ent.position, "minecraft:entity.warden.sonic_boom", 6, 3.0, 1.0, 32.0)
                            if self.vitals is not None and self.vitals.can_act(tgt):
                                await self.vitals.damage(tgt, 10.0, damage_type="minecraft:sonic_boom", attacker=ent)
                                mot = getattr(self.server, "_player_motion", None)
                                if mot is not None:
                                    dx, dz = tgt.position[0] - ex, tgt.position[2] - ez
                                    hd = max(0.1, math.hypot(dx, dz))
                                    await mot.set_velocity(tgt, (dx / hd * 2.5, 0.5, dz / hd * 2.5))
                continue

            # Shulker bullet
            if sp == "shulker":
                tgt = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 16.0),
                          key=lambda p: math.dist(p.position, ent.position), default=None)
                want_peek = 1.0 if tgt is not None else 0.0
                if (st.cooldown2_at > 0) != (want_peek > 0):
                    st.cooldown2_at = want_peek
                    await self.entities.refresh_metadata(ent)
                if tgt is not None and now >= st.cooldown_at:
                    st.cooldown_at = now + 4.0
                    eid = self.server.next_entity_id()
                    await self._spawn_proj(_AbilityProjectile(eid, uuid_lib.uuid4(), "shulker_bullet", SHULKER_BULLET_TYPE, inst, ex, ey + 0.5, ez, shooter=ent, target=tgt, max_age=240))
                continue

            # Evoker fangs & vex
            if sp == "evoker":
                tgt = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 20.0),
                          key=lambda p: math.dist(p.position, ent.position), default=None)
                if tgt is not None and now >= st.cooldown_at:
                    st.cooldown_at = now + 4.0
                    st.summoned_vex = [v for v in st.summoned_vex or () if self.entities.contains(v) and not v.dead]
                    if len(st.summoned_vex) < 3 and self.rng.random() < 0.35:
                        for _ in range(2):
                            vx_ent = await self.entities.spawn(inst, "vex", (ex + self.rng.uniform(-1.5, 1.5), ey + 1.0, ez + self.rng.uniform(-1.5, 1.5)))
                            st.summoned_vex.append(vx_ent)
                            if self.activators is not None:
                                self.activators.activate(vx_ent)
                    else:
                        dx, dz = tgt.position[0] - ex, tgt.position[2] - ez
                        hd = max(0.1, math.hypot(dx, dz))
                        ux, uz = dx / hd, dz / hd
                        n_fangs = min(12, max(5, int(hd)))
                        for step_i in range(1, n_fangs + 1):
                            fx, fz = ex + ux * (step_i * 1.25), ez + uz * (step_i * 1.25)
                            fid = self.server.next_entity_id()
                            await self._spawn_proj(_AbilityProjectile(fid, uuid_lib.uuid4(), "evoker_fangs", EVOKER_FANGS_TYPE, inst, fx, ey, fz, shooter=ent, max_age=10 + step_i))
                continue

            # Witch self-heal & splash potion
            if sp == "witch":
                if ent.health < ent.max_health * 0.6 and now >= st.cooldown2_at:
                    st.cooldown2_at = now + 3.0
                    await self.entities.heal(ent, 6.0)
                    await self.entities.refresh_metadata(ent)
                tgt = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 14.0),
                          key=lambda p: math.dist(p.position, ent.position), default=None)
                if tgt is not None and now >= st.cooldown_at:
                    st.cooldown_at = now + 3.0
                    d = max(1.0, math.dist(tgt.position, ent.position))
                    tgt_hp = self.vitals.status(tgt)[0] if self.vitals is not None else 20.0
                    peff = (1, 0, 1800) if d >= 8.0 else ((18, 0, 900) if tgt_hp >= 8.0 else (6, 0, 1))
                    pid = self.server.next_entity_id()
                    vx, vy, vz = (tgt.position[0] - ex) / d * 0.75, (tgt.position[1] + 1.0 - ey - 1.4) / d * 0.75 + 0.15, (tgt.position[2] - ez) / d * 0.75
                    await self._spawn_proj(_AbilityProjectile(pid, uuid_lib.uuid4(), "witch_potion", SPLASH_POTION_TYPE, inst, ex, ey + 1.5, ez, vx, vy, vz, shooter=ent, max_age=100, potion_effect=peff))
                continue

            # Guardian / Elder Guardian laser & mining fatigue
            if sp in ("guardian", "elder_guardian"):
                if sp == "elder_guardian" and now >= st.guardian_fatigue_at and self.effects is not None and self.effects._active:
                    st.guardian_fatigue_at = now + 60.0
                    for p in tuple(inst.players):
                        if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 50.0:
                            if await self.effects.try_update(p, ((3, 2, 6000, 6),)):
                                await self._send_to(p, GameEvent(10, 0.0))
                if st.laser_target is not None:
                    lt = st.laser_target
                    if lt.instance is not inst or (self.vitals is not None and not self.vitals.can_act(lt)) or math.dist(lt.position, ent.position) > 16.0:
                        st.laser_target = None
                        await self.entities.refresh_metadata(ent)
                    elif now - st.laser_started_at >= 4.0:
                        dmg = 8.0 if sp == "elder_guardian" else 6.0
                        if self.vitals is not None:
                            await self.vitals.damage(lt, dmg, damage_type="minecraft:indirect_magic", attacker=ent)
                        st.laser_target = None
                        st.cooldown_at = now + 2.0
                        await self.entities.refresh_metadata(ent)
                elif now >= st.cooldown_at:
                    tgt = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 16.0),
                              key=lambda p: math.dist(p.position, ent.position), default=None)
                    if tgt is not None:
                        st.laser_target = tgt
                        st.laser_started_at = now
                        await self.entities.refresh_metadata(ent)
                continue

            # Breeze jump & wind charge
            if sp == "breeze":
                tgt = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 20.0),
                          key=lambda p: math.dist(p.position, ent.position), default=None)
                if tgt is not None and now >= st.cooldown_at:
                    st.cooldown_at = now + 2.5
                    if ent.on_ground and self.motion is not None and self.motion.tracked(ent):
                        self.motion.push(ent, (0.0, 0.65, 0.0))
                    d = max(1.0, math.dist(tgt.position, ent.position))
                    bid = self.server.next_entity_id()
                    vx, vy, vz = (tgt.position[0] - ex) / d * 0.9, (tgt.position[1] + 0.9 - ey - 1.2) / d * 0.9, (tgt.position[2] - ez) / d * 0.9
                    await self._spawn_proj(_AbilityProjectile(bid, uuid_lib.uuid4(), "breeze_wind_charge", BREEZE_WIND_CHARGE_TYPE, inst, ex, ey + 1.2, ez, vx, vy, vz, shooter=ent, max_age=80))
                continue

            # Pillager crossbow
            if sp == "pillager" and self.arrows is not None and self.arrows._active:
                tgt = min((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, ent.position) <= 20.0),
                          key=lambda p: math.dist(p.position, ent.position), default=None)
                if tgt is not None and now >= st.cooldown_at:
                    st.cooldown_at = now + 2.5
                    d = max(1.0, math.dist(tgt.position, ent.position))
                    vx, vy, vz = (tgt.position[0] - ex) / d * 1.6, (tgt.position[1] + 1.0 - ey - 1.4) / d * 1.6 + 0.08, (tgt.position[2] - ez) / d * 1.6
                    try:
                        await self.arrows.spawn(inst, (ex, ey + 1.4, ez), (vx, vy, vz), owner=ent, base_damage=2.0, pickup="disallowed")
                    except (MemoryError, ValueError):
                        pass
                continue

            # Spider / Cave Spider wall climbing
            if sp in ("spider", "cave_spider"):
                vx, vy, vz = ent.velocity
                climb = False
                if abs(vx) + abs(vz) > 0.01:
                    sx, sy, sz = math.floor(ex + (0.75 if vx > 0 else -0.75)), math.floor(ey), math.floor(ez + (0.75 if vz > 0 else -0.75))
                    enc = inst.encoder
                    if enc.min_y <= sy < enc.min_y + enc.height and gd.solid(inst.get_block(sx, sy, sz)):
                        climb = True
                        ent._velocity = (vx, 0.2, vz)
                if climb != st.climbing:
                    st.climbing = climb
                    await self.entities.refresh_metadata(ent)
                continue

            # Bee pollination & post-sting death
            if sp == "bee":
                if st.bee_stung and st.bee_die_at > 0 and now >= st.bee_die_at:
                    # Consume the deadline even if an application cancels damage.
                    # An expired alarm must not restart the AI while nobody is near.
                    st.bee_die_at = 0.0
                    await self.entities.damage(ent, ent.max_health * 2.0, damage_type="minecraft:generic")
                    continue
                if now >= st.cooldown_at:
                    st.cooldown_at = now + 6.0
                    bx, by, bz = math.floor(ex), math.floor(ey), math.floor(ez)
                    enc = inst.encoder
                    y_lo, y_hi = enc.min_y, enc.min_y + enc.height - 1
                    if not st.bee_nectar:
                        for _ in range(16):
                            yy = by + self.rng.randint(-2, 2)
                            if y_lo <= yy <= y_hi:
                                bname = self._interactions.block(inst.get_block(bx + self.rng.randint(-4, 4), yy, bz + self.rng.randint(-4, 4))).name
                                if bname in ("poppy", "dandelion", "cornflower", "azure_bluet", "allium", "oxeye_daisy"):
                                    st.bee_nectar = True
                                    await self.entities.refresh_metadata(ent)
                                    break
                    else:
                        for _ in range(16):
                            xx = bx + self.rng.randint(-6, 6)
                            yy = by + self.rng.randint(-3, 3)
                            zz = bz + self.rng.randint(-6, 6)
                            if y_lo <= yy <= y_hi:
                                bst = inst.get_block(xx, yy, zz)
                                blk = self._interactions.block(bst)
                                if blk.name in ("bee_nest", "beehive"):
                                    hl = blk.properties(bst).get("honey_level", 0)
                                    if hl >= 5:
                                        continue
                                    ns = blk.state(bst, honey_level=hl + 1)
                                    pos = (xx, yy, zz)
                                    if not self._edit_block(inst, pos, ns):
                                        break
                                    st.bee_nectar = False
                                    await self._publish_blocks(inst, {pos: ns}, {pos: bst})
                                    await self.entities.refresh_metadata(ent)
                                    break
                continue

        # 2. Active Ability Projectiles
        for pid, pr in tuple(self._projectiles.items()):
            work += 1
            pr.age += 1
            inst = pr.instance
            if pr.age >= pr.max_age and pr.kind != "evoker_fangs":
                self._projectiles.pop(pid, None)
                await self._sync_proj(pr, despawn=True)
                continue

            if pr.kind == "evoker_fangs":
                if pr.age >= pr.max_age:
                    for p in tuple(inst.players):
                        if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, (pr.x, pr.y, pr.z)) <= 1.2:
                            if self.vitals is not None:
                                await self.vitals.damage(p, 6.0, damage_type="minecraft:magic", attacker=pr.shooter)
                    await self._broadcast_sound(inst, (pr.x, pr.y, pr.z), "minecraft:entity.evoker_fangs.attack", 6, 1.0, 1.0)
                    self._projectiles.pop(pid, None)
                    await self._sync_proj(pr, despawn=True)
                continue

            if pr.kind == "shulker_bullet":
                tgt = pr.target
                if tgt is None or tgt.instance is not inst:
                    self._projectiles.pop(pid, None)
                    await self._sync_proj(pr, despawn=True)
                    continue
                dx, dy, dz = tgt.position[0] - pr.x, tgt.position[1] + 1.0 - pr.y, tgt.position[2] - pr.z
                d = max(0.05, math.sqrt(dx * dx + dy * dy + dz * dz))
                pr.vx, pr.vy, pr.vz = dx / d * 0.25, dy / d * 0.25, dz / d * 0.25
                pr.x += pr.vx
                pr.y += pr.vy
                pr.z += pr.vz
                if d < 0.7:
                    if self.vitals is not None and self.vitals.can_act(tgt):
                        await self.vitals.damage(tgt, 4.0, damage_type="minecraft:mob_projectile", attacker=pr.shooter)
                    if self.effects is not None and self.effects._active:
                        await self.effects.try_update(tgt, ((24, 0, 200, 6),))
                    await self._broadcast_sound(inst, (pr.x, pr.y, pr.z), "minecraft:entity.shulker_bullet.hit", 6, 1.0, 1.0)
                    self._projectiles.pop(pid, None)
                    await self._sync_proj(pr, despawn=True)
                else:
                    await self._sync_proj(pr)
                continue

            # breeze_wind_charge / witch_potion linear/gravity
            if pr.kind == "witch_potion":
                pr.vy -= 0.05
            nx, ny, nz = pr.x + pr.vx, pr.y + pr.vy, pr.z + pr.vz
            bx, by, bz = math.floor(nx), math.floor(ny), math.floor(nz)
            enc = inst.encoder
            hit_block = enc.min_y <= by < enc.min_y + enc.height and gd.solid(inst.get_block(bx, by, bz))
            hit_p = next((p for p in inst.players if p.connection.play_joined and p.game_mode in (0, 2) and math.dist((p.position[0], p.position[1] + 0.9, p.position[2]), (nx, ny, nz)) <= 0.9), None)
            pr.x, pr.y, pr.z = nx, ny, nz
            if hit_block or hit_p is not None:
                if pr.kind == "breeze_wind_charge":
                    await self._broadcast_sound(inst, (nx, ny, nz), "minecraft:entity.breeze.wind_burst", 6, 1.0, 1.0)
                    await self._toggle_breeze_blocks(inst, (nx, ny, nz))
                    for p in tuple(inst.players):
                        if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, (nx, ny, nz)) <= 3.0:
                            if self.vitals is not None:
                                await self.vitals.damage(p, 1.0, damage_type="minecraft:wind_charge", attacker=pr.shooter)
                            mot = getattr(self.server, "_player_motion", None)
                            if mot is not None:
                                dx, dz = p.position[0] - nx, p.position[2] - nz
                                hd = max(0.1, math.hypot(dx, dz))
                                await mot.set_velocity(p, (dx / hd * 0.8, 0.45, dz / hd * 0.8))
                elif pr.kind == "witch_potion" and pr.potion_effect is not None:
                    eid, amp, dur = pr.potion_effect
                    await self._broadcast_sound(inst, (nx, ny, nz), "minecraft:entity.splash_potion.break", 6, 1.0, 1.0)
                    for p in tuple(inst.players):
                        if p.connection.play_joined and p.game_mode in (0, 2) and math.dist(p.position, (nx, ny, nz)) <= 4.0:
                            if eid == 6 and self.vitals is not None:
                                await self.vitals.damage(p, 6.0, damage_type="minecraft:indirect_magic", attacker=pr.shooter)
                            elif self.effects is not None and self.effects._active:
                                await self.effects.try_update(p, ((eid, amp, dur, 6),))
                self._projectiles.pop(pid, None)
                await self._sync_proj(pr, despawn=True)
            else:
                await self._sync_proj(pr)

        return work

    # ------------------------------------------------------------------ Event Handlers
    async def on_raw_packet(self, event: PacketReceiveEvent) -> None:
        if not self._active or event.cancelled:
            return
        conn = event.connection
        if conn.state is not State.PLAY or not getattr(conn, "play_joined", False):
            return
        pkt = event.packet
        if isinstance(pkt, Attack):
            pr = self._projectiles.get(pkt.entity_id)
            if pr is not None and pr.kind == "shulker_bullet" and pr.instance is conn.play.player.instance:
                event.cancelled = True
                self._projectiles.pop(pkt.entity_id, None)
                await self._sync_proj(pr, despawn=True)

    async def on_interact(self, event: PlayerEntityInteractEvent) -> None:
        if event.cancelled or event.handled or not self._active:
            return
        ent, item, player = event.entity, event.item, event.player
        if not self.entities.contains(ent) or ent.dead:
            return
        if ent.kind.name != "piglin" or ent.baby or item is None or item.item_id != self._gold_ingot_id:
            return
        st = self._states.get(ent)
        if st is None or st.barter_until > 0 or self.items is None or not self.items._active:
            return
        inv_mod = self.server.service("inventory")
        if (inv_mod is None or event.hand not in (0, 1) or player.game_mode not in (0, 1, 2)
                or not inv_mod._active_in(player, ent.instance) or inv_mod.menu_token(player) is not None):
            return
        pinv = inv_mod.inventories[player]
        slot = 45 if event.hand else 36 + pinv.selected
        if pinv.slots[slot] != item:
            return
        event.handled = True
        self._begin_barter(ent, st, item, self.clock())
        if player.game_mode != 1:
            pinv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
            pinv.bump()
            await inv_mod.refresh_inventory(player)
        await self.entities.refresh(instance=ent.instance)

    async def on_player_attack(self, event: PlayerAttackEvent) -> None:
        if not self._active or event.cancelled:
            return
        tgt = event.target
        if isinstance(tgt, LivingEntity) and tgt.kind.name in ("guardian", "elder_guardian"):
            if self.vitals is not None and self.vitals.can_act(event.player):
                await self.vitals.damage(event.player, 2.0, damage_type="minecraft:thorns", attacker=tgt)

    async def on_entity_death(self, event: EntityDeathEvent) -> None:
        ent = event.entity
        st = self._states.pop(ent, None)
        self._wardens.pop(ent, None)
        slots = self._equipment.pop(ent, None)
        if st is not None and st.species in ("slime", "magma_cube") and st.slime_size > 1:
            child_size = st.slime_size // 2
            n = self.rng.randint(2, 4)
            ex, ey, ez = ent.position
            for i in range(n):
                off = ((i - 1) * 0.4, 0.25, ((i % 2) - 0.5) * 0.4)
                c = self.entities.create(ent.instance, st.species, (ex + off[0], ey + off[1], ez + off[2]))
                self._slime_split_ids.add(c.entity_id)
                self.set_slime_size(c, child_size)
                if self.activators is not None:
                    self.activators.activate(c)
                self._slime_split_ids.discard(c.entity_id)
            await self.entities.refresh(instance=ent.instance)

        if slots and self.items is not None and self.items._active and isinstance(event.attacker, Player):
            drops = []
            gd = game_data()
            for item in slots:
                if item is None:
                    continue
                if self.rng.random() < 0.085:
                    mx = gd.item_info(item.item_id)[0]
                    if mx > 1:
                        item = item.with_damage(self.rng.randint(0, max(1, mx - 2)))
                    drops.append(item)
            if drops:
                for d_item in drops:
                    await self.items.spawn(ent.instance, d_item, ent.position, (0.0, 0.1, 0.0))

    async def on_view(self, event: PlayerViewEvent) -> None:
        self._on_position(event)
        p = event.player
        for pr in tuple(self._projectiles.values()):
            if pr.instance is p.instance:
                await self._sync_proj(pr)
        for ent, slots in tuple(self._equipment.items()):
            if ent.instance is p.instance and ent.kind.name == "skeleton":
                pairs = tuple((i, it) for i, it in enumerate(slots) if it is not None and i > 0)
                if pairs:
                    await self._send_to(p, EntityEquipment(ent.entity_id, pairs))

    async def on_player_leave(self, event) -> None:
        p = event.player
        for st in self._states.values():
            if st.anger:
                st.anger.pop(p, None)
            if st.laser_target is p:
                st.laser_target = None
            if st.sonic_target is p:
                st.sonic_target = None
        for pr in self._projectiles.values():
            pr.viewers.discard(p)

    async def close(self) -> None:
        self._active = False
        w = self._worker
        if w is not None and w is not asyncio.current_task():
            w.cancel()
            try:
                await w
            except asyncio.CancelledError:
                pass
        for pr in tuple(self._projectiles.values()):
            await self._sync_proj(pr, despawn=True)
        self._clear()


__all__ = ["MobAbilitiesModule"]
