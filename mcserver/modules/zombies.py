"""Optional bounded zombie pursuit/melee policy over explicit living entities."""
import asyncio
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time

from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,PlayerViewEvent,
    PlayerWorldResetEvent,PlayerVitalsEvent,EntityDeathEvent)
from ..world.navigation import GroundSearch
from .block_rules import BlockInteractionRules,_Context,PlanRejected
from .combat import PlayerCombatModule,equipment_armor
from .damage_sources import scaled_mob_damage

_ACTION=ContextVar('zombie_action',default=None)


@dataclass(slots=True)
class _Brain:
    target: object = None
    search: object = None
    path: tuple = ()
    index: int = 0
    destination: tuple = ()
    replan_at: float = 0.
    attack_at: float = 0.


class ZombieModule:
    """Explicitly track adult zombies; no natural spawning or global world tick.

    Bounded application navigation, not the entire native goal/pathfinder engine.
    One brain worker and the existing physics worker run only with nearby eligible
    survival/adventure players. Source/health callbacks may veto an attack.
    """
    def __init__(self,motion,vitals,*,equipment=None,max_entities=64,max_nodes=128,
                 max_brains=16,work_ms=5.,auto_tick=True,interval=.05):
        for name,value,lo,hi in (('max_entities',max_entities,1,256),('max_nodes',max_nodes,8,512),('max_brains',max_brains,1,64)):
            if type(value) is not int or not lo<=value<=hi:raise ValueError(name+' outside limits')
        if not math.isfinite(work_ms) or not .1<=work_ms<=50:raise ValueError('invalid work_ms')
        if not math.isfinite(interval) or not .05<=interval<=1:raise ValueError('invalid interval')
        self.motion,self.entities,self.vitals=motion,motion.entities,vitals
        self.equipment=equipment;self.max_entities,self.max_nodes,self.max_brains=max_entities,max_nodes,max_brains
        self.work_ms,self.auto_tick,self.interval=work_ms,bool(auto_tick),interval
        self._brains={};self._order=deque();self._worker=None;self._ticking=False
        self._active=False;self._context=None;self.worker_error=None;self.data=None;self._rules=None

    def setup(self,context):
        if self._active or not self.motion._active or self.motion._context.server is not context.server or not self.vitals._active or self.vitals.server is not context.server:
            raise ValueError('install matching physics and vitals providers first')
        if 'zombie' in self.motion._drivers:raise ValueError('physics already has a zombie driver')
        self.data=json.loads((Path(__file__).parents[1]/'data/zombie.json').read_text(encoding='utf-8'))
        if self.data['protocol']!=775 or self.data['minecraft']!='26.1':raise ValueError('wrong zombie metadata version')
        self._rules=BlockInteractionRules();self._active=True;self._context=context
        self._remove_driver=self.motion.provide_driver('zombie',self)
        self.entities._zombies=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        for parent in (self.motion._context,self.vitals._context):context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_damage_commits(self.on_hit))
        for event in (PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,PlayerViewEvent,PlayerWorldResetEvent,PlayerVitalsEvent):
            context.on(event,self.on_player)
        context.on(EntityDeathEvent,lambda event:self.forget(event.entity))

    def _clear(self):
        self._active=False
        self._remove_driver()
        if getattr(self.entities,'_zombies',None) is self:self.entities._zombies=None

    def track(self,entity):
        if not self._active or not self.entities.contains(entity) or entity.dead or entity.kind.name!='zombie':raise ValueError('active adult zombie required')
        if entity in self._brains:return False
        if len(self._brains)>=self.max_entities:raise MemoryError('zombie brain budget reached')
        if not self.motion.tracked(entity):self.motion.track(entity,gravity=self.data['gravity'])
        self._brains[entity]=_Brain();self._order.append(entity);self._ensure_worker();return True

    def forget(self,entity):
        if self._brains.pop(entity,None) is None:return False
        self._order.remove(entity)
        if not self._brains:self._brains.clear();self._order=deque()
        return True

    def _eligible(self,entity,player):
        return (self._active and self.vitals.difficulty!=0 and self.entities.contains(entity) and not entity.dead
            and self.motion.tracked(entity) and player.instance is entity.instance and player.game_mode in (0,2)
            and self.vitals.can_act(player) and player.can_interact and self.entities.visible_to(player,entity)
            and sum((a-b)**2 for a,b in zip(player.position,entity.position))<=self.data['follow_range']**2)

    def _sight(self,entity,player):
        eye=entity.kind.eye_height if entity.baby else self.data['eye_height']
        origin=(entity.position[0],entity.position[1]+eye,entity.position[2])
        point=(player.position[0],player.position[1]+1.62,player.position[2])
        delta=tuple(b-a for a,b in zip(origin,point));length=math.sqrt(sum(v*v for v in delta))
        if length<1e-8:return True
        try:hit=self._rules._ray(_Context(entity.instance),origin,tuple(v/length for v in delta),length,False,player.has_chunk)
        except PlanRejected:return False
        return hit is None or hit[0]>=length-1e-7

    def _target(self,entity,brain):
        if brain.target is not None and self._eligible(entity,brain.target):return brain.target
        best=None;distance=math.inf
        for player in entity.instance.players:
            if not self._eligible(entity,player):continue
            squared=sum((a-b)**2 for a,b in zip(player.position,entity.position))
            if squared<distance and self._sight(entity,player):best,distance=player,squared
        brain.target=best;brain.search=None;brain.path=();brain.index=0;return best

    def _near(self,entity,player):
        # Native unarmed Mob attack box: horizontal inflate only, vertical
        # overlap, reach initialized as sqrt(double(float32(2.04)))-float32(.6).
        reach=math.sqrt(2.0399999618530273)-.6000000238418579
        x,y,z=entity.position;px,py,pz=player.position
        return (abs(x-px)<entity.width/2+.3+reach and abs(z-pz)<entity.width/2+.3+reach
                and y<py+1.8 and y+entity.height>py)

    def on_hit(self,entity,attacker,amount):
        brain=self._brains.get(entity)
        if brain is not None and attacker is not None and self._eligible(entity,attacker):
            brain.target=attacker;brain.search=None;brain.path=();brain.replan_at=0.;self._ensure_worker()

    def on_player(self,event):
        for entity,brain in self._brains.items():
            if brain.target is event.player and (isinstance(event,PlayerLeaveEvent) or not self._eligible(entity,event.player)):
                brain.target=None;brain.search=None;brain.path=();brain.destination=()
        if not isinstance(event,PlayerLeaveEvent):self._ensure_worker(event.player)

    async def attack(self,entity,player):
        brain=self._brains.get(entity)
        if brain is None or not self._eligible(entity,player) or not self._near(entity,player) or not self._sight(entity,player):return False
        now=self.vitals.clock()
        if now<brain.attack_at:return False
        equipment=tuple(self.equipment(player)) if self.equipment is not None else (None,)*6
        if len(equipment)!=6:raise ValueError('equipment must contain six slots')
        base=self.data['attack_damage'];difficulty=self.vitals.difficulty
        amount=scaled_mob_damage(base,difficulty)
        raw_amount=amount
        armor_owner=getattr(self.vitals,'_armor_service',None)
        if armor_owner is None:amount=PlayerCombatModule.reduce_armor(amount,*equipment_armor(equipment))
        def guard():
            return (self._brains.get(entity) is brain and self._eligible(entity,player) and self._near(entity,player)
                and self._sight(entity,player) and self.vitals.difficulty==difficulty
                and getattr(self.vitals,'_armor_service',None) is armor_owner
                and (self.equipment is None or tuple(self.equipment(player))==equipment))
        # A committed hit consumes cooldown even if later network publication
        # is cancelled. Vetoed or stale source plans do not consume it.
        token=_ACTION.set(self)
        try:
            return await self.vitals.damage(player,amount,damage_type='minecraft:mob_attack',attacker=entity,
                blocking_amount=raw_amount,guard=guard,on_commit=lambda:setattr(brain,'attack_at',now+1.),
                on_block=lambda:setattr(brain,'attack_at',now+1.))
        finally:_ACTION.reset(token)

    def _obstacle_ahead(self,entity,dx,dz,distance):
        if self._rules is None or distance<1e-6:return False
        inst=entity.instance;e=inst.encoder;step_d=entity.width*.5+.45
        nx=math.floor(entity.position[0]+dx/distance*step_d)
        ny=math.floor(entity.position[1])
        nz=math.floor(entity.position[2]+dz/distance*step_d)
        if not (abs(nx)<30_000_000 and abs(nz)<30_000_000 and e.min_y<=ny<e.min_y+e.height-1):return False
        front=inst.get_block(nx,ny,nz)
        if not any(self._rules.data.boxes(front)):return False
        above=inst.get_block(nx,ny+1,nz)
        return not any(self._rules.data.boxes(above))

    def drive(self,entity):
        brain=self._brains.get(entity)
        if brain is None or brain.target is None or not self._eligible(entity,brain.target):return
        if self._near(entity,brain.target) and self._sight(entity,brain.target):
            dx=brain.target.position[0]-entity.position[0]
            dz=brain.target.position[2]-entity.position[2]
            if math.hypot(dx,dz)>=1e-8:
                yaw=math.degrees(math.atan2(-dx,dz));old=entity.rotation[0]
                yaw=old+max(-90.,min(90.,(yaw-old+180)%360-180))
                if entity.rotation!=(yaw,0.):entity._rotation=(yaw,0.);entity._revision+=1
            return
        while brain.index<len(brain.path):
            target=brain.path[brain.index];dx,dy,dz=(a-b for a,b in zip(target,entity.position))
            if math.hypot(dx,dz)>.25 or abs(dy)>.55:break
            brain.index+=1
        los=False
        if brain.index<len(brain.path):
            target=brain.path[brain.index];dx,dy,dz=(a-b for a,b in zip(target,entity.position))
        elif self._sight(entity,brain.target):
            dx,dy,dz=(a-b for a,b in zip(brain.target.position,entity.position))
            los=True
        else:
            return
        distance=math.hypot(dx,dz)
        if distance<1e-8:return
        yaw=math.degrees(math.atan2(-dx,dz));old=entity.rotation[0]
        yaw=old+max(-90.,min(90.,(yaw-old+180)%360-180))
        if entity.rotation!=(yaw,0.):entity._rotation=(yaw,0.);entity._revision+=1
        # Mob.setSpeed sets both speed and forward input. Ground travel uses
        # speed*.21600002/friction^3 and the .98 input damping in aiStep.
        speed=self.data['movement_speed']*(1.5 if entity.baby else 1.);solver=self.motion._bodies[entity].solver
        force=speed*.98*(speed*.21600002/max(.001,solver.friction**3) if entity.on_ground else .02)
        vx,vy,vz=entity.velocity
        # A path node is at the centre of its block. Approach within half
        # a block of the near face before jumping so the body clears the lip.
        jump_distance = 1.0 + entity.width * .5
        if entity.on_ground and ((dy>self.data['step_height'] and distance<=jump_distance) or (los and self._obstacle_ahead(entity,dx,dz,distance))):
            vy=self.data['jump_strength']
        entity._velocity=(max(-4.,min(4.,vx+dx/distance*force)),vy,max(-4.,min(4.,vz+dz/distance*force)))

    async def tick(self):
        if not self._active or self._ticking:return 0
        self._ticking=True;start=time.perf_counter();processed=0
        try:
            for _ in range(min(self.max_brains,len(self._order))):
                if processed and (time.perf_counter()-start)*1000>=self.work_ms:break
                entity=self._order.popleft();self._order.append(entity);brain=self._brains[entity]
                if not self.entities.contains(entity) or entity.dead or not self.motion.tracked(entity):self.forget(entity);continue
                processed+=1;player=self._target(entity,brain)
                if player is None:continue
                if self._near(entity,player) and self._sight(entity,player):
                    await self.attack(entity,player);continue
                now=self.vitals.clock();destination=tuple(math.floor(v) for v in player.position)
                if now>=brain.replan_at or destination!=brain.destination:
                    brain.search=GroundSearch(entity.instance,entity.position,player.position,entity.width,entity.height,limit=self.max_nodes)
                    brain.destination=destination;brain.replan_at=now+.35
                search=brain.search
                if search is not None:
                    for _ in range(64):
                        search.advance()
                        if search.done or (time.perf_counter()-start)*1000>=self.work_ms:break
                    if search.done:brain.path=search.path;brain.index=0;brain.search=None
                self.motion.wake(entity)
            return processed
        finally:self._ticking=False

    def _has_candidates(self):
        return any(self._eligible(entity,player) for entity in self._brains for player in entity.instance.players)

    def _ensure_worker(self,player=None):
        if self._active and self.auto_tick and self.worker_error is None and self._worker is None and (
            self._has_candidates() if player is None else any(self._eligible(entity,player) for entity in self._brains)):
            try:loop=asyncio.get_running_loop()
            except RuntimeError:return
            self._worker=loop.create_task(self._run(),name='zombie-brains');self._worker.add_done_callback(self._finished)

    def _finished(self,task):
        if self._worker is task:
            self._worker=None
            if task.cancelled() and self._active:self.worker_error='CancelledError: zombie worker cancelled'

    async def _run(self):
        try:
            while self._active and self.auto_tick and self._has_candidates():
                start=time.perf_counter();await self.tick()
                if self._active and self._has_candidates():await asyncio.sleep(max(0.,self.interval-(time.perf_counter()-start)))
        except asyncio.CancelledError:
            if self._active:self.worker_error='CancelledError: zombie worker cancelled'
            raise
        except Exception as error:
            self.worker_error=f'{type(error).__name__}: {error}'
            from ..log import get_logger
            get_logger('zombies').exception('Zombie policy stopped; use resume() after repair')
        finally:self._worker=None

    def resume(self):self.worker_error=None;self._ensure_worker()

    async def close(self):
        self._clear();worker=self._worker
        if worker is not None and worker is not asyncio.current_task() and _ACTION.get() is not self:
            worker.cancel();await asyncio.gather(worker,return_exceptions=True)
            if self._worker is worker:self._worker=None
        self._brains.clear();self._order=deque()
