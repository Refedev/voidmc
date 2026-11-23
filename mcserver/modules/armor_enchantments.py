"""Optional native Protection/Feather Falling policy over canonical armor.

The component carries all vanilla enchantments; only these two effects are
implemented here. Damage absorption runs after ordinary effect modifiers.
"""
import struct
from ..enchantments import landing_data
from ..world.fire import fire_data


def f32(value):return struct.unpack('>f',struct.pack('>f',value))[0]


def magic_absorb(amount,points):
    # Native CombatRules float operations, including the 20 point cap.
    return f32(f32(amount)*f32(1.-f32(min(20.,max(0.,points))/25.)))


class ArmorEnchantmentsModule:
    def __init__(self,vitals,inventory):
        self.vitals,self.inventory=vitals,inventory
        self.server=None;self._active=False;self.data=None;self._ids={}

    def setup(self,context):
        inventory_context=self.inventory._context
        if self._active or not self.vitals._active or self.vitals.server is not context.server:
            raise ValueError('install matching vitals first')
        if inventory_context is None or inventory_context._closed or inventory_context.server is not context.server:
            raise ValueError('install the inventory provider on the same server first')
        if getattr(self.vitals,'_armor_enchantments',None) is not None:raise ValueError('armor enchantment policy already installed')
        self.data=landing_data();self.server=context.server;self._active=True
        self.vitals._armor_enchantments=self;context.add_cleanup(self._clear)
        for provider in (self.vitals._context,inventory_context):
            context.add_cleanup(provider.add_async_cleanup(context.aclose))
        self._ids={name:context.server.registries.index_of('minecraft:enchantment','minecraft:'+name)
                   for name in ('protection','feather_falling','fire_protection')}
        context.add_cleanup(self.vitals.add_damage_modifier(self.modify_damage,priority=100))

    def _clear(self):
        if getattr(self.vitals,'_armor_enchantments',None) is self:del self.vitals._armor_enchantments
        self._active=False;self.server=None

    def modify_damage(self,player,amount,kind):
        if not self._active:return amount
        tags=self.data['damage_tags']
        if kind in tags['bypasses_enchantments'] or kind in tags['bypasses_invulnerability']:return amount
        armor=getattr(self.vitals,'_armor_service',None)
        equipment=(armor.equipment(player) if armor is not None and armor.inventory is self.inventory else
                   self.inventory.equipment(player))
        if len(equipment)!=6:raise ValueError('equipment must contain six canonical slots')
        points=0.;fall=kind in tags['is_fall'];fire=kind in fire_data()['is_fire']
        for item in equipment[2:]:
            if item is None:continue
            for identity,level in item.enchantments:
                if identity==self._ids['protection']:points+=level
                elif fall and identity==self._ids['feather_falling']:points+=3*level
                elif fire and identity==self._ids['fire_protection']:points+=2*level
        return magic_absorb(amount,points) if points else amount
