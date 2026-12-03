"""Native moving piston shapes and per-step entity contact geometry."""
from dataclasses import dataclass

from ..modules.block_rules import FACES


_BLOCK = (0., 0., 0., 1., 1., 1.)


def translated(box, point):
    x, y, z = point
    return box[0] + x, box[1] + y, box[2] + z, box[3] + x, box[4] + y, box[5] + z


def overlaps(first, second):
    return all(first[axis] < second[axis + 3] and first[axis + 3] > second[axis] for axis in range(3))


def travel_axis(face):
    axis = next(i for i, unit in enumerate(FACES[face]) if unit)
    return axis, FACES[face][axis]


def moving_origin(position, facing, extending, progress):
    offset = progress - 1. if extending else 1. - progress
    return tuple(coordinate + delta * offset for coordinate, delta in zip(position, FACES[facing]))


def collision_shapes(data, piston, state, position, source, extending, progress, *, ignore_motion=False):
    if source and not extending:
        for box in data.blocks.boxes(piston.state):
            yield translated(box, position)
    if ignore_motion and progress < 1.:
        return
    if source:
        short = extending != (1. - progress < .25)
        state = piston.short_head if short else piston.head
    origin = moving_origin(position, piston.facing, extending, progress)
    for box in data.blocks.boxes(state):
        yield translated(box, origin)


def _front(box, axis, sign, distance):
    strip = list(box)
    if sign > 0:
        strip[axis], strip[axis + 3] = box[axis + 3], box[axis + 3] + distance
    else:
        strip[axis], strip[axis + 3] = box[axis] - distance, box[axis]
    return tuple(strip)


def _overlap_distance(box, body, axis, sign):
    return box[axis + 3] - body[axis] if sign > 0 else body[axis + 3] - box[axis]


@dataclass(frozen=True, slots=True)
class Sweep:
    strips: tuple
    slime: tuple | None
    honey: tuple | None
    honey_shape: tuple | None
    retracting_base: tuple | None

    def displacement(self, body, axis, sign, distance, offset):
        overlap = max((_overlap_distance(box, body, axis, sign) for box in self.strips
                       if overlaps(box, body)), default=0.)
        return min(overlap, distance) + offset if overlap > 0. else 0.

    def carries(self, body, position, grounded, *, supported=None):
        if self.honey is None or not grounded or not overlaps(self.honey, body):
            return False
        if supported is None:
            supported = self.supports(body)
        x, _, z = position
        return supported or (self.honey[0] <= x <= self.honey[3] and self.honey[2] <= z <= self.honey[5])

    def supports(self, body):
        shape = self.honey_shape
        return shape is not None and abs(body[1] - shape[4]) < 1e-5 and all(
            body[axis] < shape[axis + 3] and body[axis + 3] > shape[axis] for axis in (0, 2)
        )


def sweep(data, piston, state, position, source, extending, progress, distance):
    travel = piston.facing if extending else piston.facing ^ 1
    axis, sign = travel_axis(travel)
    origin = moving_origin(position, piston.facing, extending, progress)
    retracting = source and not extending
    if retracting:
        state = piston.short_head if progress > .25 else piston.head
    local = data.blocks.boxes(state)
    boxes = tuple(translated(box, origin) for box in local)
    strips = tuple(_front(box, axis, sign, distance) for box in boxes)
    slime, honey, honey_shape = None, None, None
    if state == data.slime:
        box, edge = boxes[0], strips[0]
        slime = tuple(min(box[i], edge[i]) if i < 3 else max(box[i], edge[i]) for i in range(6))
    if state == data.honey and axis != 1:
        honey_shape = max(boxes, key=lambda box: box[4])
        honey = (origin[0], honey_shape[4], origin[2], origin[0] + 1., origin[1] + 1.500001, origin[2] + 1.)
    return Sweep(strips, slime, honey, honey_shape, translated(_BLOCK, position) if retracting else None)


def clear_retracting_base(base, body, axis, sign, distance, offset):
    if not overlaps(base, body):
        return 0.
    overlap = _overlap_distance(base, body, axis, -sign)
    if overlap - min(overlap, base[axis + 3] - base[axis]) >= offset:
        return 0.
    return min(overlap + offset, distance) + offset
