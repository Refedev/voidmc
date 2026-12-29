"""26.1 player/entity replication codecs; no visibility or game rules here.

Wire schemas: minecraft-data/data/pc/26.1/protocol.json.
A stationary spawn uses the one-byte zero form of lpVec3, not three shorts.
"""
from dataclasses import dataclass
import math
from ..packet import Packet, register
from ..state import State, Direction
from .gameplay import write_slot, write_position
from ..vectors import write_lp_vec3


# Registry holder VarInts verified by ExportFarmVariants.java in 26.1.
FARM_VARIANT_SERIALIZERS = (23, 28, 30)


def angle_byte(degrees):
    if not math.isfinite(degrees):
        raise ValueError('finite angle required')
    return math.floor(degrees * 256 / 360) & 255


@dataclass(frozen=True, slots=True)
class PlayerProfile:
    uuid: object
    name: str
    game_mode: int
    show_hat: bool = True
    properties: tuple = ()


@register(State.PLAY, Direction.CLIENTBOUND, 'player_info')
@dataclass(slots=True)
class PlayerInfoUpdate(Packet):
    entries: tuple[PlayerProfile, ...]
    add: bool = True

    def write(self, w):
        # add_player, update_game_mode, update_listed, update_hat.
        w.write_ubyte(0x4d if self.add else 0x4c).write_varint(len(self.entries))
        for entry in self.entries:
            w.write_uuid(entry.uuid)
            if self.add:
                w.write_string(entry.name).write_varint(len(entry.properties))
                for prop in entry.properties:
                    w.write_string(prop.name).write_string(prop.value)
                    w.write_bool(prop.signature is not None)
                    if prop.signature is not None:
                        w.write_string(prop.signature)
            w.write_varint(entry.game_mode).write_varint(1).write_bool(entry.show_hat)


@register(State.PLAY, Direction.CLIENTBOUND, 'player_remove')
@dataclass(slots=True)
class PlayerInfoRemove(Packet):
    uuids: tuple

    def write(self, w):
        w.write_varint(len(self.uuids))
        for uuid in self.uuids:
            w.write_uuid(uuid)


@register(State.PLAY, Direction.CLIENTBOUND, 'spawn_entity')
@dataclass(slots=True)
class SpawnEntity(Packet):
    entity_id: int
    uuid: object
    entity_type: int
    x: float
    y: float
    z: float
    yaw: int
    pitch: int
    velocity: tuple = (0.,0.,0.)
    object_data: int = 0
    head_yaw: int | None = None

    def write(self, w):
        w.write_varint(self.entity_id).write_uuid(self.uuid).write_varint(self.entity_type)
        w.write_double(self.x).write_double(self.y).write_double(self.z)
        write_lp_vec3(w,self.velocity)
        w.write_ubyte(self.pitch).write_ubyte(self.yaw).write_ubyte(self.yaw if self.head_yaw is None else self.head_yaw)
        w.write_varint(self.object_data)


class SpawnPlayer(SpawnEntity):
    """Compatibility constructor for the original zero-velocity player helper."""
    __slots__=()
    def __init__(self,entity_id,uuid,player_type,x,y,z,yaw,pitch):
        super().__init__(entity_id,uuid,player_type,x,y,z,yaw,pitch)
    @property
    def player_type(self):return self.entity_type


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_destroy')
@dataclass(slots=True)
class RemoveEntities(Packet):
    entity_ids: tuple[int, ...]

    def write(self, w):
        w.write_varint(len(self.entity_ids))
        for entity_id in self.entity_ids:
            w.write_varint(entity_id)


@register(State.PLAY, Direction.CLIENTBOUND, 'sync_entity_position')
@dataclass(slots=True)
class EntityPositionSync(Packet):
    entity_id: int
    x: float
    y: float
    z: float
    yaw: float
    pitch: float
    on_ground: bool
    dx: float = 0.
    dy: float = 0.
    dz: float = 0.

    def write(self, w):
        w.write_varint(self.entity_id)
        w.write_double(self.x).write_double(self.y).write_double(self.z)
        w.write_double(self.dx).write_double(self.dy).write_double(self.dz)
        w.write_float(self.yaw).write_float(self.pitch).write_bool(self.on_ground)


