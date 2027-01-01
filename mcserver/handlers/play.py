"""Play-session transport and event hooks. Gameplay belongs to installed modules."""
from __future__ import annotations

import asyncio
from collections import deque
from itertools import batched
import math
import time

from ..events import (ChatEvent, CommandEvent, CookieResponseEvent, PlayerJoinEvent, PlayerLeaveEvent,
                      PlayerLoginEvent, PlayerMoveEvent, PlayerPositionEvent, PlayerViewEvent, ChunkPreparedEvent, PlayerSettingsEvent,
                      PlayerWorldResetEvent, PlayerWorldChangedEvent, PlayerMotionEvent, WorldArrival,
                      PlayerGameModeEvent, PlayerGameModeChangedEvent, ResourcePackStatusEvent)
from ..interaction_data import interaction_data
from ..player import Player
from ..protocol import nbt
from ..protocol.packets.commands import TabCompleteRequest
from ..protocol.packets.gameplay import ContainerButtonClick, NameItem
from ..protocol.packets.play import (
    GAME_EVENT_CHANGE_GAME_MODE, GAME_EVENT_LEVEL_CHUNKS_LOAD_START, MAX_CHUNK_BIOME_ROWS,
    ChangeGameMode, ChatCommand, ChatCommandSigned, ChatMessage, ChunkBatchFinished,
    ChunkBatchReceived, ChunkBatchStart, ChunkBiomes, ClientTickEnd, ConfirmTeleportation, GameEvent,
    JoinGame, KeepAlive, KeepAliveResponse, PlayClientInformation, PlayConfigurationAcknowledged,
    PlayerAbilities, PlayerLoaded, PlayPluginMessage, SetCenterChunk, SetPlayerOnGround,
    SetPlayerPosition, SetPlayerPositionAndRotation, SetPlayerRotation,
    SynchronizePlayerPosition, UnloadChunk, UpdateTime,
)
from ..protocol.packets.protocol_extra import (
    ChatSessionUpdate,
    EditBook,
    LockDifficulty,
    MessageAcknowledgement,
    NbtQueryResponse,
    PingRequest,
    PingResponse,
    PlayCookieResponse,
    PlayPong,
    PlayResourcePackStatus,
    QueryBlockNbt,
    QueryEntityNbt,
    SelectBundleItem,
    SelectTrade,
    ServerData,
    SetBeaconEffect,
    SetCamera,
    SetDifficulty,
    SetSlotState,
    SpectateEntity,
    SpectateTeleport,
    UpdateViewDistance, SimulationDistance,
)
from ..world.chunk_tracker import AckMask, ChunkTracker
from ..protocol.block_updates import section_packet
from ..protocol.packets.vitals import Respawn, ServerDifficulty
from .base import Handler

_MAX_COORD = 3.0e7


def _valid_position(position):
    return len(position) == 3 and all(math.isfinite(v) and abs(v) < _MAX_COORD for v in position)


def _abilities_for_mode(mode: int) -> int:
    if mode == 1:
        return PlayerAbilities.FLAG_INVULNERABLE | PlayerAbilities.FLAG_ALLOW_FLYING | PlayerAbilities.FLAG_CREATIVE
    if mode == 3:
        return PlayerAbilities.FLAG_INVULNERABLE | PlayerAbilities.FLAG_ALLOW_FLYING | PlayerAbilities.FLAG_FLYING
    return 0


_DIRTY_BLOCK, _DIRTY_ENTITY = 1, 2


