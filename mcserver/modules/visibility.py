"""Opt-in, event-driven player replication. No tick, background task or world copy.

Tab is instance-local. Entity visibility additionally requires an ACKed chunk.
Each viewer owns one lock and a small map of last sent states, so spawn/move/
remove packets stay ordered even when joins and chunk ACKs race with movement.
"""
import asyncio
from itertools import chain, islice
import json
import math
from pathlib import Path

from ..gamerules import world_game_rule
from ..protocol.packets.hud import TrackedWaypoint
from ..events import (GameRulesChangedEvent, PlayerJoinEvent, PlayerLeaveEvent, PlayerPositionEvent,
                      PlayerViewEvent, PlayerSettingsEvent, PlayerEquipmentEvent,
                      PlayerFlightEvent, PlayerGameModeChangedEvent, PacketReceiveEvent,PlayerWorldResetEvent,PlayerEntityEvent,PlayerVitalsEvent,PlayerRespawnedEvent,PlayerSprintEvent,PlayerFlagsEvent)
from ..protocol.packets.entities import (PlayerProfile, PlayerInfoUpdate, PlayerInfoRemove,
    SpawnPlayer, RemoveEntities, EntityPositionSync, EntityMove, EntityMoveLook, EntityLook,
    EntityHeadLook, EntityEquipment, EntityMetadata, EntityAnimation, angle_byte)
from ..protocol.packets.gameplay import SwingArm, PlayerInput, PlayerAction, ClientAbilities
from ..protocol.packets.play import PlayerAbilities
from ..protocol.state import State

_EMPTY_EQUIPMENT = (None,) * 6


# ExportWaypoints.java checks the HEAD modifiers on all 26.1 items.
_MASKS = frozenset((358, 1234, 1235, 1236, 1237, 1238, 1239, 1240))


class _Profile:
    # Reuse the tab list's ownership and viewer lock. No second pair map.
    __slots__ = ('mode', 'hat', 'marker')

    def __init__(self, mode, hat):
        self.mode = mode
        self.hat = hat
        self.marker = None


def _marker(viewer, target, actor, previous):
    if actor is None or actor.appearance[1] == 5:
        return None
    if target.game_mode == 3:
        if viewer.game_mode != 3:
            return None
    elif actor.appearance[0] & 32:
        return None
    helmet = actor.equipment[5]
    if helmet is not None and helmet.item_id in _MASKS:
        return None

    x, y, z = target.position
    vx, vy, vz = viewer.position
    dx, dy, dz = vx - x, vy - y, vz - z
    distance2 = dx*dx + dy*dy + dz*dz
    if distance2 >= 60_000_000 ** 2 and viewer.game_mode != 3:
        return None
    if distance2 > 332 ** 2:
        # EntityAzimuthConnection uses (viewer - source).rotateClockwise90().
        angle = math.atan2(dx, -dz)
        if isinstance(previous, float) and abs(previous - angle) <= math.radians(.5):
            return previous
        return angle
    bx, bz = math.floor(x), math.floor(z)
    cx, cz = bx >> 4, bz >> 4
    if viewer.has_chunk(cx, cz):
        by = math.floor(y)
        block = actor.marker_block
        if block is None or block[0] != bx or block[1] != by or block[2] != bz:
            actor.marker_block = bx, by, bz
        return actor.marker_block
    chunk = actor.marker_chunk
    if chunk is None or chunk[0] != cx or chunk[1] != cz:
        actor.marker_chunk = cx, cz
    return actor.marker_chunk


class _Seen:
    __slots__ = ('position', 'appearance', 'equipment')

    def __init__(self, position, appearance, equipment):
        self.position = position
        self.appearance = appearance
        self.equipment = equipment


class _Participant:
    __slots__ = ('lock', 'profiles', 'visible', 'appearance', 'equipment',
                 'crouching', 'sprinting', 'flying', 'self_appearance',
                 'marker_block', 'marker_chunk', 'marker_origin')

    def __init__(self, equipment):
        self.lock = asyncio.Lock()
        self.profiles = {}
        self.visible = {}
        self.appearance = ()
        self.equipment = equipment
        self.crouching = self.sprinting = self.flying = False
        self.self_appearance = None
        # Coordinates are identical for all viewers at the same precision.
        self.marker_block = self.marker_chunk = self.marker_origin = None


