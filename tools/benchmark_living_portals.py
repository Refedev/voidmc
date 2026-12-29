"""Time living portal contacts, excluding entity creation and networking."""
import argparse
import asyncio
import json
import platform
from statistics import median
from time import perf_counter

from mcserver import NetherGenerator, PlatformGenerator, Server, ServerConfig
from mcserver.modules.end_portals import EndPortalModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.nether_portals import NetherPortalModule
from mcserver.world.end_portal import END_ARRIVAL, EndPortalSquare
from mcserver.world.nether_portal import PortalFrame


async def measure(count, repeats):
    server = Server(ServerConfig(worker_cores=1))
    try:
        home = server.create_instance('home', PlatformGenerator(radius=32))
        end = server.create_instance('end', dimension='minecraft:the_end', biome='minecraft:the_end')
        living = LivingEntitiesModule(max_entities=count, auto_tick=False)
        server.install(living)
        portals = EndPortalModule(home, end, entities=living)
        server.install(portals)
        ring = EndPortalSquare((4, 64, 0))
        for pos, face in ring.frame():
            home.set_block(*pos, portals.geometry.frames[face][1])
        if not await portals.open_ring(ring.center):
            raise RuntimeError('Cannot open test portal')
        samples = []
        for _ in range(repeats+1):
            for _ in range(count):
                living.create(home, 'pig', (4.5, 64., .5))
            start = perf_counter()
            await living.refresh(instance=home)
            samples.append((perf_counter()-start)*1000)
            if (len(living.entities) != count or portals._living_pending or
                    any(e.instance is not end or e.position != END_ARRIVAL for e in living.entities)):
                raise RuntimeError('Incomplete transfer')
            await living.clear()
            if portals._living_delay or portals._living_pending or living._cells:
                raise RuntimeError('Stale state after entity removal')
        return dict(python=platform.python_version(), count=count, repeats=repeats,
                    first_with_platform_ms=round(samples[0], 3),
                    warm_median_ms=round(median(samples[1:]), 3),
                    warm_max_ms=round(max(samples[1:]), 3))
    finally:
        await server.shutdown()


async def measure_nether(count, repeats):
    server = Server(ServerConfig(worker_cores=1))
    try:
        home = server.create_instance('home')
        nether = server.create_instance('nether', NetherGenerator(),
                                        dimension='minecraft:the_nether', biome='minecraft:nether_wastes')
        living = LivingEntitiesModule(max_entities=count, auto_tick=False)
        server.install(living)
        portals = NetherPortalModule(home, nether, entities=living, auto_tick=False)
        server.install(portals)
        frame = PortalFrame((0, 75, -16), 'x', 2, 3)
        for pos in frame.outline():
            home.set_block(*pos, portals.geometry.obsidian)
        if await portals.activate(home, frame.base) != frame:
            raise RuntimeError('Cannot open test portal')
        samples = []
        for trial in range(repeats+1):
            for _ in range(count):
                living.create(home, 'pig', (1., 75., -15.5))
            elapsed = []
            while portals._has_work() and len(elapsed) <= count:
                start = perf_counter()
                await portals.tick()
                elapsed.append((perf_counter()-start)*1000)
            if (portals._has_work() or len(living.entities) != count or
                    any(e.instance is not nether for e in living.entities)):
                raise RuntimeError('Incomplete Nether transfer')
            if trial == 0:
                first = elapsed[0]
            else:
                samples.append(sum(elapsed))
            await living.clear()
            if portals._living_blocked or portals._living_pending or living._cells:
                raise RuntimeError('Stale state after entity removal')
        return dict(python=platform.python_version(), count=count, repeats=repeats,
                    first_tick_with_construction_ms=round(first, 3), warm_ticks=len(elapsed),
                    warm_total_median_ms=round(median(samples), 3), warm_total_max_ms=round(max(samples), 3))
    finally:
        await server.shutdown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=512)
    parser.add_argument('--repeats', type=int, default=10)
    parser.add_argument('--nether', action='store_true', help='Time Nether transfer ticks on generated terrain')
    args = parser.parse_args()
    if not 1 <= args.count <= 4096 or not 1 <= args.repeats <= 100:
        parser.error('Expected 1..4096 entities and 1..100 repeats')
    benchmark = measure_nether if args.nether else measure
    print(json.dumps(asyncio.run(benchmark(args.count, args.repeats)), indent=2))
