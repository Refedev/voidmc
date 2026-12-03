"""Opt-in timed mining, canonical loot and finite survival inventory use.

One bounded record per miner and one deadline worker while mining is active.
No passive survival tick, hunger, persistence or general entity simulation.
"""
import asyncio
from dataclasses import dataclass
import heapq
import math
import random
import time
from ..events import (InventoryPacketEvent,InventoryChangeEvent,PlayerPositionEvent,
    PlayerLeaveEvent,PlayerWorldResetEvent,PlayerDeathEvent,BlocksChangedEvent,BlockLootEvent,PlayerEffectsEvent)
from ..protocol.packets.gameplay import PlayerDigging,UseItemOn,UseItem,BlockAck,BlockBreakAnimation
from ..world.mining import mining_data
from ..world.loot import block_loot,UnsupportedLoot
from ..world.ores import ore_experience
from ..world.durability import damage_stack
from .item_damage import publish_damage
from .block_interaction import BlockInteractionEngine
from .block_rules import PlanRejected,DOUBLE_PLANTS
from .inventory import snapshot,prepare_drops


@dataclass(slots=True,eq=False)
class _Mining:
    player:object
    instance:object
    inventory:object
    position:tuple
    state:int
    slot:int
    tool:object
    ground:bool
    submerged:bool
    started:float
    duration:float
    stage:int=-1
    finish:bool=False
    due:object=None
    serial:int=0
    job:object=None
    committed:bool=False

    @property
    def deadline(self):return self.started+self.duration


class _Resources:
    __slots__=('owner','player','inventory','instance','before','selected','slot','item','after','batch','node','committed','xp')
    def __init__(self,owner,player,inventory,slot,after,batch,node=None,xp=None):
        self.owner,self.player,self.inventory=owner,player,inventory
        self.instance=player.instance;self.before=snapshot(inventory);self.selected=inventory.selected
        self.slot,self.item,self.after=slot,inventory.slots[slot],after
        self.batch,self.node,self.committed=batch,node,False
        self.xp = xp
    def valid(self):
        return (not self.committed and self.owner._active_in(self.player,self.instance) and self.player.game_mode==0 and
            self.owner.inventories.get(self.player) is self.inventory and self.inventory.selected==self.selected and
            snapshot(self.inventory)==self.before and (self.batch is None or self.batch.valid()) and
            (self.xp is None or self.xp.valid()) and (self.node is None or self.owner._valid(self.node)))
    def commit(self):
        if self.batch is not None:self.batch.commit()
        if self.xp is not None:self.xp.commit()
        if self.item!=self.after:self.inventory.slots[self.slot]=self.after;self.inventory.bump()
        self.committed=True
        if self.node is not None:
            self.node.committed=True
            stats=getattr(self.player.connection.server,'_statistics_service',None)
            if stats is not None:
                if self.owner.mining.tool(self.node.state,self.node.tool)[1]:
                    stats.add(self.player,'mined',self.owner.rules.data.state_blocks[self.node.state])
                if self.item is not None and self.after is None:
                    stats.add(self.player,'broken',self.item.item_id)
            if self.owner.exhaustion is not None:self.owner.exhaustion(self.player,.005,reason='mining')
    def abort(self):
        if self.batch is not None:self.batch.abort()
        if self.xp is not None:self.xp.abort()
    async def publish(self):
        try:
            if self.item!=self.after:
                if self.node is not None:
                    await publish_damage(self.owner.inventory,self.player,self.slot,self.after is None)
                else:
                    await self.owner.inventory.refresh_inventory(self.player)
        finally:
            try:
                if self.batch is not None:await self.batch.publish()
            finally:
                if self.xp is not None:await self.xp.publish()


