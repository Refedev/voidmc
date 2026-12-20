"""Small, standard-library-only Minecraft Java framework (26.1)."""
__version__ = "0.11.0"

# Keep the public facade cheap in isolated chunk interpreters. Python 3.15
# resolves each export on first access, including explicit and star imports.
lazy from .events import AnimalProductEvent

lazy from .events import PlayerSpawnEntityEvent

lazy from .config import ServerConfig
lazy from .server import Server
lazy from .workers import ServerWorkers, WorkerLayout
lazy from .player import Player
lazy from .world import BiomeSection, LandscapeGenerator, NetherGenerator, EndGenerator, ChunkBlocks, Instance, ChunkGenerator, ChunkEncoder, EmptyGenerator, PlatformGenerator
lazy from .events import (ChatEvent, CommandEvent, PlayerLoginEvent, PlayerJoinEvent,
                     BlockBreakEvent, BlockPlaceEvent, BlockInteractEvent, PlayerPositionEvent, PlayerViewEvent, ServerDistancesChangedEvent,
                     PlayerSettingsEvent, PlayerEquipmentEvent, PlayerFlightEvent, PlayerLeaveEvent, PlayerMoveEvent, PacketReceiveEvent, RawPacketEvent)

__all__ = ["BlockInteractEvent", "PlayerPositionEvent", "PlayerViewEvent", "ServerDistancesChangedEvent", "PlayerSettingsEvent", "PlayerEquipmentEvent", "PlayerFlightEvent", "LandscapeGenerator", "NetherGenerator", "EndGenerator", "BlockBreakEvent", "BlockPlaceEvent", "ChunkBlocks", "Server", "ServerConfig", "ServerWorkers", "WorkerLayout", "Player", "Instance", "ChunkGenerator", "ChunkEncoder",
           "EmptyGenerator", "PlatformGenerator", "ChatEvent", "CommandEvent", "PlayerLoginEvent",
           "PlayerJoinEvent", "PlayerLeaveEvent", "PlayerMoveEvent", "PacketReceiveEvent", "RawPacketEvent"]

lazy from .events import (InventoryPacketEvent, InventoryChangeEvent, BlocksChangedEvent,
                     ContainerOpenEvent, ContainerClickEvent)

__all__ += ["InventoryPacketEvent", "InventoryChangeEvent", "BlocksChangedEvent",
            "ContainerOpenEvent", "ContainerClickEvent"]

lazy from .events import ItemDropEvent,ItemPickupEvent
__all__ += ["ItemDropEvent","ItemPickupEvent"]

lazy from .events import (PlayerWorldResetEvent,PlayerWorldChangedEvent,PlayerEntityEvent,PlayerVitalsEvent,PlayerDamageEvent,
                     PlayerHealEvent,PlayerDeathEvent,PlayerRespawnEvent,PlayerRespawnedEvent,PlayerAttackEvent)
__all__ += ["PlayerWorldResetEvent","PlayerWorldChangedEvent","PlayerEntityEvent","PlayerVitalsEvent","PlayerDamageEvent",
            "PlayerHealEvent","PlayerDeathEvent","PlayerRespawnEvent","PlayerRespawnedEvent","PlayerAttackEvent"]