class PlayerVisibilityModule:
    """Install before login; refresh() also discovers already joined players.

    equipment is an optional callable(player) returning six canonical stacks in
    main/off hand, boots, leggings, chest and helmet order, e.g. creative.equipment.
    locator_bar enables same-instance, precision-limited player waypoints.
    Release using await handle.aclose() to remove profiles, markers and bodies.
    """
    def __init__(self, *, equipment=None, health=None, extra_packets=None, extra_flags=None,
                 locator_bar=False):
        self.locator_bar = locator_bar
        self.equipment_provider = equipment
        self.health_provider = health
        self.extra_packets=extra_packets
        self.extra_flags=extra_flags
        self._pose_source = None
        self._players = {}
        self._active = False
        self.server = None
        self._context = None
        self._data = None

    def setup(self, context):
        if self._active:
            raise ValueError('visibility module is already installed')
        self._data = json.loads((Path(__file__).parents[1] / 'data/visibility.json').read_text(encoding='utf-8'))
        self.server = context.server
        self._context = context
        self._active = True
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        if self.locator_bar:
            context.on(GameRulesChangedEvent, self.on_rules)
        context.on(PlayerJoinEvent, self.on_join)
        context.on(PlayerLeaveEvent, self.on_leave)
        context.on(PlayerPositionEvent, self.on_position)
        context.on(PlayerViewEvent, self.on_view)
        context.on(PlayerSettingsEvent, self.on_settings)
        context.on(PlayerEquipmentEvent, self.on_equipment)
        context.on(PlayerFlightEvent, self.on_flight)
        context.on(PlayerGameModeChangedEvent, self.on_game_mode)
        context.on(PacketReceiveEvent, self.on_packet)
        context.on(PlayerWorldResetEvent,self.on_world_reset)
        context.on(PlayerEntityEvent,self.on_entity)
        context.on(PlayerVitalsEvent,self.on_vitals)
        context.on(PlayerFlagsEvent,self.on_flags)
        context.on(PlayerRespawnedEvent,self.on_respawned)
        context.on(PlayerSprintEvent,self.on_sprint)

    def _clear(self):
        self._active = False
        self._players.clear()
        self.server = None
        self._context = None

    def _live(self, player):
        return (player in self._players and player.connection.play_joined
                and not player.connection.closing)

    def visible_to(self, viewer, target):
        """Whether the observer has received the target's player entity."""
        participant = self._players.get(viewer)
        return (self._active and participant is not None and target in participant.visible
                and self._live(viewer) and self._live(target) and viewer.instance is target.instance)

    def bind_pose_source(self, source):
        """Supply a pose and an optional-position metadata entry for active actors."""
        if self._pose_source is not None:
            raise ValueError('visibility already has a pose source')
        self._pose_source = source

        def remove():
            if self._pose_source is source:
                self._pose_source = None
        return remove

    def add_spawn_packet_source(self, source):
        """Add a removable source of state packets for a newly visible player."""
        if not callable(source):
            raise TypeError('spawn packet source must be callable')
        entry = lambda player: source(player)
        self._spawn_packet_sources = (*getattr(self, '_spawn_packet_sources', ()), entry)

        def remove():
            sources = tuple(item for item in getattr(self, '_spawn_packet_sources', ()) if item is not entry)
            if sources:
                self._spawn_packet_sources = sources
            elif hasattr(self, '_spawn_packet_sources'):
                del self._spawn_packet_sources
        return remove

    def _appearance(self, player, participant):
        info = player.connection.client_info
        skin = (info.skin_parts & 127) if info is not None else 127
        hand = info.main_hand if info is not None and info.main_hand in (0, 1) else 1
        flags = ((2 if participant.crouching else 0) | (8 if participant.sprinting else 0)
                 | (32 if player.game_mode == 3 else 0))
        if self.extra_flags is not None:
            extra=self.extra_flags(player)
            if type(extra) is not int or not 0<=extra<=255:raise ValueError('extra flags must be a byte')
            flags|=extra
        pose = 5 if participant.crouching and not participant.flying else 0
        sg = getattr(self.server, '_special_gear', None)
        if sg is not None and getattr(sg, '_active', False):
            if sg.is_fall_flying(player):
                pose = 1
            elif sg.is_spin_attacking(player):
                pose = 4
        override = self._pose_source(player) if self._pose_source is not None else None
        if self.health_provider is not None:
            health,dead=self.health_provider(player)
            if not dead and override is not None:
                return flags,override[0],skin,hand,health,override[1]
            return flags,self._data['dying_pose'] if dead else pose,skin,hand,health
        if override is not None:
            return flags,override[0],skin,hand,None,override[1]
        return flags, pose, skin, hand

    def _ensure(self, player):
        participant = self._players.get(player)
        if participant is None:
            equipment = tuple(self.equipment_provider(player)) if self.equipment_provider else _EMPTY_EQUIPMENT
            if len(equipment) != 6:
                raise ValueError('equipment provider must return six slots')
            participant = self._players[player] = _Participant(equipment)
            participant.flying = player.game_mode == 3
            participant.appearance = self._appearance(player, participant)
        return participant

    def _metadata(self, player, appearance, previous=None):
        flags, pose, skin, hand = appearance[:4]
        keys = self._data['metadata_keys']
        kinds = self._data['metadata_types']
        entries=(
            (keys['shared_flags'], kinds['byte'], flags if flags<128 else flags-256),
            (keys['pose'], kinds['pose'], pose),
            (keys['player_mode_customisation'], kinds['byte'], skin),
            (keys['player_main_hand'], kinds['humanoid_arm'], hand),
        )
        if len(appearance)>=5 and appearance[4] is not None:
            entries+=((keys['health'],kinds['float'],appearance[4]),)
        if len(appearance)==6:
            entries+=(appearance[5],)
        elif previous is not None and len(previous)==6:
            key,kind,_=previous[5]
            entries+=((key,kind,None),)
        return EntityMetadata(player.entity_id,entries)

    @staticmethod
    def _position(player):
        x, y, z = player.position
        yaw, pitch = player.rotation
        snapshot = (math.floor(x*4096), math.floor(y*4096), math.floor(z*4096),
                    angle_byte(yaw), angle_byte(pitch), player.on_ground)
        # Spawn/absolute baselines are aligned to the relative wire grid too.
        # Any client-side nearest/floor conversion then has the same integer
        # base; errors cannot accumulate across fractional/negative coordinates.
        wire = snapshot[0]/4096, snapshot[1]/4096, snapshot[2]/4096, yaw, pitch
        return snapshot, wire

    async def _send(self, viewer, packet):
        connection = viewer.connection
        if connection.closing:
            return False
        try:
            await connection.send(packet)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await connection.close()
            return False
        return not connection.closing

    async def _hide_locked(self, viewer, participant, target):
        if participant.visible.pop(target, None) is not None:
            return await self._send(viewer, RemoveEntities((target.entity_id,)))
        return True

    async def _marker_locked(self, viewer, target, profile, actor):
        old = profile.marker
        marker = None
        if (actor is not None and self._active and self._live(target)
                and viewer.instance is target.instance
                and world_game_rule(viewer.instance, 'locator_bar', True)):
            marker = _marker(viewer, target, actor, old)
        if old == marker:
            return
        if old is not None and (type(marker) is not type(old)
                or isinstance(old, tuple) and len(old) != len(marker)):
            if not await self._send(viewer, TrackedWaypoint(TrackedWaypoint.UNTRACK, target.uuid)):
                return
            profile.marker = None
            if marker is None:
                return
            # A send can yield to a rule change, disconnect or world transfer.
            if (not self._active or not self._live(target) or viewer.instance is not target.instance
                    or not world_game_rule(viewer.instance, 'locator_bar', True)):
                return
            marker = _marker(viewer, target, actor, None)
        if marker is not None:
            op = TrackedWaypoint.TRACK if profile.marker is None else TrackedWaypoint.UPDATE
            if await self._send(viewer, TrackedWaypoint(op, target.uuid, marker)):
                profile.marker = marker

    async def _sync_markers(self, viewer):
        state = self._players.get(viewer)
        if state is None or not self._live(viewer):
            return
        async with state.lock:
            if not self._active or self._players.get(viewer) is not state:
                return
            for target, profile in tuple(state.profiles.items()):
                if viewer is not target:
                    await self._marker_locked(viewer, target, profile, self._players.get(target))

    async def on_rules(self, event):
        if 'locator_bar' in event.names:
            for viewer in tuple(event.instance.players):
                await self._sync_markers(viewer)

    async def _profile_locked(self, viewer, participant, target):
        actor = self._players.get(target)
        if actor is None or not self._live(target) or viewer.instance is not target.instance:
            await self._hide_locked(viewer, participant, target)
            old = participant.profiles.pop(target, None)
            if old is not None:
                if old.marker is not None:
                    await self._marker_locked(viewer, target, old, None)
                await self._send(viewer, PlayerInfoRemove((target.uuid,)))
            return False
        mode, hat = target.game_mode, bool(actor.appearance[2] & 64)
        profile = participant.profiles.get(target)
        if profile is None or profile.mode != mode or profile.hat != hat:
            packet = PlayerInfoUpdate(
                (PlayerProfile(target.uuid, target.username, mode, hat, properties=target.connection.profile_properties),),
                add=profile is None,
            )
            if not await self._send(viewer, packet):
                return False
            if profile is None:
                participant.profiles[target] = profile = _Profile(mode, hat)
            else:
                profile.mode, profile.hat = mode, hat
        if self.locator_bar and viewer is not target:
            await self._marker_locked(viewer, target, profile, actor)
        return True

    async def _pair_locked(self, viewer, participant, target, force_position=False):
        if not await self._profile_locked(viewer, participant, target):
            return
        actor = self._players.get(target)
        if actor is None:
            return
        x, _, z = target.position
        eligible = (viewer is not target and self._live(viewer) and self._live(target)
                    and viewer.instance is target.instance
                    and (target.game_mode != 3 or viewer.game_mode == 3)
                    and viewer.has_chunk(math.floor(x) // 16, math.floor(z) // 16))
        if not eligible:
            await self._hide_locked(viewer, participant, target)
            return
        position, exact = self._position(target)
        appearance, equipment = actor.appearance, actor.equipment
        seen = participant.visible.get(target)
        if seen is None:
            sources = getattr(self, '_spawn_packet_sources', ())
            if self.extra_packets is not None:
                sources = (self.extra_packets, *sources)
            extras = tuple(islice(chain.from_iterable(source(target) for source in sources), 65)) if sources else ()
            if len(extras)>64:raise ValueError('spawn extra packet limit reached')
            if not await self._send(viewer, SpawnPlayer(target.entity_id, target.uuid,
                    self._data['player_entity_id'], *exact[:3], position[3], position[4])):
                return
            # Mark what was actually sent, not a later state reached during await.
            seen = participant.visible[target] = _Seen(position, appearance, equipment)
            if not await self._send(viewer, self._metadata(target, appearance)):
                return
            await self._send(viewer, EntityEquipment(target.entity_id, tuple(enumerate(equipment))))
            for packet in extras:
                if not self._live(target) or not self._live(viewer) or target not in participant.visible:return
                if not await self._send(viewer,packet):return
            return
        old = seen.position
        delta = tuple(position[i] - old[i] for i in range(3))
        moved, rotated = any(delta), position[3:5] != old[3:5]
        grounded = position[5] != old[5]
        packet = None
        if force_position or any(v < -32768 or v > 32767 for v in delta):
            packet = EntityPositionSync(target.entity_id, *exact, position[5])
        elif moved and rotated:
            packet = EntityMoveLook(target.entity_id, *delta, position[3], position[4], position[5])
        elif moved:
            packet = EntityMove(target.entity_id, *delta, position[5])
        elif rotated or grounded:
            packet = EntityLook(target.entity_id, position[3], position[4], position[5])
        if packet is not None:
            if not await self._send(viewer, packet):
                return
            seen.position = position
        if position[3] != old[3]:
            if not await self._send(viewer, EntityHeadLook(target.entity_id, position[3])):
                return
        if seen.appearance != appearance:
            if not await self._send(viewer, self._metadata(target, appearance, seen.appearance)):
                return
            seen.appearance = appearance
        if seen.equipment != equipment:
            entries = tuple((slot, item) for slot, item in enumerate(equipment) if item != seen.equipment[slot])
            if entries and not await self._send(viewer, EntityEquipment(target.entity_id, entries)):
                return
            seen.equipment = equipment

    async def _sync_pair(self, viewer, target, force_position=False):
        participant = self._players.get(viewer)
        if not self._active or participant is None or not self._live(viewer):
            return
        async with participant.lock:
            if self._active and self._players.get(viewer) is participant:
                await self._pair_locked(viewer, participant, target, force_position)

    async def _sync_viewer(self, viewer):
        participant = self._players.get(viewer)
        if not self._active or participant is None or not self._live(viewer):
            return
        async with participant.lock:
            if not self._active or self._players.get(viewer) is not participant:
                return
            for target in tuple(participant.profiles):
                if not self._live(target) or target.instance is not viewer.instance:
                    await self._profile_locked(viewer, participant, target)
            for target in tuple(viewer.instance.players):
                if target in self._players:
                    await self._pair_locked(viewer, participant, target)
            if participant.self_appearance != participant.appearance:
                appearance = participant.appearance
                if await self._send(viewer, self._metadata(viewer, appearance, participant.self_appearance)):
                    participant.self_appearance = appearance

    async def _sync_actor(self, player, force_position=False):
        if not self._active or player not in self._players:
            return
        for viewer in tuple(player.instance.players):
            if viewer is not player:
                await self._sync_pair(viewer, player, force_position)
        await self._sync_viewer(player)

    async def refresh(self):
        """Explicitly discover existing sessions after a late installation."""
        if not self._active:
            return
        for instance in tuple(self.server.instances.values()):
            for player in tuple(instance.players):
                if player.connection.play_joined and not player.connection.closing:
                    self._ensure(player)
        for viewer in tuple(self._players):
            await self._sync_viewer(viewer)

    async def on_join(self, event):
        if not self._active:
            return
        self._ensure(event.player)
        await self._sync_actor(event.player)

    async def on_vitals(self,event):
        participant=self._players.get(event.player)
        if self._active and participant is not None and self.health_provider is not None:
            participant.appearance=self._appearance(event.player,participant)
            await self._effects(event.player,(),True,event.timeout)

    async def on_entity(self,event):
        await self._effects(event.player,event.packets,False,event.timeout,event.guard)

    async def on_flags(self,event):
        participant=self._players.get(event.player)
        if self._active and participant is not None:
            participant.appearance=self._appearance(event.player,participant)
            await self._effects(event.player,(),True,event.timeout)

    async def _effect_viewer(self,viewer,actor,packets,health,guard=None):
        participant=self._players.get(viewer)
        if participant is None:return
        async with participant.lock:
            if guard is not None and not guard():return
            source=self._players.get(actor)
            if not self._active or source is None or not self._live(viewer) or not self._live(actor):return
            if self.locator_bar and health and viewer is not actor:
                profile = participant.profiles.get(actor)
                if profile is not None:
                    await self._marker_locked(viewer, actor, profile, source)
            seen=participant.visible.get(actor)
            if viewer is not actor:
                x,_,z=actor.position
                if (seen is None or viewer.instance is not actor.instance or not viewer.has_chunk(math.floor(x)//16,math.floor(z)//16)):return
            elif not health:return
            if health:
                # Snapshot under the viewer lock; an older queued event cannot
                # overwrite a newer appearance reached while it waited.
                appearance=source.appearance
                old=participant.self_appearance if viewer is actor else seen.appearance
                if old!=appearance and await self._send(viewer,self._metadata(actor,appearance,old)):
                    if viewer is actor:participant.self_appearance=appearance
                    else:seen.appearance=appearance
            else:
                for packet in packets:
                    if guard is not None and not guard():break
                    if not await self._send(viewer,packet):break

    async def _effects(self,actor,packets,health,timeout,guard=None):
        if not self._active or not self._live(actor):return
        if not math.isfinite(timeout) or timeout<=0:raise ValueError('positive entity event timeout required')
        async def send(viewer):
            try:await asyncio.wait_for(self._effect_viewer(viewer,actor,packets,health,guard),timeout)
            except asyncio.TimeoutError:await viewer.connection.close()
        viewers=tuple(p for p in actor.instance.players if p in self._players and (health or p is not actor))
        for start in range(0,len(viewers),16):
            await asyncio.gather(*(send(viewer) for viewer in viewers[start:start+16]))

    async def on_world_reset(self,event):
        player=event.player;participant=self._players.get(player)
        if not self._active or participant is None:return
        if not math.isfinite(event.timeout) or event.timeout<=0:raise ValueError('positive reset event timeout required')
        async def reset(viewer,state):
            async with state.lock:
                if viewer is player:
                    # Respawn unloaded entities on this client. Tab survives.
                    state.visible.clear();state.self_appearance=None
                    if self.locator_bar:
                        for target, profile in tuple(state.profiles.items()):
                            if profile.marker is not None:
                                await self._marker_locked(viewer, target, profile, None)
                    state.crouching=state.sprinting=False
                    if not event.preserve_data:
                        state.flying=player.game_mode==3
                    state.appearance=self._appearance(player,state)
                    if event.previous_instance is not None:
                        for target in tuple(state.profiles):
                            if target.instance is not viewer.instance:
                                await self._profile_locked(viewer,state,target)
                elif event.previous_instance is not None:
                    await self._profile_locked(viewer,state,player)
                else:
                    await self._hide_locked(viewer,state,player)
        async def bounded(viewer,state):
            try:await asyncio.wait_for(reset(viewer,state),event.timeout)
            except asyncio.TimeoutError:await viewer.connection.close()
        selected=tuple((p,s) for p,s in self._players.items() if p is player or player in s.visible
                       or (event.previous_instance is not None and player in s.profiles))
        for start in range(0,len(selected),16):
            await asyncio.gather(*(bounded(p,s) for p,s in selected[start:start+16]))

    async def on_respawned(self,event):
        # Same-position respawns emit no movement event. The old body was
        # removed at world reset, so lifecycle completion must rebuild it too.
        player=event.player;participant=self._players.get(player)
        if not self._active or participant is None:return
        if not math.isfinite(event.timeout) or event.timeout<=0:raise ValueError('positive respawn event timeout required')
        participant.appearance=self._appearance(player,participant)
        async def sync(viewer):
            try:
                operation=self._sync_viewer(viewer) if viewer is player else self._sync_pair(viewer,player)
                await asyncio.wait_for(operation,event.timeout)
            except asyncio.TimeoutError:await viewer.connection.close()
        viewers=tuple(p for p in player.instance.players if p in self._players)
        for start in range(0,len(viewers),16):
            await asyncio.gather(*(sync(viewer) for viewer in viewers[start:start+16]))

    async def on_leave(self, event):
        player = event.player
        participant = self._players.pop(player, None)
        if participant is None:
            return
        # The departed player never keeps references to observers or entities.
        participant.visible.clear()
        participant.profiles.clear()
        if self._active:
            for viewer in tuple(self._players):
                if viewer.instance is player.instance:
                    await self._sync_pair(viewer, player)

    async def on_position(self, event):
        # Moving inside the same view does not change the mover's own visible
        # entities. ACK/view events handle its boundary changes separately.
        player = event.player
        if not self._active or player not in self._players:
            return
        for viewer in tuple(player.instance.players):
            if viewer is not player:
                await self._sync_pair(viewer, player, event.teleported)
        # The receiver moving also changes the bearing of distant sources.
        if self.locator_bar and len(player.instance.players) > 1:
            state = self._players.get(player)
            position = player.position
            if state is not None and state.marker_origin != position:
                state.marker_origin = position
                await self._sync_markers(player)

    async def on_view(self, event):
        await self._sync_viewer(event.player)

    async def on_settings(self, event):
        participant = self._players.get(event.player)
        if self._active and participant is not None:
            participant.appearance = self._appearance(event.player, participant)
            await self._sync_actor(event.player)

    async def on_equipment(self, event):
        participant = self._players.get(event.player)
        if self._active and participant is not None:
            equipment = tuple(event.equipment)
            if len(equipment) != 6:
                raise ValueError('equipment event must contain six slots')
            if participant.equipment != equipment:
                participant.equipment = equipment
                await self._sync_actor(event.player)

    async def on_flight(self, event):
        participant = self._players.get(event.player)
        if self._active and participant is not None:
            participant.flying = bool(event.flying)
            participant.appearance = self._appearance(event.player, participant)
            await self._sync_actor(event.player)

    async def on_game_mode(self, event):
        participant = self._players.get(event.player)
        if self._active and participant is not None:
            if event.game_mode == 3:
                participant.flying = True
            elif event.game_mode in (0, 2):
                participant.flying = False
            participant.appearance = self._appearance(event.player, participant)
            await self._sync_actor(event.player)

    async def on_sprint(self,event):
        if event.guard is not None and not event.guard():return
        participant=self._players.get(event.player)
        if self._active and participant is not None:
            participant.sprinting=bool(event.sprinting)
            participant.appearance=self._appearance(event.player,participant)
            await self._sync_actor(event.player)

    async def on_packet(self, event):
        if event.cancelled or not self._active or event.connection.state is not State.PLAY:
            return
        if not event.connection.play_joined:
            return
        player, packet = event.connection.play.player, event.packet
        participant = self._players.get(player)
        if participant is None:
            return
        if isinstance(packet, SwingArm):
            event.cancelled = True
            if packet.hand not in (0, 1):
                return
            animation = EntityAnimation(player.entity_id, 0 if packet.hand == 0 else 3)
            for viewer in tuple(player.instance.players):
                state = self._players.get(viewer)
                if state is None or viewer is player:
                    continue
                async with state.lock:
                    if self._active and player in state.visible and self._live(player):
                        await self._send(viewer, animation)
        elif isinstance(packet, PlayerInput):
            event.cancelled = True
            crouching = bool(packet.inputs & 32)
            if participant.crouching != crouching:
                participant.crouching = crouching
                participant.appearance = self._appearance(player, participant)
                await self._sync_actor(player)
        elif isinstance(packet, PlayerAction) and packet.action in (PlayerAction.START_SPRINTING,PlayerAction.STOP_SPRINTING):
            event.cancelled = True
            if packet.entity_id != player.entity_id:
                return
            sprinting = packet.action == PlayerAction.START_SPRINTING
            if participant.sprinting != sprinting:
                participant.sprinting = sprinting
                participant.appearance = self._appearance(player, participant)
                await self._sync_actor(player)
        elif isinstance(packet, ClientAbilities) and player.game_mode in (1, 3):
            event.cancelled = True
            participant.flying = player.game_mode == 3 or bool(packet.flags & 2)
            flags = 0x05 | (0x08 if player.game_mode == 1 else 0) | (0x02 if participant.flying else 0)
            await player.connection.send(PlayerAbilities(flags))
            participant.appearance = self._appearance(player, participant)
            await self._sync_actor(player)

    async def close(self):
        """Remove spawned entities and Tab entries inline, then release all state."""
        self._active = False
        try:
            for viewer, participant in tuple(self._players.items()):
                async with participant.lock:
                    entities = tuple(target.entity_id for target in participant.visible)
                    profiles = tuple(target.uuid for target in participant.profiles)
                    if entities:
                        await self._send(viewer, RemoveEntities(entities))
                    if self.locator_bar:
                        for target, profile in tuple(participant.profiles.items()):
                            if profile.marker is not None:
                                await self._marker_locked(viewer, target, profile, None)
                    if profiles:
                        await self._send(viewer, PlayerInfoRemove(profiles))
                    neutral = (32 if viewer.game_mode == 3 else 0, 0,
                               participant.appearance[2], participant.appearance[3])
                    if len(participant.appearance)>=5 and participant.appearance[4] is not None:
                        neutral+=(participant.appearance[4],)
                    if participant.self_appearance is not None and participant.self_appearance != neutral:
                        await self._send(viewer, self._metadata(viewer, neutral, participant.self_appearance))
                    participant.visible.clear()
                    participant.profiles.clear()
        finally:
            self._players.clear()
