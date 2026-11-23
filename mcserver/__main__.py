"""Demo application: python run.py. The library does not install these modules."""
from __future__ import annotations
import argparse
import asyncio
import sys

from .config import ServerConfig
from .log import get_logger, setup_logging
from .server import Server
from .world import PlatformGenerator, LandscapeGenerator
from .modules.lighting import LightingModule
from .modules.creative import CreativeModule
from .modules.player_inventory import PlayerInventoryModule
from .modules.survival import SurvivalModule
from .modules.crafting import CraftingModule
from .modules.processing import ProcessingModule
from .modules.containers import ContainerModule
from .modules.items import ItemEntitiesModule
from .modules.vitals import VitalsModule
from .modules.experience import ExperienceModule
from .modules.death import PlayerDeathModule
from .modules.effects import StatusEffectsModule
from .modules.metabolism import MetabolismModule
from .modules.player_motion import PlayerMotionModule
from .modules.armor_enchantments import ArmorEnchantmentsModule
from .modules.player_armor import PlayerArmorModule
from .modules.food import FoodModule
from .modules.combat import PlayerCombatModule
from .modules.shields import ShieldModule
from .modules.arrows import ArrowsModule
from .modules.bows import BowModule
from .modules.fishing import FishingModule
from .modules.sleep import SleepModule
from .modules.breathing import BreathingModule
from .modules.statistics import StatisticsModule
from .demo_advancements import install_demo_advancements
from .modules.fire import FireModule
from .modules.entities import LivingEntitiesModule
from .modules.living_physics import LivingPhysicsModule
from .modules.zombies import ZombieModule
from .modules.zombie_loot import ZombieLootModule
from .modules.animal_loot import AnimalLootModule
from .modules.animal_products import AnimalProductsModule
from .modules.farm_variants import FarmVariantsModule
from .modules.sheep_grazing import SheepGrazingModule
from .modules.spawn_eggs import SpawnEggModule
from .modules.entity_interaction import EntityInteractionModule
from .modules.entity_age import EntityAgeModule
from .modules.farm_animals import FarmAnimalsModule
from .modules.spawning import ZombieSpawningModule
from .modules.passive_spawning import PassiveSpawningModule
from .modules.entity_commands import EntityCommandsModule,create_demo_target
from .modules.fluids import WaterFlowModule
from .modules.sugar_cane import SugarCaneSupportModule
from .modules.natural_growth import NaturalGrowthModule
from .modules.visibility import PlayerVisibilityModule
from .modules.chat import ChatModule
from .modules.welcome import WelcomeModule


