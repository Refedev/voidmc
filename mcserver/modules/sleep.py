"""Optional bed use, sleep and in-memory respawn points."""
from dataclasses import dataclass
import math

from ..deadlines import DeadlineQueue
from ..events import (BlocksChangedEvent, GameRulesChangedEvent, InstanceTimeEvent, InventoryPacketEvent, PacketReceiveEvent,
    PlayerBedUseEvent, PlayerDeathEvent, PlayerFlagsEvent, PlayerJoinEvent, PlayerLeaveEvent,
    PlayerPositionEvent, PlayerRespawnEvent, PlayerVitalsEvent, PlayerWorldChangedEvent, PlayerWorldResetEvent)
from ..protocol.nbt import translated_component
from ..protocol.packets.entities import EntityAnimation, EntityMetadata
from ..protocol.packets.gameplay import BlockAck, PlayerAction, PlayerDigging, UseItem, UseItemOn
from ..protocol.packets.play import GameEvent, SystemChat
from ..protocol.packets.vitals import ActionBarText
from ..protocol.state import State
from ..gamerules import world_game_rule
from ..statistics import note_sleep
from ..world.sleep import above, look_at_bed, sleep_rules, sleepers_needed
from .block_interaction import broadcast_changes
from .vitals import _ACTIONS


@dataclass(frozen=True,slots=True)
class BedSpawn:
    instance: object
    position: tuple
    yaw: float


@dataclass(slots=True)
class _Sleeper:
    player: object
    instance: object
    bed: object
    occupied: tuple
    epoch: int
    deep_at: float
    health: float


