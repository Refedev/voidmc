"""Extensible registry for hostile, neutral, and passive mob AI, loot, XP & interactions."""
from __future__ import annotations

import asyncio
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
import math
import random
import time
from typing import Callable

from ..events import (
    EntityDeathEvent,
    PlayerEntityInteractEvent,
    PlayerJoinEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerViewEvent,
    PlayerVitalsEvent,
    PlayerWorldResetEvent,
)
from ..interaction_data import interaction_data
from ..player import Player
from .combat import PlayerCombatModule, equipment_armor
from .damage_sources import scaled_mob_damage
from .entities import living_entity_types
from .living_loot import LivingLootModule

_ACTION = ContextVar("mob_registry_action", default=None)
_EXCLUDED_SPECIES = frozenset(("zombie", "skeleton", "creeper"))


@dataclass(frozen=True, slots=True)
class MobDefinition:
    """Declarative behavior & reward spec for a living entity species."""

    name: str
    max_health: float = 20.0
    hostile: bool = True
    neutral: bool = False
    attack_damage: float = 3.0
    follow_range: float = 16.0
    movement_speed: float = 0.25
    attack_cooldown: float = 1.0
    drops: tuple[tuple[str, int, int], ...] = ()
    xp: int = 5
    on_interact: Callable | None = None
    floating: bool = False
    sets_fire: float = 0.0
    wanders: bool = True
    aquatic: bool = False


async def _default_villager_interact(player, entity, item, hand) -> bool:
    await player.send_message("Villager: Hmm...", color="green")
    return True


