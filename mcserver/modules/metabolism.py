"""Optional exhaustion, hunger and natural healing; no idle tick loop."""
from dataclasses import dataclass
import json
import math
from pathlib import Path

from ..deadlines import DeadlineQueue
from ..events import (PlayerJoinEvent,PlayerLeaveEvent,PlayerPositionEvent,PlayerFlightEvent,
    PacketReceiveEvent,PlayerVitalsEvent,PlayerConsumedEvent,PlayerDeathEvent,
    PlayerWorldResetEvent,PlayerRespawnedEvent,PlayerSprintEvent,GameRulesChangedEvent)
from ..gamerules import world_game_rule
from ..protocol.state import State
from ..protocol.packets.gameplay import PlayerAction,PlayerInput


@dataclass(slots=True,eq=False)
class _Nutrition:
    lease:object
    position:tuple
    ground:bool
    born:float
    anchor:float
    layers:tuple=()
    exhaustion:float=0.
    sprinting:bool=False
    flying:bool=False
    phase:object=None
    timer:int=0
    tick:int=0
    drain:float=math.inf
    peace_food:float=math.inf
    peace_restore:float=math.inf


class MetabolismModule:
    """Native food budgets and intervals, with bounded per-player deadlines.

    The local 20 Hz time grid is arithmetic, not a running server tick. Hunger
    integrates only the portions of effect layers that were actually active.
    Late callbacks process one health/food step and resume; they never burst
    damage or healing to catch up a stalled event loop.
    """
    def __init__(self,vitals,*,effects=None,max_players=1024,natural_regeneration=True,
                 track_movement=True,auto_tick=True):
        if type(max_players) is not int or not 1<=max_players<=4096:raise ValueError('max_players must be 1..4096')
        self.vitals,self.effects=vitals,effects
        self.natural_regeneration=bool(natural_regeneration);self.track_movement=bool(track_movement)
        self.queue=DeadlineQueue(self._tick,capacity=max_players,auto=auto_tick,clock=vitals.clock)
        self._states={};self._active=False;self._context=None;self.server=None;self.data=None
        self.limit_hits=0

    def setup(self,context):
        parent=self.vitals._context
        if self._active or not self.vitals._active or parent is None or parent.server is not context.server:
            raise ValueError('install vitality provider first')
        if self.effects is not None and (not self.effects._active or self.effects.vitals is not self.vitals):
            raise ValueError('install matching effect policy first')
        if getattr(self.vitals,'_metabolism',None) is not None:raise ValueError('vitality provider already has metabolism')
        if not self.queue.active:raise ValueError('create a new closed metabolic policy instance')
        self.data=json.loads((Path(__file__).parents[1]/'data/metabolism.json').read_text(encoding='utf-8'))
        self._context=context;self.server=context.server;self._active=True;self.vitals._metabolism=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.vitals.observe_damage_commits(self.on_damage))
        if self.effects is not None:
            context.add_cleanup(self.effects._context.add_async_cleanup(context.aclose))
            context.add_cleanup(self.effects.observe_commits(self.on_effects))
        context.on(PlayerJoinEvent,self.on_join,priority=10)
        context.on(PlayerLeaveEvent,lambda event:self._drop(event.player))
        context.on(PlayerVitalsEvent,self.on_vitals)
        context.on(PlayerConsumedEvent,self.on_vitals)
        context.on(PlayerRespawnedEvent,self.on_vitals)
        context.on(GameRulesChangedEvent,self.on_rules)
        for kind in (PlayerDeathEvent,PlayerWorldResetEvent):
            context.on(kind,lambda event:self._drop(event.player),priority=-50)
        if self.track_movement:
            context.on(PlayerPositionEvent,self.on_position)
            context.on(PlayerFlightEvent,self.on_flight)
            context.on(PacketReceiveEvent,self.on_input,priority=-65)
            context.on(PlayerSprintEvent,self.on_sprint,priority=-65)

    def _clear(self):
        if getattr(self.vitals,'_metabolism',None) is self:del self.vitals._metabolism
        self._active=False;self.server=None

    def _live(self,player):return self._active and player.game_mode in (0,2) and self.vitals.can_act(player)

    def _ensure(self,player):
        if not self._live(player):self._drop(player);return None
        state=self._states.get(player)
        if state is None:
            try:lease=self.queue.reserve(player)
            except MemoryError:self.limit_hits+=1;return None
            now=self.vitals.clock()
            layers=self.effects.hunger_layers(player) if self.effects is not None else ()
            state=self._states[player]=_Nutrition(lease,player.position,player.on_ground,now,now,layers)
        return state

    def _drop(self,player):
        state=self._states.pop(player,None)
        if state is not None:state.lease.abort()
        self.queue.discard(player)

    def _elapsed_ticks(self,state,now):return max(0,math.floor((now-state.born)*20+1e-7))
    def _next_tick(self,state,now):return state.born+(self._elapsed_ticks(state,now)+1)*.05

    def _touch(self,state,now):
        start=state.anchor
        for rate,end in state.layers:
            if end<=start:continue
            stop=min(now,end)
            if stop>start:state.exhaustion=min(40.,state.exhaustion+rate*(stop-start));start=stop
            if start>=now:break
        state.anchor=now

    def _crossing(self,state,now):
        if state.exhaustion>4.:return self._next_tick(state,now)
        start=now;needed=4.-state.exhaustion
        for rate,end in state.layers:
            if end<=start:continue
            if rate*(end-start)>needed:
                return self._next_tick(state,start+needed/rate)
            needed-=rate*(end-start);start=end
        return math.inf

    def _regenerates(self, player):
        return world_game_rule(player.instance, 'natural_health_regeneration', self.natural_regeneration)

    def _phase(self,player,health):
        if health.food==0 and self.vitals.difficulty!=0:return 'starve'
        if self._regenerates(player) and health.health<health.max_health:
            if health.food==20 and health.saturation>0:return 'fast'
            if health.food>=18:return 'slow'
        return None

    def _can_starve(self,health):
        if health.invulnerable:return False
        return health.health>(10. if self.vitals.difficulty==1 else 1. if self.vitals.difficulty==2 else 0.)

    def _reconcile(self,player,state,now):
        if self._states.get(player) is not state or not self._live(player):self._drop(player);return
        self._touch(state,now);health=self.vitals.get(player)
        tick=self._elapsed_ticks(state,now)
        if state.phase is not None:state.timer+=max(0,tick-state.tick)
        state.tick=tick;phase=self._phase(player,health)
        if phase is None:state.timer=0
        state.phase=phase;due=math.inf
        if phase is not None:
            period=10 if phase=='fast' else 80
            if phase=='starve' and not self._can_starve(health):state.timer%=period
            else:due=state.born+(tick+max(1,period-state.timer))*.05
        if state.exhaustion>4.:
            if not math.isfinite(state.drain):state.drain=self._next_tick(state,now)
        else:state.drain=self._crossing(state,now)
        peaceful=self.vitals.difficulty==0 and self._regenerates(player)
        if peaceful and health.food<20:
            if not math.isfinite(state.peace_food):state.peace_food=now+.5
        else:state.peace_food=math.inf
        if peaceful and (health.health<health.max_health or health.saturation<20):
            if not math.isfinite(state.peace_restore):state.peace_restore=now+1.
        else:state.peace_restore=math.inf
        due=min(due,state.drain,state.peace_food,state.peace_restore)
        existing=self.queue.pending.get(player)
        if math.isfinite(due):
            if existing is None or existing[0]!=due:self.queue.set(player,due)
        else:self.queue.discard(player)

    def exhaustion(self,player):
        """Current budget, materializing elapsed hunger without a polling job."""
        state=self._ensure(player)
        if state is None:return 0.
        self._touch(state,self.vitals.clock());return state.exhaustion

    def set_exhaustion(self,player,value):
        if not math.isfinite(value) or not 0<=value<=40:raise ValueError('exhaustion must be finite, 0..40')
        state=self._ensure(player)
        if state is None:return False
        now=self.vitals.clock();self._touch(state,now);state.exhaustion=float(value)
        self._reconcile(player,state,now);return True

    def exhaust(self,player,amount,*,reason='custom'):
        """Synchronous budget commit, suitable for mining/attack commit hooks."""
        if not math.isfinite(amount) or amount<0:raise ValueError('nonnegative finite exhaustion required')
        state=self._ensure(player)
        if state is None:return False
        now=self.vitals.clock();self._touch(state,now);state.exhaustion=min(40.,state.exhaustion+amount)
        self._reconcile(player,state,now);return True

    def on_damage(self,player,kind,attacker,amount):
        cost=self.data['damage_exhaustion'].get(kind,0.) if amount>0 else 0.
        if cost:self.exhaust(player,cost,reason='damage')
        else:self.on_vitals_player(player)

    def on_effects(self,player):
        state=self._ensure(player)
        if state is None:return
        now=self.vitals.clock();self._touch(state,now)
        state.layers=self.effects.hunger_layers(player);self._reconcile(player,state,now)

    def on_vitals_player(self,player):
        state=self._ensure(player)
        if state is not None:self._reconcile(player,state,self.vitals.clock())

    def on_vitals(self,event):self.on_vitals_player(event.player)

    def on_rules(self,event):
        if 'natural_health_regeneration' in event.names:
            for player in event.instance.players:
                self.on_vitals_player(player)

    async def on_join(self,event):
        if self._live(event.player) and self._ensure(event.player) is None:
            await event.player.disconnect('Metabolic session limit reached')
        else:self.on_vitals_player(event.player)

    def on_flight(self,event):
        state=self._ensure(event.player)
        if state is not None:state.flying=bool(event.flying)

    def on_input(self,event):
        if event.cancelled or event.connection.state is not State.PLAY or not event.connection.play_joined:return
        packet=event.packet
        if not isinstance(packet,(PlayerAction,PlayerInput)):return
        player=event.connection.play.player;state=self._ensure(player)
        if state is None:return
        if isinstance(packet,PlayerAction) and packet.entity_id==player.entity_id and packet.action in (PlayerAction.START_SPRINTING,PlayerAction.STOP_SPRINTING):
            state.sprinting=packet.action==PlayerAction.START_SPRINTING

    def on_sprint(self,event):
        if event.guard is not None and not event.guard():return
        state=self._ensure(event.player)
        if state is not None:state.sprinting=bool(event.sprinting)

    def _water(self,player,position):
        x,y,z=(math.floor(v) for v in position);encoder=player.instance.encoder
        if not encoder.min_y<=y<encoder.min_y+encoder.height:return False
        state=player.instance.get_block(x,y,z)
        low,high=self.data['fluid_ranges']['water']
        if low<=state<=high:return True
        # Other water-bearing states are supplied by the existing compact flags.
        from ..game_data import game_data
        data=game_data();low,high=self.data['fluid_ranges']['lava']
        return data.fluid(state) and not low<=state<=high

    def on_position(self,event):
        player=event.player;state=self._ensure(player)
        if state is None:return
        old,ground=state.position,state.ground;position=player.position
        combat=getattr(self.vitals,'_combat',None)
        fighter=combat._fighters.get(player) if combat is not None else None
        if fighter is not None:state.sprinting=fighter.sprinting
        state.position,state.ground=position,player.on_ground
        if event.teleported or state.flying or position==old:return
        dx,dy,dz=(b-a for a,b in zip(old,position));cost=0.
        if self._water(player,position):
            distance=math.sqrt(dx*dx+dy*dy+dz*dz) if self._water(player,(position[0],position[1]+1.62,position[2])) else math.hypot(dx,dz)
            cost=math.floor(distance*100+.5)*.01*.01
        else:
            if state.sprinting and player.on_ground:cost=math.floor(math.hypot(dx,dz)*100+.5)*.01*.1
            if ground and not player.on_ground and dy>0:cost+=.2 if state.sprinting else .05
        if cost:self.exhaust(player,cost,reason='movement')

    async def _tick(self,player):
        state=self._states.get(player)
        if state is None:return
        if not self._live(player):self._drop(player);return
        now=self.vitals.clock();self._touch(state,now);health=self.vitals.get(player)
        guard=lambda:self._active and self._states.get(player) is state and self._live(player)
        if state.drain<=now:
            state.drain=math.inf
            if state.exhaustion>4.:
                state.exhaustion=max(0.,state.exhaustion-4.)
                food=health.food;saturation=health.saturation
                if saturation>0:saturation=max(0.,saturation-1.)
                elif self.vitals.difficulty!=0:food=max(0,food-1)
                await self.vitals.set_food(player,food,saturation)
                if not guard():return
        tick=self._elapsed_ticks(state,now)
        if state.phase is not None:state.timer+=max(0,tick-state.tick)
        state.tick=tick;phase=self._phase(player,health)
        period=10 if phase=='fast' else 80
        if phase is not None and state.timer>=period:
            state.timer=0;state.phase=phase
            if phase=='starve':
                if self._can_starve(health):
                    await self.vitals.damage(player,1.,damage_type='minecraft:starve',
                        guard=lambda:guard() and self._phase(player,health)=='starve' and self._can_starve(health))
            else:
                cost=min(health.saturation,6.) if phase=='fast' else 6.
                try:await self.vitals.heal(player,cost/6. if phase=='fast' else 1.,guard=lambda:guard() and self._phase(player,health)==phase)
                finally:
                    if guard():self.exhaust(player,cost,reason='regeneration')
            if not guard():return
        if state.peace_food<=now:
            state.peace_food=math.inf
            if self.vitals.difficulty==0 and self._regenerates(player):
                await self.vitals.set_food(player,min(20,health.food+1),health.saturation)
                if not guard():return
        if state.peace_restore<=now:
            state.peace_restore=math.inf
            if self.vitals.difficulty==0 and self._regenerates(player):
                await self.vitals.heal(player,1.,guard=lambda:guard() and self._regenerates(player))
                if not guard():return
                if not self._regenerates(player):
                    self._reconcile(player,state,self.vitals.clock());return
                # At low food native peaceful restoration is still independent
                # of food, so commit this value without set_food's public clamp.
                saturation=min(20.,health.saturation+1.)
                if saturation!=health.saturation:
                    health.saturation=saturation;health.revision+=1;await self.vitals._health(player,health)
                    if not guard():return
        self._reconcile(player,state,self.vitals.clock())

    async def close(self):
        self._active=False
        for player in tuple(self._states):self._drop(player)
        await self.queue.close()
