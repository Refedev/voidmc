"""Opt-in End frame activation, player portals and the first return credits."""
import asyncio
from collections import OrderedDict
from math import floor
import time

from ..events import (BlocksChangedEvent, PacketReceiveEvent, PlayerLeaveEvent,
                      PlayerPositionEvent, PlayerViewEvent, PlayerWorldChangedEvent, PlayerWorldResetEvent)
from ..game_data import game_data
from ..gamerules import world_game_rule
from ..protocol.packets.gameplay import LevelEvent
from ..protocol.packets.play import GameEvent, GAME_EVENT_WIN_GAME
from ..protocol.packets.signs import BlockEntityData
from ..protocol.packets.vitals import ClientCommand
from ..world.blocks import AIR_STATES
from ..world.end_portal import END_ARRIVAL, EndPortalGeometry, EndPortalSquare, landing_cells
from .block_interaction import broadcast_changes
from .block_rules import BlockPlan, _Context
from .inventory import snapshot


_END_PORTAL_ENTITY_TYPE = 14  # BuiltInRegistries.BLOCK_ENTITY_TYPE in Java 26.1.
_EMPTY_TAG = b'\x0a\x00'
_ADD_EYE, _OPEN_PORTAL, _TRAVEL = 1503, 1038, 1032
_COOLDOWN_TICKS = 10