DEFAULT_MOB_DEFINITIONS: tuple[MobDefinition, ...] = (
    # Hostile mobs
    MobDefinition("spider", 16.0, True, False, 2.0, 16.0, 0.30, 1.0, (("string", 0, 2), ("spider_eye", 0, 1)), 5),
    MobDefinition("cave_spider", 12.0, True, False, 2.0, 16.0, 0.30, 1.0, (("string", 0, 2), ("spider_eye", 0, 1)), 5),
    MobDefinition("husk", 20.0, True, False, 3.0, 16.0, 0.23, 1.0, (("rotten_flesh", 0, 2),), 5),
    MobDefinition("drowned", 20.0, True, False, 3.0, 16.0, 0.23, 1.0, (("rotten_flesh", 0, 2), ("copper_ingot", 0, 1)), 5),
    MobDefinition("zombie_villager", 20.0, True, False, 3.0, 16.0, 0.23, 1.0, (("rotten_flesh", 0, 2),), 5),
    MobDefinition("stray", 20.0, True, False, 3.0, 16.0, 0.25, 1.0, (("bone", 0, 2), ("arrow", 0, 2)), 5),
    MobDefinition("bogged", 16.0, True, False, 3.0, 16.0, 0.25, 1.0, (("bone", 0, 2), ("arrow", 0, 2)), 5),
    MobDefinition("wither_skeleton", 20.0, True, False, 4.0, 16.0, 0.25, 1.0, (("coal", 0, 1), ("bone", 0, 2)), 5),
    MobDefinition("blaze", 20.0, True, False, 6.0, 24.0, 0.24, 1.0, (("blaze_rod", 0, 1),), 10, floating=True, sets_fire=4.0),
    MobDefinition("hoglin", 40.0, True, False, 6.0, 16.0, 0.30, 1.0, (("porkchop", 2, 4), ("leather", 0, 1)), 5),
    MobDefinition("zoglin", 40.0, True, False, 6.0, 16.0, 0.30, 1.0, (("rotten_flesh", 1, 3),), 5),
    MobDefinition("piglin", 16.0, False, True, 5.0, 16.0, 0.28, 1.0, (("gold_nugget", 0, 2),), 5),
    MobDefinition("piglin_brute", 50.0, True, False, 10.0, 16.0, 0.30, 1.0, (), 20),
    MobDefinition("vindicator", 24.0, True, False, 7.0, 16.0, 0.32, 1.0, (("emerald", 0, 1),), 5),
    MobDefinition("pillager", 24.0, True, False, 5.0, 20.0, 0.28, 1.2, (("arrow", 0, 2),), 5),
    MobDefinition("evoker", 24.0, True, False, 6.0, 20.0, 0.26, 1.2, (("totem_of_undying", 1, 1), ("emerald", 0, 1)), 10),
    MobDefinition("witch", 26.0, True, False, 4.0, 16.0, 0.25, 1.2, (("glowstone_dust", 0, 2), ("sugar", 0, 2), ("glass_bottle", 0, 2)), 5),
    MobDefinition("ravager", 100.0, True, False, 12.0, 20.0, 0.30, 1.2, (("saddle", 1, 1),), 20),
    MobDefinition("slime", 16.0, True, False, 3.0, 16.0, 0.24, 1.0, (("slime_ball", 0, 2),), 4),
    MobDefinition("magma_cube", 16.0, True, False, 4.0, 16.0, 0.24, 1.0, (("magma_cream", 0, 1),), 4, sets_fire=2.0),
    MobDefinition("silverfish", 8.0, True, False, 1.0, 16.0, 0.28, 0.8, (), 5),
    MobDefinition("endermite", 8.0, True, False, 2.0, 16.0, 0.28, 0.8, (), 3),
    MobDefinition("phantom", 20.0, True, False, 4.0, 24.0, 0.32, 1.0, (("phantom_membrane", 0, 1),), 5, floating=True),
    MobDefinition("breeze", 30.0, True, False, 3.0, 20.0, 0.32, 1.0, (("breeze_rod", 1, 2),), 10, floating=True),
    MobDefinition("vex", 14.0, True, False, 5.0, 20.0, 0.32, 1.0, (), 5, floating=True),
    MobDefinition("ghast", 10.0, True, False, 4.0, 32.0, 0.18, 1.5, (("ghast_tear", 0, 1), ("gunpowder", 0, 2)), 5, floating=True),
    MobDefinition("guardian", 30.0, True, False, 6.0, 16.0, 0.26, 1.2, (("prismarine_shard", 0, 2),), 10, floating=True),
    MobDefinition("elder_guardian", 80.0, True, False, 8.0, 20.0, 0.24, 1.2, (("prismarine_shard", 0, 2), ("wet_sponge", 1, 1)), 10, floating=True),
    MobDefinition("warden", 500.0, True, False, 30.0, 24.0, 0.30, 1.2, (("sculk_catalyst", 1, 1),), 5),
    MobDefinition("creaking", 1.0, True, False, 3.0, 16.0, 0.28, 1.0, (), 0),
    MobDefinition("shulker", 30.0, True, False, 0.0, 16.0, 0.0, 2.0, (("shulker_shell", 0, 1),), 5, wanders=False),

    # Neutral mobs
    MobDefinition("enderman", 40.0, False, True, 7.0, 24.0, 0.30, 1.0, (("ender_pearl", 0, 1),), 5),
    MobDefinition("zombified_piglin", 20.0, False, True, 5.0, 16.0, 0.23, 1.0, (("rotten_flesh", 0, 1), ("gold_nugget", 0, 1)), 5),
    MobDefinition("iron_golem", 100.0, False, True, 15.0, 20.0, 0.25, 1.0, (("iron_ingot", 3, 5), ("poppy", 0, 2)), 0),
    MobDefinition("panda", 20.0, False, True, 6.0, 16.0, 0.20, 1.1, (("bamboo", 0, 1),), 2),
    MobDefinition("polar_bear", 30.0, False, True, 6.0, 16.0, 0.25, 1.0, (("cod", 0, 2),), 2),
    MobDefinition("wolf", 8.0, False, True, 4.0, 16.0, 0.30, 1.0, (), 2),
    MobDefinition("llama", 22.0, False, True, 2.0, 12.0, 0.24, 1.2, (("leather", 0, 2),), 2),
    MobDefinition("trader_llama", 22.0, False, True, 2.0, 12.0, 0.24, 1.2, (("leather", 0, 2),), 2),
    MobDefinition("goat", 10.0, False, True, 2.0, 16.0, 0.28, 1.0, (), 2),
    MobDefinition("bee", 10.0, False, True, 2.0, 16.0, 0.28, 1.0, (), 2, floating=True),
    # Passive mobs (farm animals keep drops=(), xp=0 so AnimalLootModule stays authoritative)
    MobDefinition("villager", 20.0, False, False, 0.0, 16.0, 0.22, 1.0, (), 0, on_interact=_default_villager_interact),
    MobDefinition("wandering_trader", 20.0, False, False, 0.0, 16.0, 0.22, 1.0, (), 0),
    MobDefinition("cow", 10.0, False, False, 0.0, 12.0, 0.20, 1.0, (), 0),
    MobDefinition("mooshroom", 10.0, False, False, 0.0, 12.0, 0.20, 1.0, (), 0),
    MobDefinition("pig", 10.0, False, False, 0.0, 12.0, 0.22, 1.0, (), 0),
    MobDefinition("sheep", 8.0, False, False, 0.0, 12.0, 0.22, 1.0, (), 0),
    MobDefinition("chicken", 4.0, False, False, 0.0, 12.0, 0.24, 1.0, (), 0),
    MobDefinition("horse", 22.0, False, False, 0.0, 12.0, 0.26, 1.0, (("leather", 0, 2),), 2),
    MobDefinition("donkey", 22.0, False, False, 0.0, 12.0, 0.24, 1.0, (("leather", 0, 2),), 2),
    MobDefinition("mule", 22.0, False, False, 0.0, 12.0, 0.24, 1.0, (("leather", 0, 2),), 2),
    MobDefinition("camel", 32.0, False, False, 0.0, 12.0, 0.22, 1.0, (), 2),
    MobDefinition("fox", 10.0, False, False, 0.0, 12.0, 0.28, 1.0, (), 2),
    MobDefinition("cat", 10.0, False, False, 0.0, 12.0, 0.26, 1.0, (("string", 0, 2),), 2),
    MobDefinition("ocelot", 10.0, False, False, 0.0, 12.0, 0.26, 1.0, (), 2),
    MobDefinition("rabbit", 3.0, False, False, 0.0, 12.0, 0.28, 1.0, (("rabbit", 0, 1), ("rabbit_hide", 0, 1)), 2),
    MobDefinition("turtle", 30.0, False, False, 0.0, 12.0, 0.16, 1.0, (("seagrass", 0, 2),), 2),
    MobDefinition("frog", 10.0, False, False, 0.0, 12.0, 0.22, 1.0, (), 2),
    MobDefinition("axolotl", 14.0, False, False, 0.0, 12.0, 0.22, 1.0, (), 2, floating=True, aquatic=True),
    MobDefinition("sniffer", 14.0, False, False, 0.0, 12.0, 0.16, 1.0, (), 2),
    MobDefinition("armadillo", 12.0, False, False, 0.0, 12.0, 0.20, 1.0, (), 2),
    MobDefinition("strider", 20.0, False, False, 0.0, 12.0, 0.20, 1.0, (("string", 2, 5),), 2),
    MobDefinition("snow_golem", 4.0, False, False, 0.0, 12.0, 0.22, 1.0, (("snowball", 0, 10),), 0),
    MobDefinition("parrot", 6.0, False, False, 0.0, 12.0, 0.26, 1.0, (("feather", 1, 2),), 2, floating=True),
    MobDefinition("bat", 6.0, False, False, 0.0, 12.0, 0.28, 1.0, (), 0, floating=True),
    MobDefinition("allay", 20.0, False, False, 0.0, 12.0, 0.28, 1.0, (), 0, floating=True),
    MobDefinition("squid", 10.0, False, False, 0.0, 12.0, 0.20, 1.0, (("ink_sac", 1, 3),), 2, floating=True, aquatic=True),
    MobDefinition("glow_squid", 10.0, False, False, 0.0, 12.0, 0.20, 1.0, (("glow_ink_sac", 1, 3),), 2, floating=True, aquatic=True),
    MobDefinition("dolphin", 10.0, False, True, 3.0, 16.0, 0.28, 1.0, (("cod", 0, 1),), 2, floating=True, aquatic=True),
    MobDefinition("cod", 3.0, False, False, 0.0, 12.0, 0.22, 1.0, (("cod", 1, 1),), 2, floating=True, aquatic=True),
    MobDefinition("salmon", 3.0, False, False, 0.0, 12.0, 0.22, 1.0, (("salmon", 1, 1),), 2, floating=True, aquatic=True),
    MobDefinition("tropical_fish", 3.0, False, False, 0.0, 12.0, 0.22, 1.0, (("tropical_fish", 1, 1),), 2, floating=True, aquatic=True),
    MobDefinition("pufferfish", 3.0, False, False, 0.0, 12.0, 0.20, 1.0, (("pufferfish", 1, 1),), 2, floating=True, aquatic=True),
    MobDefinition("tadpole", 6.0, False, False, 0.0, 12.0, 0.20, 1.0, (), 1, floating=True, aquatic=True),
)


