"""Small, shared item-damage rules. No inventory, IO, timers or tasks."""
from functools import lru_cache
import math
from pathlib import Path
from .experience import f32


@lru_cache(maxsize=1)
def durability_data():
    root = Path(__file__).parents[1]/'data'
    return (root/'weapon_damage.bin').read_bytes()


def damage_stack(stack, amount, maximum, unbreaking_id, rng, *, armor=False):
    """The caller applies creative immunity and owns the canonical stack."""
    if type(amount) is not int or not 0 <= amount <= 0x7fffffff:
        raise ValueError('item damage must fit a nonnegative native integer')
    if stack is None or not maximum or not amount:
        return stack
    level = next((level for key,level in stack.enchantments if key==unbreaking_id),0)
    if level:
        chance = (f32(f32(2*level)/f32(5*level+5)) if armor else
                  f32(f32(level) / f32(level+1)))
        n=f32(amount)
        mean=f32(n*chance)
        variance=f32(mean*f32(1-chance))
        if n<=128 or mean<20 or f32(n*f32(1-chance))<20:
            amount = sum(rng.randrange(1<<24)/(1<<24) >= chance for _ in range(math.ceil(n)))
        else:
            removed=math.floor(math.floor(mean)+rng.gauss(0.,1.)*math.sqrt(variance)+.5)
            amount=int(f32(n-max(0,min(int(n),removed))))
    if not amount:
        return stack
    value = stack.damage + amount
    return stack.with_damage(value) if value < maximum else None
