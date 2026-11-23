"""Play-session transport and event hooks. Gameplay belongs to installed modules."""
from __future__ import annotations

import asyncio
from itertools import batched
import math
import time

from ..events import (ChatEvent, CommandEvent, PlayerJoinEvent, PlayerLeaveEvent,
                      PlayerLoginEvent, PlayerMoveEvent, PlayerPositionEvent, PlayerViewEvent, ChunkPreparedEvent, PlayerSettingsEvent,
                      PlayerWorldResetEvent, PlayerMotionEvent)
from ..player import Player
from ..protocol.packets.play import (
    GAME_EVENT_LEVEL_CHUNKS_LOAD_START, MAX_CHUNK_BIOME_ROWS, ChatCommand, ChatMessage, ChunkBatchFinished,
    ChunkBatchReceived, ChunkBatchStart, ChunkBiomes, ClientTickEnd, ConfirmTeleportation, GameEvent,
    JoinGame, KeepAlive, KeepAliveResponse, PlayClientInformation, PlayConfigurationAcknowledged,
    PlayerAbilities, PlayerLoaded, PlayPluginMessage, SetCenterChunk, SetPlayerOnGround,
    SetPlayerPosition, SetPlayerPositionAndRotation, SetPlayerRotation,
    SynchronizePlayerPosition, UnloadChunk, UpdateTime,
)
from ..world.chunk_tracker import ChunkTracker
from ..protocol.block_updates import section_packet
from ..protocol.packets.vitals import Respawn
from .base import Handler

_MAX_COORD = 3.0e7


def _valid_position(position):
    return len(position) == 3 and all(math.isfinite(v) and abs(v) < _MAX_COORD for v in position)


