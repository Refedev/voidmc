"""Reusable server presets and extensible service/mob-activator wiring."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

from .demo_advancements import install_demo_advancements
from .demo_end import prepare_end_demo
from .interaction_data import interaction_data
from .log import get_logger
from .modules.animal_loot import AnimalLootModule
from .modules.animal_products import AnimalProductsModule
from .modules.armor_enchantments import ArmorEnchantmentsModule
from .modules.arrows import ArrowsModule
from .modules.bosses import BossesModule
from .modules.bows import BowModule
from .modules.breathing import BreathingModule
from .modules.cactus import CactusModule
from .modules.chat import ChatModule
from .modules.combat import PlayerCombatModule
from .modules.commands import CommandModule
from .modules.containers import ContainerModule
from .modules.crafting import CraftingModule
from .modules.creative import CreativeModule
from .modules.creepers import CreeperLootModule, CreeperModule
from .modules.crossbows import CrossbowModule
from .modules.death import PlayerDeathModule
from .modules.decor_blocks import DecorBlocksModule
from .modules.effects import StatusEffectsModule
from .modules.end_portals import EndPortalModule
from .modules.end_gateways import EndGatewayModule
from .modules.entities import LivingEntitiesModule
from .modules.entity_age import EntityAgeModule
from .modules.entity_commands import EntityCommandsModule, create_demo_target
from .modules.entity_interaction import EntityInteractionModule
from .modules.experience import ExperienceModule
from .modules.explosions import ExplosionsModule
from .modules.falling_blocks import FallingBlocksModule
from .modules.farm_animals import FarmAnimalsModule
from .modules.farm_variants import FarmVariantsModule
from .modules.fire import FireModule
from .modules.fire_physics import FirePhysicsModule
from .modules.fishing import FishingModule
from .modules.fluids import WaterFlowModule
from .modules.food import FoodModule
from .modules.gamerules import GameRulesModule
from .modules.hazards import HazardsModule
from .modules.hoppers import HopperModule
from .modules.hud import HudModule
from .modules.item_frames import ItemFrameModule
from .modules.items import ItemEntitiesModule
from .modules.lighting import LightingModule
from .modules.lightning import LightningModule
from .modules.living_physics import LivingPhysicsModule
from .modules.metabolism import MetabolismModule
from .modules.mob_abilities import MobAbilitiesModule
from .modules.mob_registry import MobRegistryModule
from .modules.natural_growth import NaturalGrowthModule
from .modules.nether_portals import PORTAL_RULES, NetherPortalModule
from .modules.passive_spawning import PassiveSpawningModule
from .modules.permissions import PermissionsModule
from .modules.persistence import PersistenceModule
from .modules.player_armor import PlayerArmorModule
from .modules.player_inventory import PlayerInventoryModule
from .modules.player_motion import PlayerMotionModule
from .modules.precipitation import PrecipitationModule
from .modules.processing import ProcessingModule
from .modules.redstone import RedstoneModule
from .modules.sculk_conduit import SculkConduitModule
from .modules.sheep_grazing import SheepGrazingModule
from .modules.shields import ShieldModule
from .modules.signs import SignsModule
from .modules.skeletons import SkeletonLootModule, SkeletonModule
from .modules.sleep import SleepModule
from .modules.spawn_eggs import SpawnEggModule
from .modules.spawning import ZombieSpawningModule
from .modules.special_gear import SpecialGearModule
from .modules.special_items import SpecialItemsModule
from .modules.statistics import StatisticsModule
from .modules.sugar_cane import SugarCaneSupportModule
from .modules.survival import SurvivalModule
from .modules.taming import TamingModule
from .modules.throwables import ThrowablesModule
from .modules.tnt import TntModule
from .modules.tool_actions import ToolActionsModule
from .modules.trading import TradingModule
from .modules.vehicles import VehiclesModule
from .modules.villages import VillagePopulationModule
from .modules.visibility import PlayerVisibilityModule
from .modules.vitals import VitalsModule
from .modules.weather import WeatherModule
from .modules.welcome import WelcomeModule
from .modules.wildlife import WildlifeSpawningModule
from .modules.wildlife_behaviors import WildlifeBehaviorsModule
from .modules.world_cycle import WorldCycleModule
from .modules.workstations import WorkstationsModule
from .modules.workstations_extra import AdvancedWorkstationsModule
from .modules.mechanisms import MechanismsModule
from .modules.world_border import WorldBorderModule
from .modules.zombies import ZombieModule
from .modules.zombie_loot import ZombieLootModule
from .toml_config import GameplayOptions, PermissionOptions, WorldOptions
from .world import EndGenerator, LandscapeGenerator, NetherGenerator, PlatformGenerator
from .world.end_portal import END_ARRIVAL
from .world.living_physics import track_mob_physics

def _track_living_physics(motion, entity) -> None:
    track_mob_physics(motion, entity)


class MobActivatorRegistry:
    """Extensible registry mapping entity species names to activation callbacks."""

    def __init__(self) -> None:
        self._by_kind: dict[str, list[Callable]] = {}
        self._always: list[Callable] = []
        self._fallbacks: list[Callable] = []

    def register(self, kind: str, callback: Callable) -> Callable[[], None]:
        bucket = self._by_kind.setdefault(kind, [])
        bucket.append(callback)

        def remove() -> None:
            current = self._by_kind.get(kind)
            if current is not None and callback in current:
                current.remove(callback)
                if not current:
                    self._by_kind.pop(kind, None)

        return remove

    def register_always(self, callback: Callable) -> Callable[[], None]:
        self._always.append(callback)

        def remove() -> None:
            if callback in self._always:
                self._always.remove(callback)

        return remove

    def register_fallback(self, callback: Callable) -> Callable[[], None]:
        self._fallbacks.append(callback)

        def remove() -> None:
            if callback in self._fallbacks:
                self._fallbacks.remove(callback)

        return remove

    def activate(self, entity) -> None:
        for callback in tuple(self._always):
            callback(entity)
        handlers = tuple(self._by_kind.get(entity.kind.name, ()))
        if handlers:
            for callback in handlers:
                callback(entity)
        else:
            for callback in tuple(self._fallbacks):
                callback(entity)


class _MobActivatorAnchor:
    def __init__(self, registry: MobActivatorRegistry) -> None:
        self.registry = registry

    def setup(self, context) -> None:
        context.provide('mob_activators', self.registry)


@dataclass(slots=True)
class PresetRuntime:
    server: object
    lobby: object
    nether: object
    end: object
    handles: dict
    world: WorldOptions
    gameplay: GameplayOptions
    mob_activators: MobActivatorRegistry
    build_demo_portals: bool = False

    async def prepare(self) -> None:
        """Apply async initial setup (border, weather, demo portals) before server.run()."""
        border = self.server.service('world_border')
        if border is not None and self.world.border_diameter is not None:
            x, _, z = self.lobby.spawn
            await border.configure(self.lobby, center=(x, z), diameter=self.world.border_diameter)

        weather = self.server.service('weather')
        if weather is not None:
            await weather.set_weather(
                self.lobby,
                self.world.weather or 'clear',
                cycle=self.world.weather_cycle,
                immediate=True,
            )

        portals = self.server.service('nether_portals')
        if portals is not None and self.build_demo_portals:
            x, y, z = self.lobby.spawn
            await portals._build_exit(self.lobby, (x, y + 1, z + 2), 'x')

        end_portals = self.server.service('end_portals')
        inventory = self.server.service('inventory')
        if end_portals is not None and self.build_demo_portals:
            if await prepare_end_demo(end_portals, inventory) is None:
                get_logger('presets').warning('No clear site for the End trial ring')

        persistence = self.server.service('persistence')
        if persistence is not None:
            persistence.start_autosave()


class VanillaPreset:
    """Reusable gameplay/world preset for one-line Creative or Survival servers."""

    def __init__(
        self,
        world: WorldOptions | None = None,
        gameplay: GameplayOptions | None = None,
        permissions: PermissionOptions | None = None,
    ) -> None:
        self.world = world if world is not None else WorldOptions()
        self.gameplay = gameplay if gameplay is not None else GameplayOptions()
        self.permissions = permissions if permissions is not None else PermissionOptions()

    @classmethod
    def creative(cls, **world_overrides) -> "VanillaPreset":
        return cls(WorldOptions(gamemode=1, **world_overrides), GameplayOptions(creative=True))

    @classmethod
    def survival(cls, **world_overrides) -> "VanillaPreset":
        world_defaults = {'gamemode': 0, 'real_time': True}
        world_defaults.update(world_overrides)
        return cls(WorldOptions(**world_defaults), GameplayOptions(creative=False))

    def install(
        self,
        server,
        *,
        create_demo_zombie: bool = True,
        build_demo_portals: bool = False,
        rule_editor_authorize=None,
    ) -> PresetRuntime:
        return install_vanilla_preset(
            server,
            world=self.world,
            gameplay=self.gameplay,
            permissions=self.permissions,
            create_demo_zombie=create_demo_zombie,
            build_demo_portals=build_demo_portals,
            rule_editor_authorize=rule_editor_authorize,
        )


def _create_generator(world: WorldOptions):
    if world.type == 'empty':
        return None
    if world.type == 'landscape':
        return LandscapeGenerator(world.seed, caves=world.caves, surface_details=world.surface_details, structures=world.structures)
    return PlatformGenerator()


def install_vanilla_preset(
    server,
    *,
    world: WorldOptions | None = None,
    gameplay: GameplayOptions | None = None,
    permissions: PermissionOptions | None = None,
    create_demo_zombie: bool = True,
    build_demo_portals: bool = False,
    rule_editor_authorize=None,
) -> PresetRuntime:
    """Install a configurable vanilla-like module stack and register all services."""
    w = replace(world) if world is not None else WorldOptions()
    g = replace(gameplay) if gameplay is not None else GameplayOptions()
    handles: dict = {}
    mob_activators = MobActivatorRegistry()
    handles['mob_activators'] = server.install(_MobActivatorAnchor(mob_activators))

    def install_service(key: str, module):
        handle = server.install(module)
        handle.provide(key, module)
        handles[key] = handle
        return module

    generator = _create_generator(w)
    lobby = server.create_instance('lobby', generator, game_mode=w.gamemode)
    if isinstance(generator, LandscapeGenerator):
        lobby.spawn = generator.find_dry_spawn(lobby.encoder) or generator.spawn()

    portals = nether = None
    if w.nether:
        if isinstance(generator, LandscapeGenerator):
            nether_generator = NetherGenerator(w.seed, structures=w.structures)
        else:
            netherrack = interaction_data().by_name['netherrack'].default
            nether_generator = PlatformGenerator(radius=24, state=netherrack)
        nether = server.create_instance(
            'nether',
            nether_generator,
            dimension='minecraft:the_nether',
            biome='minecraft:nether_wastes',
            game_mode=w.gamemode,
        )
        if isinstance(nether_generator, NetherGenerator):
            x, _, z = lobby.spawn
            scale = lobby.encoder.coordinate_scale / nether.encoder.coordinate_scale
            spawn = nether_generator.find_dry_spawn(nether.encoder, int(x * scale // 1), int(z * scale // 1))
            if spawn is not None:
                nether.spawn = spawn

    end = end_portals = None
    if w.end:
        end = server.create_instance(
            'end',
            EndGenerator(w.seed, bedrock_caps=g.bosses and g.inventory and g.entities and g.vitals),
            dimension='minecraft:the_end',
            biome='minecraft:the_end',
            spawn=END_ARRIVAL,
            game_mode=w.gamemode,
        )

    lobby.time_of_day = w.time
    if w.real_time:
        lobby.time_rate = 1.0

    persistence = None
    if w.save_dir is not None:
        persistence = PersistenceModule(w.save_dir, autosave_interval=w.autosave_seconds, load_on_setup=False)
        handles['persistence'] = server.install(persistence)

    lighting = None
    if g.lighting:
        batch_cap = server.cfg.chunk_batch_size * (server.cfg.chunk_prefetch_batches + 2)
        lighting = install_service(
            'lighting',
            LightingModule(
                lobby,
                cache_bytes=server.cfg.lighting_cache_bytes,
                cache_entries=server.cfg.lighting_cache_entries,
                prepared_bytes=server.cfg.lighting_prepared_bytes,
                prepared_entries=server.cfg.lighting_prepared_entries,
                max_pending=min(4096, max(64, batch_cap * 2)),
                max_waiters=min(65536, max(256, batch_cap * 4)),
            ),
        )
        if nether is not None and isinstance(nether.generator, NetherGenerator):
            lighting.attach(nether)
        if end is not None:
            lighting.attach(end)

    inventory = None if not g.inventory else PlayerInventoryModule(creative_starter=g.creative)
    # Chunk batches and live updates share one ordered transport. A short
    # drain stall during exploration must not look like a dead viewer.
    delivery_timeout = min(1.0, server.cfg.write_timeout)
    vitals = None if not g.vitals else VitalsModule(write_timeout=delivery_timeout)
    entities = None if not g.entities else LivingEntitiesModule(
        max_entities=512, max_visible=192, write_timeout=delivery_timeout)
    if entities is not None:
        install_service('entities', entities)
    if nether is not None:
        portals = install_service('nether_portals', NetherPortalModule(lobby, nether, entities=entities))
    if end is not None:
        end_portals = install_service('end_portals', EndPortalModule(lobby, end, entities=entities))
        handles['end_gateways'] = server.install(EndGatewayModule())
    weather = WeatherModule() if (w.weather is not None or w.weather_cycle) else None
    precipitation = None if weather is None else PrecipitationModule(weather, lobby, entities=entities)

    motion = target = zombies = skeletons = creepers = age = grazing = products = None
    if entities is not None:
        handles['entity_commands'] = server.install(EntityCommandsModule(entities))
        age = install_service('entity_age', EntityAgeModule(entities))
        if g.entity_physics:
            motion = install_service(
                'living_physics',
                LivingPhysicsModule(entities, max_entities=512, max_steps=128, work_ms=15.0),
            )
            remove_fallback = mob_activators.register_fallback(
                lambda e: _track_living_physics(motion, e)
            )
            handles['living_physics'].add_cleanup(remove_fallback)
        if create_demo_zombie:
            target = create_demo_target(entities, lobby)
            if target is not None and motion is not None:
                motion.track(target)

    if vitals is not None:
        install_service('vitals', vitals)

    if motion is not None and vitals is not None and g.ai:
        zombies = install_service(
            'zombies',
            ZombieModule(motion, vitals, equipment=inventory.equipment if inventory else None),
        )
        handles['zombies'].add_cleanup(mob_activators.register('zombie', lambda e: zombies.track(e) if zombies._active else None))
        if target is not None:
            zombies.track(target)

    experience = None if vitals is None or not g.experience else install_service('experience', ExperienceModule(vitals, write_timeout=delivery_timeout))
    effects = None if vitals is None or not g.effects else install_service('effects', StatusEffectsModule(vitals))
    if g.player_motion:
        install_service(
            'player_motion',
            PlayerMotionModule(vitals, effects=effects, equipment=inventory.equipment if inventory else None),
        )
    metabolism = None if vitals is None or not g.metabolism else install_service('metabolism', MetabolismModule(vitals, effects=effects))
    exhaustion = metabolism.exhaust if metabolism is not None else None
    food = items = trading = containers = None

    if inventory is not None:
        install_service('inventory', inventory)
        if entities is not None:
            handles['spawn_eggs'] = server.install(
                SpawnEggModule(inventory, entities, vitals=vitals, activate=mob_activators.activate)
            )
            handles['entity_interaction'] = server.install(EntityInteractionModule(inventory, entities, vitals=vitals))
            if g.trading:
                trading = TradingModule(inventory, entities, experience=experience)
                handles['trading'] = server.install(trading)
            handles['farm_animals'] = server.install(
                FarmAnimalsModule(inventory, entities, age, motion=motion, experience=experience, activate=mob_activators.activate)
            )
        if vitals is not None and g.armor:
            handles['armor'] = server.install(PlayerArmorModule(vitals, inventory))
        if vitals is not None and g.enchantments:
            handles['enchantments'] = server.install(ArmorEnchantmentsModule(vitals, inventory))
        if g.creative:
            install_service('creative', CreativeModule(inventory=inventory))
        if g.items:
            items = install_service('items', ItemEntitiesModule(inventory, write_timeout=delivery_timeout))
            if vitals is not None and g.death_drops:
                install_service('death', PlayerDeathModule(vitals, items, experience=experience, keep_inventory=g.keep_inventory))
            if g.survival:
                install_service('survival', SurvivalModule(inventory, items, experience=experience, exhaustion=exhaustion))
        if g.containers:
            containers = install_service('containers', ContainerModule(inventory))
        if g.crafting:
            install_service('crafting', CraftingModule(inventory, write_timeout=delivery_timeout))
        if g.processing:
            install_service('processing', ProcessingModule(inventory, experience=experience))
        if g.hoppers:
            install_service('hoppers', HopperModule(inventory))
        if g.workstations:
            handles['workstations'] = server.install(
                WorkstationsModule(inventory, items=items, experience=experience)
            )
        if g.advanced_workstations:
            handles['advanced_workstations'] = server.install(
                AdvancedWorkstationsModule(inventory, items=items, experience=experience, effects=effects)
            )
        if g.mechanisms:
            handles['mechanisms'] = server.install(
                MechanismsModule(inventory, items=items, entities=entities, activators=mob_activators)
            )
        if g.tool_actions:
            handles['tool_actions'] = server.install(ToolActionsModule(inventory))
        if vitals is not None and g.food:
            food = install_service('food', FoodModule(inventory, vitals, effects=effects))

    shield = None
    if inventory is not None and vitals is not None and g.shields:
        shield = install_service('shields', ShieldModule(inventory, vitals))

    bow = arrows = fire = None
    if vitals is not None and g.fire:
        fire = install_service(
            'fire',
            FireModule(
                vitals,
                entities=entities,
                equipment=inventory.equipment if inventory else None,
                wet=precipitation.wet_actor if precipitation else None,
            ),
        )
        if entities is not None:
            entities.extra_flags = fire.flags

    if inventory is not None and vitals is not None and (g.bows or g.crossbows):
        arrows = install_service('arrows', ArrowsModule(inventory, vitals, entities=entities))
        if g.bows:
            bow = install_service('bows', BowModule(inventory, vitals, arrows))
            if zombies is not None:
                skeletons = install_service('skeletons', SkeletonModule(motion, vitals, arrows))
                handles['skeletons'].add_cleanup(
                    mob_activators.register('skeleton', lambda e: skeletons.track(e) if skeletons._active else None)
                )
        if g.crossbows:
            handles['crossbows'] = server.install(CrossbowModule(inventory, vitals, arrows))

    blasts = tnt = None
    if vitals is not None and g.explosions:
        blasts = install_service('explosions', ExplosionsModule(vitals, entities=entities, items=items))
        if zombies is not None:
            creepers = install_service('creepers', CreeperModule(motion, blasts))
            handles['creepers'].add_cleanup(
                mob_activators.register('creeper', lambda e: creepers.track(e) if creepers._active else None)
            )
        if g.tnt:
            tnt = install_service('tnt', TntModule(blasts))

    if zombies is not None and lighting is not None and g.spawning:
        install_service(
            'spawning',
            ZombieSpawningModule(zombies, lighting, lobby, skeletons=skeletons, creepers=creepers),
        )
    if g.redstone:
        install_service('redstone', RedstoneModule(entities=entities, items=items, arrows=arrows))
    if inventory is not None and g.signs:
        install_service('signs', SignsModule(inventory))
    if inventory is not None and g.item_frames:
        install_service('item_frames', ItemFrameModule(inventory))

    def extra_packets(player):
        result = shield.entity_packets(player) if shield is not None else ()
        return result + (bow.entity_packets(player) if bow else ()) + (
            food.entity_packets(player) if food else effects.packets(player) if effects else ()
        )

    if entities is not None and g.zombie_loot and (items is not None or experience is not None):
        handles['zombie_loot'] = server.install(
            ZombieLootModule(entities, items=items, experience=experience, burning=fire.is_burning if fire else None)
        )
    if entities is not None and g.skeleton_loot and (items is not None or experience is not None):
        handles['skeleton_loot'] = server.install(SkeletonLootModule(entities, items=items, experience=experience))
    if entities is not None and g.creeper_loot and (items is not None or experience is not None):
        handles['creeper_loot'] = server.install(CreeperLootModule(entities, items=items, experience=experience))
    if entities is not None and g.animal_loot and (items is not None or experience is not None):
        handles['animal_loot'] = server.install(
            AnimalLootModule(entities, items=items, experience=experience, burning=fire.is_burning if fire else None)
        )
    if entities is not None and g.mob_registry:
        mob_registry = MobRegistryModule(
            entities,
            motion=motion,
            vitals=vitals,
            items=items,
            experience=experience,
            activators=mob_activators,
            equipment=inventory.equipment if inventory else None,
            max_entities=384,
        )
        handles['mob_registry'] = server.install(mob_registry)
        handles['mob_registry'].add_cleanup(
            mob_activators.register_fallback(
                lambda e: mob_registry.track(e) if mob_registry._active else None
            )
        )
    if inventory is not None and entities is not None and g.animal_products:
        products = install_service('animal_products', AnimalProductsModule(inventory, entities))
        if g.grazing:
            grazing = install_service('sheep_grazing', SheepGrazingModule(products, age))
            handles['sheep_grazing'].add_cleanup(
                mob_activators.register_always(
                    lambda e: grazing.track(e) if grazing._active and e.kind.name == 'sheep' else None
                )
            )
    if entities is not None and g.animal_variants:
        install_service('farm_variants', FarmVariantsModule(entities))
    if (
        entities is not None
        and lighting is not None
        and isinstance(generator, LandscapeGenerator)
        and g.spawning
        and g.animal_spawning
    ):
        install_service(
            'passive_spawning',
            PassiveSpawningModule(
                entities,
                lighting,
                lobby,
                products=products,
                activate=mob_activators.activate,
                max_entities=32,
                max_per_instance=20,
            ),
        )

    struct_instances = tuple(
        inst for inst in (lobby, nether)
        if inst is not None and getattr(inst.generator, 'structures', False)
    )
    if entities is not None and g.villages and w.structures and struct_instances:
        handles['villages'] = server.install(
            VillagePopulationModule(
                entities,
                *struct_instances,
                trading=trading,
                containers=containers,
                activate=mob_activators.activate,
            )
        )

    if entities is not None and g.spawning and g.wildlife:
        handles['wildlife'] = server.install(
            WildlifeSpawningModule(
                entities,
                lighting=lighting,
                activate=mob_activators.activate,
                vitals=vitals,
            )
        )

    if inventory is not None or g.fluids:
        handles['sugar_cane'] = server.install(SugarCaneSupportModule(items))
    if g.cactus:
        handles['cactus'] = server.install(CactusModule(items=items, vitals=vitals, entities=entities))
    if g.falling_blocks:
        handles['falling_blocks'] = server.install(FallingBlocksModule(items=items, vitals=vitals, entities=entities))
    if g.hazards:
        handles['hazards'] = server.install(
            HazardsModule(
                vitals=vitals,
                entities=entities,
                fire=fire,
                effects=effects,
                precipitation=precipitation,
            )
        )
    if g.fire_physics:
        handles['fire_physics'] = server.install(
            FirePhysicsModule(precipitation=precipitation, tnt=tnt, nether_portals=portals)
        )
    if g.fluids:
        install_service('fluids', WaterFlowModule(items, lava=g.lava))

    raining = precipitation.raining_at if precipitation else None
    if g.natural_growth:
        install_service('natural_growth', NaturalGrowthModule(raining=raining))

    lightning = None
    if weather is not None:
        install_service('weather', weather)
        install_service('precipitation', precipitation)
        lightning = install_service('lightning', LightningModule(weather=weather, vitals=vitals, entities=entities, fire=fire))

    special_gear = None
    if inventory is not None and vitals is not None and g.special_gear:
        special_gear = SpecialGearModule(
            inventory,
            vitals,
            entities=entities,
            items=items,
            precipitation=precipitation,
            lightning=lightning,
            weather=weather,
        )
        handles['special_gear'] = server.install(special_gear)
    if inventory is not None and g.special_items:
        handles['special_items'] = server.install(
            SpecialItemsModule(inventory, entities=entities, items=items, vitals=vitals)
        )
    if inventory is not None and g.decor_blocks:
        handles['decor_blocks'] = server.install(DecorBlocksModule(inventory, items=items))
    if g.sculk_conduit:
        handles['sculk_conduit'] = server.install(SculkConduitModule(living_entities=entities, effects=effects))
    if inventory is not None and g.world_cycle:
        handles['world_cycle'] = server.install(WorldCycleModule(inventory, items=items, fire=fire))
    if inventory is not None and entities is not None and g.wildlife_behaviors:
        handles['wildlife_behaviors'] = server.install(
            WildlifeBehaviorsModule(
                inventory,
                entities,
                items=items,
                age=age,
                activators=mob_activators,
            )
        )
    if entities is not None and g.mob_abilities:
        handles['mob_abilities'] = server.install(
            MobAbilitiesModule(
                entities,
                motion=motion,
                vitals=vitals,
                items=items,
                effects=effects,
                arrows=arrows,
                activators=mob_activators,
            )
        )

    visibility = None
    if g.visibility:
        flag_providers = tuple(
            fn for fn in (
                fire.flags if fire is not None else None,
                effects.flags if effects is not None else None,
                special_gear.flags if special_gear is not None else None,
            ) if fn is not None
        )
        if not flag_providers:
            extra_flags = None
        elif len(flag_providers) == 1:
            extra_flags = flag_providers[0]
        else:
            def _combined_flags(player, _fns=flag_providers):
                mask = 0
                for fn in _fns:
                    mask |= fn(player)
                return mask
            extra_flags = _combined_flags
        visibility = install_service(
            'visibility',
            PlayerVisibilityModule(
                locator_bar=True,
                equipment=inventory.equipment if inventory else None,
                health=vitals.status if vitals else None,
                extra_packets=extra_packets,
                extra_flags=extra_flags,
            ),
        )
    if items is not None and vitals is not None and g.fishing:
        install_service(
            'fishing',
            FishingModule(
                inventory, vitals, items, experience=experience, entities=entities,
                visibility=visibility, raining=raining,
            ),
        )
    if inventory is not None and vitals is not None and g.throwables:
        handles['throwables'] = server.install(
            ThrowablesModule(
                inventory, vitals, entities=entities, experience=experience, activators=mob_activators,
            )
        )
    if inventory is not None and entities is not None and vitals is not None and g.bosses:
        handles['bosses'] = server.install(
            BossesModule(
                inventory,
                entities,
                vitals,
                items=items,
                experience=experience,
                effects=effects,
                explosions=blasts,
                fire=fire,
                activators=mob_activators,
            )
        )
    if inventory is not None and g.vehicles:
        handles['vehicles'] = server.install(
            VehiclesModule(inventory, entities=entities, items=items, vitals=vitals)
        )
    if inventory is not None and entities is not None and g.taming:
        handles['taming'] = server.install(
            TamingModule(inventory, entities, motion=motion, vitals=vitals, items=items, effects=effects)
        )
    if inventory is not None and vitals is not None and g.sleeping:
        install_service('sleep', SleepModule(inventory, vitals, entities=entities, visibility=visibility))
    if vitals is not None and g.breathing:
        install_service('breathing', BreathingModule(vitals, inventory=inventory, effects=effects, visibility=visibility))
    if vitals is not None and g.combat:
        install_service(
            'combat',
            PlayerCombatModule(vitals, inventory=inventory, entities=entities, effects=effects, exhaustion=exhaustion),
        )
    if g.statistics:
        install_service('statistics', StatisticsModule(vitals=vitals))
    if g.advancements:
        handles['advancements'] = install_demo_advancements(
            server, meals=food is not None, zombies=entities is not None
        )

    perms = None
    if g.commands or permissions is not None:
        p_opts = permissions if permissions is not None else PermissionOptions()
        perms = PermissionsModule(
            ops=p_opts.ops,
            default_level=p_opts.default_level,
            auto_op_local=p_opts.auto_op_local,
        )
        handles['permissions'] = server.install(perms)

    if g.gamerules:
        blast_rules = ('block_drops', 'block_explosion_drop_decay', 'mob_explosion_drop_decay') if blasts is not None else ()
        if tnt is not None:
            blast_rules += ('tnt_explodes', 'tnt_explosion_drop_decay')
        if portals is not None:
            blast_rules += PORTAL_RULES
        if end_portals is not None:
            blast_rules += ('global_sound_events',)

        if rule_editor_authorize is not None and perms is not None:
            combined_auth = lambda player: rule_editor_authorize(player) or perms.is_op(player)
        elif rule_editor_authorize is not None:
            combined_auth = rule_editor_authorize
        elif perms is not None:
            combined_auth = lambda player: perms.is_op(player)
        else:
            combined_auth = None

        install_service(
            'gamerules',
            GameRulesModule(
                defaults={'keep_inventory': g.keep_inventory},
                extra_rules=blast_rules,
                authorize=combined_auth,
            ),
        )

    server.default_instance = lobby
    if g.chat:
        install_service('chat', ChatModule())
    if g.welcome:
        install_service('welcome', WelcomeModule())
    if g.commands:
        handles['commands'] = server.install(CommandModule())
    if g.hud:
        handles['hud'] = server.install(HudModule(write_timeout=delivery_timeout))
    if w.border_diameter is not None:
        install_service('world_border', WorldBorderModule(vitals))

    if persistence is not None:
        persistence.load_all_sync()

    return PresetRuntime(
        server=server,
        lobby=lobby,
        nether=nether,
        end=end,
        handles=handles,
        world=w,
        gameplay=g,
        mob_activators=mob_activators,
        build_demo_portals=build_demo_portals,
    )
