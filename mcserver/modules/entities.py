"""Application-owned living entities. No natural spawning, AI or idle tick.

The service owns health, identity and bounded ACK-aware client replication.
Movement/physics/AI are separate policies; move() is an absolute application move.
"""
import asyncio
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import time
import uuid

from ..connection import Connection
from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,PlayerViewEvent,
    PlayerWorldResetEvent,EntityDamageEvent,EntityDeathEvent)
_ORIG_CONN_SEND = Connection.send
from ..protocol.packets.entities import (SpawnEntity, RemoveEntities, EntityPositionSync, EntityMetadata,
                                        EntityEquipment, EntityHeadLook, angle_byte)
from ..protocol.packets.vitals import EntityAttributes,DamageEvent,HurtAnimation,EntityStatus


@dataclass(frozen=True,slots=True)
class EntityKind:
    name: str
    id: int
    width: float
    height: float
    baby: bool = False
    baby_key: int = -1
    ageable: bool = False
    eye_height: float = 0.
    egg_offspring: bool = True


@lru_cache(maxsize=1)
def baby_entity_types():
    data=json.loads((Path(__file__).parents[1]/'data/baby_entities.json').read_bytes())
    adults=living_entity_types()
    result={}
    for name,width,height,key,ageable,eye,offspring in data['types']:
        adult=adults[name]
        result[name]=(EntityKind(name,adult.id,width,height,True,key,ageable,eye,offspring),
                      EntityKind(name,adult.id,adult.width,adult.height,False,key,ageable,0.,offspring))
    return result


@lru_cache(maxsize=1)
def living_entity_types():
    data=json.loads((Path(__file__).parents[1]/'data/living_entities.json').read_text(encoding='utf-8'))
    return {name:EntityKind(name,identity,width,height) for name,identity,width,height in data['types']}


@lru_cache(maxsize=1)
def _max_body_radius():
    # Adult registry widths also bound the supported baby and slime variants.
    return max(kind.width for kind in living_entity_types().values()) * 0.5


class LivingEntity:
    """Read state here; change it through its LivingEntitiesModule."""
    __slots__=('entity_id','uuid','instance','kind','_position','_rotation','_health','_max_health',
               '_removal_reason','_revision','_busy','_immune_until','_last_damage','_velocity','_on_ground','_owner')
    def __init__(self,identity,instance,kind,position,rotation,max_health):
        self.entity_id,self.uuid,self.instance,self.kind=identity,uuid.uuid4(),instance,kind
        self._position,self._rotation=position,rotation
        self._health=self._max_health=max_health;self._removal_reason=None;self._revision=0
        self._busy=False;self._immune_until=-math.inf;self._last_damage=0.
        self._velocity=(0.,0.,0.);self._on_ground=False
    @property
    def position(self):return self._position
    @property
    def rotation(self):return self._rotation
    @property
    def health(self):return self._health
    @property
    def max_health(self):return self._max_health
    @property
    def alive(self):return self._removal_reason is None
    @property
    def dead(self):return self._health==0
    @property
    def width(self):return self.kind.width
    @property
    def height(self):return self.kind.height
    @property
    def baby(self):return self.kind.baby
    @property
    def velocity(self):return self._velocity
    @property
    def on_ground(self):return self._on_ground


class _Seen:
    __slots__=('entity','revision','uncertain','position','rotation','velocity','grounded','health')
    def __init__(self,entity):
        self.entity=entity;self.revision=-1;self.uncertain=True;self.position=self.rotation=None
        self.velocity=self.grounded=self.health=None


class _Viewer:
    __slots__=('lock','seen')
    def __init__(self):self.lock=asyncio.Lock();self.seen={}


@dataclass(slots=True)
class _Equipped:
    health: object
    equipment: tuple
    fields: tuple
    defaults: tuple


