"""Measure retained Python allocations and propagation on a fixed 32×32 dust grid."""
import asyncio
import gc
import json
from pathlib import Path
import sys
import time
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import PlatformGenerator, Server
from mcserver.game_data import game_data
from mcserver.interaction_data import interaction_data
from mcserver.modules.redstone import RedstoneModule


def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def drain(module):
    start = time.perf_counter()
    batches, longest = 0, 0.0
    while True:
        before = time.perf_counter()
        if not await module.tick():
            break
        batches += 1
        longest = max(longest, time.perf_counter() - before)
        if batches > 20000:
            raise RuntimeError('Circuit did not settle')
    assert module.queue.error is None and not module.wires.pending
    return {'batches': batches, 'total_ms': round((time.perf_counter() - start) * 1000, 2),
            'longest_ms': round(longest * 1000, 2)}


async def check_automatic_worker(server, power):
    world = server.create_instance('automatic', PlatformGenerator())
    module = RedstoneModule()
    handle = server.install(module)
    assert module.queue.worker is None
    dust = module.data.dust
    world.set_blocks(((0, 64, 0, power, False), (1, 64, 0, dust.cross, False)))
    for expected in (15, 0):
        if expected == 0:
            world.set_block(0, 64, 0, 0)
        await asyncio.wait_for(module.queue.worker, timeout=5)
        assert dust.power(world.get_block(1, 64, 0)) == expected
        assert module.queue.worker is None and module.queue.error is None and not module.queue.slots
    await handle.aclose()


async def main():
    game_data()
    blocks = interaction_data()
    wire = blocks.by_name['redstone_wire']
    power = blocks.by_name['redstone_block'].default
    server = Server()
    world = server.create_instance('grid', PlatformGenerator(radius=64))
    cells = []
    for x in range(32):
        for z in range(32):
            state = wire.state(north='side' if z else 'none', south='side' if z < 31 else 'none',
                               west='side' if x else 'none', east='side' if x < 31 else 'none')
            cells.append((x, 64, z, state, False))
    for start in range(0, len(cells), 64):
        world.set_blocks(cells[start:start + 64])

    tracemalloc.start()
    base = retained()
    module = RedstoneModule(auto_tick=False)
    handle = server.install(module)
    idle = retained()
    for x, y, z, _, _ in cells:
        if not module.refresh_at(world, (x, y, z)):
            raise RuntimeError('Could not enroll the preplaced grid')
    await drain(module)
    indexed = retained()
    tracemalloc.stop()
    masks = module.wires.members
    sections = len(masks)
    assert sections == 4 and sum(mask.bit_count() for mask in masks.values()) == len(cells)

    def levels():
        return (module.data.dust.power(world.get_block(x, y, z)) for x, y, z, _, _ in cells)

    source = (15, 63, 15)
    world.set_block(*source, power)
    on = await drain(module)
    powered = sum(bool(level) for level in levels())
    assert powered == 421 and module.data.dust.power(world.get_block(15, 64, 15)) == 15
    world.set_block(*source, blocks.by_name['stone'].default)
    off = await drain(module)
    assert not any(levels())
    await handle.aclose()
    assert not module.wires.members and not module.queue.slots
    await check_automatic_worker(server, power)
    await server.shutdown()
    print(json.dumps({'idle_module_bytes': idle - base, 'additional_indexed_bytes': indexed - idle,
                      'wire_count': len(cells), 'section_count': sections, 'powered': powered, 'on': on, 'off': off,
                      'automatic_worker_stopped': True}, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