class EndPortalModule:
    """End portals linking an Overworld to an End instance. No periodic worker."""

    def __init__(self,overworld,end,*,entities=None,max_portals=128,max_credit_profiles=1024,credits=True,clock=time.monotonic):
        if any(type(limit) is not int or not 1<=limit<=16384 for limit in (max_portals,max_credit_profiles)):
            raise ValueError('invalid End portal capacity')
        self.overworld,self.end = overworld,end
        self.max_portals,self.max_credit_profiles = max_portals,max_credit_profiles
        self.credits,self.clock = credits,clock
        self.server = self.geometry = None
        self._portals,self._columns = set(),{}
        self._credited,self._credits = OrderedDict(),set()
        self._cooldown,self._travelling = {},set()
        self.entities = entities
        self._living_pending,self._living_delay = {},{}

    def setup(self,context):
        server = context.server
        if (self.server is not None or hasattr(server,'_end_portals')
                or any(server.instances.get(getattr(world,'name',None)) is not world or world is None
                       for world in (self.overworld,self.end))
                or self.overworld.encoder.dimension!='minecraft:overworld'
                or self.end.encoder.dimension!='minecraft:the_end'):
            raise ValueError('End portals require a registered Overworld and End')
        if self.entities is not None:
            parent = self.entities._context
            if parent is None or parent._closed or not self.entities._active or parent.server is not server:
                raise ValueError('install matching living entities first')
            context.add_cleanup(parent.add_async_cleanup(self._detach_living))
            context.add_cleanup(self.entities.observe_removals(self._forget_living))
        self.server = server
        self.geometry = EndPortalGeometry()
        self._eye = game_data().item_id('ender_eye')
        self._types = {self.geometry.portal:_END_PORTAL_ENTITY_TYPE}
        server._end_portals = self
        context.add_cleanup(self._clear)
        context.add_cleanup(server.observe_block_commits(self._on_blocks))
        context.add_cleanup(server.observe_instance_removals(self._removed))
        context.add_cleanup(server.provide_block_entities(self,section_data=True))
        context.on(PlayerPositionEvent,self._observe)
        context.on(PlayerViewEvent,self._observe)
        context.on(PlayerLeaveEvent,self._leave)
        context.on(PlayerWorldResetEvent,self._reset)
        context.on(PlayerWorldChangedEvent,self._changed)
        if self.credits:
            context.add_action_guard(lambda player: player not in self._credits)
            context.on(PacketReceiveEvent,self._packet,priority=-200)

    def _clear(self):
        self._clear_contacts()
        if self.server is not None:
            del self.server._end_portals
        self.server = None
        self._portals.clear()
        self._columns.clear()
        self._credited.clear()
        self._credits.clear()
        self._cooldown.clear()
        self._travelling.clear()

    def _registered(self,world):
        return (self.server is not None and world is not None and self.server.instances.get(world.name) is world)

    def _owned(self,world):
        return world in (self.overworld,self.end) and self._registered(world)

    def _room(self,world,square):
        return (world,square) in self._portals or len(self._portals)<self.max_portals

    def _remember(self,world,square):
        self._portals.add((world,square))
        for chunk in square.chunks():
            self._columns.setdefault((world,*chunk),set()).add(square)
        if self.entities is not None:
            self.entities._end_portals = self

    def _forget(self,world,square):
        self._portals.discard((world,square))
        for chunk in square.chunks():
            key = world,*chunk
            column = self._columns[key]
            column.discard(square)
            if not column:
                self._columns.pop(key)
        if not self._columns:
            self._clear_contacts()
        elif self._living_pending:
            for entity, pending in tuple(self._living_pending.items()):
                if pending == (world,square):
                    self._living_pending.pop(entity)

    def _removed(self,world):
        for owner,square in tuple(self._portals):
            if owner is world:
                self._forget(owner,square)

    def _on_blocks(self,world,changes,reset):
        if not self._columns or not self._owned(world):
            return
        if changes is None:
            candidates = ({square for owner,square in self._portals if owner is world} if reset is None
                          else tuple(self._columns.get((world,*reset),())))
        else:
            candidates = set()
            for x,y,z,state in changes:
                if state==self.geometry.portal:
                    continue
                for square in self._columns.get((world,x//16,z//16),()):
                    sx,sy,sz = square.center
                    if y==sy and abs(x-sx)<=1 and abs(z-sz)<=1:
                        candidates.add(square)
        for square in candidates:
            if not any(world.get_block(*cell)==self.geometry.portal for cell in square.interior()):
                self._forget(world,square)

    def chunk_block_entities(self,world,cx,cz,section_data):
        if self._owned(world):
            for x,y,z,kind in world.encoder.select_blocks(section_data,self._types):
                yield BlockEntityData((cx*16+x,y,cz*16+z),kind,b'\0')

    def block_entity_at(self,world,position):
        if self._owned(world) and world.get_block(*position)==self.geometry.portal:
            return BlockEntityData(position,_END_PORTAL_ENTITY_TYPE,_EMPTY_TAG)
        return None

    async def _publish(self,world,changes,expected):
        if changes:
            events = self.server.events
            if events.has(BlocksChangedEvent):
                await events.emit(BlocksChangedEvent(world,tuple((p,expected[p],state) for p,state in changes.items())))
            current = {p:s for p,s in changes.items() if world.get_block(*p)==s}
            await broadcast_changes(world,current,previous=expected)

    async def _send(self,player,packet):
        connection = player.connection
        if connection.closing:
            return
        try:
            async with asyncio.timeout(.25):
                await connection.send(packet)
        except (OSError,TimeoutError):
            await connection.close()

    async def _effect(self,world,position,effect,*,global_event=False):
        global_event = global_event and world_game_rule(world,'global_sound_events',True)
        packet = LevelEvent(effect,position,0,global_event)
        for player in tuple(world.players):
            if (player.instance is world and player.connection.play_joined and
                    (global_event or sum((v-p-.5)**2 for v,p in zip(player.position,position))<64**2)):
                await self._send(player,packet)

    async def _show_portal(self,world,square,changes):
        for cell in square.interior():
            if changes.get(cell)==self.geometry.portal and world.get_block(*cell)==self.geometry.portal:
                await world.publish_block_entity(cell)
        for player in tuple(world.players):
            if player.instance is world:
                await self._at_portal(player)
        # A newly opened portal can surround an already stationary body.
        owner = self.entities
        if owner is not None and owner._end_portals is self and (world,square) in self._portals:
            from .entities import _max_body_radius
            x,_,z = square.center
            pad = _max_body_radius()
            for cx in range(floor(x-1-pad)//16, floor(x+2+pad)//16+1):
                for cz in range(floor(z-1-pad)//16, floor(z+2+pad)//16+1):
                    for identity in owner._cells.get((world,cx,cz),()):
                        self.notice_living(owner.get(identity))
            if self._living_pending:
                await owner.refresh(instance=world)

    def _clear_contacts(self):
        if self.entities is not None and self.entities._end_portals is self:
            self.entities._end_portals = None
        self._living_pending.clear()
        self._living_delay.clear()

    async def _detach_living(self):
        self._clear_contacts()
        self.entities = None

    def _forget_living(self,entity):
        self._living_pending.pop(entity,None)
        self._living_delay.pop(entity.entity_id,None)

    def _living_contact(self,entity):
        world = entity.instance
        if world is not self.overworld and world is not self.end:
            return None
        x,_,z = entity.position
        r = entity.width/2
        for cx in range(floor(x-r)//16, floor(x+r)//16+1):
            for cz in range(floor(z-r)//16, floor(z+r)//16+1):
                for square in self._columns.get((world,cx,cz),()):
                    for cell in square.contacts(entity.position,entity.width,entity.height):
                        if world.get_block(*cell) == self.geometry.portal:
                            return square

    def notice_living(self,entity):
        """Only live contacts are retained, at most one per registered entity."""
        self._living_pending.pop(entity,None)
        square = self._living_contact(entity)
        if square is None or not self.entities._gateway_eligible(entity):
            return
        if self._living_delay.get(entity.entity_id,0.) > self.clock():
            return
        self._living_pending[entity] = entity.instance,square

    def _fits(self,entity,world,point,checks):
        from ..world.item_physics import ItemPhysics
        x,y,z = point
        r = entity.width/2
        if y < world.encoder.min_y or y+entity.height > world.encoder.min_y+world.encoder.height:
            return False
        if abs(x)+r >= 30_000_000 or abs(z)+r >= 30_000_000:
            return False
        border = getattr(self.server,'_world_border',None)
        if border is not None:
            left,right,near,far = border.bounds(world)
            if x-r < left or x+r > right or z-r < near or z+r > far:
                return False
        redstone = getattr(self.server,'_redstone',None)
        stationary = redstone is None or not redstone.pistons.chunks
        key = world,world._edit_revision,x,y,z,entity.width,entity.height
        if stationary and key in checks:
            return checks[key]
        solver = ItemPhysics(entity.width,entity.height)
        _,_,grounded,stuck = solver.clip(world,point,(0.,-.0625,0.),{})
        if stationary and len(checks) < 64:
            checks[key] = grounded and not stuck
        return grounded and not stuck

    async def flush_living(self,instance):
        """Revalidate contact after platform publication, then transfer without a tick task."""
        owner = self.entities
        moved = False
        # Share static geometry only for this publication. A synchronous
        # cell observer may edit the landing between two transfers.
        checks = {}
        platform_revision = None
        platform_ready = False
        for entity, pending in tuple(self._living_pending.items()):
            world,square = pending
            if instance is not None and world is not instance:
                continue
            if self._living_pending.get(entity) is not pending:
                continue
            self._living_pending.pop(entity)
            destination = self.end if world is self.overworld else self.overworld
            if (not owner._can_transfer(entity,destination) or entity.instance is not world
                    or self._living_contact(entity) != square):
                continue
            if destination is self.end and platform_revision != self.end._edit_revision:
                try:
                    platform = self._landing(build=True)
                except MemoryError:
                    platform = None
                if platform and platform[0]:
                    await self._publish(self.end,*platform)
                    if self.entities is not owner or owner._end_portals is not self:
                        break
                    checks.clear()
                    platform = self._landing()
                    if (not owner._can_transfer(entity,destination) or entity.instance is not world
                            or self._living_contact(entity) != square):
                        continue
                platform_revision = self.end._edit_revision
                platform_ready = platform is not None
            if destination is self.end and not platform_ready:
                continue
            point = END_ARRIVAL if destination is self.end else destination.spawn
            if not self._fits(entity,destination,point,checks):
                continue
            if owner._transfer(entity,destination,point,entity.rotation):
                # The same unmounted dimension-change delay used by End gateways.
                self._living_delay[entity.entity_id] = self.clock()+300/20
                self._living_pending.pop(entity,None)
                moved = True
        return moved

    async def use(self,actions,player,inventory,item,slot,position):
        world = player.instance
        if world is not self.overworld or not self._owned(world) or item is None or item.item_id!=self._eye or player.game_mode not in (0,1):
            return False
        ctx = _Context(world)
        facing = self.geometry.empty.get(ctx.original(position))
        if facing is None:
            return False
        ctx.put(position,self.geometry.frames[facing][1])
        square = self.geometry.completed(ctx.read,position,facing)

        def protected():
            return any(ctx.original(cell) not in AIR_STATES and ctx.original(cell)!=self.geometry.portal
                       and world._block_entity_at(cell) is not None for cell in square.interior())

        if square is not None:
            if not self._room(world,square) or protected():
                await actions.correct(player,position)
                return True
            for cell in square.interior():
                ctx.put(cell,self.geometry.portal)
        before = snapshot(inventory)
        actor = player.game_mode,player.position,player.movement_epoch
        consumed = player.game_mode==0

        def valid():
            return (self._owned(world) and actions.inventories.get(player) is inventory and snapshot(inventory)==before
                    and actor==(player.game_mode,player.position,player.movement_epoch)
                    and (square is None or (self._room(world,square) and not protected())))

        committed = False

        def commit():
            nonlocal committed
            committed = True
            if consumed:
                inventory.slots[slot] = item.with_count(item.count-1) if item.count>1 else None
                inventory.bump()
            if square is not None:
                self._remember(world,square)

        try:
            await actions._commit_plan(player,BlockPlan(ctx,'interact',(position,)),guard=valid,on_commit=commit,
                                       used_item=item.item_id,whole_block_loot=square is not None)
        finally:
            if committed and consumed:
                await actions.refresh_inventory(player)
        if committed and self._owned(world):
            await self._effect(world,position,_ADD_EYE)
            if square is not None:
                await self._effect(world,square.center,_OPEN_PORTAL,global_event=True)
                await self._show_portal(world,square,ctx.changes)
        return True

    async def open_exit(self,center):
        """Open a 3×3 End exit with a clear interior. The application decides when."""
        return await self._open_square(self.end,center,framed=False)

    async def register_exit(self,center):
        """Adopt a complete exit built by a separate world policy without rewriting it."""
        world = self.end
        square = EndPortalSquare(tuple(center))
        if not self._owned(world) or not self._room(world,square):
            return False
        cells = dict.fromkeys(square.interior(),self.geometry.portal)
        if not all(world.get_block(*p)==state for p,state in cells.items()):
            return False
        self._remember(world,square)
        await self._show_portal(world,square,cells)
        return True

    async def open_ring(self,center):
        """Register and open an Overworld ring with twelve inward frames and eyes."""
        return await self._open_square(self.overworld,center,framed=True)

    async def _open_square(self,world,center,*,framed):
        if not self._owned(world):
            return False
        if len(center)!=3 or any(type(value) is not int for value in center):
            raise ValueError('integer End portal center required')
        square = EndPortalSquare(tuple(center))
        if not self._room(world,square):
            return False
        ctx = _Context(world)
        if not all(ctx.inside(cell) for cell in square.interior()):
            return False
        if framed and not all(ctx.original(cell)==self.geometry.frames[face][1] for cell,face in square.frame()):
            return False
        for cell in square.interior():
            if ctx.original(cell) not in AIR_STATES and ctx.original(cell)!=self.geometry.portal:
                return False
            ctx.put(cell,self.geometry.portal)
        if ctx.changes and not world.set_blocks(((*cell,state,False) for cell,state in ctx.changes.items()),expected=ctx.expected):
            return False
        self._remember(world,square)
        await self._publish(world,ctx.changes,ctx.expected)
        if self._owned(world):
            await self._show_portal(world,square,ctx.changes)
        return True

    def _landing(self,*,build=False):
        if not self._owned(self.end):
            return None
        border = getattr(self.server,'_world_border',None)
        if border is not None:
            min_x,max_x,min_z,max_z = border.bounds(self.end)
            if not (min_x<=END_ARRIVAL[0]<max_x and min_z<=END_ARRIVAL[2]<max_z):
                return None
        changes,expected = {},{}
        for x,y,z,is_floor in landing_cells():
            cell = x,y,z
            state = self.end.get_block(*cell)
            if is_floor and state==self.geometry.obsidian or not is_floor and state in AIR_STATES:
                continue
            if not build or not is_floor or state not in AIR_STATES:
                return None
            expected[cell] = state
            changes[cell] = self.geometry.obsidian
        if changes and not self.end.set_blocks(((*p,s,False) for p,s in changes.items()),expected=expected):
            return None
        return changes,expected

    def _contact(self,player):
        world = player.instance
        px,_,pz = player.position
        if not self._columns:
            return None
        for cx in range(floor(px-.3)//16,floor(px+.3)//16+1):
            for cz in range(floor(pz-.3)//16,floor(pz+.3)//16+1):
                for square in self._columns.get((world,cx,cz),()):
                    for x,y,z in square.contacts(player.position):
                        if player.has_chunk(x//16,z//16) and world.get_block(x,y,z)==self.geometry.portal:
                            return x,y,z
        return None

    async def _observe(self,event):
        await self._at_portal(event.player)

    async def _at_portal(self,player):
        world = player.instance
        if not self._owned(world) or not player.can_interact or player.game_mode==3:
            return
        contact = self._contact(player)
        if player in self._cooldown:
            ready = self._cooldown[player]
            if ready is None:
                x,_,z = player.position
                if contact is None and player.has_chunk(floor(x)//16,floor(z)//16):
                    self._cooldown[player] = self.clock()+_COOLDOWN_TICKS/20
                return
            if ready>self.clock():
                if contact is not None:
                    self._cooldown[player] = None
                return
            self._cooldown.pop(player,None)
        if contact is None:
            return
        if world is self.end:
            if self.credits and player.uuid not in self._credited and self._registered(self.overworld):
                self._credits.add(player)
                self._credited[player.uuid] = None
                if len(self._credited)>self.max_credit_profiles:
                    self._credited.popitem(last=False)
                await self._send(player,GameEvent(GAME_EVENT_WIN_GAME))
            else:
                self._return(player,contact)
            return
        try:
            platform = self._landing(build=True)
        except MemoryError:
            return
        if platform is None:
            return
        changes,expected = platform
        if changes:
            await self._publish(self.end,changes,expected)

        def ready_to_enter():
            return (self._owned(world) and player.instance is world and self._contact(player)==contact
                    and self._landing() is not None)

        def entering(point,rotation):
            self._travelling.add(player)
            return point,rotation,None

        if ready_to_enter():
            player._handler.request_transfer(self.end,END_ARRIVAL,(90.,player.rotation[1]),_COOLDOWN_TICKS,
                                             guard=ready_to_enter,resolve=entering)

    def _return(self,player,contact=None):
        home = player.spawn_instance
        if not self._registered(home) or home is self.end:
            home = self.overworld
        if not self._registered(home):
            return False
        sleep = getattr(self.server,'_sleep_service',None)
        bed = sleep.spawn_point(player) if sleep is not None else None
        if bed is not None and self._registered(bed.instance) and bed.instance is not self.end:
            home = bed.instance
        point = player.spawn if home is player.spawn_instance else home.spawn

        def valid():
            return (self._owned(self.end) and player.instance is self.end and self._registered(home)
                    and (contact is None or self._contact(player)==contact))

        def resolve(position,rotation):
            service = getattr(self.server,'_sleep_service',None)
            self._travelling.add(player)
            mechanisms = getattr(self.server,'_mechanisms',None)
            if mechanisms is not None:
                arrival = mechanisms.anchor_arrival(player,consume=False)
                if arrival is not None:
                    return arrival
            saved = service.resolve_bed_spawn(player,home) if service is not None else None
            return (*saved,None) if saved is not None else (position,rotation,None)

        return player._handler.request_transfer(home,point,portal_cooldown=_COOLDOWN_TICKS,
                                                guard=valid,resolve=resolve)

    async def _packet(self,event):
        if not isinstance(event.packet,ClientCommand) or event.packet.action!=0 or event.cancelled:
            return
        player = event.connection.play.player
        if player not in self._credits:
            return
        self._credits.remove(player)
        if player.can_interact:
            event.cancelled = True
            if not self._return(player):
                await player.disconnect('End dönüş dünyası kullanılamıyor')

    def _leave(self,event):
        player = event.player
        self._credits.discard(player)
        self._cooldown.pop(player,None)
        self._travelling.discard(player)

    def _reset(self,event):
        if not event.preserve_data:
            self._leave(event)

    async def _changed(self,event):
        player = event.player
        if player not in self._travelling:
            self._cooldown.pop(player,None)
            return
        self._travelling.remove(player)
        self._cooldown[player] = None
        if event.instance is self.end:
            await self._send(player,LevelEvent(_TRAVEL,(0,0,0),0))
