"""26.1 use/effect codecs. Gameplay policies explicitly choose when to send."""
from dataclasses import dataclass
import math
from pathlib import Path
from ..packet import Packet,register
from ..state import State,Direction

_SIMPLE_PARTICLES=None


def _check_simple_particle(particle_type):
    global _SIMPLE_PARTICLES
    if _SIMPLE_PARTICLES is None:
        _SIMPLE_PARTICLES=(Path(__file__).parents[2]/'data/simple_particles.bin').read_bytes()
    if (type(particle_type) is not int or not 0<=particle_type<len(_SIMPLE_PARTICLES)
            or not _SIMPLE_PARTICLES[particle_type]):
        raise ValueError('payload-free particle type required')


@register(State.PLAY,Direction.CLIENTBOUND,'world_particles')
@dataclass(slots=True)
class SimpleParticle(Packet):
    particle_type:int
    position:tuple
    offset:tuple=(0.,0.,0.)
    speed:float=0.
    count:int=0
    long_distance:bool=False
    always_show:bool=False
    def __post_init__(self):
        _check_simple_particle(self.particle_type)
        if len(self.position)!=3 or len(self.offset)!=3 or not all(math.isfinite(v) for v in (*self.position,*self.offset,self.speed)):raise ValueError('finite particle coordinates required')
        if type(self.count) is not int or not 0<=self.count<=2147483647:raise ValueError('invalid particle count')
    def write(self,w):
        w.write_bool(self.long_distance).write_bool(self.always_show)
        for v in self.position:w.write_double(v)
        for v in self.offset:w.write_float(v)
        w.write_float(self.speed).write_int(self.count).write_varint(self.particle_type)


@register(State.PLAY, Direction.CLIENTBOUND, 'explosion')
@dataclass(slots=True)
class Explosion(Packet):
    center: tuple
    radius: float
    block_count: int
    knockback: tuple | None
    particle_type: int
    sound_holder: int
    block_particles: tuple = ()

    def __post_init__(self):
        _check_simple_particle(self.particle_type)
        for vector in (self.center, self.knockback):
            if vector is not None and (len(vector) != 3 or not all(map(math.isfinite, vector))):
                raise ValueError('finite explosion vectors required')
        if self.center is None or not math.isfinite(self.radius) or self.radius < 0:
            raise ValueError('invalid explosion geometry')
        if type(self.block_count) is not int or not 0 <= self.block_count <= 2147483647:
            raise ValueError('invalid explosion block count')
        if type(self.sound_holder) is not int or not 0 < self.sound_holder <= 2147483647:
            raise ValueError('registered sound holder required')
        if len(self.block_particles) > 16:
            raise ValueError('explosion particle limit reached')
        for particle, scaling, speed, weight in self.block_particles:
            _check_simple_particle(particle)
            if not math.isfinite(scaling) or not math.isfinite(speed) or not 1 <= weight <= 2147483647:
                raise ValueError('invalid explosion particle entry')

    def write(self, writer):
        for coordinate in self.center:
            writer.write_double(coordinate)
        writer.write_float(self.radius).write_int(self.block_count).write_bool(self.knockback is not None)
        if self.knockback is not None:
            for velocity in self.knockback:
                writer.write_double(velocity)
        writer.write_varint(self.particle_type).write_varint(self.sound_holder).write_varint(len(self.block_particles))
        for particle, scaling, speed, weight in self.block_particles:
            writer.write_varint(particle).write_float(scaling).write_float(speed).write_varint(weight)


@register(State.PLAY,Direction.CLIENTBOUND,'entity_effect')
@dataclass(slots=True)
class EntityEffect(Packet):
    entity_id:int
    effect_id:int
    amplifier:int
    duration:int
    flags:int=6
    def write(self,w):
        w.write_varint(self.entity_id).write_varint(self.effect_id).write_varint(self.amplifier).write_varint(self.duration).write_ubyte(self.flags)


@register(State.PLAY,Direction.CLIENTBOUND,'remove_entity_effect')
@dataclass(slots=True)
class RemoveEntityEffect(Packet):
    entity_id:int
    effect_id:int
    def write(self,w):w.write_varint(self.entity_id).write_varint(self.effect_id)


@register(State.PLAY,Direction.CLIENTBOUND,'set_cooldown')
@dataclass(slots=True)
class SetCooldown(Packet):
    group:str
    ticks:int
    def write(self,w):w.write_string(self.group).write_varint(self.ticks)


@register(State.PLAY,Direction.CLIENTBOUND,'sound_effect')
@dataclass(slots=True)
class NamedSound(Packet):
    sound:str
    category:int
    position:tuple
    volume:float=1.
    pitch:float=1.
    seed:int=0
    def write(self,w):
        # Holder ID 0 carries the inline ItemSoundEvent, without fixed range.
        w.write_varint(0).write_string(self.sound).write_bool(False).write_varint(self.category)
        for coordinate in self.position:w.write_int(int(coordinate*8))
        w.write_float(self.volume).write_float(self.pitch).write_long(self.seed)
