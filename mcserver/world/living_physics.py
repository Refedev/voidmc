"""1-to-1 Vanilla 26.1 terrestrial/aquatic entity physics over shared native block collision shapes."""
import math
import struct

from .item_physics import ItemPhysics
from .physics_blocks import (
    block_friction,
    block_speed_factor,
    bubble_column_info,
    fluid_flow_vector,
    is_climbable,
    is_lava,
    is_water,
    stuck_multiplier,
)


_FLOATING_MOBS = frozenset((
    'blaze', 'ghast', 'happy_ghast', 'phantom', 'bee', 'bat', 'parrot',
    'vex', 'allay', 'breeze', 'wither', 'ender_dragon', 'squid', 'glow_squid',
    'guardian', 'elder_guardian',
    'cod', 'salmon', 'tropical_fish', 'pufferfish', 'tadpole', 'dolphin', 'axolotl',
))

_AQUATIC_MOBS = frozenset((
    'cod', 'salmon', 'tropical_fish', 'pufferfish', 'tadpole',
    'squid', 'glow_squid', 'dolphin', 'axolotl', 'guardian', 'elder_guardian', 'turtle',
))

_HIGH_STEP_MOBS = frozenset((
    'horse', 'donkey', 'mule', 'skeleton_horse', 'zombie_horse',
    'llama', 'trader_llama', 'camel', 'iron_golem', 'ravager', 'sniffer', 'strider',
))


def mob_physics_kwargs(name: str) -> dict:
    """Return 1-to-1 Vanilla LivingPhysics tracking parameters for a mob species."""
    return {
        'gravity': 0.04 if name in _FLOATING_MOBS else 0.08,
        'step_height': 1.0 if name in _HIGH_STEP_MOBS else 0.6,
        'aquatic': name in _AQUATIC_MOBS,
        'slow_fall': name == 'chicken',
    }


def track_mob_physics(motion, entity) -> None:
    """Safely track a living entity with its vanilla physics profile."""
    if motion is None or not motion._active or motion.tracked(entity):
        return
    if not (0 < entity.width <= 4 and 0 < entity.height <= 8):
        return
    try:
        motion.track(entity, **mob_physics_kwargs(entity.kind.name))
    except (ValueError, MemoryError):
        pass