class PlayHandler(Handler):
    def __init__(self, conn):
        super().__init__(conn)
        self.tracker = ChunkTracker()
        self._confirmed_center = None
        self._confirmed_radius = 0
        self._chunk_watermark = None
        self._partial_loaded = None
        self._view_seq = 0
        self._pending_block_updates = None
        self.x = self.y = self.z = self.yaw = self.pitch = 0.0
        self.on_ground = False
        self.instance = None
        self.player = Player(self)
        self._teleport_counter = 0
        self._movement_epoch = 0
        self._pending_teleports = set()
        self._keepalive_task = self._chunk_task = None
        self._transfer_task = None
        self._ka_pending = None
        self._ka_sent_at = 0.0
        self.latency_ms = None
        self._desired_view = None
        self._batch_ack = asyncio.Event()
        self._awaiting_batch = False
        self._chunk_reload = False
        self.joined = False
        self._table = {
            ConfirmTeleportation: self.on_confirm_teleport,
            PlayClientInformation: self.on_client_information,
            KeepAliveResponse: self.on_keep_alive,
            SetPlayerPosition: self.on_position,
            SetPlayerPositionAndRotation: self.on_position,
            SetPlayerRotation: self.on_rotation,
            SetPlayerOnGround: self.on_ground_only,
            ChunkBatchReceived: self.on_chunk_batch_received,
            PlayerLoaded: self.on_player_loaded,
            ClientTickEnd: self.on_ignored,
            PlayPluginMessage: self.on_ignored,
            PlayConfigurationAcknowledged: self.on_ignored,
            ChatMessage: self.on_chat,
            ChatCommand: self.on_command,
            ChatCommandSigned: self.on_command,
            ChangeGameMode: self.on_ignored,
            TabCompleteRequest: self.on_ignored,
            NameItem: self.on_ignored,
            ContainerButtonClick: self.on_ignored,
            PingRequest: self.on_ping_request,
            PlayPong: self.on_ignored,
            MessageAcknowledgement: self.on_ignored,
            ChatSessionUpdate: self.on_ignored,
            PlayCookieResponse: self.on_cookie_response,
            PlayResourcePackStatus: self.on_resource_pack_status,
            SpectateTeleport: self.on_spectate_teleport,
            SpectateEntity: self.on_spectate_entity,
            QueryBlockNbt: self.on_query_block_nbt,
            QueryEntityNbt: self.on_query_entity_nbt,
            SetDifficulty: self.on_set_difficulty,
            LockDifficulty: self.on_lock_difficulty,
            SelectTrade: self.on_ignored,
            SetBeaconEffect: self.on_ignored,
            EditBook: self.on_ignored,
            SetSlotState: self.on_ignored,
            SelectBundleItem: self.on_ignored,
        }

    async def begin(self):
        c, player = self.conn, self.player
        event = await c.server.events.emit(PlayerLoginEvent(player, c.server.default_instance))
        if event.cancelled:
            await c.disconnect(event.reason)
            return
        instance = event.instance
        if instance is None or c.server.instances.get(instance.name) is not instance:
            await c.disconnect("Uygulama bir instance seçmedi")
            return
        player.spawn = event.spawn if event.spawn is not None else instance.spawn
        player.spawn_instance = instance
        player.game_mode = event.game_mode if event.game_mode is not None else instance.game_mode
        if not _valid_position(player.spawn) or player.game_mode not in (0, 1, 2, 3):
            raise ValueError("invalid application spawn/game mode")
        self.instance = instance
        instance.players.add(player)  # also reserves membership during initial writes
        world, cfg = instance.encoder, c.cfg
        c.entity_id = c.server.next_entity_id()
        self.x, self.y, self.z = player.spawn
        # PlayerList advertises server limits. ChunkMap separately clamps
        # each player's requested view before selecting the actual chunks.
        view, simulation = cfg.view_distance, cfg.simulation_distance
        await c.send(JoinGame(
            entity_id=c.entity_id, is_hardcore=False, dimension_names=[level.level_name for level in c.server.instances.values()],
            max_players=cfg.max_players, view_distance=view,
            simulation_distance=simulation, reduced_debug_info=False,
            enable_respawn_screen=True, do_limited_crafting=False,
            dimension_type_id=world.dimension_type_id, dimension_name=instance.level_name,
            hashed_seed=0, game_mode=player.game_mode, previous_game_mode=255,
            is_debug=False, is_flat=getattr(instance.generator, "is_flat", True), portal_cooldown=0,
            sea_level=instance.sea_level, enforces_secure_chat=False,
        ))
        await c.send(ServerData(cfg.motd))
        if player.game_mode in (1, 3):
            await c.send(PlayerAbilities(_abilities_for_mode(player.game_mode)))
        await c.send(UpdateTime(c.server.game_time, world.world_clock_id, *instance.time_snapshot()))
        await self._teleport(*player.spawn)
        await c.send(GameEvent(GAME_EVENT_LEVEL_CHUNKS_LOAD_START, 0.0))
        self.joined = True
        # A distance can change during initial writes, before play_joined.
        if view != cfg.view_distance:
            await c._send_current(lambda: UpdateViewDistance(cfg.view_distance))
        if simulation != cfg.simulation_distance:
            await c._send_current(lambda: SimulationDistance(cfg.simulation_distance))
        self._keepalive_task = asyncio.create_task(self._keepalive_loop(), name=f"keepalive-{c.id}")
        await self._update_chunks()
        c.log.info("%s joined instance=%s entity=%d", c.username, instance.name, c.entity_id)
        await c.server.events.emit(PlayerJoinEvent(player))

    async def on_close(self):
        current = asyncio.current_task()
        tasks = [t for t in (self._keepalive_task, self._chunk_task, self._transfer_task) if t is not None and t is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.instance is not None:
            self.instance.players.discard(self.player)
        if self.joined:
            self.joined = False
            await self.conn.server.events.emit(PlayerLeaveEvent(self.player))
        self._table.clear()
        self._pending_block_updates = None

    def defer_block_updates(self, changes, *, entity=False):
        """Journal only transient edits to this current, not-yet-ACKed view."""
        if self.tracker.center is None or (self._partial_loaded is None
                and self._confirmed_center == self.tracker.center
                and self._confirmed_radius == self.tracker.radius):
            return True
        pending = self._pending_block_updates
        added = {}
        flag = _DIRTY_ENTITY if entity else _DIRTY_BLOCK
        size = len(pending) if pending is not None else 0
        batch = getattr(self, '_biome_batch', ()) if entity else None
        for position in changes:
            x, _, z = position
            cx, cz = x//16, z//16
            if self.has_chunk(cx, cz) or not self.tracker._inside(cx, cz, self.tracker.center, self.tracker.radius):
                continue
            if batch is not None and (cx, cz) not in batch:
                continue
            if position not in added and (pending is None or position not in pending):
                size += 1
                if size > self.conn.cfg.pending_block_updates:
                    return False
            added[position] = flag
        if added:
            if pending is None:
                self._pending_block_updates = added
            else:
                for position in added:
                    pending[position] = pending.get(position, 0) | flag
        return True

    def _prune_block_updates(self):
        pending = self._pending_block_updates
        if pending is not None:
            for x, y, z in tuple(pending):
                if not self.tracker._inside(x//16, z//16, self.tracker.center, self.tracker.radius):
                    pending.pop((x, y, z))
            if not pending:
                self._pending_block_updates = None

    async def _flush_block_updates(self):
        pending = self._pending_block_updates
        if not pending:
            return
        groups, entities = {}, []
        for (x, y, z), flags in tuple(pending.items()):
            if self.has_chunk(x//16, z//16):
                if flags & _DIRTY_BLOCK:
                    groups.setdefault((x//16, y//16, z//16), []).append((x, y, z))
                if flags & _DIRTY_ENTITY:
                    entities.append((x, y, z))
                pending.pop((x, y, z))
        if not pending:
            self._pending_block_updates = None
        for (cx, sy, cz), positions in groups.items():
            # Read just before each packet, so a newer live update during an
            # earlier write cannot be overwritten with an old group snapshot.
            records = [(x%16, y%16, z%16, self.instance.get_block(x, y, z))
                       for x, y, z in positions]
            await self.conn.send(section_packet(cx, sy, cz, records))
        for position in entities:
            await self._send_block_entity(self.instance, position)

    async def _send_block_entity(self, instance, position):
        cx, cz = position[0] // 16, position[2] // 16

        def latest():
            if self._can_publish_chunk_data(instance) and self.has_chunk(cx, cz):
                return instance._block_entity_at(position)
            return None

        try:
            await self.conn._send_current(latest)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await self.conn.close()

    def _defer_biomes(self, keys):
        """Record only affected coordinates in the one batch awaiting an ACK."""
        batch = getattr(self, '_biome_batch', ())
        if not batch or self._chunk_reload:
            return
        pending = getattr(self, '_pending_biomes', None)
        for key in keys:
            if key in batch and not self.has_chunk(*key):
                if pending is None:
                    pending = self._pending_biomes = {}
                pending[key] = None

    def _can_publish_chunk_data(self, instance):
        return (self.instance is instance and self.conn.play_joined
                and self.conn.play is self and not self.conn.closing and not self._chunk_reload)

    async def _publish_biomes(self, instance, keys, payloads):
        if not self._can_publish_chunk_data(instance) or not any(self.has_chunk(*key) for key in keys):
            return

        def packet():
            if not self._can_publish_chunk_data(instance):
                return None
            rows = []
            for key in keys:
                if self.has_chunk(*key) and (data := instance._biome_update_payload(key, payloads)) is not None:
                    rows.append((*key, data))
            return ChunkBiomes(tuple(rows)) if rows else None

        try:
            await self.conn._send_current(packet)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await self.conn.close()

    def has_chunk(self, cx, cz):
        """True only for retained or batch-ACKed chunks in the current view.

        Completed views are squares. In a transition, new chunks are an ordered
        radial prefix, described by one watermark instead of a coordinate set.
        """
        t = self.tracker
        if not self.joined or not t._inside(cx, cz, t.center, t.radius):
            return False
        if self._partial_loaded is not None:
            return self._partial_loaded.contains(cx, cz)
        if t._inside(cx, cz, self._confirmed_center, self._confirmed_radius):
            return True
        return (self._chunk_watermark is not None
                and t.order_key(cx, cz, t.center, t.radius) <= self._chunk_watermark)

    def _snapshot_loaded_chunks(self, center, radius):
        """Copy only acknowledged overlap before replacing the old tracker."""
        mask = AckMask(center, radius)
        t = self.tracker
        cx, cz = center
        ox, oz = t.center
        for x in range(max(ox - t.radius, cx - radius), min(ox + t.radius, cx + radius) + 1):
            for z in range(max(oz - t.radius, cz - radius), min(oz + t.radius, cz + radius) + 1):
                if self.has_chunk(x, z):
                    mask.add(x, z)
        return mask

    def _instance_revision(self) -> tuple[int, int]:
        inst = self.instance
        if inst is None:
            return (0, 0)
        lighting = inst.lighting
        return (inst._edit_revision, lighting.revision if lighting is not None else 0)

    def _position_snapshot(self):
        if self.conn.server.events.has(PlayerPositionEvent):
            return self.x, self.y, self.z, self.yaw, self.pitch, self.on_ground
        return None

    async def _notify_position(self, previous, teleported=False, reset_movement=True):
        if previous is not None and self.joined:
            current = self.x, self.y, self.z, self.yaw, self.pitch, self.on_ground
            if current != previous or (teleported and reset_movement):
                await self.conn.server.events.emit(PlayerPositionEvent(self.player, teleported, reset_movement))

    async def _notify_view(self, confirmed=()):
        if self.conn.server.events.has(PlayerViewEvent):
            await self.conn.server.events.emit(PlayerViewEvent(self.player, tuple(confirmed)))

    async def _teleport(self, x, y, z, yaw=0.0, pitch=0.0, *, reset_movement=True, motion_on_ground=None,
                        preserve_velocity=False):
        previous = self._position_snapshot()
        self._teleport_counter = (self._teleport_counter + 1) & 0x7fffffff
        tid = self._teleport_counter
        self._pending_teleports.clear()  # only the latest correction is authoritative
        self._pending_teleports.add(tid)
        self.x, self.y, self.z, self.yaw, self.pitch = x, y, z, yaw, pitch
        if motion_on_ground is not None:
            self.on_ground = motion_on_ground
        elif reset_movement:
            self._movement_epoch += 1
        # DELTA_X, DELTA_Y and DELTA_Z add the packet's zero delta to client velocity.
        flags = 0xe0 if preserve_velocity else 0
        await self.conn.send(SynchronizePlayerPosition(tid, x, y, z, yaw=yaw, pitch=pitch, flags=flags))
        await self._notify_position(previous, teleported=motion_on_ground is None, reset_movement=reset_movement)

    async def teleport(self, x, y, z, yaw=0.0, pitch=0.0, *, preserve_velocity=False):
        if not self.joined:
            raise RuntimeError("teleport requires a joined player; use PlayerLoginEvent.spawn during login")
        if self._transfer_task is not None:
            raise RuntimeError("teleport is unavailable during an instance transfer")
        if not _valid_position((x, y, z)) or not all(math.isfinite(v) for v in (yaw, pitch)):
            raise ValueError("invalid teleport position/rotation")
        self.on_ground=False
        await self._teleport(x, y, z, yaw, pitch, preserve_velocity=preserve_velocity)
        await self._update_chunks()

    def _effective_radius(self):
        client = self.conn.client_info
        return max(2, min(self.conn.cfg.view_distance, client.view_distance if client else self.conn.cfg.view_distance))

    async def _update_chunks(self):
        if self.instance is None or self._chunk_reload:
            return
        self._desired_view = (math.floor(self.x) >> 4, math.floor(self.z) >> 4, self._effective_radius())
        if self._chunk_task is None or self._chunk_task.done():
            if (self._partial_loaded is None
                    and self.tracker.center == self._desired_view[:2]
                    and self.tracker.radius == self._desired_view[2]):
                return
            self._chunk_task = asyncio.create_task(self._stream_chunks(), name=f"chunks-{self.conn.id}")

    def _prefetch_batch(self, batch):
        return batch, self._instance_revision(), asyncio.create_task(
            self.instance.chunks_async(batch), name=f"chunk-prefetch-{self.conn.id}")

    async def _stream_chunks(self):
        c = self.conn
        try:
            while not c.closing:
                if self._chunk_reload:
                    return
                view = self._desired_view
                cx, cz, radius = view
                previous = self._partial_loaded
                if previous is None and self.tracker.center == (cx, cz) and self.tracker.radius == radius:
                    return
                if previous is not None:
                    self._partial_loaded = self._snapshot_loaded_chunks((cx, cz), radius)
                moving = previous is not None or self.tracker.center not in (None, (cx, cz))
                to_load, to_unload = self.tracker.plan(cx, cz, radius, previous, anticipate=True)
                self._view_seq += 1
                self._prune_block_updates()
                self._chunk_watermark = None
                await self._notify_view()  # cull entities before unloading their chunks
                header = [SetCenterChunk(cx, cz)]
                for x, z in to_unload:
                    header.append(UnloadChunk(x, z))
                    if len(header) == 64:
                        await c.send_packets(header)
                        header.clear()
                if header:
                    await c.send_packets(header)
                    header.clear()
                # While chasing a moving view, avoid queuing three full batches
                # for a center that may already be obsolete on the next ACK.
                catch_up_until = asyncio.get_running_loop().time() + .5 if moving else 0
                size = c.cfg.chunk_batch_size
                batches = batched(to_load, min(size, 4) if moving else size)
                depth = 0 if moving else c.cfg.chunk_prefetch_batches
                prefetch = deque()
                interrupted = False
                try:
                    while not self._chunk_reload and not c.closing:
                        if self._desired_view != view:
                            nx, nz, nr = self._desired_view
                            # Reuse the single small batch started during the ACK
                            # only if it still covers part of the requested view.
                            if not (moving and prefetch and any(
                                    abs(x - nx) <= nr and abs(z - nz) <= nr for x, z in prefetch[0][0])):
                                interrupted = True
                                break
                        if depth or prefetch:
                            while depth and len(prefetch) <= depth and (upcoming := next(batches, None)):
                                prefetch.append(self._prefetch_batch(upcoming))
                            if not prefetch:
                                break
                            batch, rev_snap, task = prefetch.popleft()
                            packets = await task
                            if self._chunk_reload or c.closing:
                                return
                            if self._instance_revision() != rev_snap:
                                packets = await self.instance.chunks_async(batch)
                        else:
                            batch = next(batches, None)
                            if batch is None:
                                break
                            packets = await self.instance.chunks_async(batch)
                        if self._chunk_reload or c.closing:
                            return
                        if self._desired_view != view:
                            # The client still uses the published center until
                            # the next header. Send only the intersection. A
                            # filtered batch is no longer a radial prefix.
                            nx, nz, nr = self._desired_view
                            kept = [(pos, pkt) for pos, pkt in zip(batch, packets)
                                    if abs(pos[0] - nx) <= nr and abs(pos[1] - nz) <= nr]
                            if not kept:
                                interrupted = True
                                break
                            if len(kept) != len(batch):
                                if self._partial_loaded is None:
                                    self._partial_loaded = self._snapshot_loaded_chunks((cx, cz), radius)
                                batch, packets = zip(*kept)
                                interrupted = True
                        self._biome_batch = batch
                        if c.server.events.has(ChunkPreparedEvent):
                            for (x, z), packet in zip(batch, packets):
                                event = ChunkPreparedEvent(self.player, self.instance, x, z, packet.section_data)
                                await c.server.events.emit(event)
                                if self._chunk_reload or c.closing:
                                    return
                        await c.send_packets([ChunkBatchStart(), *packets, ChunkBatchFinished(len(batch))],
                                             on_written=self._batch_written)
                        if c.closing:
                            return
                        # Start at most four more chunks after this batch has
                        # reached the transport. Do not send them until the ACK.
                        if (moving and c.cfg.chunk_prefetch_batches and not interrupted
                                and not self._chunk_reload and self._desired_view == view
                                and (upcoming := next(batches, None))):
                            prefetch.append(self._prefetch_batch(upcoming))
                        # Reader runs independently; prefetched batches build while awaiting ACK.
                        await asyncio.wait_for(self._batch_ack.wait(), c.cfg.read_timeout)
                        self._awaiting_batch = False
                        if self._chunk_reload:
                            return
                        if self._partial_loaded is not None:
                            for bx, bz in batch:
                                self._partial_loaded.add(bx, bz)
                        else:
                            last_x, last_z = batch[-1]
                            self._chunk_watermark = self.tracker.order_key(last_x, last_z, (cx, cz), radius)
                        self._view_seq += 1
                        pending_biomes = self.__dict__.pop('_pending_biomes', None)
                        del self._biome_batch
                        if pending_biomes:
                            for updates in batched(pending_biomes, MAX_CHUNK_BIOME_ROWS):
                                await self._publish_biomes(self.instance, updates, {})
                        await self._flush_block_updates()
                        await self._notify_view(batch)
                        if interrupted:
                            # Re-plan even if the player returned while awaiting
                            # the ACK. Filtered holes still need to be sent.
                            break
                        if moving and self._desired_view == view and asyncio.get_running_loop().time() >= catch_up_until:
                            # Resume normal throughput once this center holds.
                            moving = False
                            batches = batched(to_load, size)
                            depth = c.cfg.chunk_prefetch_batches
                    if self._chunk_reload or c.closing:
                        return
                    if interrupted and self._partial_loaded is None:
                        self._partial_loaded = self._snapshot_loaded_chunks((cx, cz), radius)
                finally:
                    if prefetch:
                        pending = [t for _, _, t in prefetch]
                        prefetch.clear()
                        for t in pending:
                            t.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                if not interrupted:
                    self._partial_loaded = None
                    self._confirmed_center, self._confirmed_radius = (cx, cz), radius
                    self._chunk_watermark = None
                    self._view_seq += 1
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            await c.disconnect("Chunk batch acknowledgement timed out")
        except ConnectionError:
            await c.close()
        except Exception:
            c.log.exception("Chunk streaming failed")
            await c.disconnect("Chunk stream error")
        finally:
            self._awaiting_batch = False
            self.__dict__.pop('_biome_batch', None)
            self.__dict__.pop('_pending_biomes', None)
            self._chunk_task = None

    def request_transfer(self, destination, position=None, rotation=None, portal_cooldown=0, *, guard=None, resolve=None):
        server = self.conn.server
        if server.instances.get(getattr(destination, 'name', None)) is not destination or destination is None:
            raise ValueError('destination must belong to this server')
        if destination is self.instance:
            raise ValueError('use teleport within the current instance')
        position = tuple(destination.spawn if position is None else position)
        rotation = tuple(self.player.rotation if rotation is None else rotation)
        self._validate_arrival(destination,position,rotation)
        if type(portal_cooldown) is not int or not 0<=portal_cooldown<=2147483647:
            raise ValueError('invalid portal cooldown')
        if not self.player.can_interact or self._chunk_reload:
            return False
        self._transfer_task = asyncio.create_task(
            self._transfer(destination,position,rotation,portal_cooldown,guard,resolve),name=f'transfer-{self.conn.id}')
        return True

    @staticmethod
    def _validate_arrival(instance, position, rotation):
        encoder = instance.encoder
        if (not _valid_position(position) or not encoder.min_y<=position[1]<encoder.min_y+encoder.height
                or len(rotation)!=2 or not all(math.isfinite(v) for v in rotation)):
            raise ValueError('invalid arrival position/rotation')

    async def _transfer(self, destination, position, rotation, portal_cooldown, guard, resolve=None):
        def valid():
            return self.player._allowed_to_act() and (guard is None or guard())

        try:
            await self.reload_world(position,rotation,getattr(self,'_last_death_location',None),
                                    destination=destination,preserve_data=True,
                                    portal_cooldown=portal_cooldown,guard=valid,resolve=resolve)
        except asyncio.CancelledError:
            if self.instance is destination and not self.conn.closing:
                await self.conn.close()
            raise
        except (ConnectionError,OSError):
            await self.conn.close()
        except Exception:
            self.conn.log.exception('Instance transfer failed')
            await self.conn.close()
        finally:
            self._transfer_task = None

    def _reset_chunk_view(self):
        self.tracker = ChunkTracker()
        self._pending_block_updates = None
        self._confirmed_center,self._confirmed_radius,self._chunk_watermark = None,0,None
        self._partial_loaded = None
        self._view_seq += 1
        self._desired_view = None
        self._batch_ack.clear()
        self._awaiting_batch = False

    async def reload_world(self,position,rotation,death_location=None,*,event_timeout=.25,resolve=None,
                           destination=None,preserve_data=False,portal_cooldown=0,guard=None):
        """Respawn transport; call from a separate operation task.

        The reader must remain free to consume the outstanding batch ACK. Finish
        that batch instead of cancelling it or accepting its ACK in a new view.
        Health, inventory and death policy belong to the requesting module.
        """
        if not self.joined or self._chunk_reload:raise RuntimeError('world reload is unavailable')
        if not _valid_position(position) or len(rotation)!=2 or not all(math.isfinite(v) for v in rotation):
            raise ValueError('invalid world reload position/rotation')
        self._chunk_reload=True
        interrupted = False
        reset = False
        try:
            origin = self.instance
            destination = origin if destination is None else destination
            task=self._chunk_task
            if task is asyncio.current_task():raise RuntimeError('cannot reload from the chunk streamer')
            if task is not None and not task.done():
                await asyncio.shield(task)
                interrupted = True
            if self.conn.closing:raise ConnectionError('connection closed during world reload')
            if (self.conn.server.instances.get(destination.name) is not destination or
                    (guard is not None and not guard())):
                return False
            notice = publish = None
            if resolve is not None:
                arrival = resolve(position,rotation)
                if isinstance(arrival, WorldArrival):
                    destination = arrival.instance
                    if self.conn.server.instances.get(destination.name) is not destination:
                        return False
                    position,rotation = arrival.position,arrival.rotation
                    notice,publish = arrival.notice,arrival.publish
                else:
                    position,rotation,notice = arrival
            if resolve is not None or destination is not origin:
                self._validate_arrival(destination,position,rotation)
            if destination is not origin:
                previous = self._position_snapshot()
                origin.players.discard(self.player)
                destination.players.add(self.player)
                self.instance = destination
                self.x,self.y,self.z = position
                self.yaw,self.pitch = rotation
                self._movement_epoch += 1
            self._reset_chunk_view()
            self.on_ground = False
            reset = True
            if publish is not None:
                await publish()
            world=self.instance.encoder
            await self.conn.send(Respawn(world.dimension_type_id,self.instance.level_name,self.player.game_mode,
                self.player.game_mode,getattr(self.instance.generator,'is_flat',True),death_location,
                portal_cooldown=portal_cooldown,sea_level=self.instance.sea_level))
            if self.conn.server.events.has(PlayerWorldResetEvent):
                await self.conn.server.events.emit(PlayerWorldResetEvent(self.player,event_timeout,
                    origin if destination is not origin else None,preserve_data))
            if notice is not None:
                await self.conn.send(notice)
            await self.conn.send(GameEvent(GAME_EVENT_LEVEL_CHUNKS_LOAD_START,0.))
            flags=0
            if self.player.game_mode in (1,3):
                flags=PlayerAbilities.FLAG_INVULNERABLE|PlayerAbilities.FLAG_ALLOW_FLYING
                flags|=PlayerAbilities.FLAG_CREATIVE if self.player.game_mode==1 else PlayerAbilities.FLAG_FLYING
                if preserve_data and getattr(self,'_creative_flying',False):
                    flags|=PlayerAbilities.FLAG_FLYING
            if not preserve_data:
                self.__dict__.pop('_creative_flying',None)
            await self.conn.send(PlayerAbilities(flags))
            await self.conn.send(UpdateTime(self.conn.server.game_time,world.world_clock_id,*self.instance.time_snapshot()))
            if destination is origin:
                await self._teleport(*position,*rotation)
            else:
                await self._teleport(*position,*rotation,reset_movement=False)
                await self._notify_position(previous,teleported=True)
        finally:
            self._chunk_reload = False
            if interrupted and not reset and not self.conn.closing:
                # The old streamer drained an ACK, then stopped at the reset
                # boundary. Rebuild the source view if a proposal was rejected.
                self._reset_chunk_view()
                await self._update_chunks()
        await self._update_chunks()
        events = self.conn.server.events
        if destination is not origin and events.has(PlayerWorldChangedEvent):
            try:
                await events.emit(PlayerWorldChangedEvent(self.player,origin,destination))
            except Exception:
                self.conn.log.exception('Instance change callback failed')
        return True

    async def _keepalive_loop(self):
        c, cfg = self.conn, self.conn.cfg
        try:
            while True:
                await asyncio.sleep(cfg.keepalive_interval)
                now = time.monotonic()
                if self._ka_pending is not None:
                    if now - self._ka_sent_at > cfg.keepalive_timeout:
                        await c.disconnect("Timed out")
                        return
                    continue
                self._ka_pending = int(time.time() * 1000)
                self._ka_sent_at = now
                await c.send(KeepAlive(self._ka_pending))
        except asyncio.CancelledError:
            raise
        except Exception:
            c.log.exception("Keep-alive failed")
            await c.close()

    async def on_confirm_teleport(self, p):
        self._pending_teleports.discard(p.teleport_id)

    async def on_client_information(self, p):
        self.conn.client_info = p
        await self._update_chunks()
        if self.conn.server.events.has(PlayerSettingsEvent):
            await self.conn.server.events.emit(PlayerSettingsEvent(self.player))

    async def on_keep_alive(self, p):
        if p.keep_alive_id == self._ka_pending:
            self.latency_ms = max(0, round((time.monotonic() - self._ka_sent_at) * 1000))
            self._ka_pending = None

    async def on_position(self, p):
        if self._pending_teleports or not self.player.can_interact:
            return
        position = (p.x, p.y, p.z)
        if not _valid_position(position):
            await self.conn.disconnect("Geçersiz konum")
            return
        yaw, pitch = self.yaw, self.pitch
        if isinstance(p, SetPlayerPositionAndRotation):
            yaw, pitch = p.yaw, p.pitch
            if not all(math.isfinite(v) for v in (yaw, pitch)):
                await self.conn.disconnect("Geçersiz bakış yönü")
                return
        previous = self._position_snapshot()
        token = (self.instance, self._teleport_counter, self.player.position)
        if self.conn.server.events.has(PlayerMoveEvent):
            event = await self.conn.server.events.emit(PlayerMoveEvent(self.player, self.player.position, position))
            if not self.player.can_interact or token != (self.instance, self._teleport_counter, self.player.position):return
            if event.cancelled:
                await self._teleport(self.x, self.y, self.z, self.yaw, self.pitch, reset_movement=False)
                return
            position = event.position
            if not _valid_position(position):
                raise ValueError("move listener returned invalid position")
        await self._apply_motion(position,(yaw,pitch),bool(p.flags & 1),previous,
                                 synchronize=position != (p.x,p.y,p.z))

    async def _apply_motion(self, position, rotation, on_ground, previous, *, synchronize=False):
        token=(self.instance,self._teleport_counter,self.player.position)
        original=position
        accepted_motion=False
        if self.conn.server.events.has(PlayerMotionEvent):
            event=await self.conn.server.events.emit(PlayerMotionEvent(self.player,self.player.position,position,rotation,on_ground))
            if not self.player.can_interact or token != (self.instance,self._teleport_counter,self.player.position):return
            if event.cancelled:
                await self._teleport(self.x,self.y,self.z,self.yaw,self.pitch,reset_movement=False)
                return
            position,rotation,on_ground=event.position,event.rotation,event.on_ground
            accepted_motion=event.preserve_movement
            if not _valid_position(position) or len(rotation)!=2 or not all(math.isfinite(v) for v in rotation):
                raise ValueError('motion listener returned invalid position/rotation')
        if synchronize or position != original:
            if accepted_motion:
                await self._teleport(*position,*rotation,motion_on_ground=bool(on_ground))
            else:
                self.on_ground=bool(on_ground)
                await self._teleport(*position,*rotation)
            await self._update_chunks()
            return
        self.x,self.y,self.z=position
        self.yaw,self.pitch=rotation
        self.on_ground=bool(on_ground)
        await self._update_chunks()
        await self._notify_position(previous)

    async def on_rotation(self, p):
        if self._pending_teleports or not self.player.can_interact:return
        if not all(math.isfinite(v) for v in (p.yaw, p.pitch)):
            await self.conn.disconnect("Geçersiz bakış yönü")
            return
        previous = self._position_snapshot()
        await self._apply_motion(self.player.position,(p.yaw,p.pitch),bool(p.flags & 1),previous)

    async def on_ground_only(self, p):
        if self._pending_teleports or not self.player.can_interact:return
        previous = self._position_snapshot()
        await self._apply_motion(self.player.position,self.player.rotation,bool(p.flags & 1),previous)

    def _batch_written(self):
        # Compression, packet preparation and lock contention may all yield.
        # Only accept an ACK once the complete batch is in the transport.
        self._batch_ack.clear()
        self._awaiting_batch = True

    async def on_chunk_batch_received(self, p):
        if self._awaiting_batch and math.isfinite(p.chunks_per_tick) and p.chunks_per_tick > 0:
            self._awaiting_batch = False
            self._batch_ack.set()

    async def on_player_loaded(self, p):
        self.conn.log.debug("%s finished loading", self.conn.username)

    async def on_chat(self, p):
        events = self.conn.server.events
        if events.has(ChatEvent):
            await events.emit(ChatEvent(self.player, p.message))

    async def on_command(self, p):
        events = self.conn.server.events
        if events.has(CommandEvent):
            await events.emit(CommandEvent(self.player, p.command))

    async def set_game_mode(self, mode: int) -> bool:
        if type(mode) is not int or mode not in (0, 1, 2, 3):
            raise ValueError("game_mode must be 0, 1, 2 or 3")
        if not self.joined or self.conn.closing:
            return False
        previous = self.player.game_mode
        events = self.conn.server.events
        if events.has(PlayerGameModeEvent):
            event = await events.emit(PlayerGameModeEvent(self.player, previous, mode))
            if event.cancelled or not self.joined or self.conn.closing:
                return False
            mode = event.game_mode
            if type(mode) is not int or mode not in (0, 1, 2, 3):
                raise ValueError("game_mode must be 0, 1, 2 or 3")
        self.player.game_mode = mode
        if mode not in (1, 3):
            self.__dict__.pop("_creative_flying", None)
        await self.conn.send(GameEvent(GAME_EVENT_CHANGE_GAME_MODE, float(mode)))
        await self.conn.send(PlayerAbilities(_abilities_for_mode(mode)))
        if events.has(PlayerGameModeChangedEvent):
            await events.emit(PlayerGameModeChangedEvent(self.player, previous, mode))
        return True

    async def on_ignored(self, p):
        pass

    async def on_ping_request(self, p: PingRequest) -> None:
        await self.conn.send(PingResponse(p.id))

    async def on_cookie_response(self, p: PlayCookieResponse) -> None:
        events = self.conn.server.events
        if events.has(CookieResponseEvent):
            await events.emit(CookieResponseEvent(self.conn, p.key, p.value))

    async def on_resource_pack_status(self, p: PlayResourcePackStatus) -> None:
        events = self.conn.server.events
        if events.has(ResourcePackStatusEvent):
            await events.emit(ResourcePackStatusEvent(self.conn, p.uuid, p.result))

    async def on_spectate_teleport(self, p: SpectateTeleport) -> None:
        if self.player.game_mode != 3 or not self.player.can_interact:
            return
        for inst in tuple(self.conn.server.instances.values()):
            for peer in tuple(inst.players):
                if peer is not self.player and peer.uuid == p.target:
                    if peer.instance is self.instance:
                        await self.teleport(*peer.position, *peer.rotation)
                    elif peer.instance is not None:
                        self.request_transfer(peer.instance, peer.position, peer.rotation)
                    return

    async def on_spectate_entity(self, p: SpectateEntity) -> None:
        if self.player.game_mode != 3 or not self.player.can_interact or self.instance is None:
            return
        if p.entity_id == self.player.entity_id:
            await self.conn.send(SetCamera(self.player.entity_id))
            return
        entities = self.conn.server.service("entities")
        target = entities.get(p.entity_id) if entities is not None else None
        if target is not None and target.instance is self.instance and not target.dead:
            await self.conn.send(SetCamera(p.entity_id))
            return
        for peer in tuple(self.instance.players):
            if peer.entity_id == p.entity_id:
                await self.conn.send(SetCamera(p.entity_id))
                return

    async def on_query_block_nbt(self, p: QueryBlockNbt) -> None:
        perms = self.conn.server.service("permissions")
        if perms is None or not perms.is_op(self.player, min_level=2) or self.instance is None:
            await self.conn.send(NbtQueryResponse(p.transaction_id, None))
            return
        x, y, z = p.location
        e = self.instance.encoder
        if not (abs(x) < 30_000_000 and abs(z) < 30_000_000 and e.min_y <= y < e.min_y + e.height):
            await self.conn.send(NbtQueryResponse(p.transaction_id, None))
            return
        state = self.instance.get_block(x, y, z)
        name = interaction_data().block(state).name
        tag = nbt.Compound({
            "id": nbt.String("minecraft:" + name),
            "x": nbt.Int(x),
            "y": nbt.Int(y),
            "z": nbt.Int(z),
        })
        await self.conn.send(NbtQueryResponse(p.transaction_id, tag))

    async def on_query_entity_nbt(self, p: QueryEntityNbt) -> None:
        perms = self.conn.server.service("permissions")
        if perms is None or not perms.is_op(self.player, min_level=2) or self.instance is None:
            await self.conn.send(NbtQueryResponse(p.transaction_id, None))
            return
        entities = self.conn.server.service("entities")
        target = entities.get(p.entity_id) if entities is not None else None
        if target is not None and target.instance is self.instance:
            tag = nbt.Compound({
                "id": nbt.String("minecraft:" + target.kind.name),
                "Health": nbt.Float(float(target.health)),
            })
            await self.conn.send(NbtQueryResponse(p.transaction_id, tag))
            return
        for peer in tuple(self.instance.players):
            if peer.entity_id == p.entity_id:
                tag = nbt.Compound({
                    "id": nbt.String("minecraft:player"),
                    "Name": nbt.String(peer.username),
                })
                await self.conn.send(NbtQueryResponse(p.transaction_id, tag))
                return
        await self.conn.send(NbtQueryResponse(p.transaction_id, None))

    async def on_set_difficulty(self, p: SetDifficulty) -> None:
        perms = self.conn.server.service("permissions")
        vitals = self.conn.server.service("vitals")
        if perms is None or vitals is None or not perms.is_op(self.player, min_level=2):
            return
        if getattr(vitals, "_difficulty_locked", False):
            return
        if p.difficulty in (0, 1, 2, 3):
            vitals.difficulty = p.difficulty
            pkt = ServerDifficulty(vitals.difficulty, getattr(vitals, "_difficulty_locked", False))
            for inst in tuple(self.conn.server.instances.values()):
                for peer in tuple(inst.players):
                    if peer.connection.play_joined and not peer.connection.closing:
                        await peer.connection.send(pkt)

    async def on_lock_difficulty(self, p: LockDifficulty) -> None:
        perms = self.conn.server.service("permissions")
        vitals = self.conn.server.service("vitals")
        if perms is None or vitals is None or not perms.is_op(self.player, min_level=2):
            return
        vitals._difficulty_locked = bool(p.locked)
        pkt = ServerDifficulty(vitals.difficulty, vitals._difficulty_locked)
        for inst in tuple(self.conn.server.instances.values()):
            for peer in tuple(inst.players):
                if peer.connection.play_joined and not peer.connection.closing:
                    await peer.connection.send(pkt)