class SurvivalModule(BlockInteractionEngine):
    def __init__(self,inventory,items,*,experience=None,exhaustion=None,reach=4.5,max_miners=1024,auto_tick=True,clock=time.monotonic,rng=None):
        super().__init__(getattr(inventory,'inventory_owner',inventory),reach,rules=True)
        if type(max_miners) is not int or not 1<=max_miners<=4096:raise ValueError('max_miners must be 1..4096')
        self.items,self.max_miners,self.auto_tick,self.clock=items,max_miners,bool(auto_tick),clock
        self.exhaustion=exhaustion
        self.experience=experience
        self.rng=random.Random() if rng is None else rng
        self.miners={};self._heap=[];self._jobs={};self._serial=0;self._worker=None;self._wake=asyncio.Event()
        self.worker_error=None;self.mining=None;self.loot=None

    def accepts(self,player):return player.game_mode in (0,2)

    def setup(self,context):
        parent=self.inventory._context;item_context=getattr(self.items,'_context',None)
        if (parent is None or parent._closed or parent.server is not context.server or
            item_context is None or item_context._closed or item_context.server is not context.server or
            self.items.inventory is not self.inventory):raise ValueError('install this inventory and item service first')
        if getattr(self.inventory,'_survival_service',None) is not None:raise ValueError('inventory already has survival')
        if self.experience is not None:
            if not self.experience._active or self.experience.server is not context.server:
                raise ValueError('install matching XP service before survival')
            context.add_cleanup(self.experience._context.add_async_cleanup(context.aclose))
        self.ore_enchantments = tuple(context.server.registries.index_of('minecraft:enchantment','minecraft:'+name)
                                      for name in ('silk_touch','fortune'))
        self._unbreaking = context.server.registries.index_of('minecraft:enchantment','minecraft:unbreaking')
        self.bind(context);self.mining=mining_data();self.loot=block_loot()
        self.inventory._survival_service=self
        context.add_cleanup(self._clear);context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(item_context.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent,self.on_packet)
        context.on(InventoryChangeEvent,self.on_change)
        context.on(PlayerPositionEvent,self.on_change)
        context.on(PlayerEffectsEvent,self.on_change)
        context.on(BlocksChangedEvent,self.on_blocks)
        for kind in (PlayerLeaveEvent,PlayerWorldResetEvent,PlayerDeathEvent):context.on(kind,self.on_reset,priority=-100)

    def _clear(self):
        if getattr(self.inventory,'_survival_service',None) is self:del self.inventory._survival_service
        self.miners.clear();self._heap.clear();self._jobs.clear()

    def _submerged(self,player,inventory):
        # Fluid cells are sampled on action/change, never by a global timer.
        x,y,z=player.position;y+=1.27 if inventory.sneaking and not inventory.flying else 1.62
        pos=(math.floor(x),math.floor(y),math.floor(z));encoder=player.instance.encoder
        if not encoder.min_y<=pos[1]<encoder.min_y+encoder.height:return False
        state=player.instance.get_block(*pos)
        block=self.rules.data.block(state);props=block.properties(state)
        if props.get('waterlogged') or block.name in ('bubble_column','kelp','kelp_plant','seagrass','tall_seagrass'):return True
        if block.name!='water':return False
        above=player.instance.get_block(pos[0],pos[1]+1,pos[2]) if pos[1]+1<player.instance.encoder.min_y+player.instance.encoder.height else 0
        level=props['level'];height=1. if self.rules.data.block(above).name=='water' else (8-(0 if level>=8 else level))/9
        return y-pos[1]<height

    def _valid(self,node):
        p,inv=node.player,node.inventory
        return (self.clock()<node.deadline+2 and self.miners.get(p) is node and self._active_in(p,node.instance) and p.game_mode==0 and
            self.inventories.get(p) is inv and 36+inv.selected==node.slot and inv.held==node.tool and
            p.on_ground==node.ground and self._submerged(p,inv)==node.submerged and self.reachable(p,node.position) and
            node.instance.get_block(*node.position)==node.state)

    def _compact(self):
        if not self.miners:self._heap.clear()
        elif len(self._heap)>2*len(self.miners)+64:
            self._heap[:]=[(n.due,n.serial,n) for n in self.miners.values() if n.due is not None]
            heapq.heapify(self._heap)

    def _schedule(self,node,due):
        self._serial+=1;node.serial=self._serial;node.due=due
        heapq.heappush(self._heap,(due,node.serial,node));self._compact();self._wake.set()
        if self.auto_tick and self._worker is None:self._worker=asyncio.create_task(self._run())

    async def _animation(self,node,stage):
        if node.stage==stage:return
        node.stage=stage;p=node.player;cx,cz=node.position[0]//16,node.position[2]//16
        packet=BlockBreakAnimation(p.entity_id,node.position,stage)
        peers=tuple(other for other in node.instance.players if other is not p and other.instance is node.instance and
            other.can_interact and other.has_chunk(cx,cz))
        async def send(other):
            try:await asyncio.wait_for(other.connection.send(packet),.25)
            except (ConnectionError,OSError,asyncio.TimeoutError):await other.connection.close()
        for start in range(0,len(peers),16):await asyncio.gather(*(send(other) for other in peers[start:start+16]))

    async def _cancel(self,node,*,correct=False):
        if self.miners.get(node.player) is node:self.miners.pop(node.player)
        node.due=None;self._compact();self._wake.set()
        job=node.job
        if job is not None and job is not asyncio.current_task():job.cancel()
        try:
            if node.player not in self.miners:await self._animation(node,-1)
        finally:
            if correct and node.player.instance is node.instance:await self.correct(node.player,node.position)

    async def on_change(self,event):
        node=self.miners.get(event.player)
        if node is not None and not node.committed and not self._valid(node):await self._cancel(node,correct=True)

    async def on_blocks(self,event):
        positions={pos for pos,old,new in event.changes}
        for node in tuple(self.miners.values()):
            if node.instance is event.instance and node.position in positions and not node.committed:await self._cancel(node,correct=True)

    async def on_reset(self,event):
        node=self.miners.get(event.player)
        if node is not None:await self._cancel(node)

    async def close(self):
        jobs=[job for job in self._jobs.values() if job is not asyncio.current_task()]
        for job in jobs:job.cancel()
        for node in tuple(self.miners.values()):
            await self._cancel(node)
        worker=self._worker
        if worker is not None and worker is not asyncio.current_task():worker.cancel();jobs.append(worker)
        if jobs:await asyncio.gather(*jobs,return_exceptions=True)
        self._heap.clear()

    async def _run(self):
        try:
            while self._context is not None and not self._context._closed:
                while self._heap and (self._heap[0][2].due!=self._heap[0][0] or self._heap[0][2].serial!=self._heap[0][1]):heapq.heappop(self._heap)
                if not self._heap:return
                delay=self._heap[0][0]-self.clock()
                if delay>0:
                    self._wake.clear()
                    try:await asyncio.wait_for(self._wake.wait(),delay)
                    except asyncio.TimeoutError:pass
                else:await self.tick();await asyncio.sleep(0)
        except asyncio.CancelledError:raise
        except Exception as exc:
            self.worker_error=exc
            for node in tuple(self.miners.values()):await self._cancel(node)
        finally:self._worker=None

    async def tick(self):
        """Advance due miners; deterministic manual stepping is available to hosts/tests."""
        now=self.clock()
        for _ in range(128):
            if not self._heap or self._heap[0][0]>now:break
            due,serial,node=heapq.heappop(self._heap)
            if node.due!=due or node.serial!=serial:continue
            node.due=None
            if not self._valid(node) or now>=node.deadline+2:
                await self._cancel(node,correct=True);continue
            if now>=node.deadline and node.finish:
                if node.job is None:
                    node.job=asyncio.create_task(self._finish(node));self._jobs[node.player]=node.job
                continue
            await self._animation(node,min(9,int((now-node.started)/node.duration*10)))
            if self.miners.get(node.player) is node:
                next_due=node.deadline+2 if now>=node.deadline else min(node.deadline,max(now+.05,node.started+(node.stage+1)*node.duration/10))
                self._schedule(node,next_due)

    async def _start(self,player,inv,pos):
        if player in self._jobs:
            await self.correct(player,pos);return
        node=self.miners.get(player)
        if node is not None:
            if node.position==pos and self._valid(node):return
            await self._cancel(node)
        if player.game_mode!=0 or not self._active_in(player,player.instance) or not self.reachable(player,pos):
            await self.correct(player,pos);return
        state=player.instance.get_block(*pos);wet=self._submerged(player,inv)
        seconds=self.mining.seconds(state,inv.held,on_ground=player.on_ground,submerged=wet)
        if not math.isfinite(seconds) or len(self.miners)>=self.max_miners:
            await self.correct(player,pos);return
        effects=player.connection.server.service('effects')
        if effects is not None and effects._active:
            conduit=effects.level(player,'conduit_power') if wet else 0
            if conduit>0:seconds/=5.0
            haste=max(effects.level(player,'haste'),conduit)
            if haste>0:seconds/=1.0+0.2*haste
            fatigue=effects.level(player,'mining_fatigue')
            if fatigue>0:seconds/=0.3**min(fatigue,4)
        node=_Mining(player,player.instance,inv,pos,state,36+inv.selected,inv.held,player.on_ground,wet,self.clock(),seconds)
        self.miners[player]=node
        if seconds==0:await self._finish(node)
        else:
            await self._animation(node,0)
            if self._valid(node):self._schedule(node,min(node.deadline,node.started+max(.05,seconds/10)))
            else:await self._cancel(node,correct=True)

    async def _place_plan(self,player,inv,plan,hand):
        if player.game_mode!=0:
            await self._correct_positions(player,(*plan.intent,*plan.changes));return False
        slot=36+inv.selected if hand==0 else 45;item=inv.slots[slot]
        if item is None:return False
        before=snapshot(inv);selected=inv.selected
        async def resources(final):
            if snapshot(inv)!=before or selected!=inv.selected or inv.slots[slot]!=item:return None
            return _Resources(self,player,inv,slot,item.with_count(item.count-1) if item.count>1 else None,None)
        return await self._commit_plan(player,plan,resources=resources,used_item=item.item_id)

    def _loot_positions(self,plan):
        for pos,new in plan.changes.items():
            old=plan.expected[pos];block=self.rules.data.block(old)
            if not old or self.rules.data.state_blocks[old]==self.rules.data.state_blocks[new]:continue
            if self.rules.crops.same_stem(block.name,self.rules.data.block(new).name):continue
            props=block.properties(old)
            if (self.rules.door(block) or block.name in DOUBLE_PLANTS) and props['half']=='upper':continue
            if self.rules.bed(block) and props['part']=='foot':continue
            yield pos,old

    async def _mining_resources(self,node,plan):
        if not self._valid(node):return None
        player,inv=node.player,node.inventory;before=snapshot(inv);stacks=[];batch=None
        xp = None
        points = 0
        try:
            for pos,state in self._loot_positions(plan):
                loot = ()
                if self.mining.tool(state,node.tool)[1]:
                    loot = self.loot.roll(state,node.tool,pos,plan.context.original,self.rng,
                                          ore_enchantments=self.ore_enchantments)
                    if self.experience is not None and pos == node.position:
                        name = self.rules.data.block(state).name
                        points = ore_experience(name,node.tool,self.ore_enchantments[0],self.rng)
                if self._context.server.events.has(BlockLootEvent):
                    event=await self._context.server.events.emit(BlockLootEvent(player,pos,state,node.tool,loot))
                    if event.cancelled:return None
                    loot=event.stacks
                if not isinstance(loot,tuple) or len(loot)>128 or any(stack is None or not self.data.valid_item(stack) for stack in loot):return None
                stacks.extend(loot)
                if len(stacks)>128:return None
            if not self._valid(node) or snapshot(inv)!=before:return None
            if stacks:
                x,y,z=node.position
                batch=await prepare_drops(player,inv,stacks,'block_mining',origin=(x+.5,y+.5,z+.5),velocity=(0.,.1,0.))
                if batch is None:return None
            if not self._valid(node) or snapshot(inv)!=before:return None
            if points:
                origin = tuple(axis + .5 for axis in node.position)
                try:
                    xp = await self.experience.prepare(node.instance,points,origin)
                except MemoryError:
                    return None
                if xp is None or not self._valid(node) or snapshot(inv)!=before:return None
            after=node.tool
            if after is not None and self.mining.hardness(node.state)!=0:
                maximum,armor,damage,group,flags=self.data.item_info(after.item_id)
                if damage:
                    after = damage_stack(after,damage,maximum,self._unbreaking,self.rng)
            result=_Resources(self,player,inv,node.slot,after,batch,node,xp)
            batch=xp=None
            return result
        except (UnsupportedLoot,PlanRejected):return None
        finally:
            if batch is not None:batch.abort()
            if xp is not None:xp.abort()

    async def _finish(self,node):
        try:
            if not self._valid(node):return
            try:plan=self.rules.break_block(node.instance,node.position)
            except PlanRejected:await self.correct(node.player,node.position);return
            await self._commit_plan(node.player,plan,resources=lambda plan:self._mining_resources(node,plan))
        except asyncio.CancelledError:raise
        except Exception as exc:
            # Background completion has an explicit error channel; never leave
            # an unobserved task exception or a permanently occupied miner slot.
            self.worker_error=exc
            if node.job is None:raise
        finally:
            try:await self._cancel(node,correct=not node.committed)
            finally:
                if self._jobs.get(node.player) is asyncio.current_task():self._jobs.pop(node.player)

    async def on_packet(self,event):
        if event.handled or not self.accepts(event.player):return
        player,inv,p=event.player,event.inventory,event.packet
        if self.inventories.get(player) is not inv:return
        if isinstance(p,PlayerDigging) and p.status in (0,1,2):
            event.handled=True
            if p.sequence<0:return
            try:
                if p.status==0:await self._start(player,inv,p.location)
                elif p.status==1:
                    node=self.miners.get(player)
                    if node is not None:await self._cancel(node)
                    await self.correct(player,p.location)
                else:
                    node=self.miners.get(player)
                    if node is None or node.position!=p.location or not self._valid(node):
                        if node is not None:await self._cancel(node)
                        await self.correct(player,p.location)
                    elif self.clock()>=node.deadline:
                        if node.job is None:await self._finish(node)
                    else:
                        node.finish=True
                        await self.correct(player,p.location)
            finally:await player.connection.send(BlockAck(p.sequence))
        elif isinstance(p,UseItemOn):event.handled=True;await self._use_item_on(player,inv,p)
        elif isinstance(p,UseItem):event.handled=True;await self._use_item(player,inv,p)
