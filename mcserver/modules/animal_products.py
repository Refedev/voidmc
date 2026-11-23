"""Optional cow products and sparse, replicated sheep wool state."""
from functools import lru_cache
import json,random
from pathlib import Path
from ..events import AnimalProductEvent
from ..protocol.packets.gameplay import ItemStack
from ..protocol.packets.effects import NamedSound
from ..world.durability import damage_stack
from ..world.experience import f32
from ..world.sheep import sheep_data
from .inventory import copy_inventory,fill_inventory,snapshot,prepare_drops
from .item_damage import publish_equipment_damage

@lru_cache(maxsize=1)
def products_data():
    return json.loads((Path(__file__).parents[1]/'data/animal_products.json').read_bytes())

class AnimalProductsModule:
    def __init__(self,inventory,entities,*,max_changed=1024,max_pending=64,rng=None):
        if type(max_changed) is not int or not 1<=max_changed<=4096:raise ValueError('invalid wool-state limit')
        if type(max_pending) is not int or not 1<=max_pending<=1024:raise ValueError('invalid product-operation limit')
        self.inventory=getattr(inventory,'inventory_owner',inventory);self.entities=entities
        self.max_changed,self.max_pending=max_changed,max_pending
        self.rng=random.Random() if rng is None else rng
        self._states={};self._pending=set();self._active=False;self._context=None

    def setup(self,context):
        providers=(self.inventory,self.entities)
        if self._context is not None or any(p._context is None or p._context._closed or p._context.server is not context.server for p in providers):
            raise ValueError('install matching inventory and living entities first')
        if getattr(self.inventory,'_animal_products',None) is not None or getattr(self.entities,'_animal_products',None) is not None:
            raise ValueError('animal products already installed')
        self.data=products_data();self.sheep=sheep_data();self._context=context;self._active=True
        self._unbreaking=context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        self._products={key:ItemStack(self.data['items'][name]) for key,name in (('milk','milk_bucket'),('stew','mushroom_stew'))}
        self._wool=tuple(ItemStack(row['item']) for row in self.data['colors'])
        self._metadata=tuple(((self.data['wool_key'],self.data['byte_serializer'],value),) for value in range(32))
        self.inventory._animal_products=self.entities._animal_products=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        for provider in providers:context.add_cleanup(provider._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.add_cleanup(self.entities.observe_metadata(self.metadata))

    def _clear(self):
        self._active=False
        for provider in (self.inventory,self.entities):
            if getattr(provider,'_animal_products',None) is self:del provider._animal_products

    def _forget(self,entity):
        self._states.pop(entity,None)
        if not self._states:self._states.clear()

    def wool_state(self,entity):return self._states.get(entity,0)
    def color(self,entity):return self.data['colors'][self.wool_state(entity)&15]['name']
    def is_sheared(self,entity):return bool(self.wool_state(entity)&16)
    def ready_for_shearing(self,entity):
        return self.entities.contains(entity) and not entity.dead and entity.kind.name=='sheep' and not entity.baby and not self.is_sheared(entity)
    def wool_drop(self,entity):
        return None if self.is_sheared(entity) else self.data['colors'][self.wool_state(entity)&15]['wool']
    def metadata(self,entity):return self._metadata[self.wool_state(entity)] if entity.kind.name=='sheep' else ()

    def _room(self,entity,value):return not value or entity in self._states or len(self._states)<self.max_changed
    def _put(self,entity,value):
        if value:self._states[entity]=value
        else:self._forget(entity)
        entity._revision+=1

    def _set_local(self,entity,value):
        if not self._active or self._context._closed or not self.entities.contains(entity) or entity.dead or entity.kind.name!='sheep':return False
        if self.wool_state(entity)==value:return False
        if not self._room(entity,value):raise MemoryError('changed sheep limit reached')
        self._put(entity,value)
        return True

    async def _set(self,entity,value):
        if not self._set_local(entity,value):return False
        await self.entities.refresh_metadata(entity)
        return True

    async def set_color(self,entity,color):
        if isinstance(color,str):
            color=next((i for i,row in enumerate(self.data['colors']) if row['name']==color),-1)
        if type(color) is not int or not 0<=color<16:raise ValueError('unknown wool color')
        return await self._set(entity,(self.wool_state(entity)&16)|color)

    async def set_sheared(self,entity,sheared):
        if type(sheared) is not bool:raise ValueError('sheared must be boolean')
        return await self._set(entity,(self.wool_state(entity)&15)|(16 if sheared else 0))

    def _unit(self):return self.rng.randrange(1<<24)/(1<<24)
    def _velocity(self):
        x=self.rng.random()*.2-.1;z=self.rng.random()*.2-.1
        return (x+f32(f32(self._unit()-self._unit())*f32(.1)),
                .2+f32(self._unit()*f32(.05)),z+f32(f32(self._unit()-self._unit())*f32(.1)))

    async def use(self,player,inv,entity,item,hand):
        if (not self._active or player in self._pending or len(self._pending)>=self.max_pending or item is None
            or hand not in (0,1) or not self.entities.visible_to(player,entity) or entity.dead
            or self.inventory.inventories.get(player) is not inv or not self.inventory._active_in(player,entity.instance)
            or self.inventory.menu_token(player) is not None):return False
        action=None;value=self.wool_state(entity)
        if item.item_id==self.data['items']['bucket'] and entity.kind.name in ('cow','mooshroom') and not entity.baby:action='milk'
        elif item.item_id==self.data['items']['bowl'] and entity.kind.name=='mooshroom' and not entity.baby:action='stew'
        elif item.item_id==self.data['items']['shears'] and self.ready_for_shearing(entity):action='shear'
        elif entity.kind.name=='sheep' and not value&16 and item.item_id in self.sheep['dyes'] and value&15!=self.sheep['dyes'][item.item_id]:action='dye'
        if action is None:return False
        slot=45 if hand else 36+inv.selected
        if inv.slots[slot]!=item:return False
        before=snapshot(inv);revision=entity._revision;pose=player.position,player.movement_epoch,player.game_mode
        def valid():
            return (self._active and not self._context._closed and self.entities.visible_to(player,entity) and not entity.dead
                    and entity._revision==revision and self.wool_state(entity)==value and self.inventory.inventories.get(player) is inv
                    and self.inventory._active_in(player,entity.instance) and snapshot(inv)==before
                    and (player.position,player.movement_epoch,player.game_mode)==pose and self.inventory.menu_token(player) is None)
        products=((self._wool[value&15],)*(self.data['shear_min']+self.rng.randrange(self.data['shear_max']-self.data['shear_min']+1))
                  if action=='shear' else () if action=='dye' else (self._products[action],))
        batches=[];self._pending.add(player);broken=False
        try:
            event=AnimalProductEvent(player,entity,item,hand,action,products)
            if self._context.server.events.has(AnimalProductEvent):await self._context.server.events.emit(event)
            if event.cancelled or (event.player,event.entity,event.item,event.hand,event.action,event.products)!=(player,entity,item,hand,action,products) or not valid():return False
            plan=copy_inventory(inv)
            if action=='shear':
                if not self._room(entity,value|16):return False
                if player.game_mode!=1:
                    plan.slots[slot]=damage_stack(item,1,self.data['shears_damage'],self._unbreaking,self.rng)
                    broken=plan.slots[slot] is None
                x,y,z=entity.position
                for product in products:
                    batch=await prepare_drops(player,inv,(product,),'animal_shear',origin=(x,y+1.,z),velocity=self._velocity())
                    if batch is None:return False
                    batches.append(batch)
            elif action=='dye':
                if not self._room(entity,self.sheep['dyes'][item.item_id]):return False
                if player.game_mode!=1:plan.slots[slot]=item.with_count(item.count-1) if item.count>1 else None
            else:
                plan,remainder=fill_inventory(inv,slot,item,products[0],player.game_mode==1,self.inventory.data)
                if remainder is not None:
                    batch=await prepare_drops(player,inv,(remainder,),'animal_product_overflow')
                    if batch is None:return False
                    batches.append(batch)
            changed_value=(value|16) if action=='shear' else self.sheep['dyes'][item.item_id] if action=='dye' else value
            if not valid() or any(not batch.valid() for batch in batches) or not self._room(entity,changed_value):return False
            for batch in batches:batch.commit()
            if plan.slots!=inv.slots:inv.slots[:]=plan.slots;inv.bump()
            if action in ('shear','dye'):self._put(entity,changed_value)
            sound_position=pose[0] if action=='milk' else entity.position
            try:
                try:
                    if broken:await publish_equipment_damage(self.inventory,player,((slot,True,47 if hand==0 else 48),))
                    else:await self.inventory.refresh_inventory(player)
                finally:
                    if action in ('shear','dye'):await self.entities.refresh_metadata(entity)
            finally:
                try:
                    if self._active and self.entities.contains(entity):
                        category=self.data['categories'][1 if action=='stew' else 0]
                        name=self.sheep['dye_sound'] if action=='dye' else self.data['sounds'][action]
                        sound=NamedSound(name,category,sound_position,1.,1.)
                        await self.entities._publish(entity,(sound,),exclude=player if action in ('milk','dye') else None)
                finally:
                    for batch in batches:await batch.publish()
            return True
        finally:
            for batch in batches:batch.abort()
            self._pending.discard(player)

    async def close(self):
        self._active=False;changed=tuple(self._states);self._states.clear();self._pending.clear()
        error=None
        for entity in changed:
            if self.entities.contains(entity):
                entity._revision+=1
                try:await self.entities.refresh_metadata(entity,defaults=self._metadata[0])
                except BaseException as failure:
                    if error is None:error=failure
        if error is not None:raise error