class SleepModule:
    """One record per occupied bed and one lazy deadline per sleeping world."""

    def __init__(self,inventory,vitals,*,visibility=None,entities=None,sleeping_percent=100,
                 max_sleepers=128,max_spawn_points=1024,darkness=None,threatens=None,auto_tick=True):
        for value,name,lo,hi in ((sleeping_percent,'sleeping_percent',0,1000),
                                 (max_sleepers,'max_sleepers',1,4096),(max_spawn_points,'max_spawn_points',1,16384)):
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f'{name} must be {lo}..{hi}')
        if any(cb is not None and not callable(cb) for cb in (darkness,threatens)):
            raise ValueError('bed environment providers must be callable')
        self.inventory = getattr(inventory,'inventory_owner',inventory)
        self.vitals,self.visibility,self.entities = vitals,visibility,entities
        self.clock = vitals.clock
        self.sleeping_percent,self.max_sleepers,self.max_spawn_points = sleeping_percent,max_sleepers,max_spawn_points
        self.darkness,self.threatens = darkness,threatens
        self.queue = DeadlineQueue(self._step_world,capacity=max_sleepers+4,fanout=4,auto=auto_tick,clock=self.clock)
        self._sleepers,self._occupied,self._spawn_points,self._pending = {},{},{},set()
        self._active = False
        self.server = self._context = self._detach_blocks = None

    def setup(self,context):
        providers = (self.inventory,self.vitals,self.visibility,self.entities)
        parents = tuple(provider._context for provider in providers if provider is not None)
        if (self._context is not None or any(p is None or p._closed or p.server is not context.server for p in parents)
            or getattr(context.server,'_sleep_service',None) is not None):
            raise ValueError('install matching bed providers first and use one sleep module per server')
        self.rules = sleep_rules()
        self.pose_key,self.pose_type,self.sleep_pose,self.stand_pose = self.rules.data['pose']
        self.location_key,self.location_type = self.rules.data['location']
        self.monsters = frozenset(self.rules.data['monsters'])
        self._context,self.server,self._active = context,context.server,True
        self.server._sleep_service = self
        context.add_cleanup(self._clear_service)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self.server.observe_instance_removals(self._forget_world))
        if self.visibility is not None:
            context.add_cleanup(self.visibility.bind_pose_source(self._pose))
        for parent in parents:
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent,self._on_use,priority=-36)
        context.on(PacketReceiveEvent,self._on_packet,priority=-95)
        context.on(PlayerPositionEvent,self._on_position,priority=-60)
        context.on(PlayerDeathEvent,self._on_death,priority=-50)
        context.on(PlayerVitalsEvent,self._on_vitals)
        context.on(PlayerJoinEvent,self._on_population,priority=50)
        context.on(PlayerLeaveEvent,self._on_leave,priority=50)
        context.on(PlayerWorldChangedEvent,self._on_world_change,priority=50)
        context.on(PlayerWorldResetEvent,self._on_death,priority=-90)
        context.on(PlayerRespawnEvent,self._on_respawn,priority=100)
        context.on(InstanceTimeEvent,self._on_time)
        context.on(GameRulesChangedEvent,self._on_rules)

    def _clear_service(self):
        if getattr(self.server,'_sleep_service',None) is self:
            del self.server._sleep_service

    def _forget_world(self,world):
        for identity,spawn in tuple(self._spawn_points.items()):
            if spawn.instance is world:
                self._spawn_points.pop(identity,None)
        self.queue.discard(world)

    def sleeping_at(self,player):
        sleeper = self._sleepers.get(player)
        return sleeper.bed.head if sleeper is not None else None

    def spawn_point(self,player):
        return self._spawn_points.get(player.uuid)

    def _pose(self,player):
        head = self.sleeping_at(player)
        return (self.sleep_pose,(self.location_key,self.location_type,head)) if head is not None else None

    def _live(self,player):
        return player.connection.play_joined and not player.connection.closing

    def _usable(self,player):
        return (self._active and self._live(player) and player.game_mode in (0,1,2)
                and player not in self._sleepers and player.can_interact and self.vitals.can_act(player)
                and self.inventory.menu_token(player) is None)

    def _dark(self,world):
        return self.rules.dark(world.time_of_day) if self.darkness is None else bool(self.darkness(world))

    def _bed_allowed(self,world,key):
        rule = self.rules.data['rules'].get(world.encoder.dimension)
        return rule is not None and (rule[key]=='always' or rule[key]=='when_dark' and self._dark(world))

    def _unsafe(self,player,head):
        if player.game_mode==1:
            return False
        if self.threatens is not None:
            return bool(self.threatens(player,head))
        if self.entities is None:
            return False
        x,y,z = head[0]+.5,head[1],head[2]+.5
        for cx in range(math.floor(x-10)//16,math.floor(x+10)//16+1):
            for cz in range(math.floor(z-10)//16,math.floor(z+10)//16+1):
                for identity in self.entities._cells.get((player.instance,cx,cz),()):
                    actor = self.entities.get(identity)
                    if actor is None or actor.dead or actor.kind.name not in self.monsters:
                        continue
                    a,b,c = actor.position
                    if abs(a-x)<8+actor.width/2 and abs(c-z)<8+actor.width/2 and b<y+5 and b+actor.height>y-5:
                        return True
        return False

    def _inspect(self,player,clicked):
        world = player.instance
        bed = self.rules.bed_at(world,clicked)
        if bed is None:
            return None,False,'block.minecraft.bed.obstructed'
        allows_spawn,allows_sleep = (self._bed_allowed(world,key) for key in ('can_set_spawn','can_sleep'))
        if not allows_spawn and not allows_sleep:
            return bed,False,'block.minecraft.bed.no_sleep'
        if bed.occupied or (world,bed.head) in self._occupied:
            return bed,False,'block.minecraft.bed.occupied'
        if not bed.reachable(player.position):
            return bed,False,'block.minecraft.bed.too_far_away'
        if not all(player.has_chunk(x//16,z//16) for x,_,z in (bed.head,bed.foot)) or self.rules.blocked(world,bed):
            return bed,False,'block.minecraft.bed.obstructed'
        if not allows_sleep:
            return bed,allows_spawn,'block.minecraft.bed.no_sleep'
        if self._unsafe(player,bed.head):
            return bed,allows_spawn,'block.minecraft.bed.not_safe'
        return bed,allows_spawn,None

    async def _overlay(self,player,key):
        await self.vitals._send(player,ActionBarText(translated_component(key)))

    async def _spawn_notice(self,player):
        await self.vitals._send(player,SystemChat(translated_component('block.minecraft.set_spawn')))

    async def _publish_blocks(self,world,changes,previous):
        current = {pos:new for pos,new in changes.items() if world.get_block(*pos)==new}
        if not current:
            return
        try:
            if self.server.events.has(BlocksChangedEvent):
                await self.server.events.emit(BlocksChangedEvent(world,tuple((p,previous[p],v) for p,v in current.items())))
        finally:
            latest = {pos:new for pos,new in current.items() if world.get_block(*pos)==new}
            if latest:
                await broadcast_changes(world,latest,previous=previous)

    async def _publish_pose(self,player):
        if not self._live(player):
            return
        if self.visibility is not None and self.visibility._active:
            await self.server.events.emit(PlayerFlagsEvent(player,self.vitals.write_timeout))
        else:
            head = self.sleeping_at(player)
            pose = self.sleep_pose if head is not None else self.stand_pose
            await self.vitals._send(player,EntityMetadata(player.entity_id,
                ((self.pose_key,self.pose_type,pose),(self.location_key,self.location_type,head))))

    def forget_bed(self,player):
        self._spawn_points.pop(player.uuid,None)

    def _save(self,player,bed):
        previous = self.spawn_point(player)
        if previous is None and len(self._spawn_points)>=self.max_spawn_points:
            return False
        spawn = BedSpawn(player.instance,bed.head,player.rotation[0])
        mechanisms = getattr(self.server,'_mechanisms',None)
        if mechanisms is not None:
            mechanisms.forget_anchor(player)
        self._spawn_points[player.uuid] = spawn
        return previous is None or (previous.instance,previous.position)!=(spawn.instance,spawn.position)

    async def use(self,player,position):
        """Use a reachable bed, saving its spawn even if daylight prevents sleep."""
        if (player in self._pending or not self._usable(player) or len(position)!=3
            or any(type(v) is not int for v in position) or not self.inventory.reachable(player,position)):
            return False
        world = player.instance
        source = player.position,player.rotation,player.movement_epoch,player.game_mode
        planned = self._inspect(player,position)
        bed,save,error = planned
        self._pending.add(player)
        try:
            if bed is not None and (save or error is None) and self.server.events.has(PlayerBedUseEvent):
                event = await self.server.events.emit(PlayerBedUseEvent(player,bed.head,save,error is None))
                if event.cancelled:
                    return False
            if error is None:
                await self.inventory.stop_item_use(player)
            if (player not in self._pending or not self._usable(player) or player.instance is not world
                or (player.position,player.rotation,player.movement_epoch,player.game_mode)!=source
                or self._inspect(player,position)!=planned):
                return False
            if bed is not None and not self._bed_allowed(world, 'can_set_spawn') and not self._bed_allowed(world, 'can_sleep'):
                previous = {bed.head: bed.head_state, bed.foot: bed.foot_state}
                changes = {bed.head: 0, bed.foot: 0}
                if world.set_blocks(((*p, s, False) for p, s in changes.items()), expected=previous):
                    await self._publish_blocks(world, changes, previous)
                explosions = getattr(self.server, '_explosions', None)
                if explosions is not None and explosions._active:
                    await explosions.explode(world, (bed.head[0] + 0.5, bed.head[1] + 0.5, bed.head[2] + 0.5), radius=5.0)
                fire_phys = self.server.service('fire_physics')
                if fire_phys is not None:
                    await fire_phys.ignite_radius(world, bed.head, radius=3, chance=0.33)
                return True
            saved = self._save(player,bed) if save else False
            if error is not None or len(self._sleepers)>=self.max_sleepers:
                if saved:
                    await self._spawn_notice(player)
                if error is not None:
                    await self._overlay(player,error)
                return saved
            box = self.rules.blocks.block(bed.head_state)
            states = tuple(box.state(s,occupied=True) for s in (bed.head_state,bed.foot_state))
            previous = {bed.head:bed.head_state,bed.foot:bed.foot_state}
            changes = dict(zip(previous,states))
            checks = previous.copy()
            checks.update((above(p),world.get_block(*above(p))) for p in previous)
            if not world.set_blocks(((*p,s,False) for p,s in changes.items()),expected=checks):
                return saved
            record = _Sleeper(player,world,bed,states,player.movement_epoch+1,
                              self.clock()+self.rules.data['duration']/20,self.vitals.get(player).health)
            self._sleepers[player] = self._occupied[world,bed.head] = record
            note_sleep(player, True)
            if self._detach_blocks is None:
                self._detach_blocks = self.server.observe_block_commits(self._on_commits)
            self._schedule(world)
            try:
                if saved:
                    await self._spawn_notice(player)
                if self._sleepers.get(player) is record and self._live(player):
                    await player.teleport(*bed.position,*player.rotation)
                    await self._publish_pose(player)
            finally:
                await self._publish_blocks(world,changes,previous)
            return self._sleepers.get(player) is record or saved
        finally:
            self._pending.discard(player)

    def _intact(self,record):
        bed,world = record.bed,record.instance
        return (world.get_block(*bed.head)==record.occupied[0]
                and world.get_block(*bed.foot)==record.occupied[1]
                and not self.rules.blocked(world,bed))

    def _retire(self,record):
        player,world,bed = record.player,record.instance,record.bed
        if self._sleepers.get(player) is not record:
            return None
        self._sleepers.pop(player)
        self._occupied.pop((world,bed.head),None)
        note_sleep(player, False)
        if not self._sleepers and self._detach_blocks is not None:
            self._detach_blocks();self._detach_blocks=None
        changes,previous = {},{}
        for pos,old,new in zip((bed.head,bed.foot),record.occupied,(bed.head_state,bed.foot_state)):
            if world.get_block(*pos)==old:
                changes[pos],previous[pos] = new,old
        if changes and not world.set_blocks(((*p,s,False) for p,s in changes.items()),expected=previous):
            changes.clear()
        return changes,previous

    async def _finish_wake(self,record,change,*,move):
        player,world,bed = record.player,record.instance,record.bed
        try:
            if self._live(player) and player.instance is world and player not in self._sleepers:
                await self.vitals._entity(player,(EntityAnimation(player.entity_id,self.rules.data['wake']),))
                await self._publish_pose(player)
                if (move and self.vitals.can_act(player) and player.movement_epoch==record.epoch
                    and self._live(player) and player not in self._sleepers):
                    current = self.rules.bed_at(world,bed.head)
                    if current is not None and current.head==bed.head:
                        point = self.rules.stand_up(world,current,player.rotation[0])
                        if point is None:
                            point = bed.head[0]+.5,bed.head[1]+1.1,bed.head[2]+.5
                        await player.teleport(*point,*look_at_bed(bed.head,point))
        finally:
            await self._publish_blocks(world,*change)

    async def wake(self,player,*,move=True):
        record = self._sleepers.get(player)
        if record is None:
            return False
        changes = self._retire(record)
        self._schedule(record.instance)
        await self._finish_wake(record,changes,move=move)
        return True

    def _records(self,world):
        return tuple(record for record in self._sleepers.values() if record.instance is world)

    def _needed(self,world):
        active = sum(p.game_mode!=3 and p.instance is world and self._live(p) for p in world.players)
        return sleepers_needed(active,world_game_rule(world,'players_sleeping_percentage',self.sleeping_percent))

    def _schedule(self,world,*,dirty=False):
        records = self._records(world)
        if not self._active or not records:
            self.queue.discard(world)
            return
        now = self.clock()
        due = math.inf
        if dirty or not self._dark(world):
            due = now
        elif len(records)>=self._needed(world):
            due = sorted(r.deep_at for r in records)[self._needed(world)-1]
        ticks,partial,rate = world.time_snapshot()
        if self.darkness is None and rate and self.rules.dark(ticks):
            local = ticks%self.rules.period+partial
            remaining = self.rules.dark_end-local if rate>0 else local-self.rules.dark_start+1
            due = min(due,now+remaining/(20*abs(rate)))
        if math.isfinite(due):
            self.queue.set(world,due)
        else:
            self.queue.discard(world)

    async def _step_world(self,world):
        now = self.clock()
        records = self._records(world)
        invalid = tuple(r for r in records if not self._intact(r) or not self.vitals.can_act(r.player)
                        or r.player.instance is not world or r.player.game_mode==3)
        ready = tuple(r for r in records if r not in invalid)
        dark = self._dark(world)
        skip = dark and sum(r.deep_at<=now for r in ready)>=self._needed(world)
        leaving = records if skip or not dark else invalid
        wakes = tuple((record,self._retire(record)) for record in leaving)
        self._schedule(world)
        try:
            if skip and world_game_rule(world,'advance_time',True):
                await world.set_time(self.rules.next_dawn(world.time_of_day))
            if skip and (weather := getattr(world.server, '_weather', None)) is not None:
                await weather.after_sleep(world)
        finally:
            taming = getattr(world.server, '_taming', None)
            for record,change in wakes:
                await self._finish_wake(record,change,move=True)
                if skip and taming is not None and taming._active:
                    await taming.on_player_wake_dawn(record.player)

    def _on_commits(self,world,changes,reset):
        for record in self._records(world):
            bed = record.bed
            points = (bed.head,bed.foot,above(bed.head),above(bed.foot))
            if changes is None:
                relevant = reset is None or any((p[0]//16,p[2]//16)==reset for p in points)
            else:
                relevant = any((x,y,z) in points for x,y,z,_ in changes)
            if relevant:
                self._schedule(world,dirty=True)
                return

    async def _on_use(self,event):
        if event.handled or not isinstance(event.packet,UseItemOn):
            return
        packet,player,inv = event.packet,event.player,event.inventory
        if packet.hand not in (0,1) or inv.sneaking and (inv.held is not None or inv.slots[45] is not None):
            return
        if not self.inventory.in_view(player,packet.location):
            return
        if not self.rules.is_bed(player.instance.get_block(*packet.location)):
            return
        event.handled = True
        try:
            if packet.sequence>=0 and packet.face in range(6) and all(math.isfinite(v) and 0<=v<=1 for v in packet.cursor):
                await self.use(player,packet.location)
        finally:
            if packet.sequence>=0:
                await self.vitals._send(player,BlockAck(packet.sequence))

    async def _on_packet(self,event):
        conn = event.connection
        if event.cancelled or conn.state is not State.PLAY or not conn.play_joined:
            return
        player,packet = conn.play.player,event.packet
        if player not in self._sleepers:
            return
        if isinstance(packet,PlayerAction):
            event.cancelled = True
            if packet.action==PlayerAction.STOP_SLEEPING and packet.entity_id==player.entity_id:
                await self.wake(player)
        elif isinstance(packet,_ACTIONS):
            event.cancelled = True
            if isinstance(packet,(PlayerDigging,UseItem,UseItemOn)) and packet.sequence>=0:
                await self.vitals._send(player,BlockAck(packet.sequence))

    async def _on_position(self,event):
        record = self._sleepers.get(event.player)
        if record is not None and (event.player.instance is not record.instance
            or event.player.movement_epoch!=record.epoch or event.player.position!=record.bed.position):
            await self.wake(event.player,move=False)

    async def _on_death(self,event):
        self._pending.discard(event.player)
        await self.wake(event.player,move=False)

    async def _on_vitals(self,event):
        record = self._sleepers.get(event.player)
        state = self.vitals.get(event.player)
        if record is not None and state is not None:
            if state.health<record.health:
                await self.wake(event.player)
            else:
                record.health = state.health

    def _on_population(self,event):
        self._schedule(event.player.instance)

    def _on_world_change(self,event):
        self._schedule(event.previous_instance)
        self._schedule(event.instance)

    async def _on_leave(self,event):
        await self._on_death(event)
        self._on_population(event)

    def _on_time(self,event):
        self._schedule(event.instance)

    def _on_rules(self,event):
        if 'players_sleeping_percentage' in event.names or 'advance_time' in event.names:
            self._schedule(event.instance)

    def resolve_bed_spawn(self,player,world):
        """Read the safe arrival and facing at this player's current bed."""
        spawn = self.spawn_point(player)
        if not self._active or spawn is None or spawn.instance is not world:
            return None
        bed = self.rules.bed_at(world,spawn.position)
        if bed is not None and bed.head==spawn.position and self._bed_allowed(world,'can_set_spawn'):
            target = self.rules.stand_up(world,bed,spawn.yaw)
            if target is not None:
                return target,look_at_bed(bed.head,target)
        return None

    def _on_respawn(self,event):
        player = event.player
        spawn = self.spawn_point(player)
        destination = event.instance if event.instance is not None else player.instance
        if (not self._active or not event.uses_default_spawn or event.cancelled or event.resolve is not None
            or spawn is None or spawn.instance is not destination or event.position!=player.spawn):
            return
        original = tuple(event.position),tuple(event.rotation)

        def resolve(point,rotation):
            if (point,rotation)!=original or not self._active or self.spawn_point(player) is not spawn:
                return point,rotation,None
            saved = self.resolve_bed_spawn(player,destination)
            if saved is not None:
                return (*saved,None)
            self._spawn_points.pop(player.uuid,None)
            return point,rotation,GameEvent(self.rules.data['missing_reason'],0.)

        event.resolve = resolve

    async def tick(self):
        return await self.queue.step()

    async def close(self):
        self._active = False
        self._pending.clear()
        await self.queue.close()
        for record in tuple(self._sleepers.values()):
            changes = self._retire(record)
            await self._finish_wake(record,changes,move=True)
        self._spawn_points.clear()
