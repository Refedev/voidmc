"""Terrain providers are application code; the core does not choose terrain."""
from typing import Protocol
from .encoding import ChunkEncoder
from .blocks import ChunkBlocks


class ChunkGenerator(Protocol):
    # An optional get_block(x, y, z, encoder) method may sample untouched terrain
    # without creating a chunk. It must agree with generate() at world coords.
    # Instance uses it only when no modified/cached snapshot exists; invalidate
    # generated snapshots when changing generator configuration.
    # Optional get_biome(x, y, z, encoder) follows the same ownership rules;
    # return a numeric ID from encoder.biome_ids at native quart resolution.
    def generate(self, cx: int, cz: int, encoder: ChunkEncoder) -> ChunkBlocks | bytes | None:
        """A fresh ChunkBlocks, legacy immutable section bytes, or None for air.

        Synchronous on the event loop: keep this short. The application should
        prepare expensive terrain/IO outside this callback.
        """
        ...


class EmptyGenerator:
    __slots__ = ()

    def get_block(self, x, y, z, encoder):
        return 0

    def generate(self, cx, cz, encoder) -> None:
        return None


class PlatformGenerator:
    __slots__ = ("radius", "y", "state")

    def __init__(self, radius=2, y=63, state=1) -> None:
        if radius < 0:
            raise ValueError("radius cannot be negative")
        self.radius, self.y, self.state = radius, y, state

    def get_block(self, x, y, z, encoder):
        return self.state if y == self.y and -self.radius <= x <= self.radius and -self.radius <= z <= self.radius else 0

    def generate(self, cx, cz, encoder) -> ChunkBlocks | bytes | None:
        r, y = self.radius, self.y
        if not encoder.min_y <= y < encoder.min_y + encoder.height:
            return None
        x0, x1 = max(-r, cx * 16), min(r, cx * 16 + 15)
        z0, z1 = max(-r, cz * 16), min(r, cz * 16 + 15)
        if x0 > x1 or z0 > z1:
            return None
        chunk = ChunkBlocks(encoder.min_y, encoder.height)
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                chunk.set_block(x - cx * 16, y, z - cz * 16, self.state)
        return chunk