@dataclass(slots=True)
class _MobBrain:
    definition: MobDefinition
    target: object = None
    provoked_by: object = None
    attack_at: float = 0.0
    flee_from: object = None
    panic_until: float = 0.0
    wander_target: tuple[float, float, float] | None = None
    wander_until: float = 0.0
    next_wander_at: float = 0.0


class _RegistryLootModule(LivingLootModule):
    _attribute = "_mob_registry_loot"

    def __init__(self, registry: "MobRegistryModule", entities, *, items=None, experience=None, rng=None) -> None:
        super().__init__(entities, items=items, experience=experience, rng=rng)
        self.registry = registry

    def _eligible(self, entity) -> bool:
        defn = self.registry._definitions.get(entity.kind.name)
        return defn is not None and (bool(defn.drops) or defn.xp > 0)

    def _experience_value(self, entity) -> int:
        defn = self.registry._definitions.get(entity.kind.name)
        return defn.xp if defn is not None else 0

    def _roll_items(self, entity, player_kill, looting, smelt):
        defn = self.registry._definitions.get(entity.kind.name)
        if defn is None or not defn.drops:
            return ()
        rolled = []
        for item_name, min_count, max_count in defn.drops:
            count = self.rng.randint(min_count, max_count)
            if looting and max_count > 0:
                count += self.rng.randint(0, looting)
            if count > 0:
                rolled.append((item_name, count))
        return tuple(rolled)