class LivingPhysics(ItemPhysics):
    __slots__ = ('gravity', 'friction', 'step_height', 'aquatic', 'slow_fall', 'max_cells')

    def __init__(self, width, height, *, gravity=.08, friction=.6, step_height=.6, aquatic=False, slow_fall=False, max_cells=4096):
        if not all(math.isfinite(v) for v in (width, height, gravity, friction, step_height)):
            raise ValueError('finite physics parameters required')
        if not 0 < width <= 4 or not 0 < height <= 8 or not 0 < gravity <= 1 or not 0 <= friction <= 1 or not 0 <= step_height <= 2:
            raise ValueError('terrestrial physics dimensions/forces outside limits')
        if type(max_cells) is not int or not 1 <= max_cells <= 4096:
            raise ValueError('max_cells must be 1..4096')
        super().__init__(width, height)
        self.gravity = gravity
        self.friction = struct.unpack('>f', struct.pack('>f', friction))[0]
        self.step_height = float(step_height)
        self.aquatic = bool(aquatic)
        self.slow_fall = bool(slow_fall)
        self.max_cells = max_cells

    def _adjacent_honey(self, instance, point, r, cache):
        min_x = math.floor(point[0] - r - 0.05)
        max_x = math.floor(point[0] + r + 0.05)
        min_z = math.floor(point[2] - r - 0.05)
        max_z = math.floor(point[2] + r + 0.05)
        min_y = math.floor(point[1] + 0.05)
        max_y = math.floor(point[1] + max(0.2, self.height - 0.05))
        for by in range(min_y, max_y + 1):
            for bz in range(min_z, max_z + 1):
                for bx in range(min_x, max_x + 1):
                    if abs(bx) >= 30_000_000 or abs(bz) >= 30_000_000:
                        continue
                    st = self.state(instance, bx, by, bz, cache)
                    if st and self.data.block(st).name == 'honey_block':
                        return True
        return False

    def move(self, instance, position, velocity, cache, *, on_ground=False):
        # Forces follow movement, so a new zero-velocity falling body first
        # acquires gravity, then moves on the next simulation step.
        velocity = tuple(0. if abs(v) < .003 else v for v in velocity)
        r = self.width / 2
        body = (position[0] - r, position[1], position[2] - r,
                position[0] + r, position[1] + self.height, position[2] + r)
        cells = math.prod(math.floor(max(body[i + 3], body[i + 3] + velocity[i])) -
                          math.floor(min(body[i], body[i] + velocity[i])) + 3 for i in range(3))
        if cells > self.max_cells:
            return position, (0., 0., 0.), False, True

        data = self.data
        state_fn = self.state
        bx0 = max(-29_999_999, math.floor(body[0] + 0.001))
        bx1 = min(29_999_999, math.floor(body[3] - 0.001))
        by0 = math.floor(body[1] + 0.001)
        by1 = math.floor(body[1] + max(0.05, self.height) - 0.001)
        bz0 = max(-29_999_999, math.floor(body[2] + 0.001))
        bz1 = min(29_999_999, math.floor(body[5] - 0.001))

        in_water = False
        in_lava = False
        climbable = False
        stuck = None
        bubble = None
        wfx = wfy = wfz = 0.0
        w_cnt = 0
        lfx = lfy = lfz = 0.0
        l_cnt = 0
        upper_y = position[1] + self.height * 0.45
        upper_water = False

        for by in range(by0, by1 + 1):
            for bz in range(bz0, bz1 + 1):
                for bx in range(bx0, bx1 + 1):
                    st = state_fn(instance, bx, by, bz, cache)
                    if not st:
                        continue
                    if is_water(data, st):
                        in_water = True
                        if by + 0.9 >= upper_y:
                            upper_water = True
                        fx, fy, fz = fluid_flow_vector(instance, bx, by, bz, 'water', data, state_fn, cache)
                        if fx or fy or fz:
                            wfx += fx; wfy += fy; wfz += fz; w_cnt += 1
                        if bubble is None:
                            bubble = bubble_column_info(instance, bx, by, bz, data, state_fn, cache)
                    elif is_lava(data, st):
                        in_lava = True
                        fx, fy, fz = fluid_flow_vector(instance, bx, by, bz, 'lava', data, state_fn, cache)
                        if fx or fy or fz:
                            lfx += fx; lfy += fy; lfz += fz; l_cnt += 1
                    if is_climbable(data, st):
                        climbable = True
                    sm = stuck_multiplier(data, st)
                    if sm is not None:
                        if stuck is None:
                            stuck = sm
                        else:
                            stuck = (min(stuck[0], sm[0]), min(stuck[1], sm[1]), min(stuck[2], sm[2]))

        vx, vy, vz = velocity
        if w_cnt:
            mag = math.sqrt(wfx * wfx + wfy * wfy + wfz * wfz)
            if mag > 1e-8:
                vx += wfx / mag * 0.014
                vy += wfy / mag * 0.014
                vz += wfz / mag * 0.014
        if l_cnt:
            mag = math.sqrt(lfx * lfx + lfy * lfy + lfz * lfz)
            if mag > 1e-8:
                dim = getattr(getattr(instance, 'encoder', None), 'dimension', '')
                lscale = 0.007 if dim == 'minecraft:the_nether' else 0.0023333333333333335
                vx += lfx / mag * lscale
                vy += lfy / mag * lscale
                vz += lfz / mag * lscale
        if bubble is not None:
            drag_down, at_surface = bubble
            if drag_down:
                vy = max(-0.9, vy - 0.03) if at_surface else max(-0.3, vy - 0.03)
            else:
                vy = min(1.8, vy + 0.1) if at_surface else min(0.7, vy + 0.06)
        if stuck is not None:
            vx *= stuck[0]; vy *= stuck[1]; vz *= stuck[2]
        if climbable:
            vx = max(-0.15, min(0.15, vx))
            vz = max(-0.15, min(0.15, vz))
            vy = max(vy, -0.15)

        motion_vec = (vx, vy, vz)
        order = (1, 2, 0) if abs(vx) < abs(vz) else (1, 0, 2)
        point, clipped, grounded, blocked = self.clip(instance, position, motion_vec, cache, axis_order=order)
        if blocked:
            return point, (0., 0., 0.), False, True

        x_hit = abs(clipped[0] - vx) > 1e-9
        y_hit = abs(clipped[1] - vy) > 1e-9
        z_hit = abs(clipped[2] - vz) > 1e-9

        # Vanilla step-up over obstacles up to step_height while grounded
        if self.step_height > 0.0 and (on_ground or grounded) and (x_hit or z_hit):
            up_pos, up_clip, _, up_blocked = self.clip(instance, position, (0.0, self.step_height, 0.0), cache, axis_order=(1, 0, 2))
            if not up_blocked and up_clip[1] > 1e-5:
                h_order = (1, 2, 0) if abs(vx) < abs(vz) else (1, 0, 2)
                h_pos, h_clip, _, h_blocked = self.clip(instance, up_pos, (vx, 0.0, vz), cache, axis_order=h_order)
                if not h_blocked and (h_clip[0] * h_clip[0] + h_clip[2] * h_clip[2]) > (clipped[0] * clipped[0] + clipped[2] * clipped[2]) + 1e-7:
                    down_pos, down_clip, down_ground, down_blocked = self.clip(instance, h_pos, (0.0, -up_clip[1], 0.0), cache, axis_order=(1, 0, 2))
                    if not down_blocked:
                        point = down_pos
                        clipped = (h_clip[0], up_clip[1] + down_clip[1], h_clip[2])
                        x_hit = abs(clipped[0] - vx) > 1e-9
                        z_hit = abs(clipped[2] - vz) > 1e-9
                        grounded = grounded or down_ground or True

        # A zero vertical delta does not probe support; keep the previous
        # ground state until the gravity step actually probes downwards.
        grounded = grounded or (on_ground and vy == 0.0)

        # Climbable horizontal push lifts upward at 0.2 blocks/tick
        vy_climb = None
        if climbable and (x_hit or z_hit):
            vy_climb = 0.2

        # Honey block wall slide caps downward speed
        honey_slide = False
        if not grounded and vy < -0.05 and self._adjacent_honey(instance, point, r, cache):
            honey_slide = True

        # Slime & Bed vertical bounce when landing fast vertically
        bounced = False
        if grounded and vy < -0.08:
            fx_i = max(-29_999_999, min(29_999_999, math.floor(point[0])))
            fz_i = max(-29_999_999, min(29_999_999, math.floor(point[2])))
            under_st = state_fn(instance, fx_i, math.floor(point[1] - 0.2), fz_i, cache)
            if under_st:
                uname = data.block(under_st).name
                if uname == 'slime_block':
                    vy = -vy
                    grounded = False
                    bounced = True
                elif uname.endswith('_bed'):
                    vy = -vy * 0.66
                    grounded = False
                    bounced = True

        if stuck is not None:
            vx = 0.0
            vz = 0.0
            vy = 0.0 if grounded else max(-4.0, -self.gravity)
        elif in_water:
            h_drag = 0.9 if self.aquatic else 0.8
            vx = 0.0 if x_hit else vx * h_drag
            vz = 0.0 if z_hit else vz * h_drag
            if not bounced:
                vy = 0.0 if y_hit else vy
                if self.aquatic:
                    vy *= 0.8
                elif bubble is None:
                    if upper_water:
                        vy = min(0.15, vy + 0.04)
                    else:
                        vy = max(-4.0, (vy - self.gravity * 0.25) * 0.8)
        elif in_lava:
            vx = 0.0 if x_hit else vx * 0.5
            vz = 0.0 if z_hit else vz * 0.5
            if not bounced:
                vy = 0.0 if y_hit else vy
                vy = max(-4.0, (vy - self.gravity * 0.25) * 0.5)
        else:
            below_st = 0
            if on_ground:
                fx_i = max(-29_999_999, min(29_999_999, math.floor(point[0])))
                fz_i = max(-29_999_999, min(29_999_999, math.floor(point[2])))
                below_st = state_fn(instance, fx_i, math.floor(point[1] - 0.500001), fz_i, cache)
                if not below_st:
                    below_st = state_fn(instance, fx_i, math.floor(point[1] - 0.2), fz_i, cache)
            surface_friction = block_friction(data, below_st, self.friction) if on_ground else 1.0
            drag = struct.unpack('>f', struct.pack('>f', surface_friction * .9100000262260437))[0]
            speed_fac = block_speed_factor(data, below_st) if grounded else 1.0
            vx = 0.0 if x_hit else vx * drag * speed_fac
            vz = 0.0 if z_hit else vz * drag * speed_fac
            if not bounced:
                if vy_climb is not None:
                    vy = vy_climb
                else:
                    vy = 0.0 if y_hit else vy
                    vy = max(-4.0, (vy - self.gravity) * .9800000190734863)
                    if self.slow_fall and vy < 0.0:
                        vy *= 0.6
                    if honey_slide and vy < -0.05:
                        vy = -0.05

        resting = (
            grounded
            and not in_water
            and not in_lava
            and not bounced
            and not climbable
            and stuck is None
            and max(abs(vx), abs(vz)) < .003
        )
        return point, (0., 0., 0.) if resting else (vx, vy, vz), grounded, resting

    @staticmethod
    def knockback(velocity, direction, strength, on_ground, resistance=0.):
        strength *= 1 - resistance
        if strength <= 0:
            return velocity
        dx, dz = direction
        length = math.hypot(dx, dz)
        if length < 1e-8:
            dx, dz, length = 1., 0., 1.
        vx, vy, vz = velocity
        return (vx / 2 + dx / length * strength,
                min(.4, vy / 2 + strength) if on_ground else vy,
                vz / 2 + dz / length * strength)
