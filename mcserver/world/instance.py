"""Isolated player group + generator, with a bounded encoded-chunk cache."""
from ..cache import ByteCache
from ..protocol.packets.play import ChunkDataAndLight, MAX_CHUNK_BIOME_ROWS, packed_chunk_position
from .generator import EmptyGenerator
from .blocks import ChunkBlocks, validate_state
import sys
import copy
from .clock import WorldClock,clock_ticks,clock_rate


class Instance:
    __slots__ = ("server", "name", "encoder", "generator", "spawn", "game_mode", "players", "cache",
                 "_time", "_time_revision", "_modified", "lighting")

    def __init__(self, server, name, encoder, generator=None, spawn=(0.5, 64.0, 0.5), game_mode=1):
        if game_mode not in (0, 1, 2, 3):
            raise ValueError("game_mode must be 0, 1, 2 or 3")
        self.server, self.name, self.encoder = server, name, encoder
        self.generator = generator if generator is not None else EmptyGenerator()
        self.spawn, self.game_mode = spawn, game_mode
        self._time,self._time_revision=6000,0
        self.players = set()
        self._modified = {}
        self.lighting = None
        cfg = server.cfg
        self.cache: ByteCache[tuple] = ByteCache(cfg.chunk_cache_bytes, cfg.chunk_cache_entries)

    @property
    def time_of_day(self):
        return self._time if isinstance(self._time,int) else self._time.snapshot()[0]

    @time_of_day.setter
    def time_of_day(self,value):
        value=clock_ticks(value)
        if isinstance(self._time,int):self._time=value
        else:self._time.set_ticks(value)
        self._time_revision+=1

    @property
    def time_rate(self):return 0. if isinstance(self._time,int) else self._time.rate

    @time_rate.setter
    def time_rate(self,value):
        value=clock_rate(value)
        if isinstance(self._time,int):
            if value:self._time=WorldClock(self._time,value)
        else:self._time.set_rate(value)
        self._time_revision+=1

    def time_snapshot(self):
        return (self._time,0.,0.) if isinstance(self._time,int) else self._time.snapshot()

    async def set_time(self,ticks,*,rate=None):
        """Set the clock and publish inline; frozen defaults allocate no clock object.

        Concurrent newer calls supersede an older broadcast before its next
        peer. Network cancellation preserves authoritative time; retry to resync.
        """
        import asyncio
        from ..protocol.packets.play import UpdateTime
        clock_ticks(ticks)
        if rate is not None:clock_rate(rate)
        self.time_of_day=ticks
        if rate is not None:self.time_rate=rate
        revision=self._time_revision
        for player in tuple(self.players):
            if self._time_revision!=revision:break
            if player.instance is not self or player.connection.closing or not player.connection.play_joined:continue
            try:await asyncio.wait_for(player.connection.send(UpdateTime(self.server.game_time,self.encoder.world_clock_id,*self.time_snapshot())),.25)
            except (ConnectionError,OSError,asyncio.TimeoutError):await player.connection.close()
        from ..events import InstanceTimeEvent
        if self._time_revision == revision and self.server.events.has(InstanceTimeEvent):
            await self.server.events.emit(InstanceTimeEvent(self))

    def _snapshot(self, cx, cz):
        key = (cx, cz)
        cached = self.cache.get(key)
        if cached is not None:
            sections, native = cached
            if sections is None:
                sections = self.encoder.encode_chunk(native)
                if sections == self.encoder.empty_data:
                    self.cache.discard(key)
                    return self.encoder.empty_data, native
                return self._remember_snapshot(key, sections, native)
            return cached
        blocks = self._modified.get(key)
        if blocks is None:
            blocks = self._generate(cx, cz)
            if isinstance(blocks, ChunkBlocks):
                blocks = copy.deepcopy(blocks)  # own the generator snapshot
        sections = self.encoder.encode_chunk(blocks) if isinstance(blocks, ChunkBlocks) else blocks
        if sections is None or sections == self.encoder.empty_data:
            return self.encoder.empty_data, blocks if isinstance(blocks, ChunkBlocks) else None
        native = blocks if isinstance(blocks, ChunkBlocks) else None
        return self._remember_snapshot(key, sections, native)

    def _remember_snapshot(self, key, sections, native):
        entry = (sections, native)
        size = sys.getsizeof(entry) + sys.getsizeof(sections)
        if native is not None:
            size += native.byte_size
        self.cache.put(key, entry, size)
        return entry

    def chunk(self, cx, cz) -> ChunkDataAndLight:
        if self.lighting is not None:
            result = self.lighting.cached(self, cx, cz)
            if result is None:
                raise RuntimeError('lighting requires await instance.chunk_async() on a cache miss')
            return result.packet(cx, cz)
        sections, _ = self._snapshot(cx, cz)
        return ChunkDataAndLight(cx, cz, sections, self.encoder.light_data)

    async def chunk_async(self, cx, cz) -> ChunkDataAndLight:
        if self.lighting is None:
            return self.chunk(cx, cz)
        return await self.lighting.chunk(self, cx, cz)

    def _generate(self, cx, cz):
        result = self.generator.generate(cx, cz, self.encoder)
        if result is not None and not isinstance(result, (bytes, ChunkBlocks)):
            raise TypeError("generator must return ChunkBlocks, immutable bytes or None")
        if isinstance(result, ChunkBlocks) and (result.min_y, result.height) != (self.encoder.min_y, self.encoder.height):
            raise ValueError("generator chunk dimension does not match encoder")
        return result

    def _read_blocks(self, cx, cz, *, cache=True):
        blocks = self._modified.get((cx, cz))
        if blocks is not None:
            return blocks
        cached = self.cache.get((cx, cz))
        if cached is not None:
            data, native = cached
            if native is not None:
                return native
        else:
            data = self._generate(cx, cz)
        encoded = None
        if isinstance(data, ChunkBlocks):
            # An edit stages its own copy; do not copy an uncached generator
            # result twice or encode bytes which are immediately invalidated.
            blocks = copy.deepcopy(data) if cache else data
        elif data is None or data == self.encoder.empty_data:
            return ChunkBlocks(self.encoder.min_y, self.encoder.height)
        else:
            encoded = data
            blocks = self.encoder.decode_chunk(data)
        if cache:
            self._remember_snapshot((cx, cz), encoded, blocks)
        return blocks

    def _coordinates(self, x, y, z):
        if any(type(v) is not int for v in (x, y, z)) or not self.encoder.min_y <= y < self.encoder.min_y+self.encoder.height:
            raise ValueError("integer world coordinates within dimension height required")
        return x//16, z//16, x%16, z%16

    def get_block(self, x, y, z):
        cx, cz, lx, lz = self._coordinates(x, y, z)
        modified = self._modified.get((cx, cz))
        if modified is not None:
            return modified.get_block(lx, y, lz)
        cached = self.cache.get((cx, cz))
        if cached is not None and cached[1] is not None:
            return cached[1].get_block(lx, y, lz)
        sampler = getattr(self.generator, "get_block", None)
        if cached is None and sampler is not None:
            state = sampler(x, y, z, self.encoder)
            validate_state(state)
            return state
        return self._read_blocks(cx, cz).get_block(lx, y, lz)

    def set_block(self, x, y, z, state, *, fluid=False):
        """Return whether state/fluid changed. A first edit snapshots the chunk.

        Synchronous, event-loop-owned. Does not send live client updates.
        Fluid/waterlogged state IDs require fluid=True; no state-name inference.
        """
        cx, cz, lx, lz = self._coordinates(x, y, z)
        validate_state(state, fluid)
        key = (cx, cz)
        blocks = self._read_blocks(cx, cz, cache=False)
        if key not in self._modified:
            # Avoid copying on a no-op and protect generator-owned shared templates.
            si, index = blocks._position(lx, y, lz)
            section = blocks._sections.get(si)
            if (section.value(index) if section else 0) == ((state << 1) | fluid):
                return False
            if len(self._modified) >= self.server.cfg.block_store_chunks:
                raise MemoryError("modified chunk limit reached; reset blocks or increase block_store_chunks")
            blocks = copy.deepcopy(blocks)
        if not blocks.set_block(lx, y, lz, state, fluid=fluid):
            return False
        self._modified[key] = blocks
        self.invalidate(cx, cz)
        if getattr(self.server, '_block_commit_observers', None):
            self.server._notify_block_commits(self, ((x, y, z, state),))
        return True

    def get_biome(self,x,y,z):
        cx,cz,lx,lz=self._coordinates(x,y,z);blocks=self._modified.get((cx,cz))
        if blocks is None:
            cached=self.cache.get((cx,cz))
            if cached is not None:blocks=cached[1]
            elif (sampler:=getattr(self.generator,'get_biome',None)) is not None:
                value=sampler(x,y,z,self.encoder)
                if type(value) is not int or not 0<=value<len(self.encoder.biome_ids):raise ValueError('generator biome outside registry')
                return value
        if blocks is None:blocks=self._read_blocks(cx,cz)
        return blocks.get_biome(lx,y,lz,self.encoder.biome_id)

    def set_biome(self,x,y,z,biome):
        """Edit a quart cell and invalidate the next chunk snapshot, without network IO."""
        cx,cz,lx,lz=self._coordinates(x,y,z)
        if type(biome) is not int or not 0<=biome<len(self.encoder.biome_ids):raise ValueError('biome outside registry')
        key=(cx,cz);source=self._read_blocks(cx,cz,cache=False)
        if source.get_biome(lx,y,lz,self.encoder.biome_id)==biome:return False
        if key not in self._modified and len(self._modified)>=self.server.cfg.block_store_chunks:raise MemoryError('modified chunk limit reached')
        blocks=copy.deepcopy(source);blocks.set_biome(lx,y,lz,biome,default=self.encoder.biome_id)
        self._modified[key]=blocks;self.invalidate(cx,cz);return True

    async def set_biome_live(self, x, y, z, biome):
        """Edit a quart cell and publish the chunk's current biome palettes."""
        cx, cz, _, _ = self._coordinates(x, y, z)
        packed_chunk_position(cx, cz)
        if not self.set_biome(x, y, z, biome):
            return False
        await self.publish_biomes(((cx, cz),))
        return True

    async def publish_biomes(self, chunks):
        """Send edited chunks' biomes using up to 64 (chunk_x, chunk_z) pairs.

        Source snapshots come from the modified store. Unedited positions are
        skipped without generating chunks. An in-flight chunk is updated on ACK.
        Call again to resync after a cancelled broadcast.
        """
        keys = {}
        for count, (cx, cz) in enumerate(chunks, 1):
            if count > MAX_CHUNK_BIOME_ROWS:
                raise ValueError("biome publication is limited to 64 chunk coordinates")
            packed_chunk_position(cx, cz)
            if (key := (cx, cz)) in self._modified:
                keys[key] = None
        if not keys:
            return
        viewers = []
        for player in self.players:
            handler = player._handler
            if handler._can_publish_biomes(self):
                handler._defer_biomes(keys)
                viewers.append(handler)
        payloads = {}
        for handler in viewers:
            await handler._publish_biomes(self, keys, payloads)

    def _biome_update_payload(self, key, payloads):
        blocks = self._modified.get(key)
        if blocks is None:
            return None
        # set_biome swaps the private chunk clone. Block-only edits leave the
        # biome map intact. Keep only its small identity token across writes.
        existing = payloads.get(key)
        if existing is not None and existing[0] is blocks._biomes:
            return existing[1]
        data = self.encoder.encode_biomes(blocks)
        payloads[key] = (blocks._biomes, data)
        return data

    def set_blocks(self, changes, *, expected=None):
        """Atomically apply <=64 (x,y,z,state,fluid) changes without network IO.

        Expected maps (x,y,z) to the state read by a planner. A mismatch returns
        False without changing the world. All clones, bounds, fluid metadata and
        modified-chunk budget checks complete before committing any chunk.
        """
        updates = {}
        for count, change in enumerate(changes, 1):
            if count > 64:
                raise ValueError("atomic block batch is limited to 64 changes")
            x, y, z, state, fluid = change
            self._coordinates(x, y, z)
            validate_state(state, fluid)
            updates[(x, y, z)] = (state, fluid)
        if expected is not None:
            if len(expected) > 512:
                raise ValueError("block batch dependencies are limited to 512 positions")
            for position, state in expected.items():
                if self.get_block(*position) != state:
                    return False
        sources, pending = {}, {}
        for (x, y, z), (state, fluid) in updates.items():
            cx, cz, lx, lz = self._coordinates(x, y, z)
            key = (cx, cz)
            if key not in sources:
                sources[key] = self._read_blocks(cx, cz, cache=False)
            blocks = sources[key]
            si, index = blocks._position(lx, y, lz)
            section = blocks._sections.get(si)
            old = section.value(index) if section else 0
            if old != ((state << 1) | fluid):
                pending.setdefault(key, []).append((lx, y, lz, state, fluid))
        added = sum(key not in self._modified for key in pending)
        if len(self._modified) + added > self.server.cfg.block_store_chunks:
            raise MemoryError("modified chunk limit reached")
        staged = {}
        for key, edits in pending.items():
            blocks = copy.deepcopy(sources[key])
            for x, y, z, state, fluid in edits:
                blocks.set_block(x, y, z, state, fluid=fluid)
            staged[key] = blocks
        for key, blocks in staged.items():
            self._modified[key] = blocks
            self.invalidate(*key)
        if staged and getattr(self.server, '_block_commit_observers', None):
            cells = tuple((cx*16+x, y, cz*16+z, state)
                          for (cx,cz), edits in pending.items() for x,y,z,state,_ in edits)
            self.server._notify_block_commits(self, cells)
        return bool(staged)

    @property
    def modified_chunk_count(self):
        return len(self._modified)

    def reset_blocks(self, cx=None, cz=None):
        """Explicitly discard edits and regenerate; unlike invalidate this loses data."""
        if cx is None and cz is None:
            self._modified.clear()
        elif cx is None or cz is None:
            raise ValueError("supply both cx and cz")
        else:
            self._modified.pop((cx, cz), None)
        self.invalidate(cx, cz)
        if getattr(self.server, '_block_commit_observers', None):
            self.server._notify_block_commits(self, None, None if cx is None else (cx, cz))

    def invalidate(self, cx=None, cz=None):
        """Invalidate future sends. Does not update chunks already loaded by clients."""
        if cx is None and cz is None:
            self.cache.clear()
        elif cx is None or cz is None:
            raise ValueError("supply both cx and cz")
        else:
            self.cache.discard((cx, cz))
        if self.lighting is not None:
            self.lighting.invalidate(self, cx, cz)

    async def broadcast_message(self, text, color=None, exclude=None):
        for player in tuple(self.players):
            if player is not exclude and not player.connection.closing:
                try:
                    await player.send_message(text, color)
                except ConnectionError:
                    await player.connection.close()
