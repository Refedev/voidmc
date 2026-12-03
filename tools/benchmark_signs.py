"""Retained Python allocations for preplaced blank and written signs."""
import asyncio
import gc
import json
from pathlib import Path
import sys
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import PlatformGenerator, Server
from mcserver.interaction_data import interaction_data
from mcserver.modules.signs import SignsModule


def retained():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def main():
    blocks = interaction_data()
    server = Server()
    world = server.create_instance('signs', PlatformGenerator(radius=64))
    state = blocks.by_name['oak_sign'].default
    cells = [(number % 40, 64, number // 40) for number in range(1000)]
    for start in range(0, len(cells), 64):
        world.set_blocks((*position, state, False) for position in cells[start:start + 64])

    tracemalloc.start()
    base = retained()
    module = SignsModule()
    server.install(module)
    idle = retained()
    for position in cells:
        module.get(world, position)
    blank = retained()
    for number, position in enumerate(cells):
        await module.set_text(world, position, (f'Tabela {number:04d}', '', '', ''))
    written = retained()
    tracemalloc.stop()
    assert module.sign_count == len(cells)
    assert not (module._editors or module._locks or server._tasks)
    print(json.dumps({'preplaced_signs': len(cells), 'columns': len(module._columns),
                      'idle_module_bytes': idle - base, 'extra_blank_bytes': blank - idle,
                      'extra_written_bytes': written - blank, 'network_tag_bytes': module.tag_bytes}, indent=2))
    await server.shutdown()


if __name__ == '__main__':
    asyncio.run(main())
