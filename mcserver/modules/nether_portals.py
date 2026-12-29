"""Optional Nether portal linking between two explicitly selected instances."""
import asyncio
from dataclasses import dataclass
from itertools import islice
import math
import random
import time

from ..events import (BlocksChangedEvent, GameRulesChangedEvent, PlayerLeaveEvent,
                      PlayerPositionEvent, PlayerViewEvent, PlayerWorldChangedEvent, PlayerWorldResetEvent)
from ..game_data import game_data
from ..gamerules import game_rule_data, world_game_rule
from ..log import get_logger
from ..interaction_data import interaction_data
from ..protocol.packets.gameplay import LevelEvent
from ..world.border import MAX_BORDER_COORDINATE
from ..world.durability import damage_stack
from ..world.nether_portal import (FRAME_CHANGES, FRAME_DEPENDENCIES, PortalFrame,
                                   PortalGeometry, clamp)
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import BlockPlan, _Context
from .inventory import snapshot
from .item_damage import publish_equipment_damage


PORTAL_RULES = ('allow_entering_nether_using_portals', 'players_nether_portal_creative_delay',
                'players_nether_portal_default_delay')
_TICK_SECONDS = .05
_COOLDOWN_TICKS = 10
_LIVING_BATCH = 64
# Unmounted dimension-change delay, also used by the End gateways.
_LIVING_DELAY = 300 * _TICK_SECONDS
_PORTAL_TRAVEL_SOUND = 1032
_EXIT_RADIUS = 4
_GROUNDED_EXIT_RADIUS = 16
_EXIT_VERTICAL = (0, -1, 1, -2, 2, -3, 3, -4, 4)


@dataclass(slots=True)
class _Charge:
    world: object
    age: int = 0


