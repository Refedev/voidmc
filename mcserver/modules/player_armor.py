"""Optional canonical player armor: absorption, native wear and break repair.

No retained per-player records, ticking or background work. The hit plan is
local to one damage operation and commits with its canonical health change.
"""
from functools import lru_cache
from contextvars import ContextVar
import json
from pathlib import Path
import random

from .attack_context import current_breach
from .combat import equipment_armor
from .item_damage import publish_equipment_damage
from ..world.durability import damage_stack
from ..world.experience import f32

_HIT=ContextVar('player_armor_hit',default=None)


@lru_cache(maxsize=1)
def armor_data():
    root=Path(__file__).parents[1]/'data'
    data=json.loads((root/'armor.json').read_text(encoding='utf-8'))
    for name in ('bypasses_armor','damages_helmet','is_fire'):data[name]=frozenset(data[name])
    data['damage_resistant']={int(k):frozenset(v) for k,v in data['damage_resistant'].items()}
    data['break_status']={int(k):v for k,v in data['break_status'].items()}
    return data,(root/'armor_flags.bin').read_bytes()


def armor_absorb(amount,armor,toughness,*,breach=0):
    """CombatRules float arithmetic for armor, optionally reduced by Breach."""
    divisor=f32(2+f32(f32(toughness)/4))
    reduction=min(20.,max(f32(f32(armor)*f32(.2)),f32(f32(armor)-f32(f32(amount)/divisor))))
    frac=f32(reduction/25)
    if breach>0:frac=f32(max(0.,frac*max(0.,1.-.15*breach)))
    return f32(f32(amount)*f32(1-frac))


class _ArmorHit:
    __slots__=('module','player','inv','state','mode','before','after','incoming','accepted','amount','committed')
    def __init__(self,module,player,amount,kind,previous):
        self.module,self.player=module,player
        self.inv=inv=module.inventory.inventories.get(player)
        self.state=inv.state if inv is not None else None
        self.mode=player.game_mode
        self.before=tuple(inv.slots[5:9]) if inv is not None else (None,)*4
        after=list(self.before);amount=f32(amount)

        def hurt(slot,raw):
            item=after[slot-5]
            if item is None or self.mode==1 or raw<=0:return
            flags=module.flags[item.item_id]
            if not flags&1 or kind in module.data['damage_resistant'].get(item.item_id,()):return
            cost=max(1,int(f32(raw/4)))
            after[slot-5]=damage_stack(item,cost,module.inventory.data.item_info(item.item_id)[0],
                                      module.unbreaking,module.rng,armor=bool(flags&2))

        # Native hurtHelmet precedes even the lastHurt comparison. Its damage
        # may commit when the ordinary hit is suppressed by the immunity window.
        if self.before[0] is not None and kind in module.data['damages_helmet']:
            hurt(5,amount);amount=f32(amount*.75)
        self.incoming=amount
        raw=amount if previous is None else f32(max(0.,f32(amount-previous)))
        self.accepted=raw>0
        if raw and kind not in module.data['bypasses_armor']:
            for slot in (8,7,6,5):hurt(slot,raw)
            armor,toughness=equipment_armor((None,None,*reversed(self.before)))
            raw=armor_absorb(raw,armor,toughness,breach=current_breach())
        self.amount=raw;self.after=tuple(after);self.committed=False

    def valid(self):
        m=self.module
        return (not self.committed and m._active and not m._context._closed and
                self.player.game_mode==self.mode and
                m.inventory.inventories.get(self.player) is self.inv and
                (self.inv is None or (self.inv.state==self.state and tuple(self.inv.slots[5:9])==self.before)))

    def commit(self):
        if not self.valid():return False
        if self.after!=self.before:
            self.inv.slots[5:9]=self.after;self.inv.bump()
        self.committed=True
        return True

    async def publish(self):
        if (not self.committed or self.after==self.before or
            self.module.inventory._context._closed or self.player.connection.closing):return
        changes=tuple((slot,after is None,self.module.data['break_status'][slot])
                      for slot,before,after in zip(range(5,9),self.before,self.after) if before!=after)
        await publish_equipment_damage(self.module.inventory,self.player,changes)


class PlayerArmorModule:
    """Install with matching vitals/inventory; Vitals.damage then takes raw damage.

    Melee and zombie policies detect this owner and leave armor reduction to it.
    Without it their existing equipment-only reduction remains available.
    """
    def __init__(self,vitals,inventory,*,rng=None):
        self.vitals=vitals;self.inventory=getattr(inventory,'inventory_owner',inventory)
        self.rng=random.Random() if rng is None else rng
        self._active=False;self._context=None

    def setup(self,context):
        parent=self.inventory._context
        if (self._active or not self.vitals._active or self.vitals.server is not context.server or
            parent is None or parent._closed or parent.server is not context.server):
            raise ValueError('install matching vitals and inventory first')
        if getattr(self.vitals,'_armor_service',None) is not None:raise ValueError('player armor policy already installed')
        self.data,self.flags=armor_data()
        self.unbreaking=context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        self._context=context;self._active=True;self.vitals._armor_service=self
        self._reset_immunity()
        context.add_cleanup(self._clear)
        for provider in (parent,self.vitals._context):context.add_cleanup(provider.add_async_cleanup(context.aclose))

    def _reset_immunity(self):
        # Installing/removing the owner changes last_damage's basis (legacy
        # post-armor vs native pre-armor); never compare values across that switch.
        for state in self.vitals._states.values():state.last_damage=0.;state.immune_until=-float('inf')

    def _clear(self):
        if getattr(self.vitals,'_armor_service',None) is self:
            del self.vitals._armor_service;self._reset_immunity()
        self._active=False

    def immune(self,player,kind):
        effects=getattr(self.vitals,'_effect_service',None)
        return bool(kind in self.data['is_fire'] and effects is not None and effects.level(player,'fire_resistance'))

    def prepare(self,player,amount,kind,previous):
        return _ArmorHit(self,player,amount,kind,previous)

    def enter_hit(self,plan):return _HIT.set(plan)
    def leave_hit(self,token):_HIT.reset(token)

    def equipment(self,player):
        equipment=self.inventory.equipment(player)
        plan=_HIT.get()
        if plan is not None and plan.module is self and plan.player is player:
            # Native armor attributes update on equipment detection, but magic
            # protection immediately reads the stacks remaining after wear.
            return equipment[:2]+tuple(reversed(plan.after))
        return equipment
