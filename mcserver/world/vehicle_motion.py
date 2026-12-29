"""Bounded motion along the center lines of connected rail blocks."""
import math

RAIL_NAMES = frozenset(("rail", "powered_rail", "detector_rail", "activator_rail"))
RAIL_VECTORS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "north_south": ((0, 0, -1), (0, 0, 1)),
    "east_west": ((-1, 0, 0), (1, 0, 0)),
    "ascending_east": ((-1, 0, 0), (1, 1, 0)),
    "ascending_west": ((1, 0, 0), (-1, 1, 0)),
    "ascending_north": ((0, 0, 1), (0, 1, -1)),
    "ascending_south": ((0, 0, -1), (0, 1, 1)),
    "south_east": ((0, 0, 1), (1, 0, 0)),
    "south_west": ((0, 0, 1), (-1, 0, 0)),
    "north_west": ((0, 0, -1), (-1, 0, 0)),
    "north_east": ((0, 0, -1), (1, 0, 0)),
}


def _connection(body, world, x, y, z, exit_dir, cache):
    """Match both the incoming edge and its height, including downhill entry."""
    dx, _, dz = exit_dir
    for rise in (0, 1):
        state = body.state(world, x, y-rise, z, cache)
        block = body.data.block(state)
        if block.name in RAIL_NAMES:
            a, b = RAIL_VECTORS[block.properties(state)["shape"]]
            if a == (-dx, rise, -dz):
                return a, b
            if b == (-dx, rise, -dz):
                return b, a
    return None


def follow_rail(cart, body, x, y, z, dirs):
    """Move on a chord between edge midpoints, carrying excess distance across a join."""
    a, b = dirs
    if (b[0]-a[0])*cart.vx + (b[2]-a[2])*cart.vz < 0:
        a, b = b, a
    speed = min(.4, math.hypot(cart.vx, cart.vz) * (.98 if cart.fuel_ticks else .96))
    if b[1]:
        speed = max(0., speed-.015)
    if speed < 1e-4:
        speed = 0.

    world = cart.instance
    cache = {}
    # The shortest segment is sqrt(.5) long, so a step crosses at most one join.
    for segment in range(2):
        start_x, start_z = x+.5+.5*a[0], z+.5+.5*a[2]
        dx, dz = .5*(b[0]-a[0]), .5*(b[2]-a[2])
        length = math.hypot(dx, dz)
        ux, uz = dx/length, dz/length
        if not segment:
            along = (cart.x-start_x)*ux + (cart.z-start_z)*uz
            travel = min(length, max(0., along)) + speed
        if a[1] or b[1]:
            # The body straddles the block supporting the upper track.
            upper = a if a[1] else b
            cache[world, x+upper[0], y, z+upper[2]] = 0
        if travel <= length:
            tx, tz = start_x+ux*travel, start_z+uz*travel
            ty = y+.0625+a[1]+(b[1]-a[1])*travel/length
            break
        travel -= length
        x, y, z = x+b[0], y+b[1], z+b[2]
        connection = _connection(body, world, x, y, z, b, cache)
        if connection is None:
            ux, uz = b[0], b[2]
            tx, tz = x+.5+ux*(travel-.5), z+.5+uz*(travel-.5)
            ty = y+.0625
            break
        a, b = connection
        y -= a[1]

    delta = tx-cart.x, ty-cart.y, tz-cart.z
    if any(delta):
        point, clipped, _, stuck = body.clip(world, cart.position, delta, cache)
        if stuck or clipped != delta:
            speed = 0.
            # Never slide sideways off a curve or climb partway through a ceiling.
            if not stuck and not delta[1] and not (delta[0] and delta[2]):
                cart.x, cart.y, cart.z = point
        else:
            cart.x, cart.y, cart.z = tx, ty, tz
    cart.vx, cart.vy, cart.vz = ux*speed, 0., uz*speed
    cart.on_ground = True
