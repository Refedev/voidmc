"""Original broken weapon for synchronous loot observers during one sweep."""
from contextvars import ContextVar
_CURRENT=ContextVar('sweep_weapon',default=None)
class AttackWeapon:
    __slots__=('server_id','entity_id','uuid','weapon','active','token')
    def __init__(self,player,weapon):
        self.server_id=id(player.connection.server);self.entity_id=player.entity_id;self.uuid=player.uuid
        self.weapon=weapon;self.active=True;self.token=None
    def __enter__(self):self.token=_CURRENT.set(self);return self
    def __exit__(self,*args):
        self.active=False;self.weapon=self.uuid=None;self.server_id=self.entity_id=0
        _CURRENT.reset(self.token);self.token=None
def attack_weapon(player,default):
    current=_CURRENT.get();connection=getattr(player,'connection',None)
    if (current is not None and current.active and connection is not None and current.server_id==id(connection.server)
        and current.entity_id==player.entity_id and current.uuid==player.uuid):return current.weapon
    return default
