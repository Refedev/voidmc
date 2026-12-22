"""Creative gameplay: optional inventory, validated block edits and client prediction ACKs."""
import math
import asyncio
from random import getrandbits
from ..world.blocks import validate_state
from ..world.crops import CropItemPlan
from ..world.chests import is_chest
from ..world.sign_placement import is_hanging_sign, is_sign
from ..events import PlayerJoinEvent, PlayerLeaveEvent, PacketReceiveEvent, BlockBreakEvent, BlockPlaceEvent, PlayerEquipmentEvent, PlayerFlightEvent, BlockInteractEvent, InventoryPacketEvent, InventoryChangeEvent, BlocksChangedEvent
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..statistics import award_stat
from ..protocol.state import State
from ..protocol.block_updates import section_packet
from ..protocol.packets.play import PlayerAbilities
from ..protocol.packets.gameplay import (SetCreativeSlot, SelectHotbar, PlayerDigging, UseItemOn,
    BlockUpdate, BlockAck, SetHotbar, ContainerContent, ContainerSlot, ContainerClick, CloseContainer,
    PickBlock, ClientAbilities, UseItem, ItemStack, PlayerInput, SectionBlocksUpdate, LevelEvent)
from .inventory import CreativeInventory,copy_inventory,fill_inventory,snapshot,prepare_drops
from .sugar_cane import prepare_cane_checks
from ..events import PlayerWorldResetEvent

FACES=((0,-1,0),(0,1,0),(0,0,-1),(0,0,1),(-1,0,0),(1,0,0))


async def publish_changes(instance, changes, previous):
    """Notify policies of committed edits, then replicate only states still current."""
    events = instance.server.events
    if events.has(BlocksChangedEvent):
        rows = tuple((pos, previous[pos], state) for pos, state in changes.items())
        await events.emit(BlocksChangedEvent(instance, rows))
        changes = {pos: state for pos, state in changes.items() if instance.get_block(*pos) == state}
    if changes:
        await broadcast_changes(instance, changes, previous=previous)


