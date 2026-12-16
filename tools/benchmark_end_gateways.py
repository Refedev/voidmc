"""Time all 20 End gateway links without players, networking or a tick loop.

Run from the project root with python -m tools.benchmark_end_gateways.
"""
import asyncio
import json
from statistics import median
from time import perf_counter

from mcserver import EndGenerator, Server
from mcserver.modules.end_gateways import EndGatewayModule
from mcserver.world.sleep import sleep_rules


async def measure():
    server = Server()
    gates = EndGatewayModule()
    server.install(gates)
    world = server.create_instance('end', EndGenerator(42), dimension='minecraft:the_end',
                                   biome='minecraft:the_end')
    samples = {'unlock':[], 'first_trip':[], 'return':[]}
    sleep_rules()
    try:
        for _ in range(20):
            start = perf_counter()
            source = await gates.spawn_next(world)
            unlocked = perf_counter()
            if source is None:
                raise RuntimeError('No free gateway site')
            point = await gates.destination(world, source, lambda: True)
            arrived = perf_counter()
            if point is None:
                raise RuntimeError(f'No outer landing from {source}')
            target = gates.nearest(world, point[0], point[2])
            returning = perf_counter()
            back = await gates.destination(world, target, lambda: True)
            finished = perf_counter()
            if back is None or max(abs(back[0]-source[0]), abs(back[2]-source[2])) > 5.5:
                raise RuntimeError(f'Invalid return from {target}')
            samples['unlock'].append((unlocked-start)*1000)
            samples['first_trip'].append((arrived-unlocked)*1000)
            samples['return'].append((finished-returning)*1000)
        return {'seed':42, 'pairs':20, 'modified_chunks':world.modified_chunk_count,
                'ms':{key:{'median':round(median(values), 3), 'max':round(max(values), 3)}
                      for key,values in samples.items()}}
    finally:
        await server.shutdown()


if __name__ == '__main__':
    print(json.dumps(asyncio.run(measure()), indent=2))
