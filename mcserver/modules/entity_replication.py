"""Shared bounded entity replication; payload and eligibility policies are supplied.

No world tick, canonical storage or pickup rules. The owner supplies scene data,
spatial cells, metadata payload, lifetime and an optional worker.
"""
import asyncio
from contextvars import ContextVar
import math
from ..protocol.packets.entities import (SpawnEntity,RemoveEntities,EntityMove,
    EntityVelocity,EntityPositionSync,CollectItem)

_WRITER=ContextVar('entity_replication_writer',default=None)

class _Seen:
    __slots__=('item','position','velocity','payload','serial','spawned','force_sync')
    def __init__(self,item,position,velocity,payload,serial):
        self.item,self.position,self.velocity,self.payload,self.serial=item,position,velocity,payload,serial
        self.spawned=False;self.force_sync=False

class _Viewer:
    __slots__=('lock','seen')
    def __init__(self):self.lock=asyncio.Lock();self.seen={}

class _Snapshots:
    __slots__=('version','values','limit')
    def __init__(self,limit):self.version=-1;self.values={};self.limit=max(1,limit)
    def get(self,item,version):
        if version!=self.version:self.values.clear();self.version=version
        result=self.values.get(item.entity_id)
        if result is None:
            result=((math.floor(item.x*4096),math.floor(item.y*4096),math.floor(item.z*4096),item.on_ground),
                    item.position,item.velocity,item.payload,item.serial,item.taken_by,item.taken_count)
            if len(self.values)<self.limit:self.values[item.entity_id]=result
        return result


class EntityReplication:
    def _spawn_packet(self,item,exact,velocity):
        return SpawnEntity(item.entity_id,item.uuid,self._data['entity_type'],*exact,0,0,velocity)

    def _absolute_packet(self,item,exact,velocity,on_ground):
        return EntityPositionSync(item.entity_id,*exact,0.,0.,on_ground,*velocity)

    def _eligible(self,player,item):
        return (self._active and item.alive and self._live(player) and player.instance is item.instance and
                player.has_chunk(math.floor(item.x)//16,math.floor(item.z)//16))

    async def _send(self,player,packet):
        if not self._live(player):return False
        token=_WRITER.set((self,player))
        try:
            await asyncio.wait_for(player.connection.send(packet),self.write_timeout)
            return self._live(player)
        except (ConnectionError,asyncio.TimeoutError):
            await player.connection.close();return False
        finally:_WRITER.reset(token)

    async def _sync_item(self,player,viewer,item,visible,snapshots):
        seen=viewer.seen.get(item.entity_id)
        # Snapshot before IO: never mark a newer position/payload as already sent.
        position,exact,velocity,payload,serial,collector,count=snapshots.get(item,self._scene_version)
        if (visible and item.alive and seen is not None and seen.spawned and not seen.force_sync and
            seen.position==position and seen.velocity==velocity and seen.payload==payload and seen.serial==serial):
            # No packet is needed. A queued view transition will independently
            # remove old entities before chunk unload; do not allocate/query
            # transport state once per unchanged item and viewer here.
            return
        eligible=visible and self._eligible(player,item)
        if seen is not None and serial>seen.serial:
            seen.serial=serial
            if seen.spawned and collector is not None and not await self._send(player,CollectItem(item.entity_id,collector,count)):return
        if not eligible:
            if seen is not None:
                await self._send(player,RemoveEntities((item.entity_id,)));viewer.seen.pop(item.entity_id,None)
            return
        if seen is None or not seen.spawned:
            if seen is not None and not await self._send(player,RemoveEntities((item.entity_id,))):return
            # A cancelled drain may already have written the spawn frame. Track
            # this possibility before IO so teardown can always remove it.
            seen=viewer.seen[item.entity_id]=_Seen(item,position,velocity,None,serial)
            if not await self._send(player,self._spawn_packet(item,exact,velocity)):return
            seen.spawned=True
            if await self._send(player,self._metadata(item,payload)):seen.payload=payload
            return
        if seen.payload!=payload:
            if not await self._send(player,self._metadata(item,payload)):return
            seen.payload=payload
        delta=tuple(position[i]-seen.position[i] for i in range(3))
        if seen.force_sync or any(v<-32768 or v>32767 for v in delta):
            if not await self._send(player,self._absolute_packet(item,exact,velocity,position[3])):return
            seen.position,seen.velocity=position,velocity;seen.force_sync=False
        else:
            if any(delta) or position[3]!=seen.position[3]:
                if not await self._send(player,EntityMove(item.entity_id,*delta,position[3])):return
                seen.position=position
            if seen.velocity!=velocity:
                if not await self._send(player,EntityVelocity(item.entity_id,velocity)):return
                seen.velocity=velocity

    def _selection(self,player):
        if not self._active or not self._live(player):return ()
        x,y,z=player.position;chunks={};candidates=[]
        # A four-block cell belongs to one Minecraft chunk. Check that chunk
        # once, instead of repeating the ACK query for every item in it.
        for (instance,cx,cy,cz),ids in self._cells.items():
            if instance is not player.instance:continue
            key=(cx//4,cz//4)
            allowed=chunks.get(key)
            if allowed is None:allowed=chunks[key]=player.has_chunk(*key)
            if allowed:candidates.extend(self._items[entity_id] for entity_id in ids)
        candidates.sort(key=lambda i:((i.x-x)**2+(i.y-y)**2+(i.z-z)**2,i.entity_id))
        return tuple(candidates[:self.max_visible])

    async def _refresh_viewer(self,player,selections=None,snapshots=None):
        if snapshots is None:snapshots=_Snapshots(self.max_items)
        viewer=self._viewers.get(player)
        if viewer is None and not self._live(player):return
        key=(self._scene_version,self.max_visible,player.chunk_view_token,player.position)
        candidates=selections.get(key) if selections is not None else None
        if candidates is None:
            candidates=self._selection(player)
            if selections is not None:selections[key]=candidates
        chosen={item.entity_id:item for item in candidates}
        if viewer is None:
            if not chosen:return
            viewer=self._viewers[player]=_Viewer()
        async with viewer.lock:
            if self._viewers.get(player) is not viewer:return
            try:
                for entity_id,seen in tuple(viewer.seen.items()):
                    if entity_id not in chosen:await self._sync_item(player,viewer,seen.item,False,snapshots)
                for item in chosen.values():await self._sync_item(player,viewer,item,True,snapshots)
            except asyncio.CancelledError:
                # A relative delta might be on the wire despite cancelled drain.
                # Resume from an absolute snapshot instead of duplicating it.
                for seen in viewer.seen.values():seen.force_sync=True
                raise
            if not self._live(player):viewer.seen.clear()
            if not viewer.seen:self._viewers.pop(player,None)

    async def refresh(self,*,instance=None):
        gateways=getattr(self.server,'_gateway_contacts',None)
        if gateways is not None and gateways._pending:
            await gateways.flush(self,instance)
        selections={};snapshots=_Snapshots(self.max_items)
        players=set(self._viewers)
        if self.server is not None:
            instances=(instance,) if instance is not None else tuple(self.server.instances.values())
            for world in instances:players.update(world.players)
        selected=[p for p in players if instance is None or p.instance is instance or
                  (p in self._viewers and any(s.item.instance is instance for s in self._viewers[p].seen.values()))]
        # At most 16 temporary writers run together; no queue or per-item task.
        for start in range(0,len(selected),16):
            await asyncio.gather(*(self._refresh_viewer(p,selections,snapshots) for p in selected[start:start+16]))

