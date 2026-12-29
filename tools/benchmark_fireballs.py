"""Measure projectile steps with distant and nearby entities, without socket I/O."""
import asyncio
import statistics
from time import perf_counter

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.modules.bosses import BossesModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.throwables import ThrowablesModule
from mcserver.modules.vitals import VitalsModule


async def sample(label, position, *, snowballs=False):
    server = Server(ServerConfig(worker_cores=1))
    try:
        world = server.create_instance('home', PlatformGenerator())
        inventory = PlayerInventoryModule()
        entities = LivingEntitiesModule(auto_tick=False)
        vitals = VitalsModule()
        flights = (ThrowablesModule(inventory, vitals, entities=entities, auto_tick=False) if snowballs
                   else BossesModule(inventory, entities, vitals, auto_tick=False))
        for module in (inventory, entities, vitals, flights):
            server.install(module)
        for i in range(1000):
            entities.create(world, 'pig', position(i))
        if snowballs:
            for i in range(16):
                await flights.spawn_from(world, 'snowball', (.5, 83., i + .5), (1.5, 0., 0.))
            shots, count, name = flights._projectiles, 16, 'snowballs'
        else:
            for i in range(64):
                await flights.spawn_fireball(world, 'small_fireball', (.5, 83., i + .5), (.1, 0., 0.))
            shots, count, name = flights._fireballs, 64, 'fireballs'
        samples = []
        for _ in range(23):
            start = perf_counter()
            await flights.step()
            samples.append((perf_counter() - start) * 1000)
        if len(shots) != count or any(shot.age != 23 for shot in shots.values()):
            raise RuntimeError(f'Expected all {count} {name} to travel for 23 steps')
        print(f'{label}: 1000 entities, {count} {name}, 20 steps, median {statistics.median(samples[3:]):.3f} ms')
    finally:
        await server.shutdown()


async def main():
    await sample('Distant', lambda i: (200.5 + i, 83., .5))
    await sample('Below path', lambda i: (i % 16 + .5, 75., i // 16 + .5))
    await sample('Beside path', lambda i: (i % 16 + 4.5, 83., i // 16 + .5))
    await sample('Distant', lambda i: (200.5 + i, 83., .5), snowballs=True)


if __name__ == '__main__':
    asyncio.run(main())