class NetherPortalModule:
    """Light frames and transfer players and optionally living entities."""

    def __init__(self, overworld, nether, *, entities=None, max_frames=128, max_players=128, auto_tick=True, clock=time.monotonic):
        for limit in (max_frames, max_players):
            if type(limit) is not int or not 1 <= limit <= 4096:
                raise ValueError('portal limits must be 1..4096')
        self.overworld, self.nether = overworld, nether
        self.max_frames, self.max_players = max_frames, max_players
        self.auto_tick, self.clock = auto_tick, clock
        self.server = None
        self._worker = None
        self._ticking = False
        self._frames, self._index = {}, {}
        self._dirty, self._charges, self._blocked = set(), {}, {}
        self._pending_ignitions = set()
        self._fire_states = frozenset()
        self.entities = entities
        self._living_pending, self._living_blocked = {}, {}
        self._failed_site = None

    def setup(self, context):
        server = context.server
        if (self.server is not None or hasattr(server, '_nether_portals')
                or any(server.instances.get(getattr(world, 'name', None)) is not world or world is None
                       for world in (self.overworld, self.nether))
                or (self.overworld.encoder.dimension, self.nether.encoder.dimension)
                   != ('minecraft:overworld', 'minecraft:the_nether')):
            raise ValueError('Nether portals require a registered Overworld and Nether')
        if self.entities is not None:
            parent = self.entities._context
            if parent is None or parent._closed or not self.entities._active or parent.server is not server:
                raise ValueError('install matching living entities first')
            context.add_cleanup(parent.add_async_cleanup(self._detach_living))
            context.add_cleanup(self.entities.observe_removals(self._forget_living))
        data = game_data()
        self.geometry = PortalGeometry()
        blocks = interaction_data().by_name
        self._fire_states = frozenset(
            s for name in ('fire', 'soul_fire') for s in range(blocks[name].minimum, blocks[name].maximum + 1)
        )
        self._flint, self._charge = (data.item_id(item) for item in ('flint_and_steel', 'fire_charge'))
        self._unbreaking = server.registries.index_of('minecraft:enchantment', 'minecraft:unbreaking')
        self._defaults = {name: default for name, default, *_ in game_rule_data()['rules'] if name in PORTAL_RULES}
        self.server = server
        server._nether_portals = self
        context.add_cleanup(server.observe_block_commits(self._on_commits))
        context.add_cleanup(server.observe_instance_removals(self._on_remove))
        context.add_async_cleanup(self.close)
        context.on(PlayerPositionEvent, self._on_player)
        context.on(PlayerViewEvent, self._on_view)
        context.on(PlayerLeaveEvent, self._on_leave)
        context.on(PlayerWorldResetEvent, self._on_reset)
        context.on(PlayerWorldChangedEvent, self._on_transfer)
        context.on(GameRulesChangedEvent, self._on_rules)

    def _owned(self, world):
        return (self.server is not None and world in (self.overworld, self.nether)
                and self.server.instances.get(world.name) is world)

    def _other(self, world):
        return self.nether if world is self.overworld else self.overworld

    def frames(self, world):
        """Return the currently indexed frame geometry for this world."""
        return tuple(frame for owner, frame in self._frames if owner is world)

    def _can_index(self, world, frame):
        return self._owned(world) and ((world, frame) in self._frames or len(self._frames) < self.max_frames)

    def _remember(self, world, frame):
        key = world, frame
        if key in self._frames:
            return
        self._frames[key] = None
        for chunk in frame.chunks():
            self._index.setdefault((world, *chunk), set()).add(frame)
        for player in tuple(world.players):
            if frame.touches(player.position):
                self._observe(player)
        if self.entities is not None:
            self.entities._nether_portals = self
            self._scan_frame(world, frame)

    def _forget(self, world, frame):
        key = world, frame
        self._frames.pop(key, None)
        self._dirty.discard(key)
        for chunk in frame.chunks():
            bucket = self._index[world, *chunk]
            bucket.discard(frame)
            if not bucket:
                self._index.pop((world, *chunk))
        if not self._frames:
            self._clear_contacts()
        elif self.entities is not None:
            self._scan_frame(world, frame)

    def _clear_contacts(self):
        if self.entities is not None and self.entities._nether_portals is self:
            self.entities._nether_portals = None
        self._living_pending.clear()
        self._living_blocked.clear()
        self._failed_site = None

    async def _detach_living(self):
        self._clear_contacts()
        self.entities = None

    def _forget_living(self, entity):
        self._living_pending.pop(entity, None)
        self._living_blocked.pop(entity, None)

    def _scan_frame(self, world, frame):
        """A stationary entity can gain or lose contact when the frame changes."""
        from .entities import _max_body_radius
        owner = self.entities
        if not owner._cells:
            return
        pad = _max_body_radius()
        x, _, z = frame.base
        end_x, _, end_z = frame.cell(frame.width-1, 0)
        for cx in range(math.floor(x-pad)//16, math.floor(end_x+1+pad)//16+1):
            for cz in range(math.floor(z-pad)//16, math.floor(end_z+1+pad)//16+1):
                for identity in owner._cells.get((world, cx, cz), ()):
                    entity = owner.get(identity)
                    if frame.touches(entity.position, entity.width, entity.height):
                        self.notice_living(entity)

    def _living_contact(self, entity):
        world = entity.instance
        if world is not self.overworld and world is not self.nether:
            return None
        x, _, z = entity.position
        # The frame index already includes the one-block fringe.
        extra = max(0., entity.width / 2 - 1.)
        for cx in range(math.floor(x-extra)//16, math.floor(x+extra)//16+1):
            for cz in range(math.floor(z-extra)//16, math.floor(z+extra)//16+1):
                for frame in self._index.get((world, cx, cz), ()):
                    if frame.touches(entity.position, entity.width, entity.height):
                        return frame

    def notice_living(self, entity):
        """Keep one contact per live body. No timer runs for an occupied exit."""
        frame = self._living_contact(entity)
        world = entity.instance
        blocked = self._living_blocked.get(entity)
        if blocked is not None:
            destination, until = blocked
            if world is not destination or (until is not None and until <= self.clock()):
                self._living_blocked.pop(entity)
            else:
                if frame is None and until is None:
                    self._living_blocked[entity] = world, self.clock() + _LIVING_DELAY
                elif frame is not None and until is not None:
                    self._living_blocked[entity] = world, None
                return
        if (frame is None or not self.entities._gateway_eligible(entity) or not self._open(world)
                or not self._owned(self._other(world))):
            self._living_pending.pop(entity, None)
            return
        if not self._living_pending and not self._ticking:
            self._failed_site = None
        self._living_pending[entity] = world, frame
        self._schedule()

    def _on_commits(self, world, cells, reset):
        if cells is None:
            frames = self.frames(world) if reset is None else self._index.get((world, *reset), ())
            self._dirty.update((world, frame) for frame in frames)
            self._schedule()
            return
        for x, y, z, state in cells:
            for frame in self._index.get((world, x // 16, z // 16), ()):
                along, up, across = frame.offsets((x, y, z))
                if across == 0 and -1 <= along <= frame.width and -1 <= up <= frame.height:
                    self._dirty.add((world, frame))
            if state in self._fire_states and self._owned(world) and len(self._pending_ignitions) < 64:
                self._pending_ignitions.add((world, (x, y, z)))
        self._schedule()

    def _on_remove(self, world):
        for frame in self.frames(world):
            self._forget(world, frame)
        for key in tuple(self._pending_ignitions):
            if key[0] is world:
                self._pending_ignitions.discard(key)
        for player in tuple(self._blocked):
            if self._blocked[player][0] is world:
                self._blocked.pop(player)
        if world is self.overworld or world is self.nether:
            self._clear_contacts()

    async def _publish(self, world, changes, previous):
        if not changes:
            return
        server = self.server
        if server is not None and server.events.has(BlocksChangedEvent):
            await server.events.emit(BlocksChangedEvent(world,tuple((p, previous[p], s) for p, s in changes.items())))
        current = {pos: state for pos, state in changes.items() if world.get_block(*pos) == state}
        await broadcast_changes(world, current, previous=previous)

    async def activate(self, world, position, *, axis=None):
        """Light or index an existing frame at an interior block. Return its geometry."""
        if not self._owned(world):
            return None
        if axis not in (None, 'x', 'z') or len(position) != 3 or any(type(value) is not int for value in position):
            raise ValueError('portal activation requires an integer position and optional x/z axis')
        result = self.geometry.ignition(world, tuple(position), axis)
        if result is None:
            return None
        frame, expected, changes = result
        if not self._can_index(world, frame):
            return None
        if changes and not self._set(world, changes, expected):
            return None
        self._remember(world, frame)
        await self._publish(world, changes, expected)
        return frame

    @staticmethod
    def _set(world, changes, expected, *, prepared=None):
        try:
            return world._set_blocks(((*pos, state, False) for pos, state in changes.items()), expected,
                                     FRAME_CHANGES, FRAME_DEPENDENCIES, prepared=prepared)
        except MemoryError:
            return False

    async def use(self, actions, player, inventory, item, slot, clicked, adjacent, hand):
        world = player.instance
        if (item is None or item.item_id not in (self._flint, self._charge) or player.game_mode not in (0, 1)
                or not self._owned(world)):
            return False
        e = world.encoder
        ax, ay, az = adjacent
        if not actions.in_view(player, adjacent):
            return False
        if not (abs(ax) < 30_000_000 and abs(az) < 30_000_000 and e.min_y <= ay < e.min_y + e.height):
            return False
        if world.get_block(ax, ay, az) not in self.geometry.empty:
            return False
        first_axis = 'x' if abs(math.cos(math.radians(player.rotation[0]))) >= math.sqrt(.5) else 'z'
        result = self.geometry.ignition(world, adjacent, first_axis)
        if result is None:
            result = self.geometry.ignition(world, adjacent, 'z' if first_axis == 'x' else 'x')
        if result is None:
            return False
        frame, expected, changes = result
        if not changes:
            return False
        ctx = _Context(world)
        ctx.expected, ctx.changes = expected, changes
        before = snapshot(inventory)
        actor = player.position, player.movement_epoch, player.game_mode
        after = item
        if player.game_mode != 1:
            if item.item_id == self._flint:
                after = damage_stack(item, 1, actions.data.item_info(item.item_id)[0], self._unbreaking, random)
            else:
                after = item.with_count(item.count - 1) if item.count > 1 else None

        def valid():
            return (self._can_index(world, frame) and actions.inventories.get(player) is inventory
                    and snapshot(inventory) == before and actor == (player.position, player.movement_epoch, player.game_mode))

        committed = False

        def commit():
            nonlocal committed
            self._remember(world, frame)
            if after != item:
                inventory.slots[slot] = after
                inventory.bump()
                committed = True

        sound = 'minecraft:item.flintandsteel.use' if item.item_id == self._flint else 'minecraft:item.firecharge.use'
        ok = False
        try:
            ok = await actions._commit_plan(player,BlockPlan(ctx, 'interact', (clicked,)), guard=valid, on_commit=commit,
                                            used_item=item.item_id, block_budget=(FRAME_CHANGES, FRAME_DEPENDENCIES))
        finally:
            if committed and after is None and item.item_id == self._flint:
                await publish_equipment_damage(actions.inventory, player, ((slot, True, 48 if hand else 47),))
            elif committed:
                await actions.inventory.refresh_inventory(player)
        if ok:
            await broadcast_block_sound(world, adjacent, (sound, 8, 1.0, 1.0, 16.0))
        return True

    def _contact(self, player):
        world, position = player.instance, player.position
        x, _, z = position
        cx, cz = math.floor(x) // 16, math.floor(z) // 16
        if not player.has_chunk(cx, cz):
            return None
        for frame in self._index.get((world, cx, cz), ()):
            if frame.touches(position):
                along, _, _ = frame.offsets(position)
                bx, _, bz = frame.cell(clamp(math.floor(along), 0, frame.width - 1), 0)
                if player.has_chunk(bx // 16, bz // 16):
                    return frame
        return None

    def _observe(self, player):
        world = player.instance
        if not self._owned(world) or not player.can_interact or player.game_mode == 3:
            return
        frame = self._contact(player)
        blocked = self._blocked.get(player)
        if blocked is not None:
            destination, until = blocked
            if world is not destination or (until is not None and until <= self.clock()):
                self._blocked.pop(player)
            elif frame is not None:
                self._blocked[player] = destination, None
                return
            elif until is None:
                self._blocked[player] = destination, self.clock() + _COOLDOWN_TICKS * _TICK_SECONDS
        if frame is None or player in self._blocked or player in self._charges or not self._owned(self._other(world)):
            return
        if len(self._charges) + len(self._blocked) >= self.max_players:
            now = self.clock()
            for other, (_, until) in tuple(self._blocked.items()):
                if until is not None and until <= now:
                    self._blocked.pop(other)
        if len(self._charges) + len(self._blocked) < self.max_players:
            self._charges[player] = _Charge(world)
            self._schedule()

    def _on_player(self, event):
        self._observe(event.player)

    def _on_view(self, event):
        if event.confirmed:
            self._observe(event.player)

    def _on_leave(self, event):
        self._charges.pop(event.player, None)
        self._blocked.pop(event.player, None)

    def _on_reset(self, event):
        player = event.player
        self._charges.pop(player, None)
        blocked = self._blocked.get(player)
        if blocked is not None and (not event.preserve_data or blocked[0] is not player.instance):
            self._blocked.pop(player)

    async def _on_transfer(self, event):
        if self._blocked.get(event.player, (None,))[0] is event.instance:
            connection = event.player.connection
            try:
                async with asyncio.timeout(.25):
                    await connection.send(LevelEvent(_PORTAL_TRAVEL_SOUND, (0, 0, 0), 0))
            except (OSError, TimeoutError):
                await connection.close()

    def _on_rules(self, event):
        if self._owned(event.instance) and PORTAL_RULES[0] in event.names:
            for player in tuple(event.instance.players):
                self._observe(player)
            if self.entities is not None and self._frames:
                for frame in self.frames(event.instance):
                    self._scan_frame(event.instance, frame)

    def _rule(self, world, name):
        return world_game_rule(world, name, self._defaults[name])

    def _open(self, world):
        return world is self.nether or self._rule(world, PORTAL_RULES[0])

    async def _collapse(self, world, frame):
        if self.geometry.intact(world, frame):
            return
        expected = {pos: old for pos in frame.interior()
                    if (old := world.get_block(*pos)) == self.geometry.states[frame.axis]}
        changes = dict.fromkeys(expected, 0)
        if changes and not self._set(world, changes, expected):
            return
        self._forget(world, frame)
        for player in tuple(world.players):
            if player in self._blocked and frame.touches(player.position):
                self._observe(player)
        await self._publish(world, changes, expected)

    @staticmethod
    def _within_border(frame, bounds):
        low_x, high_x, low_z, high_z = bounds
        x0, _, z0 = frame.base
        x1, _, z1 = frame.cell(frame.width - 1, 0)
        return low_x <= x0 and x1 + 1 <= high_x and low_z <= z0 and z1 + 1 <= high_z

    def _nearby_frames(self, world, x, z, radius):
        left, right = math.floor(x-radius)//16, math.floor(x+radius)//16
        near, far = math.floor(z-radius)//16, math.floor(z+radius)//16
        if len(self._frames) <= (right-left+1)*(far-near+1):
            for owner, frame in self._frames:
                if owner is world:
                    yield frame
            return
        seen = set()
        for cx in range(left, right+1):
            for cz in range(near, far+1):
                for frame in self._index.get((world, cx, cz), ()):
                    if frame not in seen:
                        seen.add(frame)
                        yield frame

    def _existing_exit(self, world, target, bounds, *, width=.6, height=1.8, checked=None):
        radius = 16 if world is self.nether else 128
        x, y, z = target
        def distance(frame):
            a, b, c = frame.base
            end_x, _, end_z = frame.cell(frame.width - 1, 0)
            dx = x - clamp(x, a, end_x)
            dz = z - clamp(z, c, end_z)
            dy = y - clamp(y, b, b + frame.height - 1)
            return dx*dx + dy*dy + dz*dz, b, a, c, frame.axis
        candidates = (frame for frame in self._nearby_frames(world, x, z, radius)
                      if width <= frame.width and height <= frame.height
                      and abs(x - clamp(x, frame.base[0], frame.cell(frame.width - 1, 0)[0])) <= radius
                      and abs(z - clamp(z, frame.base[2], frame.cell(frame.width - 1, 0)[2])) <= radius
                      and self._within_border(frame, bounds))
        # Validate the nearest candidate first. A large frame can span 441 portal blocks.
        for frame in sorted(candidates, key=distance):
            if checked is None:
                valid = self.geometry.intact(world, frame)
            else:
                valid = self._intact(world, frame, checked)
            if valid:
                return frame
        return None

    def _intact(self, world, frame, checked):
        key = world, world._edit_revision, frame
        if key not in checked:
            checked[key] = self.geometry.intact(world, frame)
        return checked[key]

    def _exit_site(self, world, frame, *, grounded=False, bounds=None):
        expected, changes = {}, {}
        blocks = interaction_data()

        def read(pos):
            if pos not in expected:
                expected[pos] = world.get_block(*pos)
            return expected[pos]

        def support(pos):
            state = read(pos)
            return blocks.supports(state,1) and (not grounded or state != blocks.by_name['magma_block'].default)

        for pos in (*frame.outline(), *frame.interior()):
            if read(pos) not in self.geometry.air:
                return None
        for along in range(frame.width):
            for side in (-1, 1):
                for up in (0, 1):
                    if read(frame.cell(along, up, side)) not in self.geometry.air:
                        return None
                floor = frame.cell(along, -1, side)
                if read(floor) in self.geometry.air:
                    if grounded and not support(frame.cell(along,-2,side)):
                        return None
                    changes[floor] = self.geometry.obsidian
                elif not support(floor):
                    return None
                if grounded:
                    next_floor = frame.cell(along,-1,side*2)
                    if any(read(frame.cell(along,up,side*2)) not in self.geometry.air for up in (0,1)):
                        return None
                    if not support(next_floor) and (read(next_floor) not in self.geometry.air
                            or not support(frame.cell(along,-2,side*2))):
                        return None
        if grounded:
            x0,x1,z0,z1 = bounds
            if any(not (x0<=x and x+1<=x1 and z0<=z and z+1<=z1) for x,_,z in expected):
                return None
        changes.update((pos, self.geometry.obsidian) for pos in frame.outline())
        changes.update((pos, self.geometry.states[frame.axis]) for pos in frame.interior())
        return expected, changes

    def _bounds(self, world):
        border = getattr(self.server, '_world_border', None)
        return border.bounds(world) if border is not None else (-MAX_BORDER_COORDINATE, MAX_BORDER_COORDINATE) * 2

    async def _build_exit(self, world, target, axis, *, guard=None, allow_carve=True):
        def available():
            return (self._owned(world) and len(self._frames)<self.max_frames
                    and (guard is None or guard()))

        async def commit(frame, changes, expected):
            generator = world.generator
            prepared = await world._prepare_edit_chunks(changes)
            if (not available() or world.generator is not generator
                    or not self._within_border(frame, self._bounds(world))):
                return None
            if changes and not self._set(world, changes, expected, prepared=prepared):
                return None
            self._remember(world, frame)
            await self._publish(world, changes, expected)
            return frame

        if not available():
            return None
        x, y, z = map(math.floor, target)
        low = world.encoder.min_y + 1
        high = world.encoder.min_y + world.encoder.height - 4
        surface = getattr(world.generator,'portal_floor',None)
        limit = _GROUNDED_EXIT_RADIUS if surface is not None else _EXIT_RADIUS
        for radius in range(limit + 1):
            if radius:
                await asyncio.sleep(0)
            if not available():
                return None
            bounds = self._bounds(world)
            trials = 0
            for dx in range(-radius, radius + 1):
                for dz in range(-radius, radius + 1):
                    if max(abs(dx), abs(dz)) != radius:
                        continue
                    wx,wz = x+dx,z+dz
                    if surface is not None:
                        if trials==8:
                            await asyncio.sleep(0)
                            if not available():
                                return None
                            bounds = self._bounds(world)
                            trials = 0
                        trials += 1
                        floor = surface(wx,wz,world.encoder)
                        if floor is None:
                            continue
                        levels = (floor+2,)
                        axes = (axis,'z' if axis=='x' else 'x')
                    else:
                        levels = (y+dy for dy in _EXIT_VERTICAL)
                        axes = (axis,)
                    for level in levels:
                        if not low<=level<=high:
                            continue
                        for direction in axes:
                            frame = PortalFrame((wx,level,wz),direction,2,3)
                            if not self._within_border(frame,bounds):
                                continue
                            site = self._exit_site(world,frame,grounded=surface is not None,bounds=bounds)
                            if site is None:
                                continue
                            expected,changes = site
                            return await commit(frame, changes, expected)

        # Vanilla fallback: carve an obsidian portal with standing platforms when terrain/lava blocks natural sites.
        if not allow_carve or not available():
            return None
        bounds = self._bounds(world)
        low_x, high_x, low_z, high_z = bounds
        wx = int(clamp(x, math.ceil(low_x) + 2, math.floor(high_x) - 3))
        wz = int(clamp(z, math.ceil(low_z) + 2, math.floor(high_z) - 3))
        max_lvl = min(high, 118) if world is self.nether else high
        level = int(clamp(y, low + 1, max(low + 1, max_lvl)))
        frame = PortalFrame((wx, level, wz), axis, 2, 3)
        if not self._within_border(frame, bounds):
            return None
        changes = {}
        for along in range(frame.width):
            for up in range(frame.height):
                for side in (-1, 1):
                    changes[frame.cell(along, up, side)] = 0
            for side in (-1, 1):
                changes[frame.cell(along, -1, side)] = self.geometry.obsidian
        for pos in frame.outline():
            changes[pos] = self.geometry.obsidian
        portal_state = self.geometry.states[frame.axis]
        for pos in frame.interior():
            changes[pos] = portal_state
        expected = {pos: world.get_block(*pos) for pos in changes}
        for pos, st in tuple(changes.items()):
            if expected[pos] == st:
                changes.pop(pos)
        return await commit(frame, changes, expected)

    def _target(self, world, position):
        destination = self._other(world)
        scale = world.encoder.coordinate_scale / destination.encoder.coordinate_scale
        x, y, z = position
        low_x, high_x, low_z, high_z = bounds = self._bounds(destination)
        target = (clamp(x * scale, low_x, high_x),
                  clamp(y, destination.encoder.min_y + 1, destination.encoder.min_y + destination.encoder.height - 4),
                  clamp(z * scale, low_z, high_z))
        return destination, target, bounds

    async def _transit(self, player, world, entry):
        position, epoch = player.position, player.movement_epoch
        destination, target, bounds = self._target(world, position)
        def origin_current():
            return (self._owned(world) and self._owned(destination) and self._open(world)
                    and player.instance is world and entry.touches(player.position)
                    and player.movement_epoch == epoch
                    and (world,entry) in self._frames and self.geometry.intact(world,entry))

        exit_frame = self._existing_exit(destination, target, bounds)
        if exit_frame is None:
            exit_frame = await self._build_exit(destination,target,entry.axis,
                                               guard=lambda:player.can_interact and origin_current())
        if exit_frame is None:
            return False

        def intact():
            return (origin_current() and (destination,exit_frame) in self._frames
                    and self._within_border(exit_frame, self._bounds(destination))
                    and self.geometry.intact(destination, exit_frame))

        if not intact():
            return False
        point, facing = entry.arrival(exit_frame, player.position, player.rotation)
        if player._handler.request_transfer(destination, point, facing, _COOLDOWN_TICKS, guard=intact):
            self._blocked[player] = destination, None
            return True
        return False

    def _clear_arrival(self, world, point, width, height, checks):
        from ..world.item_physics import ItemPhysics
        x, y, z = point
        r = width / 2
        x0, x1, z0, z1 = self._bounds(world)
        if (x-r < x0 or x+r > x1 or z-r < z0 or z+r > z1 or y < world.encoder.min_y
                or y+height > world.encoder.min_y+world.encoder.height):
            return False
        redstone = getattr(self.server, '_redstone', None)
        stationary = redstone is None or not redstone.pistons.chunks
        key = world, world._edit_revision, point, width, height
        if stationary and key in checks:
            return checks[key]
        clear = ItemPhysics(width, height).clear(world, (x-r, y, z-r, x+r, y+height, z+r), {})
        if stationary:
            checks[key] = clear
        return clear

    async def _flush_living(self):
        """Bound each pass and publish once per destination, including former viewers."""
        owner = self.entities
        arrivals = set()
        exits, checks, intact = {}, {}, {}
        searched = False
        for entity, contact in tuple(islice(self._living_pending.items(), _LIVING_BATCH)):
            if self._living_pending.get(entity) is not contact:
                continue
            world, entry = contact
            self._living_pending.pop(entity)
            destination, target, bounds = self._target(world, entity.position)
            if (entity.instance is not world or not owner._gateway_eligible(entity)
                    or not owner._can_transfer(entity, destination) or not self._open(world)
                    or (world, entry) not in self._frames
                    or not entry.touches(entity.position, entity.width, entity.height)):
                continue
            if not self._intact(world, entry, intact):
                continue
            width, height = entity.width, entity.height
            key = destination, destination._edit_revision, target, bounds, width, height
            if key not in exits:
                exits[key] = self._existing_exit(destination, target, bounds, width=width,
                                                 height=height, checked=intact)
            exit_frame = exits[key]
            if exit_frame is None:
                if width > 2 or height > 3 or len(self._frames) >= self.max_frames:
                    continue
                # A failed search covers every body with the same integer origin.
                # Retain just one result while the current queue drains.
                site = destination, destination._edit_revision, tuple(map(math.floor, target)), entry.axis, bounds
                if self._failed_site == site:
                    continue
                # At most one terrain search per tick, even with a crowded portal.
                if searched:
                    self._living_pending[entity] = contact
                    continue
                searched = True
                revision = entity._revision

                def current():
                    return (self.entities is owner and owner._nether_portals is self
                            and owner._can_transfer(entity, destination) and entity.instance is world
                            and entity._revision == revision and self._open(world)
                            and (world, entry) in self._frames and self._intact(world, entry, intact))

                exit_frame = await self._build_exit(destination, target, entry.axis,
                                                    guard=current, allow_carve=False)
                checks.clear()
                if self.entities is not owner or self.server is None:
                    break
                if not current():
                    continue
                if exit_frame is None:
                    self._failed_site = site
                    continue
                if ((destination, exit_frame) not in self._frames
                        or not self._within_border(exit_frame, self._bounds(destination))
                        or not self._intact(destination, exit_frame, intact)):
                    continue
            point, rotation = entry.arrival(exit_frame, entity.position, entity.rotation, width, height)
            if not self._clear_arrival(destination, point, width, height, checks):
                continue
            self._living_blocked[entity] = destination, None
            if owner._transfer(entity, destination, point, rotation):
                arrivals.add(destination)
            else:
                self._living_blocked.pop(entity, None)
        for world in arrivals:
            if owner._active:
                await owner.refresh(instance=world)

    async def tick(self):
        """Advance one tick for each bounded contact and apply queued frame breaks."""
        if self.server is None or self._ticking:
            return
        self._ticking = True
        try:
            ignitions = tuple(self._pending_ignitions)
            self._pending_ignitions.clear()
            for world, pos in ignitions:
                if self._owned(world) and world.get_block(*pos) in self._fire_states:
                    await self.activate(world, pos)
            dirty = tuple(self._dirty)
            self._dirty.clear()
            for world, frame in dirty:
                if (world, frame) in self._frames:
                    await self._collapse(world, frame)
            for player, charge in tuple(self._charges.items()):
                world = charge.world
                if (self._charges.get(player) is not charge or not self._owned(world)
                        or player.instance is not world or not player.can_interact or player.game_mode == 3
                        or not self._owned(self._other(world)) or not self._open(world)):
                    self._charges.pop(player, None)
                    continue
                frame = self._contact(player)
                if frame is None:
                    charge.age = max(0, charge.age - 4)
                    if not charge.age:
                        self._charges.pop(player, None)
                    continue
                delay = self._rule(world, PORTAL_RULES[1 if player.game_mode == 1 else 2])
                if charge.age >= delay:
                    self._charges.pop(player, None)
                    ok = await self._transit(player, world, frame)
                    if (
                        not ok
                        and self._owned(world)
                        and player.instance is world
                        and player not in self._blocked
                        and player not in self._charges
                        and self._contact(player) is not None
                    ):
                        self._charges[player] = _Charge(world, age=max(0, delay - 10))
                else:
                    charge.age += 1
            if self._living_pending:
                await self._flush_living()
        finally:
            self._ticking = False
            if not self._living_pending:
                self._failed_site = None

    def _has_work(self):
        return self._charges or self._dirty or self._pending_ignitions or self._living_pending

    def _schedule(self):
        if self.server is None or not self.auto_tick or self._worker is not None or not self._has_work():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run(), name='nether-portals')

    async def _run(self):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _TICK_SECONDS
        try:
            while self.server is not None and self._has_work():
                await asyncio.sleep(max(0., deadline - loop.time()))
                await self.tick()
                deadline = max(deadline + _TICK_SECONDS, loop.time())
        except Exception:
            get_logger('nether-portals').exception('Portal worker stopped')
        finally:
            self._worker = None

    async def close(self):
        server, self.server = self.server, None
        if server is None:
            return
        del server._nether_portals
        self._clear_contacts()
        self._frames.clear()
        self._index.clear()
        self._dirty.clear()
        self._charges.clear()
        self._blocked.clear()
        self._pending_ignitions.clear()
        worker = self._worker
        if worker is not None and worker is not asyncio.current_task():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
