"""Optional fishing with confirmed views and bounded bobber work."""
import asyncio
import math
import random
import uuid

from ..deadlines import DeadlineQueue
from ..events import (FishingCastEvent, FishingReelEvent, InventoryChangeEvent, InventoryPacketEvent,
    PlayerDeathEvent, PlayerLeaveEvent, PlayerPositionEvent, PlayerViewEvent, PlayerWorldResetEvent)
from ..player import Player
from ..protocol.packets.effects import NamedSound, SimpleParticle
from ..protocol.packets.entities import EntityMetadata, SpawnEntity, angle_byte
from ..protocol.packets.gameplay import BlockAck, UseItem
from ..protocol.packets.vitals import EntityStatus
from ..statistics import award_stat
from ..world.arrow_physics import ArrowCollision, ArrowContext, arrow_rotation, bow_data, collision_margin, entry
from ..world.durability import damage_stack
from ..world.experience import f32
from ..world.fishing import FishCycle, cast_motion, fishing_rules, pull_vector, random_float
from ..world.item_physics import ItemPhysics
from ..world.lighting import sample_light
from ..world.native_math import trig_lookup
from .entities import LivingEntity
from .entity_replication import EntityReplication, _WRITER
from .inventory import snapshot
from .item_damage import publish_equipment_damage
from .items import ItemEntity
from .player_impulse import PlayerImpulse


class FishingBobber(FishCycle):
    __slots__ = ('owner', 'instance', 'entity_id', 'uuid', 'position', 'velocity', 'rotation', 'lure', 'luck',
                 'alive', 'on_ground', 'ground_until', 'wet', 'open_water', 'out_of_water', 'checked_water',
                 'target', 'busy', 'age', 'waiting_view', 'until_update')
    serial = taken_count = 0
    taken_by = None

    def __init__(self, owner, entity_id, position, velocity, lure, luck):
        super().__init__()
        self.owner, self.instance = owner, owner.instance
        self.entity_id, self.uuid = entity_id, uuid.uuid4()
        self.position, self.velocity, self.rotation = position, velocity, arrow_rotation(velocity)
        self.lure, self.luck = lure, luck
        self.alive = self.open_water = True
        self.on_ground = self.wet = self.busy = self.waiting_view = False
        self.out_of_water = self.ground_until = self.until_update = self.age = 0
        self.checked_water = self.target = None

    @property
    def x(self):
        return self.position[0]

    @property
    def y(self):
        return self.position[1]

    @property
    def z(self):
        return self.position[2]

    @property
    def payload(self):
        return 0 if self.target is None else self.target.entity_id + 1, self.bite > 0


