"""Optional feeding and breeding over the shared living, age and motion providers."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import random

from ..deadlines import DeadlineQueue
from ..events import AnimalFeedEvent,AnimalBreedEvent,EntityDeathEvent,PlayerViewEvent,ExperienceAwardEvent
from ..protocol.packets.vitals import EntityStatus
from ..protocol.packets.effects import NamedSound
from ..world.experience import f32
from ..world.navigation import GroundSearch
from .entity_age import feeding_seconds
from .inventory import snapshot
from .world_loot import WorldLoot,WorldLootDelivery


@lru_cache(maxsize=1)
def farm_data():
    data=json.loads((Path(__file__).parents[1]/'data/farm_animals.json').read_bytes())
    for row in data['species'].values():row['food']=frozenset(row['food'])
    return data


@dataclass(slots=True)
class _Love:
    remaining:int
    elapsed:int=0
    partner:object=None
    search:object=None
    path:tuple=()
    index:int=0
    replan_at:float=0.


class FarmAnimalsModule:
    def __init__(self,inventory,entities,age,*,motion=None,experience=None,activate=None,
                 max_active=64,auto_tick=True,rng=None):
        if type(max_active) is not int or not 1<=max_active<=4096:raise ValueError('invalid animal budget')
        if activate is not None and not callable(activate):raise ValueError('activate must be synchronous')
        self.inventory=getattr(inventory,'inventory_owner',inventory)
        self.entities,self.age,self.motion,self.experience=entities,age,motion,experience
        self.activate,self.max_active=activate,max_active
        self.rng=random.Random() if rng is None else rng
        self.queue=DeadlineQueue(self._step,capacity=max_active,fanout=8,auto=auto_tick,clock=entities.clock)
        self.rewards=WorldLootDelivery(None,experience,max_pending=max_active,max_pending_bytes=1048576,
            batch_size=8,retry_interval=.25,auto_tick=auto_tick,clock=entities.clock)
        self._love={};self._busy=set()
        self._active=False;self._context=None

    def setup(self,context):
        providers=[self.inventory,self.entities,self.age]
        providers.extend(p for p in (self.motion,self.experience) if p is not None)
        if (self._context is not None or any(not getattr(p,'_active',True) or p._context is None
                or p._context._closed or p._context.server is not context.server for p in providers)
            or self.age.entities is not self.entities):
            raise ValueError('install matching animal providers first')
        if getattr(self.inventory,'_farm_animals',None) is not None:raise ValueError('animal policy already installed')
        if self.motion is not None and self.motion.entities is not self.entities:raise ValueError('matching physics required')
        self.data=farm_data();self._context=context;self._active=True;self.rewards._active=True
        self.rewards.server=context.server
        self.inventory._farm_animals=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        for provider in providers:context.add_cleanup(provider._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.add_cleanup(self.entities.observe_damage_commits(lambda e,a,n:self._forget(e)))
        context.on(EntityDeathEvent,lambda event:self._forget(event.entity))
        context.on(PlayerViewEvent,self.on_view)

    def _clear(self):
        self._active=False
        if getattr(self.inventory,'_farm_animals',None) is self:del self.inventory._farm_animals

    def _live(self,entity):
        return self._active and self.entities.contains(entity) and not entity.dead and not entity.baby

    def _loaded(self,entity):
        x,_,z=entity.position
        return any(p.connection.play_joined and not p.connection.closing and p.has_chunk(math.floor(x)//16,math.floor(z)//16)
                   for p in entity.instance.players)

    def is_in_love(self,entity):return entity in self._love and self._love[entity].remaining>0

    def _forget(self,entity):
        self._love.pop(entity,None);self.queue.discard(entity)
        if not self._love:self._love.clear()

    def on_view(self,event):
        for entity in self._love:
            if entity.instance is event.player.instance and entity not in self.queue.slots and self._loaded(entity):
                self.queue.set(entity,self.entities.clock()+.05)

    async def feed(self,player,inv,entity,item,hand):
        if (not self._active or item is None or hand not in (0,1) or entity in self._busy
            or not self.entities.contains(entity) or entity.dead or self.inventory.inventories.get(player) is not inv
            or not self.inventory._active_in(player,entity.instance) or self.inventory.menu_token(player) is not None):return False
        species=self.data['species'].get(entity.kind.name)
        if species is None or item.item_id not in species['food']:return False
        if not entity.baby and (entity in self._love or entity in self.age._ages):return False
        slot=45 if hand else 36+inv.selected
        if inv.slots[slot]!=item:return False
        before=snapshot(inv);revision=entity._revision;pose=player.position,player.movement_epoch,player.game_mode
        was_baby=entity.baby
        def valid():
            return (self._active and not self._context._closed and self.entities.visible_to(player,entity)
                    and not entity.dead and entity._revision==revision and entity.baby==was_baby
                    and self.inventory._active_in(player,entity.instance) and self.inventory.inventories.get(player) is inv
                    and snapshot(inv)==before and (player.position,player.movement_epoch,player.game_mode)==pose
                    and self.inventory.menu_token(player) is None)
        event=AnimalFeedEvent(player,entity,item,hand)
        if self._context.server.events.has(AnimalFeedEvent):await self._context.server.events.emit(event)
        if (event.cancelled or (event.player,event.entity,event.item,event.hand)!=(player,entity,item,hand) or not valid()):return False
        if not was_baby and (entity in self._love or entity in self.age._ages):return False
        lease=None;tracked=False
        try:
            if was_baby:
                self.age.track(entity)
                seconds=feeding_seconds(self.age.remaining_ticks(entity))
                if not self.age.accelerate(entity,seconds):return False
            else:
                if len(self._love)>=self.max_active:return False
                lease=self.queue.reserve(entity)
                if self.motion is not None and not self.motion.tracked(entity):
                    self.motion.track(entity);tracked=True
                self._love[entity]=_Love(self.data['love_ticks'])
                lease.commit(self.entities.clock()+.05)
            if player.game_mode!=1:
                inv.slots[slot]=item.with_count(item.count-1) if item.count>1 else None
                inv.bump()
        except (MemoryError,ValueError):
            if tracked:self.motion.forget(entity)
            return False
        finally:
            if lease is not None:lease.abort()
        try:
            if not was_baby:
                await self.entities._publish(entity,(EntityStatus(entity.entity_id,self.data['heart_status']),))
            if entity.kind.name=='pig':
                first=self.rng.randrange(1<<24)/(1<<24);second=self.rng.randrange(1<<24)/(1<<24)
                pitch=f32(f32(f32(first-second)*f32(.2))+(1.5 if was_baby else 1.))
                sound=self.data['pig_eating']['baby' if was_baby else 'adult']
                await self.entities._publish(entity,(NamedSound(sound,6,entity.position,1.,pitch),))
        finally:await self.inventory.refresh_inventory(player)
        return True

    @staticmethod
    def _distance(first,second):return sum((a-b)**2 for a,b in zip(first.position,second.position))

    def _partner(self,entity,record):
        other=record.partner
        if (other in self._love and self._live(other) and other.instance is entity.instance
            and self._distance(entity,other)<=self.data['search_radius']**2):return other
        record.partner=None;record.elapsed=0;record.search=None;record.path=();record.index=0
        x,_,z=entity.position;radius=self.data['search_radius'];best=None
        for cx in range(math.floor(x-radius)//16,math.floor(x+radius)//16+1):
            for cz in range(math.floor(z-radius)//16,math.floor(z+radius)//16+1):
                for identity in self.entities._cells.get((entity.instance,cx,cz),()):
                    actor=self.entities.get(identity)
                    if actor is entity or actor not in self._love or not self._live(actor) or actor.kind.name!=entity.kind.name:continue
                    distance=self._distance(entity,actor)
                    if distance<=radius*radius and (best is None or (distance,identity)<best[0]):best=((distance,identity),actor)
        if best is not None:record.partner=best[1]
        return record.partner

    def _navigate(self,entity,record,partner):
        if self.motion is None or not self.motion._active or not self.motion.tracked(entity):return
        now=self.entities.clock()
        if record.search is None and now>=record.replan_at:
            record.search=GroundSearch(entity.instance,entity.position,partner.position,entity.width,entity.height,limit=256)
            record.replan_at=now+.5
        search=record.search
        if search is not None:
            for _ in range(4):
                if search.done:break
                search.advance()
            if search.done:record.path=search.path;record.index=0;record.search=None
        while record.index<len(record.path):
            target=record.path[record.index]
            dx,dy,dz=(a-b for a,b in zip(target,entity.position))
            if math.hypot(dx,dz)>.25 or abs(dy)>.55:break
            record.index+=1
        if record.index>=len(record.path):return
        distance=math.hypot(dx,dz)
        if distance<1e-8:return
        body=self.motion._bodies[entity].solver
        attributes=self.data['species'][entity.kind.name]
        speed=attributes['speed']
        force=speed*.98*(speed*.21600002/max(.001,body.friction**3) if entity.on_ground else .02)
        vx,vy,vz=entity.velocity
        if entity.on_ground and dy>attributes['step'] and distance<1.1:vy=attributes['jump']
        self.motion.velocity(entity,(max(-4.,min(4.,vx+dx/distance*force)),vy,max(-4.,min(4.,vz+dz/distance*force))))

    async def _step(self,entity):
        record=self._love.get(entity)
        if record is None:return
        if not self._live(entity):self._forget(entity);return
        if not self._loaded(entity):return
        if entity in self._busy:self.queue.set(entity,self.entities.clock()+.05);return
        record.remaining-=1
        if not record.remaining:self._forget(entity);return
        partner=self._partner(entity,record)
        if partner is not None:
            record.elapsed+=1
            self._navigate(entity,record,partner)
            if record.elapsed>=self.data['breed_ticks']:
                if self._distance(entity,partner)<self.data['breed_distance']**2:await self._breed(entity,partner)
                if entity in self._love:record.elapsed=0;record.partner=None
        if self._active and self._love.get(entity) is record:self.queue.set(entity,self.entities.clock()+.05)

    async def _breed(self,first,second):
        if first in self._busy or second in self._busy:return False
        a,b=self._love.get(first),self._love.get(second)
        if a is None or b is None:return False
        point=first.position;world=first.instance
        revisions=first._revision,second._revision
        def valid():
            return (self._active and not self._context._closed and self._love.get(first) is a and self._love.get(second) is b
                    and self._live(first) and self._live(second) and first.instance is world and second.instance is world
                    and first.position==point and (first._revision,second._revision)==revisions
                    and self._loaded(first) and self._loaded(second) and self._distance(first,second)<self.data['breed_distance']**2)
        self._busy.update((first,second))
        child=None;committed=False;reward=None;lease=None;age_leases=[]
        try:
            if not valid():return False
            event=AnimalBreedEvent(first,second,point,first.kind.name)
            if self._context.server.events.has(AnimalBreedEvent):await self._context.server.events.emit(event)
            if event.cancelled or (event.first,event.second,event.position,event.kind)!=(first,second,point,first.kind.name) or not valid():return False
            value=0
            if self.experience is not None:
                value=self.rng.randrange(self.data['xp_max'])+self.data['xp_min']
                if self._context.server.events.has(ExperienceAwardEvent):
                    award=await self._context.server.events.emit(ExperienceAwardEvent(world,point,value))
                    if award.instance is not world or award.position!=point or not valid():return False
                    value=0 if award.cancelled else award.amount
                    if type(value) is not int or not 0<=value<=2147483647:raise ValueError('invalid breeding XP amount')
            try:
                for parent in (first,second):age_leases.append(self.age.queue.reserve(parent))
                if value:
                    now=self.entities.clock()
                    reward=WorldLoot(world,point,self.rewards._epoch,values=(value,),xp_expire=now+self.experience.lifetime,exact_xp=True)
                    lease=self.rewards.queue.reserve(reward);self.rewards._charge(reward)
                child=self.entities.create(world,first.kind.name,point,baby=True,
                    max_health=self.data['species'][first.kind.name]['health'])
                variants = getattr(self.entities, '_farm_variants', None)
                if variants is not None:
                    variants.initialize(child, first, second)
                self.age.track(child)
                if self.activate is not None:self.activate(child)
                elif self.motion is not None:
                    self.motion.track(child)
                if not valid() or not self.entities.contains(child) or child.dead:
                    self.entities._retire(child);return False
                self.age.cooldown(first,self.data['cooldown_ticks']/20)
                self.age.cooldown(second,self.data['cooldown_ticks']/20)
            except (MemoryError,ValueError):
                if child is not None:self.entities._retire(child)
                return False
            except BaseException:
                if child is not None:self.entities._retire(child)
                raise
            self._forget(first);self._forget(second)
            if reward is not None:
                self.rewards._pending.add(reward);lease.commit(self.entities.clock()+.05)
            committed=True
            try:await self.entities.refresh(instance=world)
            finally:await self.entities._publish(first,(EntityStatus(first.entity_id,self.data['heart_status']),))
            return True
        finally:
            self._busy.discard(first);self._busy.discard(second)
            if lease is not None:lease.abort()
            for pending in age_leases:pending.abort()
            if not committed and reward is not None:self.rewards._release(reward)

    async def tick(self):
        result=await self.queue.step()
        await self.rewards.tick()
        return result

    async def close(self):
        self._active=False
        await self.queue.close();await self.rewards.close()
        self._love.clear();self._busy.clear()