class LivingEntitiesModule:
    """Bounded living entity store, explicitly installed by the application.

    max_health is application policy (20 by default), not a registry-derived
    vanilla attribute. Entity-type IDs, dimensions and common metadata are 26.1.
    create() works before the event loop starts; await refresh() publishes it to
    existing viewers. await spawn() combines these two operations.
    """
    def __init__(self,*,max_entities=1024,max_visible=256,hurt_interval=.5,death_delay=1.,
                 auto_tick=True,write_timeout=.25,clock=time.monotonic,extra_flags=None):
        if type(max_entities) is not int or not 0<=max_entities<=4096:raise ValueError('max_entities must be 0..4096')
        if type(max_visible) is not int or not 1<=max_visible<=4096:raise ValueError('max_visible must be 1..4096')
        if not all(math.isfinite(v) for v in (hurt_interval,death_delay,write_timeout)):raise ValueError('finite timing values required')
        if not 0<=hurt_interval<=10 or not 0<=death_delay<=10 or write_timeout<=0:raise ValueError('invalid entity deadlines')
        self.max_entities,self.max_visible=max_entities,max_visible
        self.hurt_interval,self.death_delay,self.write_timeout=hurt_interval,death_delay,write_timeout
        self.auto_tick,self.clock=bool(auto_tick),clock
        self._entities={};self._cells={};self._viewers={};self._deadlines={};self._watchers=[]
        self._worker=None;self._wake=asyncio.Event();self._sending={}
        self._active=False;self._context=None;self.server=None;self._data=None;self.worker_error=None
        self._motion=None
        self._end_portals=None
        self._nether_portals=None
        self._damage_observers=[]
        self._removal_observers=[]
        self.extra_flags=extra_flags

    def setup(self,context):
        if self._active:raise ValueError('entity module already installed')
        self._data=json.loads((Path(__file__).parents[1]/'data/vitals.json').read_text(encoding='utf-8'))
        self.server=context.server;self._context=context;self._active=True
        sources=getattr(self.server,'_living_pick_sources',None)
        if sources is None:sources=self.server._living_pick_sources=[]
        sources.append(self)
        def remove_pick_source():
            sources.remove(self)
            if not sources:del context.server._living_pick_sources
        context.add_cleanup(remove_pick_source)
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.on(PlayerLeaveEvent,self.on_leave)
        context.on(PlayerWorldResetEvent,self.on_world_reset)

    def _clear(self):
        self._active=False;self.server=None;self._unwatch()

    def _watch(self):
        if self._active and self._entities and not self._watchers:
            self._watchers.append(self.server.observe_instance_removals(self._remove_instance))
            for kind,callback in ((PlayerJoinEvent,self.on_view),(PlayerViewEvent,self.on_view),
                                  (PlayerPositionEvent,self.on_position)):
                self._watchers.append(self.server.events.on(kind,callback))
        elif not self._entities:self._unwatch()

    def _remove_instance(self, instance):
        # Instance removal requires an empty player set. There is nobody to refresh.
        for entity in tuple(self._entities.values()):
            if entity.instance is instance:
                self._retire(entity)

    def _unwatch(self):
        for remove in self._watchers:remove()
        self._watchers.clear()

    @property
    def entities(self):return tuple(self._entities.values())

    def get(self,entity_id):return self._entities.get(entity_id)

    def _intersects_body(self, world, body):
        """Check live bodies indexed by centre, including those across a cell boundary."""
        if not self._entities:
            return False
        x0, y0, z0, x1, y1, z1 = body
        pad = _max_body_radius()
        left, right = math.floor(x0 - pad) // 16, math.floor(x1 + pad) // 16
        front, back = math.floor(z0 - pad) // 16, math.floor(z1 + pad) // 16
        for cx in range(left, right + 1):
            for cz in range(front, back + 1):
                for identity in self._cells.get((world, cx, cz), ()):
                    entity = self._entities[identity]
                    if entity.dead:
                        continue
                    x, y, z = entity.position
                    r = entity.width * 0.5
                    # ItemPhysics.overlaps tolerance, without allocating a box per candidate.
                    if (x1 > x - r + 1e-9 and x0 < x + r - 1e-9
                            and z1 > z - r + 1e-9 and z0 < z + r - 1e-9
                            and y1 > y + 1e-9 and y0 < y + entity.height - 1e-9):
                        return True
        return False

    def _projectile_candidates(self, world, start, end, shooter_id, *, thrown=False):
        """Yield bodies from cells along a bounded shot, including across chunk edges."""
        if not self._entities:
            return
        pad = _max_body_radius() + .15 if thrown else max(.5, _max_body_radius() * 1.1)
        x, y, z = start
        ex, ey, ez = end
        left, right = min(x, ex), max(x, ex)
        low, high = min(y, ey), max(y, ey)
        front, back = min(z, ez), max(z, ez)
        for cx in range(math.floor(left-pad)//16, math.floor(right+pad)//16+1):
            for cz in range(math.floor(front-pad)//16, math.floor(back+pad)//16+1):
                for identity in self._cells.get((world, cx, cz), ()):
                    entity = self._entities[identity]
                    # Most residents in a chunk are above or below the shot.
                    ax, ay, az = entity._position
                    if ay > high or (ay + .8 < low and ay + entity.kind.height < low):
                        continue
                    half = entity.kind.width * .5 + .15 if thrown else max(.5, entity.kind.width * .55)
                    if (left-half <= ax <= right+half and front-half <= az <= back+half
                            and identity != shooter_id and not entity.dead):
                        yield entity

    def _nearby_species(self, world, position, radius, species=None):
        """Iterate local cells synchronously. Callers must not move entities while iterating."""
        if not self._entities:
            return
        x, _, z = position
        for cx in range(math.floor(x - radius) // 16, math.floor(x + radius) // 16 + 1):
            for cz in range(math.floor(z - radius) // 16, math.floor(z + radius) // 16 + 1):
                for identity in self._cells.get((world, cx, cz), ()):
                    entity = self._entities[identity]
                    if ((species is None or entity.kind.name == species) and not entity.dead
                            and math.dist(position, entity.position) <= radius):
                        yield entity

    def _has_nearby_tracked(self, player, tracked, radius):
        """Synchronous wake check for optional AI modules, using the smaller search space."""
        if not tracked or not player.connection.play_joined or player.connection.closing:
            return False
        world, pos = player.instance, player.position
        x, _, z = pos
        left, right = math.floor(x - radius) // 16, math.floor(x + radius) // 16
        front, back = math.floor(z - radius) // 16, math.floor(z + radius) // 16
        if len(tracked) <= (right - left + 1) * (back - front + 1):
            for entity in tracked:
                if entity.instance is world and not entity.dead and math.dist(entity.position, pos) <= radius:
                    return True
        else:
            for cx in range(left, right + 1):
                for cz in range(front, back + 1):
                    for identity in self._cells.get((world, cx, cz), ()):
                        entity = self._entities[identity]
                        if entity in tracked and not entity.dead and math.dist(entity.position, pos) <= radius:
                            return True
        return False

    def contains(self,entity):
        return (self._active and isinstance(entity,LivingEntity) and entity.alive and
                self._entities.get(entity.entity_id) is entity and
                self.server.instances.get(entity.instance.name) is entity.instance)

    @staticmethod
    def _position(instance,position,rotation):
        position,rotation=tuple(position),tuple(rotation)
        if len(position)!=3 or not all(math.isfinite(v) for v in position):raise ValueError('finite entity position required')
        if len(rotation)!=2 or not all(math.isfinite(v) for v in rotation):raise ValueError('finite rotation required')
        x,y,z=position;e=instance.encoder
        if not abs(x)<30000000 or not abs(z)<30000000 or not e.min_y<=y<e.min_y+e.height:
            raise ValueError('entity position outside dimension')
        return position,rotation

    @staticmethod
    def _cell(entity):
        x,_,z=entity.position
        return entity.instance,math.floor(x)//16,math.floor(z)//16

    def _index(self,entity,*,key=None):
        key=self._cell(entity) if key is None else key
        cell=self._cells.get(key)
        if cell is None:self._cells[key]=cell=set()
        cell.add(entity.entity_id);return key
    def _unindex(self,entity,*,key=None):
        key=self._cell(entity) if key is None else key;cell=self._cells.get(key)
        if cell is not None:
            cell.discard(entity.entity_id)
            if not cell:self._cells.pop(key,None)
        return key

    def observe_cell_changes(self,callback):
        if not callable(callback):raise TypeError('cell observer must be synchronous')
        callbacks=getattr(self,'_cell_observers',())
        if len(callbacks)>=16:raise MemoryError('cell observer limit reached')
        self._cell_observers=callbacks+(callback,)
        def remove():
            callbacks=getattr(self,'_cell_observers',())
            remaining=tuple(c for c in callbacks if c is not callback)
            if remaining:self._cell_observers=remaining
            elif hasattr(self,'_cell_observers'):del self._cell_observers
        return remove

    def _cell_changed(self,entity,old,new):
        self._notice_contacts(entity)
        if old==new:return
        for callback in getattr(self,'_cell_observers',()):
            try:callback(entity,old,new)
            except Exception:
                from ..log import get_logger
                get_logger('entities').exception('Entity cell observer failed')

    def _notice_contacts(self,entity):
        if (contact:=getattr(self,'_redstone_contact',None)) is not None:contact(entity)
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:
            x,y,z=entity.position
            gateways.notice(self,entity,x,y,z,entity.width,entity.height)
        if self._end_portals is not None:
            self._end_portals.notice_living(entity)
        if self._nether_portals is not None:
            self._nether_portals.notice_living(entity)

    def create(self,instance,kind,position,*,rotation=(0.,0.),max_health=20.,baby=False):
        if not self._active:raise RuntimeError('entity module is not installed')
        if self.server.instances.get(instance.name) is not instance:raise ValueError('instance does not belong to this server')
        position,rotation=self._position(instance,position,rotation)
        if not math.isfinite(max_health) or not 0<max_health<=1024:raise ValueError('max_health must be in (0,1024]')
        kind=living_entity_types().get(kind.removeprefix('minecraft:')) if isinstance(kind,str) else None
        if kind is None:raise ValueError('unknown or non-living entity type')
        if baby:
            pair=baby_entity_types().get(kind.name)
            if pair is None:raise ValueError('this entity type cannot become a baby')
            kind=pair[0]
        if len(self._entities)>=self.max_entities:raise MemoryError('living entity limit reached')
        identity=self.server.next_entity_id()
        if not 0<identity<=0x7fffffff:raise OverflowError('entity ID exceeds protocol bounds')
        entity=LivingEntity(identity,instance,kind,position,rotation,float(max_health))
        entity._owner=self
        self._entities[identity]=entity;self._index(entity);self._watch()
        self._notice_contacts(entity)
        return entity

    async def spawn(self,*args,**kwargs):
        entity=self.create(*args,**kwargs)
        await self.refresh(instance=entity.instance)
        return entity

    async def set_baby(self,entity,baby):
        if type(baby) is not bool:raise ValueError('baby must be boolean')
        if not self.contains(entity) or entity.dead or entity.baby==baby:return False
        pair=baby_entity_types().get(entity.kind.name)
        if pair is None:raise ValueError('this entity type cannot become a baby')
        kind=pair[0 if baby else 1]
        if self._motion is not None:self._motion.resize(entity,kind.width,kind.height)
        entity.kind=kind;entity._revision+=1
        if self._end_portals is not None:self._end_portals.notice_living(entity)
        if self._nether_portals is not None:self._nether_portals.notice_living(entity)
        from ..events import EntityBabyChangedEvent
        age=getattr(self,'_age_service',None)
        age_record=age._ages.get(entity) if age is not None else None
        try:
            if self.server.events.has(EntityBabyChangedEvent):await self.server.events.emit(EntityBabyChangedEvent(entity,baby))
        finally:
            await self.refresh(instance=entity.instance)
            # A running maturity callback owns this record until its publication
            # succeeds; its existing deadline supplies cancellation retries.
            if (age is not None and not baby and not entity.baby and age._ages.get(entity) is age_record
                    and entity not in age.queue.running):age.forget(entity)
        return True

    async def move(self,entity,position,*,rotation=None):
        if not self.contains(entity) or entity.dead:return False
        position,rotation=self._position(entity.instance,position,entity.rotation if rotation is None else rotation)
        if position==entity.position and rotation==entity.rotation:return False
        self._set_position(entity,position,rotation,reset=True)
        await self.refresh(instance=entity.instance);return True

    def _gateway_eligible(self,entity):
        return self.contains(entity) and not entity.dead and entity.kind.name not in ('ender_dragon','wither')

    @staticmethod
    def _gateway_size(entity):
        return entity.width,entity.height

    def _gateway_move(self,entity,point):
        entity._on_ground=False
        self._set_position(entity,point,entity.rotation,reset=False)

    def _can_transfer(self,entity,world):
        if (not self._gateway_eligible(entity) or entity._busy or world is entity.instance
                or world is None or self.server.instances.get(world.name) is not world):
            return False
        vehicles=getattr(self.server,'_vehicles',None)
        return vehicles is None or not vehicles._living_riders.get(entity)

    def _transfer(self,entity,world,position,rotation):
        """Commit a world change and both index updates without yielding to a viewer."""
        if not self._can_transfer(entity,world):return False
        position,rotation=self._position(world,position,rotation)
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:
            gateways.forget(entity)
        old_cell=self._cell(entity)
        entity.instance=world
        entity._velocity=(0.,0.,0.)
        entity._on_ground=False
        self._set_position(entity,position,rotation,reset=True,old_cell=old_cell)
        return True

    async def transfer(self,entity,world,position,*,rotation=None):
        """Move a living entity to a registered world without despawning its identity."""
        if not self._transfer(entity,world,position,entity.rotation if rotation is None else rotation):
            return False
        # refresh includes old viewers whose seen entry now points at the destination.
        await self.refresh(instance=world)
        return True

    def _set_position(self,entity,position,rotation,*,reset,old_cell=None):
        if old_cell is None:old_cell=self._cell(entity)
        entity._position,entity._rotation=position,rotation
        age=getattr(self,'_age_service',None)
        if age is not None:age.update(entity)
        if self._motion is not None:self._motion.wake(entity,reset=reset)
        entity._revision+=1;new_cell=self._cell(entity)
        if old_cell!=new_cell:self._unindex(entity,key=old_cell);self._index(entity,key=new_cell)
        self._cell_changed(entity,old_cell,new_cell)

    def _retire(self,entity,reason='discarded'):
        if self._entities.get(entity.entity_id) is not entity:return False
        if (gateways:=getattr(self.server,'_gateway_contacts',None)) is not None:gateways.forget(entity)
        if self._motion is not None:self._motion.forget(entity)
        entity._removal_reason=reason;entity._revision+=1;self._unindex(entity)
        self._entities.pop(entity.entity_id,None);self._deadlines.pop(entity,None)
        for observer in tuple(self._removal_observers):
            try:observer(entity)
            except Exception:
                from ..log import get_logger
                get_logger('entities').exception('Entity removal observer failed')
        self._wake.set();self._watch();return True

    async def remove(self,entity):
        if not self._retire(entity):return False
        await self.refresh(instance=entity.instance);return True

    async def clear(self,instance=None):
        for entity in tuple(self._entities.values()):
            if instance is None or entity.instance is instance:self._retire(entity)
        await self.refresh(instance=instance)

    @staticmethod
    def _live(player):return player.connection.play_joined and not player.connection.closing

    def _eligible(self,player,entity):
        return (self.contains(entity) and self._live(player) and player.instance is entity.instance and
                player.has_chunk(*self._cell(entity)[1:]))

    def visible_to(self,player,entity):
        viewer=self._viewers.get(player)
        seen=viewer.seen.get(entity.entity_id) if viewer is not None else None
        return self._eligible(player,entity) and seen is not None and not seen.uncertain

    async def _send(self,player,packet):
        if not self._live(player):return False
        async def send():
            task=asyncio.current_task();self._sending[task]=player
            try:await player.connection.send(packet)
            finally:self._sending.pop(task,None)
        try:
            await asyncio.wait_for(send(),self.write_timeout)
            return self._live(player)
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await player.connection.close();return False

    async def _send_batch(self,player,packets):
        if not packets:return True
        conn=player.connection
        if len(packets)==1 or not hasattr(conn,'send_packets') or (isinstance(conn,Connection) and type(conn).send is not _ORIG_CONN_SEND):
            for packet in packets:
                if not await self._send(player,packet):return False
            return True
        if not self._live(player):return False
        async def send():
            task=asyncio.current_task();self._sending[task]=player
            try:await conn.send_packets(packets)
            finally:self._sending.pop(task,None)
        try:
            await asyncio.wait_for(send(),self.write_timeout)
            return self._live(player)
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await conn.close();return False

    def _metadata(self,entity,health,kind=None,fields=()):
        # Common keys and types come from exact 26.1 metadata + existing vitals
        # fixtures. No per-type metadata is inferred from ordinal inheritance.
        entries=((5,8,True),(9,3,health),(6,20,self._data['dying_pose'] if health==0 else 0))
        if self.extra_flags is not None:
            flags=self.extra_flags(entity)
            if type(flags) is not int or not 0<=flags<=255:raise ValueError('extra flags must be a byte')
            entries=((0,0,flags if flags<128 else flags-256),)+entries
        kind=entity.kind if kind is None else kind
        if kind.baby_key>=0:entries+=((kind.baby_key,8,kind.baby),)
        if fields:
            keys={key for key,_,_ in entries}
            for key,_,_ in fields:
                if type(key) is not int or not 0<=key<255 or key in keys:raise ValueError('duplicate or invalid metadata key')
                keys.add(key)
            entries+=fields
        for provider in getattr(self,'_metadata_providers',()):
            extra=provider(entity)
            if type(extra) is not tuple or len(entries)+len(extra)>32:raise ValueError('bounded metadata tuple required')
            if not extra:continue
            keys={key for key,_,_ in entries}
            for key,serializer,value in extra:
                if type(key) is not int or not 0<=key<255 or key in keys:raise ValueError('duplicate or invalid metadata key')
                keys.add(key)
            entries+=extra
        return EntityMetadata(entity.entity_id,entries)

    def observe_metadata(self,provider):
        """Add a bounded synchronous metadata provider; notify changes explicitly."""
        if not callable(provider):raise TypeError('metadata provider must be synchronous')
        if not hasattr(self,'_metadata_providers'):self._metadata_providers=[]
        if len(self._metadata_providers)>=16:raise MemoryError('metadata provider limit reached')
        self._metadata_providers.append(provider)
        def remove():
            providers=getattr(self,'_metadata_providers',())
            if provider in providers:providers.remove(provider)
            if not providers and hasattr(self,'_metadata_providers'):del self._metadata_providers
        return remove

    def observe_equipment(self, kind, provider, *, metadata=None, defaults=()):
        """Publish sparse equipment and its optional pose fields with view updates."""
        if not callable(provider) or (metadata is not None and not callable(metadata)):
            raise TypeError('equipment and metadata providers must be synchronous')
        if kind not in living_entity_types() or type(defaults) is not tuple or len(defaults)>16:
            raise ValueError('living entity kind and bounded metadata defaults required')
        providers = getattr(self, '_equipment_providers', None)
        if providers is None:
            providers = self._equipment_providers = {}
        if kind in providers:
            raise ValueError('living entity kind already has equipment')
        record = (provider,metadata,defaults)
        providers[kind] = record

        def remove():
            if providers.get(kind) is record:
                del providers[kind]
            if not providers and getattr(self, '_equipment_providers', None) is providers:
                del self._equipment_providers

        return remove

    async def refresh_metadata(self,entity,*,defaults=()):
        """Publish current metadata under each viewer's lock; defaults reset removed fields."""
        if type(defaults) is not tuple or len(defaults)>32:raise ValueError('bounded metadata defaults required')
        defaults_keys=set()
        for key,serializer,value in defaults:
            if type(key) is not int or not 0<=key<255 or key in defaults_keys:raise ValueError('duplicate or invalid metadata default')
            defaults_keys.add(key)
        if not self.contains(entity):return False
        def packets():
            providers=getattr(self,'_equipment_providers',None)
            loadout=None if providers is None else providers.get(entity.kind.name)
            fields=loadout[1](entity) if loadout is not None and loadout[1] is not None else ()
            packet=self._metadata(entity,entity.health,fields=fields)
            keys={entry[0] for entry in packet.entries}
            extra=tuple(entry for entry in defaults if entry[0] not in keys)
            if len(packet.entries)+len(extra)>32:raise ValueError('metadata entry limit reached')
            return (EntityMetadata(entity.entity_id,packet.entries+extra),)
        await self._publish(entity,packets)
        return True

    def _selection(self,player):
        if not self._active or not self._live(player):return ()
        candidates=[]
        for (instance,cx,cz),ids in self._cells.items():
            if instance is player.instance and self.server.instances.get(instance.name) is instance and player.has_chunk(cx,cz):
                candidates.extend(self._entities[identity] for identity in ids)
        x,y,z=player.position
        candidates.sort(key=lambda e:((e.position[0]-x)**2+(e.position[1]-y)**2+(e.position[2]-z)**2,e.entity_id))
        return tuple(candidates[:self.max_visible])

    async def _sync(self,player,viewer):
        chosen={e.entity_id:e for e in self._selection(player)}
        batch=[]
        pending_removals=[]
        remove_ids=[]
        for identity,seen in tuple(viewer.seen.items()):
            if identity not in chosen or seen.uncertain:
                entity = seen.entity
                if (not seen.uncertain and entity._removal_reason=='killed' and
                    player.instance is entity.instance and player.has_chunk(*self._cell(entity)[1:])):
                    # LivingEntity.tickDeath broadcasts event 60 before removing
                    # the body. Serialize both frames under this viewer's lock.
                    seen.uncertain = True
                    batch.append(EntityStatus(identity,60))
                else:
                    seen.uncertain = True
                remove_ids.append(identity)
                pending_removals.append((identity,seen))
        if remove_ids:
            batch.append(RemoveEntities(tuple(remove_ids)))
        removed_set=set(remove_ids)

        commits=[]
        for entity in chosen.values():
            if self._viewers.get(player) is not viewer:return
            if not self._eligible(player,entity):continue
            revision,position,rotation,health=entity._revision,entity.position,entity.rotation,entity.health
            velocity,grounded=entity.velocity,entity.on_ground
            kind=entity.kind
            metadata_state=(health,kind) if kind.baby_key>=0 else health
            providers=getattr(self,'_equipment_providers',None)
            loadout=None if providers is None else providers.get(kind.name)
            equipment=fields=defaults=()
            if loadout is not None:
                provider,pose,defaults=loadout
                equipment=provider(entity)
                if pose is not None:
                    fields=pose(entity)
                    if type(fields) is not tuple or len(fields)>16:raise ValueError('bounded equipment metadata required')
            seen=None if entity.entity_id in removed_set else viewer.seen.get(entity.entity_id)
            old=seen.health if seen is not None else None
            old_health=old.health if isinstance(old,_Equipped) else old
            old_equipment=old.equipment if isinstance(old,_Equipped) else ()
            old_fields=old.fields if isinstance(old,_Equipped) else ()
            if seen is not None and seen.revision==revision and old_equipment==equipment and old_fields==fields:continue
            if seen is None:
                seen=viewer.seen[entity.entity_id]=_Seen(entity)
                yaw,pitch=map(angle_byte,rotation)
                batch.append(SpawnEntity(entity.entity_id,entity.uuid,entity.kind.id,*position,yaw,pitch,velocity))
                vehicles=getattr(self.server,'_vehicles',None)
                if vehicles is not None and (riders:=vehicles._living_riders.get(entity)):
                    from ..protocol.packets.protocol_extra import SetPassengers
                    batch.append(SetPassengers(entity.entity_id,tuple(p.entity_id for p in riders)))
                batch.append(EntityAttributes(entity.entity_id,((self._data['attributes']['generic.max_health'],entity.max_health,()),)))
            elif (seen.position,seen.rotation,seen.velocity,seen.grounded)!=(position,rotation,velocity,grounded):
                seen.uncertain=True
                batch.append(EntityPositionSync(entity.entity_id,*position,*rotation,grounded,*velocity))
                if angle_byte(seen.rotation[0])!=angle_byte(rotation[0]):
                    batch.append(EntityHeadLook(entity.entity_id,angle_byte(rotation[0])))
            metadata_changed=old_health!=metadata_state or old_fields!=fields
            if metadata_changed:
                published_fields=fields if loadout is not None or not isinstance(old,_Equipped) else old.defaults
                seen.uncertain=True
                batch.append(self._metadata(entity,health,kind,published_fields))
            if old_equipment!=equipment:
                entries=tuple(sorted((dict.fromkeys(slot for slot,_ in old_equipment) | dict(equipment)).items()))
                seen.uncertain=True
                batch.append(EntityEquipment(entity.entity_id,entries))
            if health==0:
                seen.uncertain=True
                batch.append(EntityStatus(entity.entity_id,self._data['death_status']))
            commits.append((entity.entity_id,seen,revision,position,rotation,velocity,grounded,metadata_changed,old_equipment!=equipment,equipment,fields,defaults,metadata_state))

        if not batch:
            return
        if not await self._send_batch(player,batch):
            return
        if self._viewers.get(player) is not viewer:
            return
        for identity,seen in pending_removals:
            if viewer.seen.get(identity) is seen:
                viewer.seen.pop(identity,None)
        for identity,seen,revision,position,rotation,velocity,grounded,meta_ch,eq_ch,equipment,fields,defaults,metadata_state in commits:
            viewer.seen[identity]=seen
            seen.revision=revision;seen.position=position;seen.rotation=rotation;seen.uncertain=False
            seen.velocity,seen.grounded=velocity,grounded
            if meta_ch or eq_ch:
                seen.health=_Equipped(metadata_state,equipment,fields,defaults) if equipment or fields else metadata_state

    async def _refresh_viewer(self,player):
        viewer=self._viewers.get(player)
        if viewer is None:
            if not self._selection(player):return
            viewer=self._viewers[player]=_Viewer()
        async with viewer.lock:
            if self._viewers.get(player) is not viewer:return
            try:await self._sync(player,viewer)
            except asyncio.CancelledError:
                for seen in viewer.seen.values():seen.uncertain=True
                raise
            if not self._live(player):viewer.seen.clear()
            if not viewer.seen and self._viewers.get(player) is viewer:self._viewers.pop(player,None)

    async def refresh(self,*,instance=None):
        # create() can collect contacts before an event loop is running.
        nether=self._nether_portals
        if nether is not None and nether._living_pending and nether._worker is None:
            nether._schedule()
        portals=self._end_portals
        arrival=None
        if portals is not None and portals._living_pending:
            if await portals.flush_living(instance) and instance is not None:
                arrival=portals.end if instance is portals.overworld else portals.overworld
        gateways=getattr(self.server,'_gateway_contacts',None)
        if gateways is not None and gateways._pending:
            await gateways.flush(self,instance)
        players=set(self._viewers)
        if self.server is not None:
            worlds=tuple(self.server.instances.values()) if instance is None else (instance,)
            for world in worlds:players.update(world.players)
            if arrival is not None:players.update(arrival.players)
        selected=[p for p in players if instance is None or p.instance is instance or p.instance is arrival or any(
            s.entity.instance is instance for s in self._viewers.get(p,_EMPTY_VIEWER).seen.values())]
        for start in range(0,len(selected),16):
            await asyncio.gather(*(self._refresh_viewer(p) for p in selected[start:start+16]))
        if self._motion is not None:
            for driver in self._motion._drivers.values():driver._ensure_worker()

    async def _publish(self,entity,packets,*,exclude=None):
        players=tuple(player for player in self._viewers if player is not exclude) if exclude is not None else tuple(self._viewers)
        async def publish(player):
            viewer=self._viewers.get(player)
            if viewer is None:return
            async with viewer.lock:
                if self._viewers.get(player) is not viewer or not self.visible_to(player,entity):return
                for packet in packets() if callable(packets) else packets:
                    if not self.visible_to(player,entity) or not await self._send(player,packet):return
        for start in range(0,len(players),16):await asyncio.gather(*(publish(p) for p in players[start:start+16]))

    @staticmethod
    def _amount(amount):
        if not math.isfinite(amount) or not 0<=amount<=1000000:raise ValueError('amount must be finite, 0..1000000')
        return amount

    def observe_damage_commits(self,callback,*,include_direct=False):
        entry=(callback,True) if include_direct else callback
        self._damage_observers.append(entry)
        def remove():
            if entry in self._damage_observers:self._damage_observers.remove(entry)
            if not self._damage_observers:self._damage_observers.clear()
        return remove

    def observe_removals(self,callback):
        self._removal_observers.append(callback)
        def remove():
            if callback in self._removal_observers:self._removal_observers.remove(callback)
            if not self._removal_observers:self._removal_observers.clear()
        return remove

    async def damage(self,entity,amount,*,attacker=None,direct=None,position=None,damage_type='minecraft:generic',bypass_immunity=False,guard=None,on_commit=None,before_health_change=None):
        from .damage_sources import valid_damage_source
        self._amount(amount)
        if not self.contains(entity) or entity.dead or entity._busy or not amount:return False
        if attacker is not None and not valid_damage_source(attacker,self.server,entity.instance):return False
        if position is not None and (len(position)!=3 or not all(math.isfinite(v) for v in position)):raise ValueError('finite source position required')
        kind=self.server.registries.index_of('minecraft:damage_type',damage_type)
        revision=entity._revision;entity._busy=True
        try:
            if self.server.events.has(EntityDamageEvent):
                event=await self.server.events.emit(EntityDamageEvent(entity,amount,damage_type,attacker))
                if event.cancelled:return False
                amount=self._amount(event.amount)
            if not self.contains(entity) or entity.dead or entity._revision!=revision or not amount:return False
            if attacker is not None and not valid_damage_source(attacker,self.server,entity.instance):return False
            if guard is not None and not guard():return False
            now=self.clock();applied=amount
            if not bypass_immunity and now<entity._immune_until:applied=max(0.,amount-entity._last_damage)
            if not applied:return False
            if self.auto_tick and applied>=entity.health:asyncio.get_running_loop()
            # Accepted impact effects must be visible to lethal-hit loot observers.
            if before_health_change is not None:before_health_change()
            if bypass_immunity or now>=entity._immune_until:entity._immune_until=now+self.hurt_interval
            entity._last_damage=amount;entity._health=max(0.,entity.health-applied);entity._revision+=1
            for observer in tuple(self._damage_observers):
                try:
                    if isinstance(observer,tuple):observer[0](entity,attacker,applied,direct if direct is not None else attacker)
                    else:observer(entity,attacker,applied)
                except Exception:
                    from ..log import get_logger
                    get_logger('entities').exception('Damage commit observer failed')
            if on_commit is not None:
                try:on_commit()
                except Exception:
                    from ..log import get_logger
                    get_logger('entities').exception('Damage commit callback failed')
            if entity.dead:
                self._deadlines[entity]=now+self.death_delay;self._wake.set();self._ensure_worker()
                if self.server.events.has(EntityDeathEvent):await self.server.events.emit(EntityDeathEvent(entity,damage_type,attacker))
            if not self.contains(entity):return True
            cause=attacker.entity_id+1 if attacker is not None else 0
            direct_id=direct.entity_id+1 if direct is not None else cause
            hurt_yaw=0.
            src_pos=position if position is not None else (getattr(direct,'position',None) or getattr(attacker,'position',None))
            if src_pos is not None:
                dx=src_pos[0]-entity.position[0];dz=src_pos[2]-entity.position[2]
                if dx*dx+dz*dz>=1e-8:
                    hurt_yaw=float((math.degrees(math.atan2(dz,dx))-entity.rotation[0])%360.)
            await self._publish(entity,(DamageEvent(entity.entity_id,kind,cause,direct_id,position),HurtAnimation(entity.entity_id,hurt_yaw)))
            await self.refresh(instance=entity.instance);return True
        finally:entity._busy=False

    async def heal(self,entity,amount):
        self._amount(amount)
        if not self.contains(entity) or entity.dead or not amount:return False
        value=min(entity.max_health,entity.health+amount)
        if value==entity.health:return False
        entity._health=value;entity._revision+=1
        await self.refresh(instance=entity.instance);return True

    async def tick(self):
        now=self.clock();worlds=set()
        for entity,deadline in tuple(self._deadlines.items()):
            if deadline<=now:self._retire(entity,'killed');worlds.add(entity.instance)
        for instance in worlds:await self.refresh(instance=instance)
        return len(worlds)

    def _ensure_worker(self):
        if self._active and self.auto_tick and self._deadlines and self._worker is None:
            self._worker=asyncio.create_task(self._run(),name='entity-death-deadlines')

    async def _run(self):
        try:
            while self._active and self._deadlines and self.auto_tick:
                self._wake.clear();await self.tick()
                if not self._deadlines:break
                delay=max(0.,min(self._deadlines.values())-self.clock())
                try:await asyncio.wait_for(self._wake.wait(),delay)
                except asyncio.TimeoutError:pass
        except Exception as exc:
            from ..log import get_logger
            self.worker_error=str(exc);self.auto_tick=False
            get_logger('entities').exception('Entity deadline worker stopped')
        finally:self._worker=None

    async def on_view(self,event):await self._refresh_viewer(event.player)
    async def on_position(self,event):
        viewer=self._viewers.get(event.player)
        if viewer is not None and len(viewer.seen)>=self.max_visible:await self._refresh_viewer(event.player)
    def on_leave(self,event):self._viewers.pop(event.player,None)
    async def on_world_reset(self,event):
        # Respawn has already discarded these client entities. Do not send old
        # removes into the new world or keep an old ACK-visible record.
        self._viewers.pop(event.player,None)

    async def close(self):
        self._active=False;self._wake.set();self._unwatch()
        reentrant=self._sending.get(asyncio.current_task())
        worker=self._worker
        if worker is not None and worker is not asyncio.current_task() and reentrant is None:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
            if self._worker is worker:self._worker=None
        gateways=getattr(self.server,'_gateway_contacts',None)
        for entity in self._entities.values():
            if gateways is not None:gateways.forget(entity)
            entity._removal_reason='discarded'
        self._entities.clear();self._cells.clear();self._deadlines.clear()
        if reentrant is not None:
            self._viewers.pop(reentrant,None);await reentrant.connection.close()
        await self.refresh();self._viewers.clear()


class _EmptyViewer:
    seen={}


_EMPTY_VIEWER=_EmptyViewer()
