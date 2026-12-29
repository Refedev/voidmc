"""Compare parked vehicles with manually stepping the same vehicles at 20 Hz."""
import argparse
import asyncio
import json
import platform
from time import perf_counter, process_time

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vehicles import VehiclesModule


class MeasuredVehicles(VehiclesModule):
    steps = 0

    async def step(self):
        self.steps += 1
        return await super().step()


async def sample(count, seconds, automatic):
    server = Server()
    world = server.create_instance('garage', PlatformGenerator(radius=count+1))
    inventory = PlayerInventoryModule(creative_starter=False)
    vehicles = MeasuredVehicles(inventory, auto_tick=automatic, max_vehicles=count)
    server.install(inventory)
    server.install(vehicles)
    try:
        for i in range(count):
            kind = 'minecart' if i%2 else 'oak_boat'
            await vehicles.spawn_vehicle(world, kind, (i+.5,64.,.5))
        if automatic:
            await asyncio.wait_for(vehicles._worker, 3.)
            if sum(map(len, vehicles._parked.values())) != count:
                raise RuntimeError('Some vehicles are still moving')
        else:
            await vehicles.step()
        vehicles.steps = 0
        start = perf_counter()
        cpu = process_time()
        if automatic:
            await asyncio.sleep(seconds)
        else:
            for tick in range(round(seconds*20)):
                await vehicles.step()
                await asyncio.sleep(max(0., start+(tick+1)/20-perf_counter()))
        used = process_time()-cpu
        result = dict(elapsed=round(perf_counter()-start,4),cpu_seconds=round(used,6),
                      steps=vehicles.steps,worker=vehicles._worker is not None)
        if automatic:
            world.set_block(0,62,0,1)
            world.set_block(0,63,0,0)
            result['woken_by_support_edit'] = len(vehicles._awake)
            await asyncio.wait_for(vehicles._worker, 3.)
            result['restored_idle'] = vehicles._worker is None and not vehicles._awake
        return result
    finally:
        await server.shutdown()


async def moving_sample():
    """Fixed rail layout, no viewers or network. Time only the motion steps."""
    server = Server(ServerConfig(worker_cores=1))
    try:
        world = server.create_instance('track', PlatformGenerator(radius=32))
        inventory = PlayerInventoryModule()
        vehicles = VehiclesModule(inventory, auto_tick=False)
        server.install(inventory)
        server.install(vehicles)
        rail = interaction_data().by_name['rail'].state(shape='east_west')
        carts = []
        for z in range(-10, 10):
            for x in range(20):
                world.set_block(x, 64, z, rail)
            for x in range(0, 10, 2):
                cart = await vehicles.spawn_vehicle(world, 'minecart', (x+.5, 64.0625, z+.5))
                cart.vx = .38
                carts.append(cart)
        samples = []
        for _ in range(3):
            start = perf_counter()
            for _ in range(10):
                await vehicles.step()
            samples.append(round((perf_counter()-start)*1000/10, 3))
        if any(cart.vx <= 0. or cart.y != 64.0625 for cart in carts):
            raise RuntimeError('Expected every cart to remain in motion on the track')
        return dict(count=len(carts), steps_per_sample=10, ms_per_step=samples)
    finally:
        await server.shutdown()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count',type=int,default=100)
    parser.add_argument('--seconds',type=int,default=5)
    parser.add_argument('--moving', action='store_true', help='Also time 100 moving rail carts')
    args = parser.parse_args()
    if not 1 <= args.count <= 2048 or args.seconds < 1:
        parser.error('Expected 1..2048 vehicles and at least one second')
    result = dict(python=platform.python_version(), count=args.count,
                  parked=await sample(args.count,args.seconds,True),
                  manual_20hz=await sample(args.count,args.seconds,False))
    if args.moving:
        result['moving'] = await moving_sample()
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