def parse_args(argv=None):
    d = ServerConfig()
    ap = argparse.ArgumentParser(description="Lightweight Minecraft framework demo (26.1)")
    ap.add_argument("--host", default=d.host)
    ap.add_argument("--port", type=int, default=d.port)
    ap.add_argument("--motd", default=d.motd)
    ap.add_argument("--max-players", type=int, default=d.max_players)
    ap.add_argument("--view-distance", type=int, default=d.view_distance)
    ap.add_argument("--gamemode", type=int, choices=range(4), default=1)
    ap.add_argument("--compression", type=int, default=d.compression_threshold)
    ap.add_argument("--compression-level", type=int, default=d.compression_level)
    ap.add_argument("--batch-size", type=int, default=d.chunk_batch_size)
    ap.add_argument("--chunk-cache-kib", type=int, default=d.chunk_cache_bytes // 1024)
    ap.add_argument("--frame-cache-kib", type=int, default=d.frame_cache_bytes // 1024)
    ap.add_argument("--world", choices=("platform", "landscape", "empty"), default="landscape")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-caves", action="store_true", help="generate landscape with solid underground terrain and ore veins")
    ap.add_argument("--no-surface-details", action="store_true", help="disable rock outcrops and fallen logs")
    ap.add_argument("--creative", action="store_true", default=True, help="install creative block policy and starter items")
    ap.add_argument("--no-creative", dest="creative", action="store_false")
    ap.add_argument("--no-inventory", action="store_true", help="disable inventory and its creative/survival/crafting/item/container components")
    ap.add_argument("--no-survival", action="store_true", help="disable timed mining, block loot and survival placement")
    ap.add_argument("--no-crafting", action="store_true", help="disable player/workbench crafting")
    ap.add_argument("--no-processing", action="store_true", help="disable furnace, blast furnace and smoker")
    ap.add_argument("--no-items", action="store_true", help="disable dropped item entities and pickup")
    ap.add_argument("--no-vitals", action="store_true", help="disable health, damage, death and respawn")
    ap.add_argument("--no-experience", action="store_true", help="disable XP orbs and furnace XP payout")
    ap.add_argument("--no-death-drops", action="store_true", help="disable the player death loot module")
    ap.add_argument("--keep-inventory", action="store_true", help="keep inventory and experience on player death")
    ap.add_argument("--no-effects", action="store_true", help="disable server status effects and effect-bearing consumables")
    ap.add_argument("--no-food", action="store_true", help="disable authoritative eating and drinking")
    ap.add_argument("--no-metabolism", action="store_true", help="disable hunger exhaustion and natural regeneration")
    ap.add_argument("--no-player-motion", action="store_true", help="disable player block collision, support validation and landing damage")
    ap.add_argument("--no-enchantments", action="store_true", help="disable Protection and Feather Falling armor behavior")
    ap.add_argument("--no-armor", action="store_true", help="disable canonical player armor absorption and durability policy")
    ap.add_argument("--no-combat", action="store_true", help="disable melee player attacks")
    ap.add_argument("--no-shields", action="store_true", help="disable optional shield blocking")
    ap.add_argument("--no-bows", action="store_true", help="disable ordinary bows and arrows")
    ap.add_argument("--no-fishing", action="store_true", help="disable fishing rods and fishing rewards")
    ap.add_argument("--no-sleeping", action="store_true", help="disable beds, saved spawn points and night skipping")
    ap.add_argument("--no-breathing", action="store_true", help="disable the player air supply and drowning policy")
    ap.add_argument("--no-statistics", action="store_true", help="disable the in-memory player statistics module")
    ap.add_argument("--no-advancements", action="store_true", help="disable the demo advancement tree")
    ap.add_argument("--no-entities", action="store_true", help="disable demo living targets and /spawn commands")
    ap.add_argument("--no-entity-physics", action="store_true", help="disable demo terrestrial entity gravity/collision/knockback")
    ap.add_argument("--no-ai", action="store_true", help="disable demo zombie pursuit and attacks")
    ap.add_argument("--no-spawning", action="store_true", help="disable natural Overworld mob spawning")
    ap.add_argument("--no-animal-spawning", action="store_true", help="disable natural farm animal packs")
    ap.add_argument("--no-zombie-loot", action="store_true", help="disable zombie item and XP drops")
    ap.add_argument("--no-animal-loot", action="store_true", help="disable farm-animal item and XP drops")
    ap.add_argument("--no-animal-products", action="store_true", help="disable cow products, sheep shearing and dyeing")
    ap.add_argument("--no-animal-variants", action="store_true", help="disable climate models and offspring appearance")
    ap.add_argument("--no-grazing", action="store_true", help="disable optional sheep grazing and wool regrowth")
    ap.add_argument("--time", type=int, default=6000, help="initial world clock ticks (18000 is midnight)")
    ap.add_argument("--no-fluids", action="store_true", help="disable event-driven water and lava")
    ap.add_argument("--no-natural-growth", action="store_true", help="disable random crop ticks and farmland moisture")
    ap.add_argument("--no-lava", action="store_true", help="keep water flow only")
    ap.add_argument("--no-lighting", action="store_true", help="disable optional physical light and heightmap generation")
    ap.add_argument("--no-containers", action="store_true", help="disable chest/barrel and custom container screens")
    ap.add_argument("--no-visibility", action="store_true", help="disable player entities and instance-local Tab")
    ap.add_argument("--no-fire", action="store_true", help="disable living fire timers, Fire Aspect and Flame arrows")
    ap.add_argument("--no-platform", action="store_true")
    ap.add_argument("--no-chat", action="store_true")
    ap.add_argument("--no-welcome", action="store_true")
    ap.add_argument("--real-time", action="store_true")
    levels = ["TRACE", "DEBUG", "INFO", "WARNING", "ERROR"]
    ap.add_argument("--log-level", choices=levels, default=d.log_level)
    ap.add_argument("--log-dir", default=d.log_dir, help="optional; file logging is disabled by default")
    ap.add_argument("--file-log-level", choices=levels, default=d.file_log_level)
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    try:
        cfg = ServerConfig(host=a.host, port=a.port, motd=a.motd, max_players=a.max_players,
                           view_distance=a.view_distance, simulation_distance=a.view_distance,
                           compression_threshold=a.compression, compression_level=a.compression_level,
                           chunk_batch_size=a.batch_size, chunk_cache_bytes=a.chunk_cache_kib * 1024,
                           frame_cache_bytes=a.frame_cache_kib * 1024, log_level=a.log_level,
                           log_dir=a.log_dir, file_log_level=a.file_log_level)
        setup_logging(cfg.log_level, cfg.log_dir, cfg.file_log_level)
        server = Server(cfg)
        if a.no_platform or a.world == "empty":
            generator = None
        elif a.world == "landscape":
            generator = LandscapeGenerator(a.seed, caves=not a.no_caves, surface_details=not a.no_surface_details)
        else:
            generator = PlatformGenerator()
        lobby = server.create_instance("lobby", generator, game_mode=a.gamemode)
        if isinstance(generator, LandscapeGenerator):
            lobby.spawn = generator.find_dry_spawn(lobby.encoder) or generator.spawn()
        lobby.time_of_day=a.time
        lighting=None
        if not a.no_lighting:
            lighting=LightingModule(lobby);server.install(lighting)
        inventory = None if a.no_inventory else PlayerInventoryModule(creative_starter=a.creative)
        vitals = None if a.no_vitals else VitalsModule()
        entities=None if a.no_entities else LivingEntitiesModule(max_entities=128,max_visible=64)
        motion=target=zombies=age=grazing=products=None
        if entities is not None:
            server.install(entities);server.install(EntityCommandsModule(entities))
            age=EntityAgeModule(entities);server.install(age)
            motion=None if a.no_entity_physics else LivingPhysicsModule(entities,max_entities=128)
            if motion is not None:server.install(motion)
            target=create_demo_target(entities,lobby)
            if target is not None and motion is not None:motion.track(target)
        if vitals is not None:server.install(vitals)
        if motion is not None and vitals is not None and not a.no_ai:
            zombies=ZombieModule(motion,vitals,equipment=inventory.equipment if inventory else None)
            server.install(zombies)
            if target is not None:zombies.track(target)
            if lighting is not None and not a.no_spawning:server.install(ZombieSpawningModule(zombies,lighting,lobby))
        experience=None if vitals is None or a.no_experience else ExperienceModule(vitals)
        if experience is not None:server.install(experience)
        effects=None if vitals is None or a.no_effects else StatusEffectsModule(vitals)
        if effects is not None:server.install(effects)
        if not a.no_player_motion:server.install(PlayerMotionModule(vitals,effects=effects,equipment=inventory.equipment if inventory else None))
        metabolism=None if vitals is None or a.no_metabolism else MetabolismModule(vitals,effects=effects)
        if metabolism is not None:server.install(metabolism)
        exhaustion=metabolism.exhaust if metabolism is not None else None
        food=None
        items=None
        def activate_spawn(entity):
            if grazing is not None and grazing._active and entity.kind.name=='sheep':grazing.track(entity)
            if entity.kind.name=='zombie' and zombies is not None and zombies._active:
                zombies.track(entity)
            elif motion is not None and motion._active and entity.kind.name in ('zombie','husk','drowned','pig','cow','mooshroom','sheep','chicken',
                    'creeper','skeleton','stray','bogged','villager','wandering_trader'):
                motion.track(entity)
        if inventory is not None:
            server.install(inventory)
            if entities is not None:
                server.install(SpawnEggModule(inventory,entities,vitals=vitals,activate=activate_spawn))
                server.install(EntityInteractionModule(inventory,entities,vitals=vitals))
                server.install(FarmAnimalsModule(inventory,entities,age,motion=motion,experience=experience,activate=activate_spawn))
            if vitals is not None and not a.no_armor:server.install(PlayerArmorModule(vitals,inventory))
            if vitals is not None and not a.no_enchantments:server.install(ArmorEnchantmentsModule(vitals,inventory))
            if a.creative:server.install(CreativeModule(inventory=inventory))
            items=None if a.no_items else ItemEntitiesModule(inventory)
            if items is not None:
                server.install(items)
                if vitals is not None and not a.no_death_drops:
                    server.install(PlayerDeathModule(vitals, items, experience=experience,
                                                     keep_inventory=a.keep_inventory))
                if not a.no_survival:server.install(SurvivalModule(inventory,items,experience=experience,exhaustion=exhaustion))
            if not a.no_containers:server.install(ContainerModule(inventory))
            if not a.no_crafting:server.install(CraftingModule(inventory))
            if not a.no_processing:server.install(ProcessingModule(inventory,experience=experience))
            if vitals is not None and not a.no_food:
                food=FoodModule(inventory,vitals,effects=effects);server.install(food)
        shield=None
        if inventory is not None and vitals is not None and not a.no_shields:
            shield=ShieldModule(inventory,vitals);server.install(shield)
        bow=None
        fire=None
        if vitals is not None and not a.no_fire:
            fire=FireModule(vitals,entities=entities,equipment=inventory.equipment if inventory else None);server.install(fire)
            if entities is not None:entities.extra_flags=fire.flags
        if inventory is not None and vitals is not None and not a.no_bows:
            arrows=ArrowsModule(inventory,vitals,entities=entities);server.install(arrows)
            bow=BowModule(inventory,vitals,arrows);server.install(bow)
        def extra_packets(player):
            result=shield.entity_packets(player) if shield is not None else ()
            return result+(bow.entity_packets(player) if bow else ())+(food.entity_packets(player) if food else effects.packets(player) if effects else ())
        if entities is not None and not a.no_zombie_loot and (items is not None or experience is not None):
            server.install(ZombieLootModule(entities, items=items, experience=experience,burning=fire.is_burning if fire else None))
        if entities is not None and not a.no_animal_loot and (items is not None or experience is not None):
            server.install(AnimalLootModule(entities, items=items, experience=experience,burning=fire.is_burning if fire else None))
        if inventory is not None and entities is not None and not a.no_animal_products:
            products=AnimalProductsModule(inventory,entities);server.install(products)
            if not a.no_grazing:
                grazing=SheepGrazingModule(products,age);server.install(grazing)
        if entities is not None and not a.no_animal_variants:
            server.install(FarmVariantsModule(entities))
        if (entities is not None and lighting is not None and isinstance(generator, LandscapeGenerator)
                and not a.no_spawning and not a.no_animal_spawning):
            server.install(PassiveSpawningModule(entities, lighting, lobby, products=products, activate=activate_spawn))
        if inventory is not None or not a.no_fluids:server.install(SugarCaneSupportModule(items))
        if not a.no_fluids:server.install(WaterFlowModule(items,lava=not a.no_lava))
        if not a.no_natural_growth:server.install(NaturalGrowthModule())
        visibility = None
        if not a.no_visibility:
            visibility = PlayerVisibilityModule(equipment=inventory.equipment if inventory else None,health=vitals.status if vitals else None,
                extra_packets=extra_packets,extra_flags=fire.flags if fire else None)
            server.install(visibility)
        if items is not None and vitals is not None and not a.no_fishing:
            server.install(FishingModule(inventory,vitals,items,experience=experience,entities=entities,visibility=visibility))
        if inventory is not None and vitals is not None and not a.no_sleeping:
            server.install(SleepModule(inventory,vitals,entities=entities,visibility=visibility))
        if vitals is not None and not a.no_breathing:
            server.install(BreathingModule(vitals, inventory=inventory, effects=effects, visibility=visibility))
        if vitals is not None and not a.no_combat:
            server.install(PlayerCombatModule(vitals,inventory=inventory,entities=entities,effects=effects,exhaustion=exhaustion))
        if not a.no_statistics:
            server.install(StatisticsModule(vitals=vitals))
        if not a.no_advancements:
            install_demo_advancements(server, meals=food is not None, zombies=entities is not None)
        if a.real_time:
            lobby.time_rate = 1.0
        server.default_instance = lobby
        if not a.no_chat:
            server.install(ChatModule())
        if not a.no_welcome:
            server.install(WelcomeModule())
        asyncio.run(server.run())
    except KeyboardInterrupt:
        get_logger("main").info("Server stopped")
    except (ValueError, FileNotFoundError, OSError) as exc:
        get_logger("main").error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