class PlayHandler(Handler):
    def __init__(self, conn):
        super().__init__(conn)
        self.tracker = ChunkTracker()
        self._confirmed_center = None
        self._confirmed_radius = 0
        self._chunk_watermark = None
        self._pending_block_updates = None
        self.x = self.y = self.z = self.yaw = self.pitch = 0.0
        self.on_ground = False
        self.instance = None
        self.player = Player(self)
        self._teleport_counter = 0
        self._movement_epoch = 0
        self._pending_teleports = set()
        self._keepalive_task = self._chunk_task = None
        self._ka_pending = None
        self._ka_sent_at = 0.0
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
        player.game_mode = event.game_mode if event.game_mode is not None else instance.game_mode
        if not _valid_position(player.spawn) or player.game_mode not in (0, 1, 2, 3):
            raise ValueError("invalid application spawn/game mode")
        self.instance = instance
        instance.players.add(player)  # also reserves membership during initial writes
        world, cfg = instance.encoder, c.cfg
        c.entity_id = c.server.next_entity_id()
        self.x, self.y, self.z = player.spawn
        await c.send(JoinGame(
            entity_id=c.entity_id, is_hardcore=False, dimension_names=[world.dimension],
            max_players=cfg.max_players, view_distance=self._effective_radius(),
            simulation_distance=cfg.simulation_distance, reduced_debug_info=False,
            enable_respawn_screen=True, do_limited_crafting=False,
            dimension_type_id=world.dimension_type_id, dimension_name=world.dimension,
            hashed_seed=0, game_mode=player.game_mode, previous_game_mode=255,
            is_debug=False, is_flat=getattr(instance.generator, "is_flat", True), portal_cooldown=0,
            sea_level=getattr(instance.generator, "sea_level", 63), enforces_secure_chat=False,
        ))
        if player.game_mode in (1, 3):
            flags = PlayerAbilities.FLAG_INVULNERABLE | PlayerAbilities.FLAG_ALLOW_FLYING
            if player.game_mode == 1:
                flags |= PlayerAbilities.FLAG_CREATIVE
            else:
                flags |= PlayerAbilities.FLAG_FLYING
            await c.send(PlayerAbilities(flags))
        await c.send(UpdateTime(c.server.game_time, world.world_clock_id, *instance.time_snapshot()))
        await self._teleport(*player.spawn)
        await c.send(GameEvent(GAME_EVENT_LEVEL_CHUNKS_LOAD_START, 0.0))
        self.joined = True
        self._keepalive_task = asyncio.create_task(self._keepalive_loop(), name=f"keepalive-{c.id}")
        await self._update_chunks()
        c.log.info("%s joined instance=%s entity=%d", c.username, instance.name, c.entity_id)
        await c.server.events.emit(PlayerJoinEvent(player))

    async def on_close(self):
        current = asyncio.current_task()
        tasks = [t for t in (self._keepalive_task, self._chunk_task) if t is not None and t is not current]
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

    def defer_block_updates(self, changes):
        """Journal only transient edits to this current, not-yet-ACKed view."""
        if self.tracker.center is None or (self._confirmed_center == self.tracker.center
                and self._confirmed_radius == self.tracker.radius):
            return True
        pending = self._pending_block_updates
        added = []
        for position in changes:
            x, _, z = position
            cx, cz = x//16, z//16
            if self.has_chunk(cx, cz) or not self.tracker._inside(cx, cz, self.tracker.center, self.tracker.radius):
                continue
            if pending is not None and position in pending:
                continue
            if len(added) + (len(pending) if pending is not None else 0) >= self.conn.cfg.pending_block_updates:
                return False
            added.append(position)
        if added:
            if pending is None:
                pending = self._pending_block_updates = {}
            for position in added:
                pending[position] = None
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
        groups = {}
        for x, y, z in tuple(pending):
            if self.has_chunk(x//16, z//16):
                groups.setdefault((x//16, y//16, z//16), []).append((x, y, z))
                pending.pop((x, y, z))
        if not pending:
            self._pending_block_updates = None
        for (cx, sy, cz), positions in groups.items():
            # Read just before each packet, so a newer live update during an
            # earlier write cannot be overwritten with an old group snapshot.
            records = [(x%16, y%16, z%16, self.instance.get_block(x, y, z))
                       for x, y, z in positions]
            await self.conn.send(section_packet(cx, sy, cz, records))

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

    def _can_publish_biomes(self, instance):
        return (self.instance is instance and self.conn.play_joined
                and self.conn.play is self and not self.conn.closing and not self._chunk_reload)

    async def _publish_biomes(self, instance, keys, payloads):
        if not self._can_publish_biomes(instance) or not any(self.has_chunk(*key) for key in keys):
            return

        def packet():
            if not self._can_publish_biomes(instance):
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
        if t._inside(cx, cz, self._confirmed_center, self._confirmed_radius):
            return True
        return (self._chunk_watermark is not None
                and t.order_key(cx, cz, t.center, t.radius) <= self._chunk_watermark)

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

    async def _teleport(self, x, y, z, yaw=0.0, pitch=0.0, *, reset_movement=True):
        previous = self._position_snapshot()
        self._teleport_counter = (self._teleport_counter + 1) & 0x7fffffff
        tid = self._teleport_counter
        self._pending_teleports.clear()  # only the latest correction is authoritative
        self._pending_teleports.add(tid)
        self.x, self.y, self.z, self.yaw, self.pitch = x, y, z, yaw, pitch
        if reset_movement:
            self._movement_epoch += 1
        await self.conn.send(SynchronizePlayerPosition(tid, x, y, z, yaw=yaw, pitch=pitch))
        await self._notify_position(previous, teleported=True, reset_movement=reset_movement)

    async def teleport(self, x, y, z, yaw=0.0, pitch=0.0):
        if not self.joined:
            raise RuntimeError("teleport requires a joined player; use PlayerLoginEvent.spawn during login")
        if not _valid_position((x, y, z)) or not all(math.isfinite(v) for v in (yaw, pitch)):
            raise ValueError("invalid teleport position/rotation")
        self.on_ground=False
        await self._teleport(x, y, z, yaw, pitch)
        await self._update_chunks()

    def _effective_radius(self):
        client = self.conn.client_info
        return max(2, min(self.conn.cfg.view_distance, client.view_distance if client else self.conn.cfg.view_distance))

    async def _update_chunks(self):
        if self.instance is None or self._chunk_reload:
            return
        self._desired_view = (math.floor(self.x) >> 4, math.floor(self.z) >> 4, self._effective_radius())
        if self._chunk_task is None or self._chunk_task.done():
            if self.tracker.center == self._desired_view[:2] and self.tracker.radius == self._desired_view[2]:
                return
            self._chunk_task = asyncio.create_task(self._stream_chunks(), name=f"chunks-{self.conn.id}")

    async def _stream_chunks(self):
        c = self.conn
        try:
            while not c.closing:
                if self._chunk_reload:return
                cx, cz, radius = self._desired_view
                if self.tracker.center == (cx, cz) and self.tracker.radius == radius:
                    return
                to_load, to_unload = self.tracker.update(cx, cz, radius)
                self._prune_block_updates()
                self._chunk_watermark = None
                await self._notify_view()  # cull entities before unloading their chunks
                await c.send(SetCenterChunk(cx, cz))
                for x, z in to_unload:
                    await c.send(UnloadChunk(x, z))
                size = c.cfg.chunk_batch_size
                for start in range(0, len(to_load), size):
                    if self._chunk_reload or c.closing:return
                    batch = to_load[start:start + size]
                    self._biome_batch = batch
                    self._batch_ack.clear()
                    self._awaiting_batch = True
                    await c.send(ChunkBatchStart())
                    for x, z in batch:
                        packet = (self.instance.chunk(x, z) if self.instance.lighting is None
                                  else await self.instance.chunk_async(x, z))
                        if c.server.events.has(ChunkPreparedEvent):
                            event = ChunkPreparedEvent(self.player, self.instance, x, z, packet.section_data)
                            await c.server.events.emit(event)
                        await c.send(packet)
                    await c.send(ChunkBatchFinished(len(batch)))
                    # Reader runs independently; at most one chunk batch is in flight.
                    await asyncio.wait_for(self._batch_ack.wait(), c.cfg.read_timeout)
                    self._awaiting_batch = False
                    if self._chunk_reload:return
                    last_x, last_z = batch[-1]
                    self._chunk_watermark = self.tracker.order_key(last_x, last_z, (cx, cz), radius)
                    pending_biomes = self.__dict__.pop('_pending_biomes', None)
                    del self._biome_batch
                    if pending_biomes:
                        for updates in batched(pending_biomes, MAX_CHUNK_BIOME_ROWS):
                            await self._publish_biomes(self.instance, updates, {})
                    await self._flush_block_updates()
                    await self._notify_view(batch)
                self._confirmed_center, self._confirmed_radius = (cx, cz), radius
                self._chunk_watermark = None
                # Finish this view before coalescing to the latest requested view.
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            await c.disconnect("Chunk batch acknowledgement timed out")
        except Exception:
            c.log.exception("Chunk streaming failed")
            await c.disconnect("Chunk stream error")
        finally:
            self._awaiting_batch = False
            self.__dict__.pop('_biome_batch', None)
            self.__dict__.pop('_pending_biomes', None)
            self._chunk_task = None

    async def reload_world(self,position,rotation,death_location=None,*,event_timeout=.25,resolve=None):
        """Same-instance Respawn transport; call from a separate operation task.

        The reader must remain free to consume the outstanding batch ACK. Finish
        that batch instead of cancelling it or accepting its ACK in a new view.
        Health, inventory and death policy belong to the requesting module.
        """
        if not self.joined or self._chunk_reload:raise RuntimeError('world reload is unavailable')
        if not _valid_position(position) or len(rotation)!=2 or not all(math.isfinite(v) for v in rotation):
            raise ValueError('invalid world reload position/rotation')
        self._chunk_reload=True
        try:
            task=self._chunk_task
            if task is asyncio.current_task():raise RuntimeError('cannot reload from the chunk streamer')
            if task is not None and not task.done():await asyncio.shield(task)
            if self.conn.closing:raise ConnectionError('connection closed during world reload')
            notice = None
            if resolve is not None:
                position,rotation,notice = resolve(position,rotation)
                encoder = self.instance.encoder
                if (not _valid_position(position) or not encoder.min_y <= position[1] < encoder.min_y+encoder.height
                    or len(rotation)!=2 or not all(math.isfinite(v) for v in rotation)):
                    raise ValueError('invalid resolved respawn position/rotation')
            self.tracker=ChunkTracker()
            self._pending_block_updates = None
            self._confirmed_center=None;self._confirmed_radius=0;self._chunk_watermark=None
            self._desired_view=None;self._batch_ack.clear();self._awaiting_batch=False;self.on_ground=False
            world=self.instance.encoder
            await self.conn.send(Respawn(world.dimension_type_id,world.dimension,self.player.game_mode,
                self.player.game_mode,getattr(self.instance.generator,'is_flat',True),death_location,
                sea_level=getattr(self.instance.generator,'sea_level',63)))
            if self.conn.server.events.has(PlayerWorldResetEvent):
                await self.conn.server.events.emit(PlayerWorldResetEvent(self.player,event_timeout))
            if notice is not None:
                await self.conn.send(notice)
            await self.conn.send(GameEvent(GAME_EVENT_LEVEL_CHUNKS_LOAD_START,0.))
            flags=0
            if self.player.game_mode in (1,3):
                flags=PlayerAbilities.FLAG_INVULNERABLE|PlayerAbilities.FLAG_ALLOW_FLYING
                flags|=PlayerAbilities.FLAG_CREATIVE if self.player.game_mode==1 else PlayerAbilities.FLAG_FLYING
            await self.conn.send(PlayerAbilities(flags))
            await self.conn.send(UpdateTime(self.conn.server.game_time,world.world_clock_id,*self.instance.time_snapshot()))
            await self._teleport(*position,*rotation)
        finally:self._chunk_reload=False
        await self._update_chunks()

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
        if self.conn.server.events.has(PlayerMotionEvent):
            event=await self.conn.server.events.emit(PlayerMotionEvent(self.player,self.player.position,position,rotation,on_ground))
            if not self.player.can_interact or token != (self.instance,self._teleport_counter,self.player.position):return
            if event.cancelled:
                await self._teleport(self.x,self.y,self.z,self.yaw,self.pitch,reset_movement=False)
                return
            position,rotation,on_ground=event.position,event.rotation,event.on_ground
            if not _valid_position(position) or len(rotation)!=2 or not all(math.isfinite(v) for v in rotation):
                raise ValueError('motion listener returned invalid position/rotation')
        if synchronize or position != original:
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

    async def on_ignored(self, p):
        pass
