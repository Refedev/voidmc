"""Java 26.1 EyeOfEnder steering. Does not read chunks or allocate a trajectory."""
import math


def signal_target(x, y, z, destination):
    dx, dz = destination[0] - x, destination[2] - z
    distance = math.sqrt(dx * dx + dz * dz)
    if distance <= 12.:
        return destination
    return x + dx / distance * 12., y + 8., z + dz / distance * 12.


def fly(eye):
    """Advance with the previous velocity, then steer toward the signal."""
    tx, ty, tz = eye.target
    eye.x += eye.vx
    eye.y += eye.vy
    eye.z += eye.vz
    dx, dz = tx - eye.x, tz - eye.z
    distance = math.sqrt(dx * dx + dz * dz)
    speed = math.sqrt(eye.vx * eye.vx + eye.vz * eye.vz)
    speed += .0025 * (distance - speed)
    vertical = eye.vy
    if distance < 1.:
        speed *= .8
        vertical *= .8
    # A throw exactly over the portal must never put NaNs on the wire.
    scale = speed / distance if distance else 0.
    eye.vx, eye.vz = dx * scale, dz * scale
    sign = 1. if eye.y - eye.vy < ty else -1.
    eye.vy = vertical + (sign - vertical) * .015
