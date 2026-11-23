"""Deterministic dry caves. A 64-block region stores only its tunnel axes."""
from dataclasses import dataclass

# Half-height of the open interval at each horizontal distance from its axis.
_TUNNEL = (2, 2, 1)
_HALL = (3, 3, 2, 1)
_ROOM = (4, 4, 3, 3, 2, 1)
_ROOM_END = (2, 2, 1)
_ROOM_SHOULDER = (3, 3, 2, 1, 1)


@dataclass(frozen=True, slots=True)
class Passage:
    along_x: bool
    start: int
    stop: int
    cross: int
    rise_from: int
    across: int
    rise: int
    bend: int
    profile: tuple
    lower: int
    upper: int

    def axis(self, step):
        length = self.stop - self.start
        offset = step - self.start
        curve = 2 * min(offset, length-offset)
        return (self.cross + (self.across*offset + self.bend*curve)//length,
                self.rise_from + self.rise*offset//length)

    def section(self, step):
        if self.profile is _ROOM:
            edge = min(step-self.start, self.stop-step)
            if edge < 2:
                return _ROOM_END if edge == 0 else _ROOM_SHOULDER
        return self.profile

    def contains(self, x, y, z):
        if y < self.lower or y > self.upper:
            return False
        step, cross = (x, z) if self.along_x else (z, x)
        if not self.start <= step <= self.stop:
            return False
        center, height = self.axis(step)
        distance = abs(cross-center)
        profile = self.section(step)
        if distance >= len(profile):
            return False
        half = profile[distance]
        return height-min(2,half) <= y <= height+half

    def columns(self, x0, z0):
        along, across = (x0, z0) if self.along_x else (z0, x0)
        for step in range(max(along,self.start), min(along+15,self.stop)+1):
            center, y = self.axis(step)
            profile = self.section(step)
            radius = len(profile) - 1
            for c in range(max(across,center-radius), min(across+15,center+radius)+1):
                half = profile[abs(c-center)]
                x, z = (step, c) if self.along_x else (c, step)
                # Increase headroom in chambers while keeping the centerline
                # floor level with the incoming passages at every junction.
                yield x-x0, z-z0, y-min(2,half), y+half


def _link(a, b, bend=0, profile=_TUNNEL, along_x=None):
    x, y, z = a
    u, v, w = b
    if along_x is None:
        along_x = abs(u-x) >= abs(w-z)
    if not along_x:
        x,z,u,w = z,x,w,u
    if u < x:
        x,y,z,u,v,w = u,v,w,x,y,z
    return Passage(along_x, x, u, z, y, w-z, v-y, bend, profile,
                   min(y,v)-profile[0], max(y,v)+profile[0])


def region(generator, rx, rz):
    """Edge coordinates depend only on the shared edge, including at negative X/Z."""
    passages = []
    rooms = []
    deposits = []
    sea = generator.sea_level
    for layer, depth in enumerate((21, 62)):
        salt = 700 + layer*13
        bits = generator._hash(rx, rz, salt)
        x, z = 26 + (bits & 15), 26 + ((bits >> 4) & 15)
        y = sea - depth + ((bits >> 8) & 7) - 3
        hub = (x, y, z)
        rooms.append(hub)
        if bits & 4096:
            rock = ('tuff','tuff','calcite','dripstone_block')[(bits >> 15) & 3]
            deposits.append((x + ((bits >> 20) & 3)-1, y-3, z+3, generator.geology[rock]))
        passages.append(_link((x-4,y,z), (x+4,y,z+1), profile=_ROOM))
        for along_x in (True, False):
            for side in (0, 1):
                edge = generator._hash(rx + side*along_x, rz + side*(not along_x),
                                       salt + (1 if along_x else 2))
                if not along_x and edge % 3 == 0:
                    continue
                cross = 17 + (edge & 31)
                ey = sea-depth + ((edge >> 5) & 7) - 3
                end = (64*side, ey, cross) if along_x else (cross, ey, 64*side)
                passages.append(_link(hub, end, ((edge >> 8) & 7)-3,
                                      _HALL if edge & 2048 else _TUNNEL, along_x))
    bits = generator._hash(rx,rz,740)
    upper, lower = rooms
    if bits % 4 == 0:
        # Keep the sloping flight away from both junction floors. Two
        # overlapping flights can otherwise cut out one another's stairs.
        side = 6 if bits & 16 else 57
        top, foot = (5,upper[1],side), (58,lower[1],side)
        passages.extend((_link(upper,top), _link(top,foot), _link(foot,lower)))
    if (bits >> 12) % 3 == 0:
        x, y, z = upper
        end_x = 3 if x >= 32 else 60
        end_z = z + ((bits >> 17) & 7) - 3
        ground = generator.height_at(rx*64+end_x, rz*64+end_z)
        landing_x = x + (5 if end_x > x else -5)
        if sea+2 < ground and ground+2-y <= abs(end_x-landing_x):
            passages.append(_link((landing_x,y,z), (end_x,ground+2,end_z), profile=_HALL))
    return tuple(passages), tuple(deposits)


def seam_half_height(dx, dz):
    # Flattened, asymmetric mineral lens in the chamber floor and side wall.
    radius = dx*dx + (dz*2+dx//2)**2
    return 1 if radius <= 8 else 0 if radius <= 23 else -1
