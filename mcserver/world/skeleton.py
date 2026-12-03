"""Java 26.1 skeleton bow timing and launch math."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from .experience import f32


@lru_cache(maxsize=1)
def skeleton_data():
    data = json.loads((Path(__file__).parents[1] / 'data/skeleton.json').read_bytes())
    if (data['minecraft'], data['protocol']) != ('26.1', 775):
        raise ValueError('Invalid 26.1 skeleton data')
    return data


@dataclass(slots=True)
class BowGoal:
    seen: int = 0
    strafe: int = -1
    clockwise: bool = False
    backwards: bool = False
    cooldown: int = -1
    draw_at: int | None = None

    def advance(self, tick, visible, squared_distance, rng):
        if visible != (self.seen > 0):
            self.seen = 0
        self.seen += 1 if visible else -1
        self.strafe = self.strafe + 1 if squared_distance <= 225 and self.seen >= 20 else -1
        if self.strafe >= 20:
            if f32(rng.random()) < .3:
                self.clockwise = not self.clockwise
            if f32(rng.random()) < .3:
                self.backwards = not self.backwards
            self.strafe = 0
        if self.strafe >= 0:
            if squared_distance > 225 * .75:
                self.backwards = False
            elif squared_distance < 225 * .25:
                self.backwards = True
        if self.draw_at is not None:
            if not visible and self.seen < -60:
                self.draw_at = None
            return visible and self.draw_at is not None and tick - self.draw_at >= 20
        self.cooldown -= 1
        if self.cooldown <= 0 and self.seen >= -60:
            self.draw_at = tick
        return False

    def fired(self, delay):
        self.draw_at = None
        self.cooldown = delay


def launch(direction, difficulty, rng):
    """Base damage and native triangular spread for a full-draw mob arrow."""
    def triangle(center, radius):
        return center + radius * (rng.random() - rng.random())

    base = 2. + triangle(difficulty * .11, .57425)
    length = math.sqrt(sum(axis*axis for axis in direction))
    unit = (0., 0., 0.) if length < 1e-5 else tuple(axis / length for axis in direction)
    spread = (14 - 4*difficulty) * .0172275
    velocity = tuple((axis + triangle(0., spread)) * f32(1.6) for axis in unit)
    return velocity, base
