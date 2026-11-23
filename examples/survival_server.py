"""python -m examples.survival_server — optional timed mining/loot demo.

Survival starts empty. /kit supplies developer-test items; crafting is optional.
"""
import asyncio
from mcserver import Server,ServerConfig,LandscapeGenerator,CommandEvent
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.containers import ContainerModule
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.processing import ProcessingModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.death import PlayerDeathModule
from mcserver.modules.zombie_loot import ZombieLootModule
from mcserver.modules.animal_loot import AnimalLootModule
from mcserver.modules.animal_products import AnimalProductsModule
from mcserver.modules.farm_variants import FarmVariantsModule
from mcserver.modules.sheep_grazing import SheepGrazingModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.passive_spawning import PassiveSpawningModule
from mcserver.modules.spawn_eggs import SpawnEggModule
from mcserver.modules.entity_interaction import EntityInteractionModule
from mcserver.modules.entity_age import EntityAgeModule
from mcserver.modules.farm_animals import FarmAnimalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.modules.food import FoodModule
from mcserver.modules.combat import PlayerCombatModule
from mcserver.modules.shields import ShieldModule
from mcserver.modules.arrows import ArrowsModule
from mcserver.modules.bows import BowModule
from mcserver.modules.fishing import FishingModule
from mcserver.modules.sleep import SleepModule
from mcserver.modules.breathing import BreathingModule
from mcserver.modules.statistics import StatisticsModule
from mcserver.demo_advancements import install_demo_advancements
from mcserver.modules.player_armor import PlayerArmorModule
from mcserver.modules.armor_enchantments import ArmorEnchantmentsModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.entity_commands import EntityCommandsModule,create_demo_target
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.sugar_cane import SugarCaneSupportModule
from mcserver.modules.natural_growth import NaturalGrowthModule
from mcserver.modules.chat import ChatModule


def main():
    server=Server(ServerConfig());terrain=LandscapeGenerator(42)
    world=server.create_instance('survival',terrain,game_mode=0)
    world.spawn=terrain.find_dry_spawn(world.encoder) or terrain.spawn()
    world.time_rate=1.
    server.default_instance=world
    lighting = LightingModule(world)
    server.install(lighting)
    inventory=PlayerInventoryModule(game_modes=(0,2));server.install(inventory)
    items=ItemEntitiesModule(inventory);server.install(items)
    server.install(SugarCaneSupportModule(items))
    server.install(WaterFlowModule(items,lava=True))
    server.install(NaturalGrowthModule(world))
    entities=LivingEntitiesModule(max_entities=128,max_visible=64);server.install(entities)
    age=EntityAgeModule(entities);server.install(age)
    server.install(EntityCommandsModule(entities));create_demo_target(entities,server.default_instance)
    server.install(ContainerModule(inventory))
    server.install(CraftingModule(inventory))
    vitals=VitalsModule();server.install(vitals)
    server.install(PlayerArmorModule(vitals,inventory))
    server.install(ArmorEnchantmentsModule(vitals,inventory))
    experience=ExperienceModule(vitals);server.install(experience)
    def activate(entity):
        grazing=getattr(entities,'_grazing',None)
        if grazing is not None and entity.kind.name=='sheep':grazing.track(entity)
    server.install(SpawnEggModule(inventory,entities,vitals=vitals,activate=activate))
    server.install(EntityInteractionModule(inventory,entities,vitals=vitals))
    server.install(FarmAnimalsModule(inventory,entities,age,experience=experience,activate=activate))
    server.install(PlayerDeathModule(vitals, items, experience=experience))
    server.install(ZombieLootModule(entities, items=items, experience=experience))
    server.install(AnimalLootModule(entities, items=items, experience=experience))
    products=AnimalProductsModule(inventory,entities);server.install(products)
    server.install(SheepGrazingModule(products,age))
    server.install(FarmVariantsModule(entities))
    server.install(PassiveSpawningModule(entities, lighting, world, products=products, activate=activate))
    server.install(ProcessingModule(inventory,experience=experience))
    effects=StatusEffectsModule(vitals);server.install(effects)
    server.install(PlayerMotionModule(vitals,effects=effects,equipment=inventory.equipment))
    metabolism=MetabolismModule(vitals,effects=effects);server.install(metabolism)
    food=FoodModule(inventory,vitals,effects=effects);server.install(food)
    server.install(SurvivalModule(inventory,items,experience=experience,exhaustion=metabolism.exhaust))
    shield=ShieldModule(inventory,vitals);server.install(shield)
    arrows=ArrowsModule(inventory,vitals,entities=entities);server.install(arrows)
    bow=BowModule(inventory,vitals,arrows);server.install(bow)
    visibility=PlayerVisibilityModule(equipment=inventory.equipment,health=vitals.status,
                   extra_packets=lambda player:shield.entity_packets(player)+bow.entity_packets(player)+food.entity_packets(player))
    server.install(visibility)
    server.install(FishingModule(inventory,vitals,items,experience=experience,entities=entities,visibility=visibility))
    server.install(SleepModule(inventory,vitals,entities=entities,visibility=visibility))
    server.install(BreathingModule(vitals, inventory=inventory, effects=effects, visibility=visibility))
    server.install(PlayerCombatModule(vitals,inventory=inventory,entities=entities,effects=effects,exhaustion=metabolism.exhaust))
    server.install(StatisticsModule(vitals=vitals))
    install_demo_advancements(server, meals=True, zombies=True)
    server.install(ChatModule())

    async def commands(event):
        if event.command.strip()!='kit':return
        event.handled=True
        for name,count in (('iron_pickaxe',1),('oak_log',16),('oak_door',3),('water_bucket',1),('lava_bucket',1),('bucket',4),
                           ('bread',16),('golden_apple',2),('honey_bottle',1),('milk_bucket',1),
                           ('furnace',1),('blast_furnace',1),('smoker',1),('raw_iron',8),('coal',4),('bow',1),('arrow',32),
                           ('fishing_rod',1),('red_bed',1),('potion',1)):
            remaining=await inventory.give(event.player,inventory.item(name,count,
                                           potion='water_breathing' if name=='potion' else None))
            if remaining is not None:
                await event.player.send_message('Inventory full; remaining test items were not granted.');break
        else:await event.player.send_message('Test kit granted. Timed mining and finite placement are active.')
    server.events.on(CommandEvent,commands)
    asyncio.run(server.run())


if __name__=='__main__':main()