class FishingModule(EntityReplication):
    """One rod per player, one deadline per bobber. Install item and vitals providers first."""

    def __init__(self, inventory, vitals, items, *, experience=None, entities=None, visibility=None,
                 max_bobbers=64, raining=None, sees_sky=None, luck=None, rng=None, auto_tick=True):
        if type(max_bobbers) is not int or not 1 <= max_bobbers <= 256:
            raise ValueError('max_bobbers must be 1..256')
        if any(hook is not None and not callable(hook) for hook in (raining, sees_sky, luck)):
            raise ValueError('fishing environment hooks must be callable')
        self.inventory = getattr(inventory, 'inventory_owner', inventory)
        self.vitals, self.items, self.experience = vitals, items, experience
        self.entities, self.visibility = entities, visibility
        self.raining, self.sees_sky, self.luck = raining, sees_sky, luck
        self.rng = random.Random() if rng is None else rng
        self.clock, self.write_timeout = vitals.clock, vitals.write_timeout
        self.max_items = self.max_visible = max_bobbers
        self.queue = DeadlineQueue(self._tick_bobber, capacity=max_bobbers+4, fanout=4, auto=auto_tick, clock=self.clock)
        self._items, self._by_owner, self._viewers, self._pending = {}, {}, {}, set()
        self._scene_version = 0
        self._active = False
        self.server = self._context = self._detach_blocks = None

    def setup(self, context):
        server = context.server
        providers = (self.inventory, self.vitals, self.items, self.experience, self.entities, self.visibility)
        parents = tuple(p._context for p in providers if p is not None)
        if (self._context is not None or any(p is None or p._closed or p.server is not server for p in parents)
            or self.items.inventory is not self.inventory
            or (self.experience is not None and self.experience.vitals is not self.vitals)
            or (self.visibility is not None and self.visibility.server is not server)):
            raise ValueError('install matching fishing providers on this server first')
        if getattr(self.inventory, '_fishing_service', None) is not None:
            raise ValueError('fishing provider already installed')
        self.rules = fishing_rules()
        self.rod_id = self.rules.data['fishing_rod']
        self.maximum = self.inventory.data.item_info(self.rod_id)[0]
        self.unbreaking = server.registries.index_of('minecraft:enchantment', 'minecraft:unbreaking')
        self.jungle = frozenset(server.registries.index_of('minecraft:worldgen/biome', name)
                                for name in self.rules.data['jungle'])
        self.kind, width, height, self.track_range, self.update_interval = self.rules.data['entity']
        self.body, self.collision = ItemPhysics(width, height), ArrowCollision()
        self.eye = bow_data()['eye_heights']
        self._context, self.server, self._active = context, server, True
        self.inventory._fishing_service = self
        context.add_async_cleanup(self.close)
        for parent in parents:
            context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(InventoryPacketEvent, self._on_packet, priority=-34)
        context.on(InventoryChangeEvent, self._on_owner_change)
        context.on(PlayerPositionEvent, self._on_owner_change, priority=20)
        context.on(PlayerViewEvent, self._on_view, priority=20)
        context.on(PlayerDeathEvent, self._on_death)
        for kind in (PlayerLeaveEvent, PlayerWorldResetEvent):
            context.on(kind, self._on_unload, priority=20)

    def hook(self, player):
        return self._by_owner.get(player)

    @staticmethod
    def _live(player):
        return player.connection.play_joined and not player.connection.closing

    def _is_rod(self, item):
        return item is not None and item.item_id == self.rod_id

    def _can_use(self, player):
        return (self._active and player.game_mode in (0, 1, 2) and self.vitals.can_act(player)
                and player.can_interact and self.inventory.menu_token(player) is None)

    def _kept(self, hook):
        p = hook.owner
        inv = self.inventory.inventories.get(p)
        return (self._active and hook.alive and hook.instance is p.instance and self.vitals.can_act(p)
                and p.can_interact and p.game_mode in (0, 1, 2) and inv is not None
                and (self._is_rod(inv.held) or self._is_rod(inv.slots[45]))
                and math.dist(hook.position, p.position) <= 32.)

    def _eligible(self, player, hook):
        return (super()._eligible(player, hook)
                and abs(hook.x-player.position[0]) <= self.track_range
                and abs(hook.z-player.position[2]) <= self.track_range
                and (player is hook.owner or (self.visibility is not None
                    and self.visibility.visible_to(player, hook.owner))))

    def _selection(self, player):
        return tuple(hook for hook in self._items.values() if self._eligible(player, hook))

    async def _refresh_viewer(self, player, selections=None, snapshots=None):
        # Identical view boundaries can still know different owners.
        await super()._refresh_viewer(player, snapshots=snapshots)

    def _spawn_packet(self, hook, exact, velocity):
        yaw, pitch = map(angle_byte, hook.rotation)
        return SpawnEntity(hook.entity_id, hook.uuid, self.kind, *exact, yaw, pitch, velocity, hook.owner.entity_id)

    def _metadata(self, hook, payload):
        entity_key, entity_type, bite_key, bite_type = self.rules.data['metadata']
        return EntityMetadata(hook.entity_id, ((entity_key, entity_type, payload[0]), (bite_key, bite_type, payload[1])))

    def _retire(self, hook):
        if hook is None or not hook.alive:
            return False
        hook.alive = False
        self._by_owner.pop(hook.owner, None)
        self._items.pop(hook.entity_id, None)
        self._scene_version += 1
        self.queue.discard(hook)
        if not self._items and self._detach_blocks is not None:
            self._detach_blocks()
            self._detach_blocks = None
        return True

    async def _remove(self, hook):
        if self._retire(hook):
            writer = _WRITER.get()
            if writer is not None and writer[0] is self and self.queue.active:
                # The connection closes inside its viewer lock. Finish removal
                # on the existing queue after that writer unwinds.
                self.queue.set(hook, self.clock())
            else:
                await self.refresh(instance=hook.instance)

    def _on_commits(self, world, changes, reset):
        for hook in self._items.values():
            if hook.instance is not world:
                continue
            cell = tuple(map(math.floor, hook.position))
            x, y, z = cell
            if changes is None:
                relevant = reset is None or (abs(x//16-reset[0]) <= 1 and abs(z//16-reset[1]) <= 1)
            else:
                relevant = any(abs(x-a)<=2 and abs(z-c)<=2 and y-2<=b<=y+2 for a,b,c,_ in changes)
            if relevant:
                hook.checked_water = None
                if hook.on_ground:
                    hook.on_ground = False
                    self.queue.set(hook, self.clock())

    async def _on_owner_change(self, event):
        hook = self.hook(event.player)
        if hook is not None and not self._kept(hook):
            await self._remove(hook)

    async def _on_view(self, event):
        hook = self.hook(event.player)
        if (hook is not None and hook.waiting_view
            and hook.owner.has_chunk(math.floor(hook.x)//16,math.floor(hook.z)//16)):
            hook.waiting_view = False
            self.queue.set(hook,self.clock())
        if self._items or event.player in self._viewers:
            await self._refresh_viewer(event.player)

    async def _on_unload(self, event):
        self._viewers.pop(event.player, None)
        self._pending.discard(event.player)
        await self._remove(self.hook(event.player))

    async def _on_death(self, event):
        self._pending.discard(event.player)
        await self._remove(self.hook(event.player))

    async def _audience(self, world, position, packets, radius):
        players = [p for p in world.players if self._live(p) and math.dist(p.position, position) <= radius]
        async def send(player):
            for packet in packets:
                if not self._active or player.instance is not world or not await self._send(player, packet):
                    break
        for start in range(0, len(players), 16):
            await asyncio.gather(*(send(p) for p in players[start:start+16]))

    def _sound(self, name, position, volume, pitch):
        return NamedSound('minecraft:entity.fishing_bobber.'+name, self.rules.data['sound_category'],
                          position, volume, pitch)

    async def _use_sound(self, name, instance, position, volume):
        pitch = f32(f32(.4) / f32(f32(random_float(self.rng) * f32(.4)) + f32(.8)))
        await self._audience(instance, position, (self._sound(name, position, volume, pitch),), 16.)

    def _source(self, p, inv, hand):
        slot = 45 if hand else 36 + inv.selected
        return (p.instance, p.position, p.rotation, p.movement_epoch, p.game_mode, slot, snapshot(inv))

    def _still(self, p, inv, hand, before):
        return (self._can_use(p) and p in self._pending and self.inventory.inventories.get(p) is inv
                and self._source(p, inv, hand) == before)

    async def _cast(self, p, inv, hand, rod, before):
        if len(self._items) + sum(owner not in self._by_owner for owner in self._pending) > self.max_items:
            return False
        motion = getattr(self.server, '_player_motion', None)
        state = motion._states.get(p) if motion is not None else None
        pose = state.pose if state is not None else 'crouching' if inv.sneaking and not inv.flying else 'standing'
        position, velocity = cast_motion(p.position, self.eye.get(pose, self.eye['standing']), *p.rotation, self.rng)
        if not p.has_chunk(math.floor(position[0])//16, math.floor(position[2])//16):
            return False
        if self.server.events.has(FishingCastEvent):
            event = await self.server.events.emit(FishingCastEvent(p, hand, rod, position, velocity))
            if event.cancelled:
                return False
        if not self._still(p, inv, hand, before) or self.hook(p) is not None:
            return False
        hook = FishingBobber(p, self.server.next_entity_id(), position, velocity, *self.rules.bonuses(rod))
        if not 0 < hook.entity_id <= 0x7fffffff:
            raise OverflowError('bobber ID outside protocol range')
        try:
            lease = self.queue.reserve(hook)
        except MemoryError:
            return False
        try:
            self._items[hook.entity_id] = self._by_owner[p] = hook
            self._scene_version += 1
            if self._detach_blocks is None:
                self._detach_blocks = self.server.observe_block_commits(self._on_commits)
            lease.commit(self.clock()+.05)
        finally:
            lease.abort()
        award_stat(p, 'used', rod.item_id)
        try:
            await self.refresh(instance=hook.instance)
        finally:
            await self._use_sound('throw', hook.instance, before[1], .5)
        return True

    def _target_live(self, target, world):
        if target is None or target.instance is not world:
            return False
        if isinstance(target, Player):
            return self.vitals.can_act(target) and target.can_interact and target.game_mode != 3
        if isinstance(target, LivingEntity):
            return self.entities.contains(target) and not target.dead
        return target.alive and self.items._items.get(target.entity_id) is target and not target.picking

    def _dimensions(self, target):
        if isinstance(target, LivingEntity):
            return target.width, target.height
        if isinstance(target, ItemEntity):
            return .25, .25
        motion = getattr(self.server, '_player_motion', None)
        state = motion._states.get(target) if motion is not None else None
        return motion.data['poses'][state.pose] if state is not None else (.6, 1.8)

    def _targets(self, hook, end):
        world, start = hook.instance, hook.position
        for target in world.players:
            if target is not hook.owner and self._target_live(target, world):
                yield target
        if self.entities is not None:
            for cx in range(math.floor(min(start[0],end[0])-2)//16, math.floor(max(start[0],end[0])+2)//16+1):
                for cz in range(math.floor(min(start[2],end[2])-2)//16, math.floor(max(start[2],end[2])+2)//16+1):
                    for identity in self.entities._cells.get((world,cx,cz), ()):
                        target = self.entities.get(identity)
                        if self._target_live(target, world):
                            yield target
        for target in self.items._near(world, *start):
            if self._target_live(target, world):
                yield target

    def _hit(self, hook, end):
        start = hook.position
        best, distance = None, math.dist(start, end)
        # The latest possible intersection is the block struck by the ray.
        obstruction = self.collision.block(ArrowContext(hook.instance), start, end, hook.owner.has_chunk)
        if obstruction is not None:
            distance = math.dist(start, obstruction[0])
        margin = collision_margin(hook.age)
        for target in self._targets(hook, end):
            x,y,z = target.position
            if max(abs(x-hook.x),abs(y-hook.y),abs(z-hook.z)) > 6:
                continue
            width, height = self._dimensions(target)
            radius = width/2 + margin
            point = entry(start, end, (x-radius,y-margin,z-radius,x+radius,y+height+margin,z+radius))
            if point is not None and math.dist(start,point) < distance:
                best, distance = target, math.dist(start,point)
        return best

    def _open(self, hook, cell):
        if hook.checked_water is None or hook.checked_water[0] != cell:
            hook.checked_water = cell, self.rules.open_water(hook.instance, cell)
        return hook.checked_water[1]

    def _sees_sky(self, world, cell):
        if self.sees_sky is not None:
            return bool(self.sees_sky(world, cell))
        x,y,z = cell
        encoder = world.encoder
        if not encoder.has_skylight:
            return False
        if world.lighting is not None and encoder.min_y <= y < encoder.min_y + encoder.height:
            snapshot = world.lighting.cached(world, x//16, z//16)
            if snapshot is not None:
                return sample_light(snapshot.light_data, x,y,z, min_y=encoder.min_y, height=encoder.height)[0] == 15
        return True

    def _water_step(self, hook, cell, height):
        vx, vy, vz = hook.velocity
        delta = hook.y + vy - cell[1] - height
        if 0 < abs(delta) < .01:
            delta += math.copysign(.1, delta)
        vy -= delta * random_float(self.rng) * .2
        if hook.bite or hook.approach > 0:
            hook.open_water = hook.open_water and hook.out_of_water < 10 and self._open(hook, cell)
        else:
            hook.open_water = True
        if height:
            hook.out_of_water = max(0, hook.out_of_water-1)
            if hook.bite:
                vy -= .1 * random_float(self.rng) * random_float(self.rng)
            above = cell[0], cell[1]+1, cell[2]
            action = hook.advance(self.rng, hook.lure,
                                  raining=self.raining is not None and self.raining(hook.instance, above),
                                  sky=self._sees_sky(hook.instance, above))
        else:
            hook.out_of_water = min(10, hook.out_of_water+1)
            action = None
        if action == 'bite':
            vy = f32(-.4 * f32(.6 + random_float(self.rng) * .4))
        return (.9*vx, vy, .9*vz), action

    def _fish_effects(self, hook, position, action):
        bubble, fishing, splash = self.rules.data['particles']
        x,y,z = position
        if action == 'bite':
            pitch = f32(1.+f32((random_float(self.rng)-random_float(self.rng)) * f32(.4)))
            point = x,y+.5,z
            return (self._sound('splash', position, .25, pitch),
                    SimpleParticle(bubble, point, (.25,0.,.25), .2, 6),
                    SimpleParticle(fishing, point, (.25,0.,.25), .2, 6))
        if action == 'wake':
            angle, distance = f32(hook.angle * f32(math.pi/180)), f32(hook.approach * f32(.1))
        elif action == 'splash':
            angle = f32(f32(random_float(self.rng)*360) * f32(math.pi/180))
            distance = f32(25. + f32(random_float(self.rng)*35.)) * .1
        else:
            return ()
        sin, cos = trig_lookup(angle), trig_lookup(angle,True)
        point = x+sin*distance, math.floor(y)+1., z+cos*distance
        state = hook.instance.get_block(math.floor(point[0]), math.floor(y), math.floor(point[2]))
        water = self.rules.water_block
        if not water.minimum <= state <= water.maximum:
            return ()
        if action == 'splash':
            return (SimpleParticle(splash, point, (.1,0.,.1), count=2+self.rng.randrange(2)),)
        packets = ()
        if random_float(self.rng) < f32(.15):
            packets = (SimpleParticle(bubble, (point[0],point[1]-.1,point[2]), (sin,.1,cos), count=1),)
        side_x, side_z = f32(cos*f32(.04)), f32(sin*f32(.04))
        return packets + (SimpleParticle(fishing, point, (side_x,.01,-side_z), 1.),
                          SimpleParticle(fishing, point, (-side_x,.01,side_z), 1.))

    async def _tick_bobber(self, hook):
        if not hook.alive:
            await self.refresh(instance=hook.instance)
            return
        if not self._kept(hook):
            await self._remove(hook)
            return
        now = self.clock()
        if hook.busy:
            self.queue.set(hook, now+.05)
            return
        if hook.on_ground:
            if now >= hook.ground_until:
                await self._remove(hook)
            return
        if not hook.owner.has_chunk(math.floor(hook.x)//16,math.floor(hook.z)//16):
            hook.waiting_view = True
            return
        hook.age += 1
        start, previous = hook.position, hook.payload
        world = hook.instance
        action = None
        if self._target_live(hook.target, world):
            _, height = self._dimensions(hook.target)
            x,y,z = hook.target.position
            hook.position = x,y+.8*height,z
        else:
            hook.target = None
            cell = tuple(map(math.floor, start))
            height = self.rules.water_height(world, cell)
            vx,vy,vz = hook.velocity
            if height and not hook.wet:
                hook.wet, hook.velocity = True, (.3*vx,.2*vy,.3*vz)
            else:
                if hook.wet:
                    (vx,vy,vz), action = self._water_step(hook,cell,height)
                if not hook.wet:
                    end = start[0]+vx,start[1]+vy,start[2]+vz
                    hook.target = self._hit(hook,end)
                if not height:
                    vy -= .03
                delta = vx,vy,vz
                if hook.target is not None:
                    hook.velocity = (0.,0.,0.)
                else:
                    order = (1,2,0) if abs(vx)<abs(vz) else (1,0,2)
                    point, clipped, grounded, blocked = self.body.clip(world,start,delta,{},axis_order=order)
                    hook.position, hook.on_ground = point, grounded
                    hook.velocity = tuple(.92*v if d==v and not blocked else 0. for v,d in zip(delta,clipped))
                    if grounded:
                        hook.ground_until = now+60.
        if not self._kept(hook):
            await self._remove(hook)
            return
        self._scene_version += 1
        hook.until_update -= 1
        publish = previous != hook.payload or hook.until_update <= 0 or hook.on_ground
        self.queue.set(hook, hook.ground_until if hook.on_ground else now+.05)
        if publish:
            hook.until_update = self.update_interval
            await self.refresh(instance=world)
        if action and hook.alive and (packets := self._fish_effects(hook, start, action)):
            await self._audience(world, start, packets, 32.)

    def _pull(self, hook, target):
        delta = pull_vector(hook.owner.position, hook.position)
        if isinstance(target, ItemEntity):
            self.items.push(target,delta)
        elif isinstance(target, LivingEntity):
            motion = target._owner._motion
            if motion is not None:
                motion.push(target,delta)
        else:
            motion = getattr(self.server,'_player_motion',None)
            state = motion._ensure(target) if motion is not None else None
            if state is not None:
                plan = PlayerImpulse(motion, target, state, tuple(a+b for a,b in zip(state.velocity,delta)))
                if plan.commit():
                    return plan
        return None

    async def _pulled(self, hook, target, impulse):
        packet = EntityStatus(hook.entity_id,self.rules.data['reel_event'])
        for player, viewer in tuple(self._viewers.items()):
            async with viewer.lock:
                seen = viewer.seen.get(hook.entity_id)
                if (self._viewers.get(player) is not viewer or seen is None
                    or not seen.spawned or player.instance is not hook.instance):
                    continue
                if player is target:
                    if seen.payload is None or seen.payload[0] != target.entity_id+1:
                        continue
                    if impulse is not None:
                        # The local client applies this event as an additive pull.
                        impulse.owner = False
                await self._send(player,packet)

    async def _reel(self, p, inv, hand, rod, before, hook):
        if not self._kept(hook):
            await self._remove(hook)
            return False
        item_batch = xp_batch = impulse = target = target_position = caught = None
        committed = False
        world, owner_position, _, _, mode, slot, _ = before
        points, wear = 0, 0
        hook.busy = True
        try:
            cell = tuple(map(math.floor,hook.position))
            treasure = hook.open_water and hook.out_of_water < 10 and self._open(hook,cell) if hook.bite else False
            if self._target_live(hook.target,world):
                target = hook.target
                target_position = target.position
                wear = 3 if isinstance(target,ItemEntity) else 5
            elif hook.bite:
                bonus = 0. if self.luck is None else self.luck(p)
                if not math.isfinite(bonus) or not -64 <= bonus <= 64:
                    raise ValueError('fishing luck must be in -64..64')
                jungle = world.get_biome(*cell) in self.jungle
                caught = self.rules.catch(self.rng,open_water=treasure,luck=hook.luck+bonus,jungle=jungle)
                wear = 1
                if caught is not None:
                    velocity = pull_vector(owner_position,hook.position,catch=True)
                    item_batch = self.items.reserve(world,((caught,hook.position,velocity),),pickup_delay=0.,speed_limit=4.)
                    item_batch.prepare()
                    if self.experience is not None:
                        points = self.rng.randrange(1,7)
                        x,y,z = owner_position
                        xp_batch = self.experience.reserve(world,points,(x,y+.5,z+.5),exact_values=True)
            if hook.on_ground:
                wear = 2
            if self.server.events.has(FishingReelEvent):
                event = await self.server.events.emit(FishingReelEvent(p,hand,rod,hook,target,caught,points))
                if event.cancelled:
                    return False
            if (not self._still(p,inv,hand,before) or not self._kept(hook)
                or (target is not None and (not self._target_live(target,world) or target.position != target_position))
                or (item_batch is not None and not item_batch.valid()) or (xp_batch is not None and not xp_batch.valid())
                or (treasure and not self._open(hook,cell))):
                return False
            after = rod if not wear or mode == 1 else damage_stack(rod,wear,self.maximum,self.unbreaking,self.rng)
            if item_batch is not None:
                item_batch.commit()
            if xp_batch is not None:
                xp_batch.commit()
            if target is not None:
                impulse = self._pull(hook,target)
            if after != rod:
                inv.slots[slot] = after
                inv.bump()
            committed = True
            stats = getattr(self.server, '_statistics_service', None)
            if stats is not None:
                if caught is not None and caught.item_id in stats.data.fish:
                    stats.add(p, 'custom', 'fish_caught')
                if after is None:
                    stats.add(p, 'broken', rod.item_id)
            if target is not None:
                await self._pulled(hook,target,impulse)
            return True
        except MemoryError:
            if committed:
                raise
            return False
        finally:
            hook.busy = False
            if item_batch is not None:
                item_batch.abort()
            if xp_batch is not None:
                xp_batch.abort()
            if committed:
                self._retire(hook)
                try:
                    await self.refresh(instance=world)
                finally:
                    try:
                        if item_batch is not None:
                            await item_batch.publish()
                        elif isinstance(target,ItemEntity):
                            await self.items.refresh(instance=world)
                        elif isinstance(target,LivingEntity):
                            await self.entities.refresh(instance=world)
                        elif impulse is not None:
                            await impulse.publish()
                    finally:
                        try:
                            if xp_batch is not None:
                                await xp_batch.publish()
                        finally:
                            if after != rod:
                                await publish_equipment_damage(self.inventory,p,((slot,after is None,48 if hand else 47),))
                            await self._use_sound('retrieve', world, owner_position, 1.)

    async def use(self,p,hand):
        """Cast or retrieve from the canonical stack in the selected hand."""
        if hand not in (0,1) or p in self._pending or not self._can_use(p):
            return False
        inv = self.inventory.inventories.get(p)
        if inv is None:
            return False
        rod = inv.slots[45 if hand else 36+inv.selected]
        if not self._is_rod(rod):
            return False
        before = self._source(p,inv,hand)
        hook = self.hook(p)
        self._pending.add(p)
        try:
            if hook is None:
                return await self._cast(p,inv,hand,rod,before)
            return not hook.busy and await self._reel(p,inv,hand,rod,before,hook)
        finally:
            self._pending.discard(p)

    async def _on_packet(self,event):
        packet, p, inv = event.packet,event.player,event.inventory
        if event.handled or not isinstance(packet,UseItem) or packet.hand not in (0,1):
            return
        if not self._is_rod(inv.slots[45 if packet.hand else 36+inv.selected]):
            return
        event.handled = True
        try:
            if (packet.sequence >= 0 and self._can_use(p) and math.isfinite(packet.yaw)
                and math.isfinite(packet.pitch) and -90 <= packet.pitch <= 90):
                handler = p._handler
                before = handler._position_snapshot()
                source = p.instance, p.movement_epoch
                handler.yaw, handler.pitch = (packet.yaw+180)%360-180, packet.pitch
                await handler._notify_position(before,reset_movement=False)
                if (p.instance,p.movement_epoch) == source:
                    await self.use(p,packet.hand)
        finally:
            if packet.sequence >= 0:
                await self.vitals._send(p,BlockAck(packet.sequence))

    async def tick(self):
        return await self.queue.step()

    async def close(self):
        self._active = False
        if getattr(self.inventory,'_fishing_service',None) is self:
            del self.inventory._fishing_service
        self._pending.clear()
        writer = _WRITER.get()
        if writer is not None and writer[0] is self:
            self._viewers.pop(writer[1],None)
        await self.queue.close()
        for hook in tuple(self._items.values()):
            self._retire(hook)
        await self.refresh()
        self._viewers.clear()
