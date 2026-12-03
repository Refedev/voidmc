"""Measure retained allocations for two physical halves and their shared view."""
import asyncio
import gc
import json
from pathlib import Path
import sys
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import PlatformGenerator, Server
from mcserver.interaction_data import interaction_data
from mcserver.modules.containers import ContainerModule
from mcserver.modules.player_inventory import PlayerInventoryModule


def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def main():
    block = interaction_data().by_name['chest']
    server = Server()
    world = server.create_instance('chests', PlatformGenerator(radius=64))
    inventory = PlayerInventoryModule()
    server.install(inventory)
    # Preplace 256 double chests before measuring container allocations.
    pairs = [((x + 1, 64, z), (x, 64, z)) for x in range(0, 32, 2) for z in range(16)]
    states = [(x, y, z, block.state(type=side), False) for pair in pairs
              for (x, y, z), side in zip(pair, ('right', 'left'))]
    for start in range(0, len(states), 64):
        world.set_blocks(states[start:start+64])
    tracemalloc.start()
    base = retained()
    module = ContainerModule(inventory, max_containers=len(states))
    server.install(module)
    idle = retained()
    for pair in pairs:
        for position in pair:
            if module._anchored_menu(world, (position,)) is None:
                raise RuntimeError('physical storage limit reached')
    halves = retained()
    for pair in pairs:
        menu = module._anchored_menu(world, pair)
        assert menu._slots.first is menu.parts[0]._slots and menu._slots.second is menu.parts[1]._slots
    combined = retained()
    tracemalloc.stop()
    assert not module._sessions and not module._lid_chunks and not server._tasks
    print(json.dumps({'chests': len(module._blocks), 'pairs': len(pairs), 'idle_bytes': idle - base,
                      'physical_bytes': halves - idle, 'paired_view_bytes': combined - halves}, indent=2))
    await server.shutdown()


if __name__ == '__main__':
    asyncio.run(main())
