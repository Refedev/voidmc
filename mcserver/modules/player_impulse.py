"""Transient commit/publication of the optional movement owner's velocity."""
from ..events import PlayerEntityEvent
from ..protocol.packets.entities import EntityVelocity

class PlayerImpulse:
    __slots__=('module','player','state','revision','epoch','instance','before','after','owner','trackers','restore','committed','resistance','ground')
    def __init__(self,module,player,state,after,*,owner=True,trackers=True,restore=False,resistance=None):
        self.module,self.player,self.state=module,player,state
        self.revision,self.epoch,self.instance=state.revision,player.movement_epoch,player.instance
        self.before,self.after=state.velocity,after
        self.owner,self.restore,self.committed=owner,restore,False
        self.trackers=trackers
        self.resistance,self.ground=resistance,player.on_ground
    def valid(self):
        if self.committed:return False
        m,p,s=self.module,self.player,self.state
        if self.resistance is not None and (p.on_ground!=self.ground or m.resistance(p)!=self.resistance):return False
        return (not self.committed and m._active and m._states.get(p) is s and s.revision==self.revision
                and p.instance is self.instance and p.movement_epoch==self.epoch and p.can_interact)
    def commit(self):
        if not self.valid():return False
        self.state.velocity=self.after;self.state.revision+=1;self.revision=self.state.revision
        self.committed=True;return True
    async def publish(self):
        m,p=self.module,self.player
        if (not self.committed or not m._active or p.connection.closing or p.instance is not self.instance
            or p.movement_epoch!=self.epoch):return
        state=m._states.get(p)
        value=state.velocity if state is self.state else self.after
        packet=EntityVelocity(p.entity_id,value)
        try:
            if self.owner:await m.vitals._send(p,packet)
            if self.trackers and m._active and p.instance is self.instance and p.movement_epoch==self.epoch:
                current=m._states.get(p)
                value=current.velocity if current is not None else self.after
                revision=current.revision if current is not None else None
                packet=EntityVelocity(p.entity_id,value)
                def guard():
                    state=m._states.get(p)
                    return (m._active and p.instance is self.instance and p.movement_epoch==self.epoch
                            and state is current and (state is None or state.revision==revision))
                events=m.server.events
                if events.has(PlayerEntityEvent):await events.emit(PlayerEntityEvent(p,(packet,),m.vitals.write_timeout,guard))
        finally:
            if (self.restore and m._states.get(p) is self.state and self.state.velocity==self.after
                and self.state.revision==self.revision
                and p.instance is self.instance and p.movement_epoch==self.epoch):
                self.state.velocity=self.before;self.state.revision+=1