@register(State.PLAY, Direction.CLIENTBOUND, 'rel_entity_move')
@dataclass(slots=True)
class EntityMove(Packet):
    entity_id: int
    dx: int
    dy: int
    dz: int
    on_ground: bool

    def write(self, w):
        w.write_varint(self.entity_id).write_short(self.dx).write_short(self.dy).write_short(self.dz)
        w.write_bool(self.on_ground)


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_move_look')
@dataclass(slots=True)
class EntityMoveLook(Packet):
    entity_id: int
    dx: int
    dy: int
    dz: int
    yaw: int
    pitch: int
    on_ground: bool

    def write(self, w):
        w.write_varint(self.entity_id).write_short(self.dx).write_short(self.dy).write_short(self.dz)
        w.write_ubyte(self.yaw).write_ubyte(self.pitch).write_bool(self.on_ground)


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_look')
@dataclass(slots=True)
class EntityLook(Packet):
    entity_id: int
    yaw: int
    pitch: int
    on_ground: bool

    def write(self, w):
        w.write_varint(self.entity_id).write_ubyte(self.yaw).write_ubyte(self.pitch).write_bool(self.on_ground)


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_head_rotation')
@dataclass(slots=True)
class EntityHeadLook(Packet):
    entity_id: int
    yaw: int

    def write(self, w):
        w.write_varint(self.entity_id).write_ubyte(self.yaw)


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_equipment')
@dataclass(slots=True)
class EntityEquipment(Packet):
    entity_id: int
    entries: tuple

    def write(self, w):
        if not self.entries:
            raise ValueError('equipment packet needs at least one slot')
        w.write_varint(self.entity_id)
        for index, (slot, item) in enumerate(self.entries):
            if not 0 <= slot <= 7:
                raise ValueError('invalid equipment slot')
            w.write_ubyte(slot | (0x80 if index + 1 < len(self.entries) else 0))
            write_slot(w, item)


@register(State.PLAY, Direction.CLIENTBOUND, 'animation')
@dataclass(slots=True)
class EntityAnimation(Packet):
    entity_id: int
    animation: int

    def write(self, w):
        w.write_varint(self.entity_id).write_ubyte(self.animation)


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_metadata')
@dataclass(slots=True)
class EntityMetadata(Packet):
    entity_id: int
    entries: tuple

    def write(self, w):
        from .. import nbt
        from .hud import coerce_text_node
        w.write_varint(self.entity_id)
        for key, kind, value in self.entries:
            if not 0 <= key < 255:
                raise ValueError('invalid metadata key')
            w.write_ubyte(key).write_varint(kind)
            if kind == 0:  # byte
                w.write_ubyte(value & 255)
            elif kind == 3:
                w.write_float(value)
            elif kind == 6:  # optional_component
                w.write_bool(value is not None)
                if value is not None:
                    if isinstance(value, (bytes, bytearray, memoryview)):
                        w.write_bytes(value)
                    else:
                        w.write_bytes(nbt.encode_network_nbt(coerce_text_node(value)))
            elif kind == 7:  # canonical Slot
                write_slot(w, value)
            elif kind == 8:
                w.write_bool(value)
            elif kind == 11:  # optional BlockPos
                w.write_bool(value is not None)
                if value is not None:
                    write_position(w, value)
            elif kind in (1, 20, 42):  # varint, pose, humanoid arm (26.1)
                w.write_varint(value)
            elif kind == 12:  # Direction, using the legacy six-facing index
                if type(value) is not int or not 0 <= value < 6:
                    raise ValueError('invalid entity direction')
                w.write_varint(value)
            elif kind == 13:  # optional UUID
                w.write_bool(value is not None)
                if value is not None:
                    w.write_uuid(value)
            elif kind in (14, 15):  # block_state, optional_block_state
                state_id = 0 if value is None else value
                if type(state_id) is not int or not 0 <= state_id <= 32767:
                    raise ValueError('invalid entity block state')
                w.write_varint(state_id)
            elif kind == 16:  # ENTITY_EFFECT particle only (tools/CheckPotionCloud.java)
                w.write_varint(0x15).write_uint(value)
            elif kind == 19:  # optional_unsigned_int / optvarint
                if value is None:
                    w.write_varint(0)
                else:
                    if type(value) is not int or not 0 <= value <= 0x7ffffffe:
                        raise ValueError('invalid optional varint')
                    w.write_varint(value + 1)
            elif kind in FARM_VARIANT_SERIALIZERS:
                if type(value) is not int or not 0 <= value <= 0x7fffffff:
                    raise ValueError('invalid farm variant registry index')
                w.write_varint(value)
            elif kind == 34:  # painting_variant Holder ID (inline offset +1)
                if type(value) is not int or not 0 <= value <= 0x7ffffffe:
                    raise ValueError('invalid painting variant registry index')
                w.write_varint(value + 1)
            else:
                raise ValueError('unsupported metadata type for this helper')
        w.write_ubyte(255)


@register(State.PLAY, Direction.CLIENTBOUND, 'entity_velocity')
@dataclass(slots=True)
class EntityVelocity(Packet):
    entity_id: int
    velocity: tuple
    def write(self,w):
        w.write_varint(self.entity_id)
        write_lp_vec3(w,self.velocity)


@register(State.PLAY, Direction.CLIENTBOUND, 'collect')
@dataclass(slots=True)
class CollectItem(Packet):
    item_entity_id: int
    collector_entity_id: int
    count: int
    def write(self,w):
        w.write_varint(self.item_entity_id).write_varint(self.collector_entity_id).write_varint(self.count)
