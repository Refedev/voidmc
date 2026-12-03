"""Optional entity movement driven by a piston's existing deadline."""
from itertools import chain
import math

from ..world.border import clip_body
from ..world.piston_motion import clear_retracting_base, overlaps, sweep, travel_axis


def _body(solver, point):
    x, y, z = point
    half = solver.width / 2
    return x - half, y, z - half, x + half, y + solver.height, z + half


class PistonEntities:
    def __init__(self, owner):
        self.owner = owner
        self.deltas = {}

    def providers(self):
        player = getattr(self.owner.server, '_player_motion', None)
        living = getattr(self.owner.entities, '_motion', None)
        return (player if player is not None and player._active else None,
                living if living is not None and living._active else None)

    def _clip(self, world, actor, solver, point, grounded, deltas, face, axis, desired, cache, bounds):
        key = actor, axis
        used = deltas.get(key, 0.)
        limit = self.owner.pistons.data.push_limit
        maximum = max(-limit, min(limit, used + desired))
        deltas[key] = maximum
        amount = maximum - used
        if abs(amount) < 1e-7:
            return point, grounded
        delta = tuple(amount if i == axis else 0. for i in range(3))
        new, _, floor, blocked = solver.clip(world, point, delta, cache, piston_direction=face)
        if axis != 1 and bounds is not None:
            new = clip_body(bounds, point, new, solver.width / 2)
        encoder = world.encoder
        if (blocked or abs(new[0]) >= 30000000 or abs(new[2]) >= 30000000
                or not encoder.min_y <= new[1] < encoder.min_y + encoder.height):
            return point, grounded
        return new, (grounded if axis != 1 else floor)

    def prepare(self, world, motion, tick):
        player_policy, living = self.providers()
        players = tuple(world.players) if player_policy is not None else ()
        if living is None and not players:
            return None
        data = self.owner.pistons.data
        face = motion.piston.facing if motion.extending else motion.piston.facing ^ 1
        axis, sign = travel_axis(face)
        distance = 1. / data.motion_ticks
        progress = motion.steps * distance
        regions = tuple(sweep(data, motion.piston, block.state, pos, block.source, motion.extending, progress, distance)
                        for pos, block in motion.blocks.items())
        if not regions:
            return None
        mobs = set(chain.from_iterable(self.owner._near(world, pos, 'entities') for pos in motion.blocks)) if living else ()
        border = getattr(world.server, '_world_border', None)
        bounds = border.bounds(world) if border is not None else None
        low = tuple(min(pos[i] for pos in motion.blocks) - 2 for i in range(3))
        high = tuple(max(pos[i] for pos in motion.blocks) + 3 for i in range(3))
        while len(self.deltas) >= 4 and tick not in self.deltas:
            del self.deltas[min(self.deltas)]
        deltas = self.deltas.setdefault(tick, {})
        cache, corrections = {}, []
        changed_mobs = False
        for actor, is_player in chain(((actor, True) for actor in players), ((actor, False) for actor in mobs)):
            point = actor.position
            if is_player:
                if (actor.instance is not world or actor.game_mode == 3 or not actor.can_interact
                        or not (low[0] <= point[0] <= high[0] and low[1] <= point[1] <= high[1]
                                and low[2] <= point[2] <= high[2])
                        or not actor.has_chunk(math.floor(point[0]) >> 4, math.floor(point[2]) >> 4)):
                    continue
                solver = player_policy._piston_solver(actor)
                if solver is None:
                    continue
            else:
                body = living._bodies.get(actor)
                if body is None or actor.dead or not actor.alive:
                    continue
                solver = body.solver
            original, grounded = point, actor.on_ground
            shapes = _body(solver, point)
            displace, base, launch = 0., None, False
            for region in regions:
                step = region.displacement(shapes, axis, sign, distance, data.push_offset)
                if step > displace:
                    displace, base = step, region.retracting_base
                if region.slime is not None and not is_player and overlaps(region.slime, shapes):
                    launch = True
            if displace:
                point, grounded = self._clip(world, actor, solver, point, grounded, deltas, face, axis,
                                             sign * displace, cache, bounds)
                shapes = _body(solver, point)
                if base is not None:
                    retreat = clear_retracting_base(base, shapes, axis, sign, distance, data.push_offset)
                    if retreat:
                        point, grounded = self._clip(world, actor, solver, point, grounded, deltas, face, axis,
                                                     -sign * retreat, cache, bounds)
                        shapes = _body(solver, point)
            if not is_player and not grounded and actor.velocity[1] <= 0:
                grounded = any(region.supports(shapes) for region in regions)
            if any(region.carries(shapes, point, grounded) for region in regions):
                point, grounded = self._clip(world, actor, solver, point, grounded, deltas, face, axis,
                                             sign * distance, cache, bounds)
            if is_player:
                if point != original:
                    corrections.append((actor, actor.movement_epoch, original, point, grounded))
            else:
                velocity = actor.velocity
                if launch:
                    velocity = tuple(float(sign) if i == axis else component for i, component in enumerate(velocity))
                changed_mobs |= living._piston_displace(actor, point, velocity, grounded)
        return player_policy, corrections, living if changed_mobs else None

    async def publish(self, world, base, motion, revision, changes):
        if changes is None:
            return
        players, corrections, living = changes
        for actor, epoch, previous, point, grounded in corrections:
            if self.owner.pistons.phases.get((world, base)) is not motion or motion.revision != revision:
                break
            await players._piston_displace(actor, world, epoch, previous, point, grounded)
        if living is not None and living._active:
            await living.entities.refresh(instance=world)