async def broadcast_changes(instance,changes,*,previous=None,breaker=None,broken_pos=None):
    """Bounded block replication shared by world policies and containers."""
    redstone = getattr(instance.server, '_redstone', None)
    current = redstone is not None and any(
        redstone._is_device(state) or (previous is not None and redstone._is_device(previous.get(pos)))
        for pos, state in changes.items()
    )
    signs = getattr(instance.server, '_signs', None)
    sign_changes = () if signs is None else tuple(
        pos for pos, state in changes.items()
        if signs.is_sign_state(state) or (previous is not None and signs.is_sign_state(previous.get(pos)))
    )
    current = current or bool(sign_changes)
    if instance.lighting is not None:
        relevant = changes if previous is None else (position for position, state in changes.items()
            if position not in previous or instance.lighting.data.different(previous[position], state))
        instance.lighting.notify(instance, relevant)
    for player in tuple(instance.players):
        if player.instance is not instance or player.connection.closing or not player.connection.play_joined:
            continue
        defer = getattr(getattr(player, '_handler', None), 'defer_block_updates', None)
        if defer is not None and not defer(changes):
            await player.disconnect('Pending block update limit reached')
    sections={}
    for (x,y,z),state in changes.items():sections.setdefault((x//16,y//16,z//16),[]).append((x%16,y%16,z%16,state))
    for (cx,sy,cz),records in sections.items():
        packet=section_packet(cx,sy,cz,records)
        peers=tuple(p for p in instance.players if p.instance is instance and p.connection.play_joined and
                    not p.connection.closing and p.has_chunk(cx,cz))
        effect = None
        if breaker is not None and peers and broken_pos in changes:
            x,y,z = broken_pos
            if (x//16,y//16,z//16)==(cx,sy,cz) and any(p is not breaker for p in peers):
                effect = LevelEvent(2001,broken_pos,previous[broken_pos])
        async def send(player):
            try:
                if player.instance is not instance or player.connection.closing or not player.has_chunk(cx,cz):return
                if effect is not None and player is not breaker:
                    px,py,pz = player.position
                    if (px-x)**2 + (py-y)**2 + (pz-z)**2 < 64**2:
                        await asyncio.wait_for(player.connection.send(effect),.25)
                        if player.instance is not instance or player.connection.closing or not player.has_chunk(cx,cz):return
                if current:
                    def latest():
                        if player.instance is not instance or not player.has_chunk(cx,cz):
                            return None
                        states = [
                            (x,y,z,instance.get_block(cx*16+x,sy*16+y,cz*16+z)) for x,y,z,_ in records
                        ]
                        return packet if states == records else section_packet(cx,sy,cz,states)
                    async with asyncio.timeout(.25):
                        await player.connection._send_current(latest)
                else:
                    await asyncio.wait_for(player.connection.send(packet),.25)
            except (ConnectionError,OSError,asyncio.TimeoutError):await player.connection.close()
        for start in range(0,len(peers),16):await asyncio.gather(*(send(p) for p in peers[start:start+16]))
    for position in sign_changes:
        if signs.needs_block_entity_refresh(instance, position, previous):
            await instance.publish_block_entity(position)


async def broadcast_block_sound(instance,location,profile,*,exclude=None,position=None):
    from ..protocol.packets.effects import NamedSound

    name,category,volume,pitch,distance=profile
    if position is None:position=tuple(coordinate+.5 for coordinate in location)
    packet=NamedSound(name,category,position,volume,pitch,getrandbits(64)-(1<<63))
    for observer in tuple(instance.players):
        if observer is exclude:continue
        connection=observer.connection
        def current():
            if (observer.instance is instance and connection.play_joined and not connection.closing
                    and sum((a-b)**2 for a,b in zip(observer.position,position))<distance**2):
                return packet
            return None
        if current() is None:continue
        try:
            async with asyncio.timeout(.25):
                await connection._send_current(current)
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await connection.close()


async def broadcast_block_event(world, position, effect, data=0):
    await broadcast_block_packet(world, position, LevelEvent(effect, position, data))


async def broadcast_block_packet(world, position, packet, *, valid=None):
    cx, cz = position[0] // 16, position[2] // 16
    for observer in tuple(world.players):
        connection = observer.connection

        def current():
            if (observer.instance is world and not connection.closing and connection.play_joined
                    and observer.has_chunk(cx, cz)
                    and sum((a - b) ** 2 for a, b in zip(observer.position, position)) < 64 ** 2
                    and (valid is None or valid())):
                return packet
            return None

        if current() is None:
            continue
        try:
            async with asyncio.timeout(.25):
                await connection._send_current(current)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await connection.close()


class BlockInteractionEngine:
    """Shared bounded world plans. Inventory and game-mode policy are supplied."""
    def __init__(self,inventory,reach=6.,*,rules=True):
        if not math.isfinite(reach) or not 0<reach<=16:raise ValueError('reach must be in (0,16]')
        self.inventory=inventory;self.reach=reach;self._rules_spec=rules;self.rules=None;self._context=None
    @property
    def data(self):return self.inventory.data
    @property
    def inventories(self):return self.inventory.inventories
    def bind(self,context):
        self._context=context
        if self._rules_spec is True:
            from .block_rules import BlockInteractionRules
            self.rules=BlockInteractionRules()
        elif self._rules_spec is not False:self.rules=self._rules_spec
    def equipment(self,player):return self.inventory.equipment(player)
    async def refresh_inventory(self,player):return await self.inventory.refresh_inventory(player)
    async def return_cursor(self,player,inv,reason):return await self.inventory.return_cursor(player,inv,reason)
    async def join(self,event):return await self.inventory.join(event)
    async def _notify_equipment(self,player):return await self.inventory._notify_equipment(player)
    def accepts(self,player):return player.game_mode==1
    async def _place_plan(self,player,inv,plan,hand):
        item=inv.slots[36+inv.selected if hand==0 else 45]
        return await self._commit_plan(player,plan,used_item=item.item_id if item is not None else None)

    def _state_for_item(self,item):
        if item is None:return None
        state=self.data.block_for_item(item.item_id)
        if state is None:return None
        properties=item.block_state
        if not properties:return state
        if self.rules is None:return None
        block=self.rules.data.block(state);updates={}
        for name,values,stride in block.schema:
            if name not in properties:continue
            value=properties[name]
            if isinstance(values[0],bool):
                if value not in ('true','false'):continue
                value=value=='true'
            elif isinstance(values[0],int):
                try:value=int(value)
                except ValueError:continue
            if value in values:updates[name]=value
        return block.state(state,**updates)

    def in_view(self,player,pos):
        x,y,z=pos
        e=player.instance.encoder
        return (e.min_y<=y<e.min_y+e.height and abs(x)<30000000 and abs(z)<30000000
                and player.has_chunk(x//16,z//16))


    def reachable(self,player,pos):
        if not self.in_view(player,pos): return False
        x,y,z=player.position
        return (pos[0]+.5-x)**2+(pos[1]+.5-y-1.62)**2+(pos[2]+.5-z)**2<=self.reach**2


    async def correct(self,player,pos):
        if self.in_view(player,pos):
            await player.connection.send(BlockUpdate(pos,player.instance.get_block(*pos)))


    async def broadcast(self,player,pos,state):
        instance=player.instance
        packet=BlockUpdate(pos,state)
        for other in tuple(instance.players):
            if other.instance is instance and other.connection.play_joined and not other.connection.closing and self.in_view(other,pos):
                try: await other.connection.send(packet)
                except (ConnectionError,asyncio.TimeoutError): await other.connection.close()


    async def edit(self,player,pos,state,break_block=False,*,used_item=None):
        from .block_rules import _Context,BlockPlan
        validate_state(state)
        context=_Context(player.instance);context.put(pos,state)
        return await self._commit_plan(player,BlockPlan(context,'break' if break_block else 'place',(pos,)),used_item=used_item)


    async def _correct_positions(self,player,positions):
        for pos in dict.fromkeys(positions):
            await self.correct(player,pos)


    def _body_collision(self,player,changes):
        for other in tuple(player.instance.players):
            if not other.connection.play_joined or other.game_mode==3:continue
            x,y,z=other.position
            body=(x-.3,y,z-.3,x+.3,y+1.8,z+.3)
            for pos,state in changes.items():
                if self.rules.data.intersects(state,pos,body):return True
        return False


    def _active_in(self,player,instance):
        return (self._context is not None and not self._context._closed and self.accepts(player) and player.instance is instance and player in self.inventories and
                player.can_interact)


    def _prepare_plant_drops(self,player,plan,*,whole_block_loot=False):
        items=getattr(self.inventory,'_item_service',None)
        if items is None or self.rules is None or not plan.changes or (plan.cause=='break' and player.game_mode==0):
            return None
        if whole_block_loot and not world_game_rule(plan.context.instance,'block_drops',True):
            return None
        drops=[]
        crops=getattr(self.rules,'crops',None)
        if isinstance(plan,CropItemPlan) and plan.drop_face is not None:
            x,y,z=plan.intent[0]
            dx,dy,dz=FACES[plan.drop_face]
            width, height = items._data['width']/2, items._data['height']/2
            rng=self.rules.crop_rng
            origin=(x+.5+(dx*(.5+width) if dx else rng.uniform(-.25,.25)),
                    y+.5+(dy*(.5+height) if dy else rng.uniform(-.25,.25))-height,
                    z+.5+(dz*(.5+width) if dz else rng.uniform(-.25,.25)))
            velocity=(dx*.1 if dx else rng.uniform(-.1,.1),
                      dy*.1+.1 if dy else rng.uniform(0.,.1),
                      dz*.1 if dz else rng.uniform(-.1,.1))
            drops.append((ItemStack(crops.roots_item),origin,velocity))
        for pos,state in plan.changes.items():
            if plan.cause=='break' and pos in plan.intent:continue
            old_state=plan.expected[pos]
            old=self.rules.data.block(old_state)
            new=self.rules.data.block(state)
            if new is old or (crops is not None and crops.same_stem(old.name,new.name)):continue
            if whole_block_loot:
                from ..world.loot import block_loot, UnsupportedLoot
                try:
                    stacks = block_loot().roll(old_state,None,pos,plan.context.original,self.rules.crop_rng)
                except UnsupportedLoot:
                    continue
            elif old.name in ('lily_pad','firefly_bush'):
                stacks=(ItemStack(self.data.item_id(old.name)),)
            elif old.name in ('redstone_wire','repeater','comparator','redstone_torch','redstone_wall_torch') or is_sign(old):
                stacks=(ItemStack(self.data.item_for_state(old_state)),)
            elif crops is not None and old.name in crops.washable:
                from ..world.loot import block_loot
                stacks=block_loot().roll(old_state,None,pos,plan.context.original,self.rules.crop_rng)
            else:continue
            drops.extend((stack,tuple(v+.5 for v in pos),(0.,.1,0.)) for stack in stacks)
            if len(drops)>128:raise ValueError('plant drop batch limit reached')
        if not drops:return None
        batch=items.reserve(plan.context.instance,drops)
        try:
            batch.prepare()
        except BaseException:
            batch.abort()
            raise
        return batch

    async def _crop_placements_lit(self,player,plan):
        world=plan.context.instance
        lighting=world.lighting
        crops=getattr(self.rules,'crops',None)
        if lighting is None or crops is None:return True
        revision=lighting.revision
        try:
            for pos,state in plan.changes.items():
                minimum=crops.light.get(self.rules.data.block(state).name)
                if minimum is not None:
                    if not self.in_view(player,pos) or max(await lighting.levels(world,*pos))<minimum:
                        return False
                    if world.lighting is not lighting or lighting.revision!=revision:
                        return False
        except MemoryError:return False
        except RuntimeError:
            if world.lighting is not lighting or not lighting._active:return False
            raise
        return True

    async def _commit_plan(self,player,plan,*,guard=None,on_commit=None,resources=None,allow_unchanged=False,
                           used_item=None,block_budget=None,whole_block_loot=False):
        effects=();cane_checks=None
        try:
            from .block_rules import PlanRejected
            ctx=plan.context;events=player.connection.server.events
            instance=ctx.instance
            if not self._active_in(player,instance):return False
            targets=plan.intent if allow_unchanged else ()
            if any(not self.in_view(player,pos) for pos in (*targets,*plan.changes)):
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            event_type=BlockBreakEvent if plan.cause=='break' else BlockPlaceEvent
            if plan.cause in ('place','break') and events.has(event_type):
                for pos in plan.intent:
                    if pos not in plan.changes:continue
                    old=plan.expected[pos]
                    event=event_type(player,pos,old) if plan.cause=='break' else event_type(player,pos,old,plan.changes[pos])
                    await events.emit(event)
                    if not self._active_in(player,instance):return False
                    if event.cancelled:
                        await self._correct_positions(player,(*plan.intent,*plan.changes));return False
                    if plan.cause=='place':
                        validate_state(event.state);ctx.put(pos,event.state)
                if self.rules is not None:self.rules.finish(plan)
            if not plan.changes and not allow_unchanged:
                await self._correct_positions(player,plan.intent);return False
            fluids=getattr(instance.server,'_fluid_contacts',None) if plan.changes else None
            if fluids is not None:
                try:
                    reaction=fluids.prepare_contacts(plan)
                except PlanRejected:
                    await self._correct_positions(player,(*plan.intent,*plan.changes));return False
                if reaction is not None:effects=(reaction,)
            if events.has(BlockInteractEvent):
                changes=tuple((pos,plan.expected[pos],state) for pos,state in plan.changes.items())
                event=BlockInteractEvent(player,plan.intent[0],plan.cause,changes)
                try:await events.emit(event)
                finally:effects+=event.effects
                if (event.cancelled or event.changes!=changes or event.player is not player
                        or event.position!=plan.intent[0] or event.action!=plan.cause):
                    await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            if resources is not None:
                effect=await resources(plan)
                if effect is None:
                    await self._correct_positions(player,(*plan.intent,*plan.changes));return False
                effects+= (effect,)
            if plan.cause=='place' and not await self._crop_placements_lit(player,plan):
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            if not self._active_in(player,instance):return False
            if any(not self.in_view(player,pos) for pos in (*targets,*plan.changes)) or (plan.cause=='place' and self.rules is not None and self._body_collision(player,plan.changes)):
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            if any(not effect.valid() for effect in effects):
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            if guard is not None and not guard():
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            try:
                plant_drops=(self._prepare_plant_drops(player,plan,whole_block_loot=True) if whole_block_loot
                             else self._prepare_plant_drops(player,plan))
                if plant_drops is not None:effects+=(plant_drops,)
                cane_checks=prepare_cane_checks(instance,plan.changes)
                if plan.changes:
                    updates=((x,y,z,state,self.data.fluid(state)) for (x,y,z),state in plan.changes.items())
                    if block_budget is None:
                        valid=instance.set_blocks(updates,expected=plan.expected)
                    else:
                        valid=instance._set_blocks(updates,plan.expected,*block_budget)
                else:
                    valid=all(instance.get_block(*pos)==state for pos,state in plan.expected.items())
            except (MemoryError,ValueError):
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            if not valid:
                await self._correct_positions(player,(*plan.intent,*plan.changes));return False
            if cane_checks is not None:cane_checks.commit()
            for effect in effects:effect.commit()
            if on_commit is not None:on_commit()
            if used_item is not None:award_stat(player,'used',used_item)
            try:
                if plan.changes:
                    if events.has(BlocksChangedEvent):
                        await events.emit(BlocksChangedEvent(instance,tuple((pos,plan.expected[pos],state) for pos,state in plan.changes.items())))
                    await broadcast_changes(instance,plan.changes,previous=plan.expected,
                                            breaker=player if plan.cause=='break' else None,
                                            broken_pos=plan.intent[0] if plan.cause=='break' else None)
            finally:
                error=None
                for effect in effects:
                    try:await effect.publish()
                    except BaseException as exc:
                        if error is None:error=exc
                if error is not None:raise error
            await self._correct_positions(player,(pos for pos in plan.intent if pos not in plan.changes))
            return True

        finally:
            if cane_checks is not None:cane_checks.abort()
            for effect in reversed(effects):effect.abort()


    async def _use_item_on(self,player,inv,p):
        if p.sequence<0:return
        c=player.connection;pos=p.location
        adjacent=tuple(a+b for a,b in zip(pos,FACES[p.face])) if 0<=p.face<6 else pos
        valid=(self.reachable(player,pos) and 0<=p.face<6 and p.hand in (0,1)
               and not p.border_hit and all(math.isfinite(v) and 0<=v<=1 for v in p.cursor))
        slot=36+inv.selected if p.hand==0 else 45
        item=inv.slots[slot]
        state=self._state_for_item(item)
        from .block_rules import PlanRejected
        try:
            if not valid:
                await self._correct_positions(player,(pos,adjacent));return
            if self.rules is None:
                if state is not None:
                    target=pos if self.data.replaceable(player.instance.get_block(*pos)) else adjacent
                    if self.in_view(player,target) and self.data.replaceable(player.instance.get_block(*target)):
                        occupied=False
                        if self.data.solid(state):
                            for other in player.instance.players:
                                x,y,z=other.position
                                if target[0]<x+.3 and target[0]+1>x-.3 and target[2]<z+.3 and target[2]+1>z-.3 and target[1]<y+1.8 and target[1]+1>y:
                                    occupied=True;break
                        if not occupied:await self.edit(player,target,state,used_item=item.item_id)
                        else:await self.correct(player,target)
                    else:await self.correct(player,target)
                else:await self._correct_positions(player,(pos,adjacent))
                return
            from .block_rules import BlockInteractionRules,CauldronPlan,INTERACTION_CONSUMED,relative,horizontal,DOUBLE_PLANTS
            signs = getattr(player.instance.server, '_signs', None)
            if signs is not None and signs.inventory is self.inventory:
                if await signs.use(player, inv, p, item, slot, state):
                    return
            end_portals = getattr(player.instance.server,'_end_portals',None)
            if end_portals is not None and await end_portals.use(self,player,inv,item,slot,pos):
                return
            portals = getattr(player.instance.server,'_nether_portals',None)
            if portals is not None and await portals.use(self,player,inv,item,slot,pos,adjacent,p.hand):
                return
            if not inv.sneaking:
                tnt = getattr(player.instance.server,'_tnt',None)
                if tnt is not None and await tnt.use(self,player,inv,item,slot,pos,p.hand):
                    return
                interact=self.rules.interact
                args=(player.instance,pos,player.rotation[0])
                if getattr(interact,'__func__',None) is BlockInteractionRules.interact:
                    interaction=interact(*args,item=item,may_build=player.game_mode in (0,1))
                else:interaction=interact(*args)
                if interaction is INTERACTION_CONSUMED:return
                if isinstance(interaction,CauldronPlan):
                    inventory_plan,overflow=fill_inventory(inv,slot,item,interaction.product,player.game_mode==1,self.data)
                    await self._commit_item_plan(player,inv,interaction,inventory_plan,overflow,'cauldron_overflow')
                    return
                if interaction is not None:
                    await self._commit_plan(player,interaction);return
            frames = getattr(player.instance.server, '_item_frames', None)
            if frames is not None and frames.inventory is self.inventory:
                if await frames.use(player, inv, p, item, slot):
                    return
            if item and (self.rules.is_bucket(item.item_id) or item.item_id==getattr(self.rules,'lily_item',None)):
                return  # These items use the look ray from UseItem.
            crops=getattr(self.rules,'crops',None)
            if item is not None and crops is not None and (item.item_id in crops.hoes or item.item_id==crops.meal_item):
                if player.game_mode in (0,1):
                    await self._use_crop_item(player,inv,item,slot,pos,p.face,crops)
                return
            tools = getattr(player.instance.server, '_tool_actions', None)
            if tools is not None and await tools.use(self, player, inv, item, slot, pos, adjacent, p.face, p.hand):
                return
            if state is not None:
                try:
                    place = self.rules.place
                    args = (player.instance, pos, p.face, p.cursor, *player.rotation, state)
                    block = self.rules.data.block(state) if getattr(place, '__func__', None) is BlockInteractionRules.place else None
                    if block is not None and (is_hanging_sign(block) or is_chest(block.name)):
                        plan = place(*args, sneaking=inv.sneaking)
                    else:
                        plan = place(*args)
                    await self._place_plan(player,inv,plan,p.hand)
                except PlanRejected:
                    positions=[pos,adjacent]
                    block=self.rules.data.block(state)
                    for target in (pos,adjacent):
                        if self.rules.door(block) or block.name in DOUBLE_PLANTS:
                            positions.append(relative(target,'up'))
                        if self.rules.bed(block):positions.append(relative(target,horizontal(player.rotation[0])))
                    await self._correct_positions(player,positions)
            else:await self._correct_positions(player,(pos,adjacent))
        except PlanRejected:
            await self._correct_positions(player,(pos,adjacent))
        finally:
            await c.send(BlockAck(p.sequence))


    async def _use_item(self,player,inv,p):
        if p.sequence<0:return
        try:
            if self.rules is None or p.hand not in (0,1) or player.game_mode not in (0,1):return
            slot=36+inv.selected if p.hand==0 else 45;item=inv.slots[slot]
            if item is None:return
            from .block_rules import BlockInteractionRules,PlanRejected
            x,y,z=player.position
            eye=1.27 if inv.sneaking and not inv.flying else 1.62
            if item.item_id==getattr(self.rules,'lily_item',None):
                motion=getattr(player.instance.server,'_player_motion',None)
                state=motion._states.get(player) if motion is not None else None
                if state is not None:eye=.4 if state.pose=='swimming' else 1.27 if state.pose=='crouching' else 1.62
                plan=None
                try:
                    plan=self.rules.lily_pad(player.instance,(x,y+eye,z),p.yaw,p.pitch,
                                             min(self.reach,5. if player.game_mode==1 else 4.5),player.has_chunk)
                    if plan is not None:
                        inventory_plan=copy_inventory(inv)
                        if player.game_mode==0:
                            inventory_plan.slots[slot]=item.with_count(item.count-1) if item.count>1 else None
                        await self._commit_item_plan(player,inv,plan,inventory_plan,None,'lily_pad')
                except PlanRejected:
                    if plan is not None:await self._correct_positions(player,plan.intent)
                return
            if not self.rules.is_bucket(item.item_id):return
            bucket=self.rules.bucket
            args=(player.instance,(x,y+eye,z),p.yaw,p.pitch,item.item_id,self.reach,player.has_chunk)
            try:
                if getattr(bucket,'__func__',None) is BlockInteractionRules.bucket:
                    plan=bucket(*args,sneaking=inv.sneaking)
                else:plan=bucket(*args)
            except PlanRejected:return
            if plan is None:return
            inventory_plan=copy_inventory(inv);overflow=None
            if player.game_mode==1:
                give=plan.give_item is not None and not any(stack and stack.item_id==plan.give_item for stack in inv.slots)
                if give:overflow=inventory_plan._merge(ItemStack(plan.give_item),range(9,45),self.data)
            elif plan.give_item is not None:
                result=ItemStack(plan.give_item)
                if item.count==1:inventory_plan.slots[slot]=result
                else:
                    inventory_plan.slots[slot]=item.with_count(item.count-1)
                    overflow=inventory_plan._merge(result,range(9,45),self.data)
            else:inventory_plan.slots[slot]=ItemStack(self.rules.data.items['bucket'])
            await self._commit_item_plan(player,inv,plan,inventory_plan,overflow,'bucket_overflow')
        finally:await player.connection.send(BlockAck(p.sequence))


    async def _use_crop_item(self,player,inv,item,slot,pos,face,crops):
        world=player.instance
        rng=self.rules.crop_rng
        check=None
        if item.item_id in crops.hoes:
            plan=crops.till_plan(self.rules,world,pos,face)
        else:
            light=15
            lighting=world.lighting
            target=self.rules.data.block(world.get_block(*pos))
            if lighting is not None and target.name in crops.stems:
                epoch,origin,mode,saved,revision=player.movement_epoch,player.position,player.game_mode,snapshot(inv),lighting.revision
                def check():
                    return (player.instance is world and player.movement_epoch==epoch and player.position==origin
                            and player.game_mode==mode and snapshot(inv)==saved and world.lighting is lighting
                            and lighting.revision==revision)
                try:
                    light=max(await lighting.levels(world,*pos))
                except MemoryError:return
                except RuntimeError:
                    if world.lighting is not lighting or not lighting._active:return
                    raise
                if not check():return
            plan=crops.meal_plan(self.rules,world,pos,rng,light=light)
        if plan is None:return
        inventory_plan=copy_inventory(inv)
        if player.game_mode==0:
            if item.item_id==crops.meal_item:
                inventory_plan.slots[slot]=item.with_count(item.count-1) if item.count>1 else None
            else:
                from ..world.durability import damage_stack
                maximum=self.data.item_info(item.item_id)[0]
                unbreaking=-1
                if item.enchantments:
                    from ..enchantments import landing_data
                    unbreaking=landing_data()['enchantment_registry'].index('minecraft:unbreaking')
                inventory_plan.slots[slot]=damage_stack(item,1,maximum,unbreaking,rng)
        await self._commit_item_plan(player,inv,plan,inventory_plan,None,plan.cause,check=check)

    async def _commit_item_plan(self,player,inv,plan,inventory_plan,overflow,reason,*,check=None):
        from .block_rules import BucketEmptyPlan,CauldronPlan

        before=snapshot(inv)
        mode,selected=player.game_mode,inv.selected
        pose,epoch=player.position,player.movement_epoch
        stance=inv.sneaking,inv.flying
        changed=inventory_plan.slots!=inv.slots
        allow_unchanged=isinstance(plan,(BucketEmptyPlan,CauldronPlan,CropItemPlan))
        committed=False
        batch=None
        if overflow is not None:
            batch=await prepare_drops(player,inv,(overflow,),reason)
            if batch is None:
                await self._correct_positions(player,(*plan.intent,*plan.changes));return

        def guard():
            return (snapshot(inv)==before and player.game_mode==mode and inv.selected==selected and
                    player.position==pose and player.movement_epoch==epoch and
                    (inv.sneaking,inv.flying)==stance and self.inventories.get(player) is inv and
                    (batch is None or batch.valid()) and (check is None or check()))

        def commit():
            nonlocal committed
            if batch is not None:batch.commit()
            if changed:inv.slots[:]=inventory_plan.slots;inv.bump()
            committed=True

        try:
            await self._commit_plan(player,plan,guard=guard,on_commit=commit,allow_unchanged=allow_unchanged)
        finally:
            try:
                if committed:
                    try:
                        if changed:await self.refresh_inventory(player)
                    finally:
                        if isinstance(plan,CauldronPlan):
                            await self._publish_block_sound(plan.context.instance,plan.intent[0],plan.sound)
                        elif isinstance(plan,BucketEmptyPlan):
                            await self._publish_bucket_sounds(player,plan)
                        elif isinstance(plan,CropItemPlan):
                            await self._publish_crop_use(player,plan)
            finally:
                if batch is not None:
                    try:
                        if committed:await batch.publish()
                    finally:batch.abort()

    async def _publish_crop_use(self,player,plan):
        world=plan.context.instance
        position=plan.intent[0]
        if plan.sound is not None:
            await self._publish_block_sound(world,position,plan.sound,exclude=player)
        if plan.particles is None:return
        effect,data=plan.particles
        await broadcast_block_event(world, position, effect, data)


    async def _publish_block_sound(self,instance,location,profile,*,exclude=None):
        await broadcast_block_sound(instance,location,profile,exclude=exclude)


    async def _publish_bucket_sounds(self,player,plan):
        from ..world.bucket import bucket_data
        from ..world.experience import f32

        instance=plan.context.instance
        profiles=bucket_data().sounds
        for cue in plan.sounds:
            name,category,volume,distance=profiles[cue]
            pitch=1.
            if cue=='evaporate':
                variation=(getrandbits(24)-getrandbits(24))/(1<<24)
                pitch=f32(f32(2.6)+f32(f32(variation)*f32(.8)))
            exclude=player if cue in ('water','lava','evaporate') else None
            await self._publish_block_sound(instance,plan.intent[0],(name,category,volume,pitch,distance),exclude=exclude)
