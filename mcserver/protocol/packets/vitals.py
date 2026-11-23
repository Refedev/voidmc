"""26.1 health/combat/respawn wire codecs. No automatic gameplay rules."""
from dataclasses import dataclass
from ..packet import Packet,register
from ..state import State,Direction
from ..nbt import Node, encode_network_nbt
from .gameplay import write_position


@register(State.PLAY,Direction.SERVERBOUND,'attack')
@dataclass(slots=True)
class Attack(Packet):
    entity_id:int
    @classmethod
    def read(cls,r):return cls(r.read_varint())


@register(State.PLAY,Direction.SERVERBOUND,'client_command')
@dataclass(slots=True)
class ClientCommand(Packet):
    action:int
    @classmethod
    def read(cls,r):return cls(r.read_varint())


@register(State.PLAY,Direction.CLIENTBOUND,'update_health')
@dataclass(slots=True)
class UpdateHealth(Packet):
    health:float
    food:int=20
    saturation:float=5.
    def write(self,w):w.write_float(self.health).write_varint(self.food).write_float(self.saturation)


@register(State.PLAY,Direction.CLIENTBOUND,'experience')
@dataclass(slots=True)
class SetExperience(Packet):
    progress:float=0.
    level:int=0
    total:int=0
    def write(self,w):w.write_float(self.progress).write_varint(self.level).write_varint(self.total)


@register(State.PLAY,Direction.CLIENTBOUND,'difficulty')
@dataclass(slots=True)
class ServerDifficulty(Packet):
    difficulty:int=2
    locked:bool=False
    def write(self,w):w.write_varint(self.difficulty).write_bool(self.locked)


@register(State.PLAY,Direction.CLIENTBOUND,'spawn_position')
@dataclass(slots=True)
class SetSpawnPosition(Packet):
    dimension:str
    position:tuple
    yaw:float=0.
    pitch:float=0.
    def write(self,w):
        w.write_string(self.dimension);write_position(w,self.position)
        w.write_float(self.yaw).write_float(self.pitch)


@register(State.PLAY,Direction.CLIENTBOUND,'action_bar')
@dataclass(slots=True)
class ActionBarText(Packet):
    content:Node

    def write(self,w):
        w.write_bytes(encode_network_nbt(self.content))


@register(State.PLAY,Direction.CLIENTBOUND,'respawn')
@dataclass(slots=True)
class Respawn(Packet):
    dimension_type:int
    dimension:str
    game_mode:int
    previous_game_mode:int
    is_flat:bool
    death_location:object=None  # optional (dimension, block position)
    copy_data:int=3  # target COPY_ATTRIBUTES | COPY_METADATA
    hashed_seed:int=0
    is_debug:bool=False
    portal_cooldown:int=0
    sea_level:int=63
    def write(self,w):
        w.write_varint(self.dimension_type).write_string(self.dimension).write_long(self.hashed_seed)
        w.write_byte(self.game_mode).write_ubyte(self.previous_game_mode)
        w.write_bool(self.is_debug).write_bool(self.is_flat).write_bool(self.death_location is not None)
        if self.death_location is not None:
            dimension,position=self.death_location
            # GlobalPos uses BlockPos.asLong(), including its 12-bit Y mask
            # when a player's last death was far above or below the build area.
            x, y, z = position
            packed_y = ((y + 2048) & 0xfff) - 2048
            w.write_string(dimension)
            write_position(w, (x, packed_y, z))
        w.write_varint(self.portal_cooldown).write_varint(self.sea_level).write_ubyte(self.copy_data)


@register(State.PLAY,Direction.CLIENTBOUND,'death_combat_event')
@dataclass(slots=True)
class DeathCombatEvent(Packet):
    entity_id:int
    message:dict
    def write(self,w):w.write_varint(self.entity_id).write_bytes(encode_network_nbt(self.message))


@register(State.PLAY,Direction.CLIENTBOUND,'damage_event')
@dataclass(slots=True)
class DamageEvent(Packet):
    entity_id:int
    damage_type_id:int
    cause:int=0  # zero or entity ID + 1
    direct:int=0
    position:object=None
    def write(self,w):
        w.write_varint(self.entity_id).write_varint(self.damage_type_id).write_varint(self.cause).write_varint(self.direct)
        w.write_bool(self.position is not None)
        if self.position is not None:
            for value in self.position:w.write_double(value)


@register(State.PLAY,Direction.CLIENTBOUND,'hurt_animation')
@dataclass(slots=True)
class HurtAnimation(Packet):
    entity_id:int
    yaw:float
    def write(self,w):w.write_varint(self.entity_id).write_float(self.yaw)


@register(State.PLAY,Direction.CLIENTBOUND,'entity_status')
@dataclass(slots=True)
class EntityStatus(Packet):
    entity_id:int
    status:int
    def write(self,w):w.write_int(self.entity_id).write_byte(self.status)


@register(State.PLAY,Direction.CLIENTBOUND,'entity_update_attributes')
@dataclass(slots=True)
class EntityAttributes(Packet):
    entity_id:int
    attributes:tuple  # (registry ID, base value, ((identifier, amount, operation), ...))
    def write(self,w):
        if len(self.attributes)>64:raise ValueError('attribute limit exceeded')
        w.write_varint(self.entity_id).write_varint(len(self.attributes))
        for key,value,modifiers in self.attributes:
            if len(modifiers)>16:raise ValueError('attribute modifier limit exceeded')
            w.write_varint(key).write_double(value).write_varint(len(modifiers))
            for identifier,amount,operation in modifiers:
                w.write_string(identifier).write_double(amount).write_byte(operation)