class MobRegistryModule:
    """Extensible registry powering mob AI (hostile, neutral, passive wander/panic), drops & interactions."""

    def __init__(
        self,
        entities,
        *,
        motion=None,
        vitals=None,
        items=None,
        experience=None,
        activators=None,
        equipment=None,
        max_entities: int = 128,
        auto_tick: bool = True,
        interval: float = 0.05,
        work_ms: float = 4.0,
        register_defaults: bool = True,
        rng=None,
    ) -> None:
        if type(max_entities) is not int or not 1 <= max_entities <= 512:
            raise ValueError("max_entities must be 1..512")
        if not math.isfinite(interval) or not 0.05 <= interval <= 1.0:
            raise ValueError("interval must be 0.05..1.0")
        if not math.isfinite(work_ms) or not 0.1 <= work_ms <= 50.0:
            raise ValueError("work_ms must be 0.1..50.0")
        self.entities = entities
        self.motion = motion
        self.vitals = vitals
        self.items = items
        self.experience = experience
        self.activators = activators
        self.equipment = equipment
        self.max_entities = max_entities
        self.auto_tick = bool(auto_tick)
        self.interval = float(interval)
        self.work_ms = float(work_ms)
        self.register_defaults = bool(register_defaults)
        self.rng = random.Random() if rng is None else rng

        self._context = None
        self._active = False
        self._ticking = False
        self._worker = None
        self.worker_error: str | None = None
        self._definitions: dict[str, MobDefinition] = {}
        self._driver_removals: dict[str, object] = {}
        self._activator_removals: dict[str, object] = {}
        self._brains: dict[object, _MobBrain] = {}
        self._targeted: set[object] = set()
        self._order: deque = deque()
        self._loot_handle = None
        self._interactions = None

    @property
    def definitions(self) -> dict[str, MobDefinition]:
        return dict(self._definitions)

    def _clock(self) -> float:
        if self.vitals is not None:
            return self.vitals.clock()
        return self.entities.clock()

    def setup(self, context) -> None:
        if self._active or not self.entities._active or self.entities._context.server is not context.server:
            raise ValueError("install matching LivingEntitiesModule on this server first")
        self._context = context
        self._active = True
        self._interactions = interaction_data()
        context.provide("mob_registry", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))

        if self.motion is not None:
            context.add_cleanup(self.motion._context.add_async_cleanup(context.aclose))
        if self.vitals is not None:
            context.add_cleanup(self.vitals._context.add_async_cleanup(context.aclose))

        if self.items is not None or self.experience is not None:
            loot = _RegistryLootModule(
                self,
                self.entities,
                items=self.items,
                experience=self.experience,
                rng=self.rng,
            )
            self._loot_handle = context.server.install(loot)

        context.add_cleanup(self.entities.observe_damage_commits(self.on_hit))
        context.add_cleanup(self.entities.observe_removals(self.forget))
        context.on(PlayerEntityInteractEvent, self.on_entity_interact)
        context.on(EntityDeathEvent, lambda event: self.forget(event.entity))
        for event in (
            PlayerJoinEvent,
            PlayerLeaveEvent,
            PlayerPositionEvent,
            PlayerViewEvent,
            PlayerWorldResetEvent,
            PlayerVitalsEvent,
        ):
            context.on(event, self.on_player)

        if self.register_defaults:
            for defn in DEFAULT_MOB_DEFINITIONS:
                self.register(defn)

    def _clear(self) -> None:
        self._active = False
        for remove in self._driver_removals.values():
            remove()
        self._driver_removals.clear()
        for remove in self._activator_removals.values():
            remove()
        self._activator_removals.clear()
        self._definitions.clear()
        self._brains.clear()
        self._targeted.clear()
        self._order.clear()
        self._context = None

    def register(self, definition: MobDefinition) -> MobDefinition:
        if not self._active:
            raise RuntimeError("MobRegistryModule is not active")
        name = definition.name.removeprefix("minecraft:")
        if name not in living_entity_types():
            raise ValueError(f"unknown living entity type: {definition.name}")
        if name != definition.name:
            definition = MobDefinition(
                name=name,
                max_health=definition.max_health,
                hostile=definition.hostile,
                neutral=definition.neutral,
                attack_damage=definition.attack_damage,
                follow_range=definition.follow_range,
                movement_speed=definition.movement_speed,
                attack_cooldown=definition.attack_cooldown,
                drops=definition.drops,
                xp=definition.xp,
                on_interact=definition.on_interact,
                floating=definition.floating,
                sets_fire=definition.sets_fire,
                wanders=definition.wanders,
                aquatic=definition.aquatic,
            )
        self._definitions[name] = definition
        for entity, brain in self._brains.items():
            if entity.kind.name == name:
                brain.definition = definition
        if self.motion is not None and self.motion._active and name not in self._driver_removals:
            if name not in self.motion._drivers:
                self._driver_removals[name] = self.motion.provide_driver(name, self)
        if self.activators is not None and name not in self._activator_removals:
            self._activator_removals[name] = self.activators.register(
                name, lambda entity, _self=self: _self.track(entity)
            )
        return definition

    def track(self, entity) -> bool:
        if not self._active or not self.entities.contains(entity) or entity.dead:
            return False
        species = entity.kind.name
        if species in _EXCLUDED_SPECIES:
            return False
        defn = self._definitions.get(species)
        if defn is None:
            if not (0 < entity.width <= 4 and 0 < entity.height <= 8):
                return False
            defn = self.register(
                MobDefinition(name=species, max_health=20.0, hostile=False, neutral=False, attack_damage=0.0, drops=(), xp=0)
            )
        abilities = getattr(self._context.server, "_mob_abilities", None) if self._context is not None else None
        keep_slime_hp = (
            abilities is not None
            and abilities._active
            and species in ("slime", "magma_cube")
            and entity in abilities._states
        )
        if not keep_slime_hp and entity._max_health != defn.max_health:
            if entity._health == entity._max_health:
                entity._health = float(defn.max_health)
            else:
                entity._health = min(float(defn.max_health), entity._health)
            entity._max_health = float(defn.max_health)
            entity._revision += 1
        if self.motion is not None and self.motion._active and not self.motion.tracked(entity):
            if 0 < entity.width <= 4 and 0 < entity.height <= 8:
                try:
                    grav = 0.01 if defn.aquatic else (0.04 if defn.floating else 0.08)
                    self.motion.track(entity, gravity=grav)
                except (ValueError, MemoryError):
                    pass
        if entity in self._brains:
            self._brains[entity].definition = defn
            return False
        if len(self._brains) >= self.max_entities:
            return False
        self._brains[entity] = _MobBrain(
            definition=defn,
            next_wander_at=self._clock() + self.rng.uniform(0.5, 2.5),
        )
        self._order.append(entity)
        self._ensure_worker()
        return True

    def forget(self, entity) -> bool:
        self._targeted.discard(entity)
        if self._brains.pop(entity, None) is None:
            return False
        try:
            self._order.remove(entity)
        except ValueError:
            pass
        if not self._brains:
            self._order.clear()
        return True

    def provoke(self, entity, player) -> bool:
        """Provoke a tracked neutral mob (e.g. bees when disturbing a nest) toward player."""
        brain = self._brains.get(entity)
        if brain is None or not brain.definition.neutral:
            return False
        if entity.kind.name == "bee":
            abilities = self._context.server.service("mob_abilities")
            if abilities is not None and not abilities.should_target_player(entity, player):
                return False
        brain.provoked_by = player
        if self._eligible(entity, player, brain):
            brain.target = player
            self._targeted.add(entity)
        self._ensure_worker()
        return True

    # ------------------------------------------------------------------ Interactions
    async def on_entity_interact(self, event: PlayerEntityInteractEvent) -> None:
        if event.cancelled or event.handled or not self._active:
            return
        entity = event.entity
        if not self.entities.contains(entity) or entity.dead:
            return
        defn = self._definitions.get(entity.kind.name)
        if defn is None or defn.on_interact is None:
            return
        result = defn.on_interact(event.player, entity, event.item, event.hand)
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            event.handled = True

    # ------------------------------------------------------------------ AI, Wander, Panic & Melee
    def _eligible(self, entity, player, brain: _MobBrain) -> bool:
        if not self._active or self.vitals is None:
            return False
        defn = brain.definition
        abilities = getattr(self._context.server, "_mob_abilities", None) if self._context is not None else None
        if entity.kind.name == "warden" and abilities is not None and abilities._active:
            if not abilities.should_target_player(entity, player):
                return False
        elif defn.hostile:
            if self.vitals.difficulty == 0:
                return False
        elif defn.neutral:
            if entity.kind.name == "bee" and abilities is not None and abilities._active:
                if not abilities.should_target_player(entity, player):
                    return False
            if entity.kind.name == "piglin" and abilities is not None and abilities._active:
                if self.vitals.difficulty == 0:
                    return False
                if brain.provoked_by is not player and not abilities.should_target_player(entity, player):
                    return False
            else:
                if brain.provoked_by is not player:
                    return False
                if self.vitals.difficulty == 0 and entity.kind.name != "iron_golem":
                    return False
        else:
            return False
        return (
            self.entities.contains(entity)
            and not entity.dead
            and player.instance is entity.instance
            and player.game_mode in (0, 2)
            and self.vitals.can_act(player)
            and player.can_interact
            and sum((a - b) ** 2 for a, b in zip(player.position, entity.position)) <= defn.follow_range ** 2
        )

    def _near(self, entity, player) -> bool:
        reach = 1.4
        x, y, z = entity.position
        px, py, pz = player.position
        return (
            abs(x - px) < entity.width / 2 + reach
            and abs(z - pz) < entity.width / 2 + reach
            and y < py + 1.8
            and y + entity.height > py
        )

    def _target(self, entity, brain: _MobBrain):
        if brain.target is not None and self._eligible(entity, brain.target, brain):
            return brain.target
        if not brain.definition.hostile and brain.provoked_by is not None:
            if self._eligible(entity, brain.provoked_by, brain):
                brain.target = brain.provoked_by
                self._targeted.add(entity)
                return brain.target
            brain.provoked_by = None
        best = None
        best_dist = math.inf
        for player in entity.instance.players:
            if not self._eligible(entity, player, brain):
                continue
            dist = sum((a - b) ** 2 for a, b in zip(player.position, entity.position))
            if dist < best_dist:
                best, best_dist = player, dist
        brain.target = best
        if best is not None:
            self._targeted.add(entity)
        else:
            self._targeted.discard(entity)
        return best

    def on_hit(self, entity, attacker, amount: float) -> None:
        brain = self._brains.get(entity)
        if brain is None:
            return
        defn = brain.definition
        if isinstance(attacker, Player):
            if defn.neutral:
                self.provoke(entity, attacker)
                return
            if defn.hostile:
                if self._eligible(entity, attacker, brain):
                    brain.target = attacker
                    self._targeted.add(entity)
            else:
                brain.flee_from = attacker
                brain.panic_until = self._clock() + 4.0
                brain.wander_target = None
            self._ensure_worker()
        elif attacker is None and not defn.hostile and not defn.neutral:
            brain.flee_from = None
            brain.panic_until = self._clock() + 4.0
            brain.wander_until = brain.panic_until
            angle = self.rng.uniform(0.0, math.tau)
            dist = self.rng.uniform(3.5, 7.0)
            ox, oy, oz = entity.position
            brain.wander_target = (ox + math.cos(angle) * dist, oy, oz + math.sin(angle) * dist)
            self._ensure_worker()

    def on_player(self, event) -> None:
        player = event.player
        if isinstance(event, PlayerLeaveEvent):
            for entity, brain in self._brains.items():
                if brain.target is player:
                    brain.target = None
                    self._targeted.discard(entity)
                if brain.provoked_by is player:
                    brain.provoked_by = None
                if brain.flee_from is player:
                    brain.flee_from = None
                    brain.panic_until = 0.0
            return
        for entity in tuple(self._targeted):
            brain = self._brains.get(entity)
            if brain is not None and brain.target is player and not self._eligible(entity, player, brain):
                brain.target = None
                self._targeted.discard(entity)
        if self._worker is None and self._brains:
            self._ensure_worker(player)

    def _phantom_escape(self, entity):
        if entity.kind.name == "phantom" and self._context is not None:
            taming = getattr(self._context.server, "_taming", None)
            if taming is not None and taming._active:
                return taming.repel_vector(entity)
        return None

    async def attack(self, entity, player, brain: _MobBrain) -> bool:
        if self.vitals is None or not self._eligible(entity, player, brain) or not self._near(entity, player):
            return False
        if self._phantom_escape(entity) is not None:
            if self.motion is not None and self.motion.tracked(entity):
                self.motion.wake(entity)
            return False
        now = self.vitals.clock()
        if now < brain.attack_at:
            return False
        defn = brain.definition
        abilities = getattr(self._context.server, "_mob_abilities", None) if self._context is not None else None
        slime_dmg = abilities.slime_damage(entity) if (abilities is not None and abilities._active) else None
        base_atk = slime_dmg if slime_dmg is not None else defn.attack_damage
        if base_atk <= 0:
            return False
        if abilities is not None and abilities._active:
            w_bonus = abilities.weapon_bonus(entity)
            if w_bonus > 0:
                base_atk = max(base_atk, w_bonus)
        difficulty = self.vitals.difficulty
        amount = scaled_mob_damage(base_atk, difficulty)
        if amount <= 0 and entity.kind.name == "iron_golem":
            amount = base_atk
        raw_amount = amount
        equipment = tuple(self.equipment(player)) if self.equipment is not None else (None,) * 6
        armor_owner = getattr(self.vitals, "_armor_service", None)
        if armor_owner is None:
            amount = PlayerCombatModule.reduce_armor(amount, *equipment_armor(equipment))
        if amount <= 0:
            return False

        cooldown = defn.attack_cooldown

        def guard() -> bool:
            return (
                self._brains.get(entity) is brain
                and self._eligible(entity, player, brain)
                and self._near(entity, player)
                and self._phantom_escape(entity) is None
                and self.vitals.difficulty == difficulty
                and getattr(self.vitals, "_armor_service", None) is armor_owner
            )

        token = _ACTION.set(self)
        try:
            hit = await self.vitals.damage(
                player,
                amount,
                damage_type="minecraft:mob_attack",
                attacker=entity,
                blocking_amount=raw_amount,
                guard=guard,
                on_commit=lambda: setattr(brain, "attack_at", now + cooldown),
                on_block=lambda: setattr(brain, "attack_at", now + cooldown),
            )
            if hit and defn.sets_fire > 0 and self._context is not None:
                fire = getattr(self.vitals, "_fire_service", None) or self._context.server.service("fire")
                if fire is not None:
                    await fire.ignite(player, defn.sets_fire)
            if hit and abilities is not None and abilities._active:
                await abilities.on_melee_hit(entity, player)
            return hit
        finally:
            _ACTION.reset(token)

    def _obstacle_ahead(self, entity, dx: float, dz: float, dist: float) -> bool:
        if self._interactions is None or dist < 1e-6:
            return False
        inst = entity.instance
        e = inst.encoder
        step_d = entity.width * 0.5 + 0.45
        nx = math.floor(entity.position[0] + dx / dist * step_d)
        ny = math.floor(entity.position[1])
        nz = math.floor(entity.position[2] + dz / dist * step_d)
        if not (abs(nx) < 30_000_000 and abs(nz) < 30_000_000 and e.min_y <= ny < e.min_y + e.height - 1):
            return False
        front = inst.get_block(nx, ny, nz)
        if not any(self._interactions.boxes(front)):
            return False
        above = inst.get_block(nx, ny + 1, nz)
        return not any(self._interactions.boxes(above))

    def _steer_toward(self, entity, tx: float, ty: float, tz: float, speed: float, floating: bool, *, jump_diff: float = 0.5) -> bool:
        dx = tx - entity.position[0]
        dy = ty - entity.position[1]
        dz = tz - entity.position[2]
        dist = math.hypot(dx, dz)
        if dist < 1e-6:
            return False
        yaw = math.degrees(math.atan2(-dx, dz))
        if entity.rotation != (yaw, 0.0):
            entity._rotation = (yaw, 0.0)
            entity._revision += 1
        if entity.on_ground and self.motion is not None and entity in self.motion._bodies:
            friction = self.motion._bodies[entity].solver.friction
            force = speed * 0.98 * (speed * 0.21600002 / max(0.001, friction ** 3))
        elif floating:
            force = speed * 0.06
        else:
            force = speed * 0.98 * 0.02
        vx, vy, vz = entity.velocity
        if floating:
            desired_vy = max(-0.25, min(0.25, (ty + 0.6 - entity.position[1]) * 0.08))
            vy = vy * 0.7 + desired_vy
        elif entity.on_ground and ((dy > jump_diff and dist < 3.0) or self._obstacle_ahead(entity, dx, dz, dist)):
            vy = 0.42
        entity._velocity = (
            max(-4.0, min(4.0, vx + dx / dist * force)),
            max(-4.0, min(4.0, vy)),
            max(-4.0, min(4.0, vz + dz / dist * force)),
        )
        return True

    def _in_water_at(self, inst, x: float, y: float, z: float) -> bool:
        if self._interactions is None or inst is None:
            return False
        e = inst.encoder
        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
        if not (abs(bx) < 30_000_000 and abs(bz) < 30_000_000 and e.min_y <= by < e.min_y + e.height):
            return False
        st = inst.get_block(bx, by, bz)
        blk = self._interactions.block(st)
        return blk.name == "water" or bool(blk.properties(st).get("waterlogged", False))

    def drive(self, entity) -> None:
        """Physics driver hook invoked by LivingPhysicsModule."""
        brain = self._brains.get(entity)
        if brain is None:
            return
        defn = brain.definition
        repel = self._phantom_escape(entity)
        if repel is not None:
            x, y, z = entity.position
            self._steer_toward(entity, x + repel[0]*6., y + 1., z + repel[1]*6., defn.movement_speed*1.4, True)
            return
        if brain.target is not None and self._eligible(entity, brain.target, brain):
            if self._near(entity, brain.target):
                dx = brain.target.position[0] - entity.position[0]
                dz = brain.target.position[2] - entity.position[2]
                if math.hypot(dx, dz) >= 1e-6:
                    yaw = math.degrees(math.atan2(-dx, dz))
                    if entity.rotation != (yaw, 0.0):
                        entity._rotation = (yaw, 0.0)
                        entity._revision += 1
                if defn.floating:
                    vx, vy, vz = entity.velocity
                    entity._velocity = (vx * 0.8, max(-0.25, min(0.25, vy * 0.75 + 0.04)), vz * 0.8)
                return
            self._steer_toward(entity, *brain.target.position, defn.movement_speed, defn.floating)
            return

        now = self._clock()
        if now < brain.panic_until:
            if brain.flee_from is not None and brain.flee_from.instance is entity.instance:
                fx, _, fz = brain.flee_from.position
                ex, ey, ez = entity.position
                away_x = ex + (ex - fx)
                away_z = ez + (ez - fz)
                if math.hypot(ex - fx, ez - fz) < 0.05:
                    away_x, away_z = ex + 4.0, ez + 4.0
                self._steer_toward(entity, away_x, ey, away_z, defn.movement_speed * 1.45, defn.floating)
                return
            if brain.wander_target is not None:
                wx, wy, wz = brain.wander_target
                self._steer_toward(entity, wx, wy, wz, defn.movement_speed * 1.45, defn.floating)
                return

        if defn.aquatic:
            inst = entity.instance
            ex, ey, ez = entity.position
            in_water = self._in_water_at(inst, ex, ey + 0.1, ez)
            if brain.wander_target is not None and now < brain.wander_until and in_water:
                wx, wy, wz = brain.wander_target
                if math.hypot(wx - ex, wz - ez) < 0.6:
                    brain.wander_target = None
                else:
                    self._steer_toward(entity, wx, wy, wz, defn.movement_speed * 0.7, True, jump_diff=99.0)
                    # Keep aquatic mobs below the water surface
                    if not self._in_water_at(inst, ex, ey + 0.8, ez):
                        vx, vy, vz = entity.velocity
                        entity._velocity = (vx, min(vy, -0.02), vz)
                    return
            vx, vy, vz = entity.velocity
            if in_water:
                if not self._near_any_player(entity, 48.0):
                    if abs(vx) < 0.005 and abs(vy) < 0.005 and abs(vz) < 0.005:
                        entity._velocity = (0.0, 0.0, 0.0)
                    else:
                        entity._velocity = (vx * 0.7, vy * 0.7, vz * 0.7)
                else:
                    entity._velocity = (vx * 0.82, max(-0.15, min(0.15, vy * 0.75 + 0.01)), vz * 0.82)
            else:
                entity._velocity = (vx * 0.7, max(-0.5, vy - 0.06), vz * 0.7)
            return

        if brain.wander_target is not None and now < brain.wander_until:
            wx, wy, wz = brain.wander_target
            if math.hypot(wx - entity.position[0], wz - entity.position[2]) < 0.6:
                brain.wander_target = None
            else:
                self._steer_toward(entity, wx, wy, wz, defn.movement_speed * 0.75, defn.floating, jump_diff=0.8)
                return

        if defn.floating:
            vx, vy, vz = entity.velocity
            if not self._near_any_player(entity, 48.0):
                if abs(vx) < 0.005 and abs(vy) < 0.005 and abs(vz) < 0.005:
                    entity._velocity = (0.0, 0.0, 0.0)
                else:
                    entity._velocity = (vx * 0.7, vy * 0.7, vz * 0.7)
            else:
                entity._velocity = (vx * 0.85, max(-0.2, min(0.2, vy * 0.75 + 0.04)), vz * 0.85)

    async def tick(self) -> int:
        if not self._active or self._ticking:
            return 0
        self._ticking = True
        start = time.perf_counter()
        processed = 0
        now = self._clock()
        try:
            for _ in range(min(len(self._order), 32)):
                if processed and (time.perf_counter() - start) * 1000 >= self.work_ms:
                    break
                entity = self._order.popleft()
                self._order.append(entity)
                brain = self._brains.get(entity)
                if brain is None or not self.entities.contains(entity) or entity.dead:
                    self.forget(entity)
                    continue
                processed += 1
                defn = brain.definition

                # 1. Hostile / provoked combat
                player = self._target(entity, brain)
                if player is not None:
                    if entity.kind.name in ("blaze", "ghast"):
                        bosses = getattr(self._context.server, "_bosses", None) if self._context is not None else None
                        if bosses is not None and bosses._active and now >= brain.attack_at:
                            ex, ey, ez = entity.position
                            px, py, pz = player.position
                            dist = math.dist((ex, ey + 1.0, ez), (px, py + 1.0, pz))
                            if 1.5 <= dist <= (32.0 if entity.kind.name == "ghast" else 24.0):
                                brain.attack_at = now + (3.0 if entity.kind.name == "ghast" else 2.0)
                                fb_kind = "fireball" if entity.kind.name == "ghast" else "small_fireball"
                                speed = 0.75 if entity.kind.name == "ghast" else 0.9
                                origin = (ex, ey + (1.8 if entity.kind.name == "ghast" else 1.1), ez)
                                d = max(0.1, dist)
                                await bosses.spawn_fireball(
                                    entity.instance,
                                    fb_kind,
                                    origin,
                                    ((px - ex) / d * speed, (py + 1.0 - origin[1]) / d * speed, (pz - ez) / d * speed),
                                    shooter=entity,
                                )
                    if self._near(entity, player):
                        await self.attack(entity, player, brain)
                        continue
                    if self.motion is not None and self.motion.tracked(entity):
                        self.motion.wake(entity)
                    continue

                # 2. Panic flee when hit (passive mobs)
                if now < brain.panic_until and (
                    (brain.flee_from is not None and brain.flee_from.instance is entity.instance)
                    or brain.wander_target is not None
                ):
                    if self.motion is not None and self.motion.tracked(entity):
                        self.motion.wake(entity)
                    continue

                # 3. Iron golem village protection vs hostile mobs
                if entity.kind.name == "iron_golem" and self._near_any_player(entity, 48.0):
                    ex, ey, ez = entity.position
                    best_mob = None
                    best_d2 = 144.0
                    for cand in self.entities._entities.values():
                        if cand is entity or cand.dead or cand.instance is not entity.instance:
                            continue
                        cname = cand.kind.name
                        cdef = self._definitions.get(cname)
                        if cname not in ("zombie", "skeleton", "creeper") and (cdef is None or not cdef.hostile):
                            continue
                        d2 = sum((a - b) ** 2 for a, b in zip(cand.position, entity.position))
                        if d2 < best_d2:
                            best_d2 = d2
                            best_mob = cand
                    if best_mob is not None:
                        if best_d2 <= 6.25 and now >= brain.attack_at:
                            brain.attack_at = now + defn.attack_cooldown
                            await self.entities.damage(best_mob, defn.attack_damage, damage_type="minecraft:mob_attack", attacker=entity)
                            if self.motion is not None and self.motion.tracked(best_mob) and not best_mob.dead:
                                self.motion.knockback(best_mob, (best_mob.position[0] - ex, best_mob.position[2] - ez), strength=0.6)
                        elif self.motion is not None and self.motion.tracked(entity):
                            self._steer_toward(entity, *best_mob.position, defn.movement_speed, False)
                            self.motion.wake(entity)
                        continue

                # 4. Idle wandering near connected players
                if defn.wanders and self.motion is not None and self.motion.tracked(entity):
                    if not self._near_any_player(entity, 40.0):
                        continue
                    if brain.wander_target is not None and now < brain.wander_until:
                        if math.hypot(brain.wander_target[0] - entity.position[0], brain.wander_target[2] - entity.position[2]) < 0.6:
                            brain.wander_target = None
                        else:
                            self.motion.wake(entity)
                    elif now >= brain.next_wander_at:
                        ox, oy, oz = entity.position
                        if defn.aquatic:
                            tx = ox + self.rng.uniform(-6.0, 6.0)
                            ty = oy + self.rng.uniform(-1.5, 1.5)
                            tz = oz + self.rng.uniform(-6.0, 6.0)
                            if not self._in_water_at(entity.instance, tx, ty, tz):
                                continue
                            brain.wander_target = (tx, ty, tz)
                        elif entity.kind.name == "bee":
                            brain.wander_target = (
                                ox + self.rng.uniform(-5.0, 5.0),
                                oy + self.rng.uniform(-0.8, 1.2),
                                oz + self.rng.uniform(-5.0, 5.0),
                            )
                        else:
                            brain.wander_target = (
                                ox + self.rng.uniform(-6.0, 6.0),
                                oy,
                                oz + self.rng.uniform(-6.0, 6.0),
                            )
                        brain.wander_until = now + 3.0
                        brain.next_wander_at = now + self.rng.uniform(3.0, 6.5)
                        self.motion.wake(entity)
            return processed
        finally:
            self._ticking = False

    def _near_any_player(self, entity, max_dist: float) -> bool:
        r2 = max_dist * max_dist
        ex, ey, ez = entity.position
        for player in entity.instance.players:
            if not player.connection.play_joined or player.connection.closing:
                continue
            px, py, pz = player.position
            if (px - ex) ** 2 + (py - ey) ** 2 + (pz - ez) ** 2 <= r2:
                return True
        return False

    def _has_candidates(self) -> bool:
        if not self._brains or self._context is None:
            return False
        server = self._context.server
        if not any(
            p.connection.play_joined and not p.connection.closing
            for w in server.instances.values()
            for p in w.players
        ):
            return False
        return any(self._near_any_player(entity, 48.0) for entity in self._brains)

    def _ensure_worker(self, player=None) -> None:
        if not (self._active and self.auto_tick and self.worker_error is None and self._worker is None):
            return
        if player is not None:
            if not self.entities._has_nearby_tracked(player, self._brains, 48.0):
                return
        elif not self._has_candidates():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name="mob-registry-ai")
        self._worker.add_done_callback(self._finished)

    def _finished(self, task) -> None:
        if self._worker is task:
            self._worker = None
            if task.cancelled() and self._active:
                self.worker_error = "CancelledError: mob registry worker cancelled"

    async def _run(self) -> None:
        try:
            while self._active and self.auto_tick and self._has_candidates():
                start = time.perf_counter()
                await self.tick()
                if self._active and self._has_candidates():
                    await asyncio.sleep(max(0.0, self.interval - (time.perf_counter() - start)))
        except asyncio.CancelledError:
            if self._active:
                self.worker_error = "CancelledError: mob registry worker cancelled"
            raise
        except Exception as error:
            self.worker_error = f"{type(error).__name__}: {error}"
            from ..log import get_logger

            get_logger("mob_registry").exception("MobRegistry AI worker stopped; call resume()")
        finally:
            self._worker = None

    def resume(self) -> None:
        self.worker_error = None
        self._ensure_worker()

    async def close(self) -> None:
        worker = self._worker
        self._clear()
        if worker is not None and worker is not asyncio.current_task() and _ACTION.get() is not self:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._worker is worker:
                self._worker = None
        if self._loot_handle is not None:
            handle = self._loot_handle
            self._loot_handle = None
            await handle.aclose()