lazy from .events import BlockLootEvent
__all__ += ["BlockLootEvent"]
lazy from .events import InventoryScreenEvent
__all__ += ["InventoryScreenEvent"]
lazy from .events import AdvancementCompletedEvent, CraftEvent, GameRulesChangedEvent, WeatherChangedEvent
__all__ += ["AdvancementCompletedEvent", "CraftEvent", "GameRulesChangedEvent", "WeatherChangedEvent"]
lazy from .events import EntityDamageEvent,EntityDeathEvent
__all__ += ["EntityDamageEvent","EntityDeathEvent"]
lazy from .events import NaturalSpawnEvent, ExplosionEvent
__all__ += ["NaturalSpawnEvent", "ExplosionEvent"]
lazy from .events import FluidFlowEvent
__all__ += ["FluidFlowEvent"]
lazy from .events import PlayerMotionEvent
__all__ += ["PlayerMotionEvent"]
lazy from .events import PlayerDeathLootEvent
__all__ += ["PlayerDeathLootEvent"]
lazy from .events import EffectApplyEvent,PlayerEffectsEvent
__all__ += ["EffectApplyEvent","PlayerEffectsEvent"]
lazy from .events import ItemUseStartEvent,ItemConsumeEvent,PlayerConsumedEvent
__all__ += ["ItemUseStartEvent","ItemConsumeEvent","PlayerConsumedEvent"]
lazy from .events import FurnaceBurnEvent,FurnaceSmeltEvent,FurnaceCookedEvent
__all__ += ["FurnaceBurnEvent","FurnaceSmeltEvent","FurnaceCookedEvent"]
lazy from .events import ExperiencePickupEvent,ExperienceAwardEvent
__all__ += ["ExperiencePickupEvent","ExperienceAwardEvent"]
__all__ += ["BiomeSection"]
lazy from .events import PlayerShootEvent
__all__ += ["PlayerShootEvent"]
lazy from .events import PlayerSprintEvent
__all__ += ["PlayerSprintEvent"]
lazy from .events import PlayerSweepEvent
__all__ += ["PlayerSweepEvent"]
lazy from .events import PlayerFlagsEvent
__all__ += ["PlayerFlagsEvent"]
__all__ += ["PlayerSpawnEntityEvent"]
lazy from .events import PlayerEntityInteractEvent
__all__ += ["PlayerEntityInteractEvent"]
lazy from .events import AnimalFeedEvent,AnimalBreedEvent
__all__ += ["AnimalFeedEvent","AnimalBreedEvent"]
__all__ += ["AnimalProductEvent"]
lazy from .events import EntityBabyChangedEvent,AnimalGrazeEvent
__all__ += ["EntityBabyChangedEvent","AnimalGrazeEvent"]
lazy from .events import FishingCastEvent,FishingReelEvent
__all__ += ["FishingCastEvent","FishingReelEvent"]
lazy from .events import PlayerBedUseEvent,InstanceTimeEvent
__all__ += ["PlayerBedUseEvent","InstanceTimeEvent"]
lazy from .events import PlayerGameModeEvent, PlayerGameModeChangedEvent
__all__ += ["PlayerGameModeEvent", "PlayerGameModeChangedEvent"]
lazy from .toml_config import AppConfig, WorldOptions, GameplayOptions, PermissionOptions, load_config, write_default_config
__all__ += ["AppConfig", "WorldOptions", "GameplayOptions", "PermissionOptions", "load_config", "write_default_config"]
lazy from .presets import MobActivatorRegistry, PresetRuntime, VanillaPreset, install_vanilla_preset
__all__ += ["MobActivatorRegistry", "PresetRuntime", "VanillaPreset", "install_vanilla_preset"]
lazy from .persistence import (
    DirectoryStorage,
    decode_chunk_blocks,
    decode_item_stack,
    encode_chunk_blocks,
    encode_item_stack,
)
lazy from .modules.persistence import PersistenceModule
__all__ += [
    "DirectoryStorage",
    "PersistenceModule",
    "decode_chunk_blocks",
    "decode_item_stack",
    "encode_chunk_blocks",
    "encode_item_stack",
]
lazy from .modules.permissions import PermissionsModule
lazy from .modules.commands import CommandArg, CommandContext, CommandModule, CommandSpec
lazy from .modules.hud import BossBarHandle, HudModule, ScoreboardObjectiveHandle
lazy from .modules.mob_registry import MobDefinition, MobRegistryModule
lazy from .modules.workstations import WorkstationsModule
lazy from .modules.workstations_extra import AdvancedWorkstationsModule
lazy from .modules.mechanisms import MechanismsModule
lazy from .modules.cactus import CactusModule
lazy from .modules.falling_blocks import FallingBlocksModule
lazy from .modules.fire_physics import FirePhysicsModule
lazy from .modules.hazards import HazardsModule
lazy from .modules.throwables import ThrowablesModule
lazy from .modules.tool_actions import ToolActionsModule
lazy from .modules.trading import TradingModule
lazy from .modules.villages import VillagePopulationModule
lazy from .modules.bosses import BossesModule
lazy from .modules.crossbows import CrossbowModule
lazy from .modules.taming import TamingModule
lazy from .modules.vehicles import VehiclesModule
lazy from .modules.wildlife import WildlifeSpawningModule
lazy from .modules.special_gear import SpecialGearModule
lazy from .modules.special_items import SpecialItemsModule
lazy from .modules.mob_abilities import MobAbilitiesModule
lazy from .modules.decor_blocks import DecorBlocksModule
lazy from .modules.sculk_conduit import SculkConduitModule
lazy from .modules.wildlife_behaviors import WildlifeBehaviorsModule
lazy from .modules.world_cycle import WorldCycleModule
__all__ += [
    "BossBarHandle",
    "BossesModule",
    "CactusModule",
    "CommandArg",
    "CommandContext",
    "CommandModule",
    "CommandSpec",
    "CrossbowModule",
    "DecorBlocksModule",
    "FallingBlocksModule",
    "FirePhysicsModule",
    "HazardsModule",
    "MobAbilitiesModule",
    "SculkConduitModule",
    "SpecialGearModule",
    "SpecialItemsModule",
    "TamingModule",
    "ThrowablesModule",
    "ToolActionsModule",
    "TradingModule",
    "VehiclesModule",
    "VillagePopulationModule",
    "WildlifeSpawningModule",
    "WildlifeBehaviorsModule",
    "WorldCycleModule",
    "HudModule",
    "MobDefinition",
    "MobRegistryModule",
    "MechanismsModule",
    "PermissionsModule",
    "ScoreboardObjectiveHandle",
    "WorkstationsModule",
    "AdvancedWorkstationsModule",
]
