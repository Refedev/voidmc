"""Loot of unmounted, unequipped 26.1 zombies, including baby XP."""
import math
from ..world.experience import f32
from .living_loot import LivingLootModule

def _unit(rng):
    return rng.randrange(1 << 24) / (1 << 24)


def roll_zombie_loot(rng, player_kill, looting, smelt):
    flesh = rng.randrange(3)
    if looting:
        flesh += math.floor(f32(looting * _unit(rng)) + .5)
    drops = [('rotten_flesh', flesh)] if flesh else []
    if player_kill:
        chance = (f32(.025) if not looting else
                  f32(f32(.035) + f32((looting - 1) * f32(.01))))
        if _unit(rng) < chance:
            rare = ('iron_ingot', 'carrot', 'baked_potato' if smelt else 'potato')
            drops.append((rare[rng.randrange(3)], 1))
    return drops


class ZombieLootModule(LivingLootModule):
    _attribute = '_zombie_loot'

    def _eligible(self,entity):return entity.kind.name=='zombie'
    def _experience_value(self,entity):return 12 if entity.baby else 5
    def _roll_items(self,entity,player_kill,looting,smelt):
        return roll_zombie_loot(self.rng,player_kill,looting,smelt)
