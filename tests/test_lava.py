"""Native 26.1 lava rules, bounded scheduling and transactions over TCP."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import BlockInteractEvent, CommandEvent, FluidFlowEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.modules.block_rules import FACES, DIRECTION, _Context, offset
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import UseItem, read_position
from mcserver.world.lava import LavaRules
from mcserver.world.water import WaterRules, liquid_amount
from test_survival import Clock
from test_visibility import RecordingClient
from test_worldgen_tcp import section_biomes


NATIVE = json.loads((Path(__file__).parent/'data/lava_native.json').read_bytes())
ORIGIN = (0, 64, 0)


class NativeLavaTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.warm = self.server.create_instance('normal')
        self.fast = self.server.create_instance('fast', dimension='minecraft:the_nether')
        self.water = WaterRules()
        self.lava = LavaRules(self.water)

    def put(self, instance, position, name, **properties):
        state = self.water.data.by_name[name].state(**properties)
        instance.set_block(*position, state, fluid=self.water.basic.fluid(state))
        return state

    def test_native_serialized_levels_and_host_mask(self):
        for fluid, rules in (('water', self.water), ('lava', self.lava)):
            for level, state, source, amount, falling in NATIVE['levels'][fluid]:
                self.assertEqual(rules.level(state), level)
                self.assertEqual((level == 0, liquid_amount(level), level >= 8), (source, amount, falling))
        mask = self.lava.data.host_mask
        self.assertEqual(sum(value.bit_count() for value in mask), NATIVE['accepted'])
        self.assertEqual(len(mask), 3735)
        for name in ('air', 'water', 'lava', 'tall_dry_grass', 'powder_snow'):
            self.assertTrue(self.lava._host(self.water.data.by_name[name].default, 8), name)
        for name in ('oak_slab', 'oak_sign', 'rail', 'blue_ice', 'nether_portal', 'kelp'):
            self.assertFalse(self.lava._host(self.water.data.by_name[name].default, 8), name)

    def test_native_environment_and_individual_flow_levels(self):
        self.assertEqual(self.lava.source_conversion, NATIVE['source_conversion'])
        self.assertEqual(len(NATIVE['flow']), 64)
        for fast, face, level, expected in NATIVE['flow']:
            with self.subTest(fast=fast, face=face, level=level):
                world = self.fast if fast else self.warm
                world.reset_blocks()
                ticks, slope, decay = NATIVE['environment'][str(fast).lower()]
                self.assertEqual(self.lava.profile(world), (ticks/20, slope, decay))
                self.put(world, (0, 63, 0), 'stone')
                self.put(world, offset(ORIGIN, FACES[DIRECTION[face]]), 'lava', level=level)
                result = self.lava._new_level(_Context(world), ORIGIN, decay)
                self.assertEqual(0 if result is None else self.lava.first+result, expected)

    def test_native_water_ice_and_contact_order(self):
        world = self.warm
        self.assertEqual(len(NATIVE['contact']), 72)
        for level, face, neighbor, expected, spread, fizz in NATIVE['contact']:
            with self.subTest(level=level, face=face, neighbor=neighbor):
                world.reset_blocks()
                initial = self.put(world, ORIGIN, 'lava', level=level)
                world.set_block(*offset(ORIGIN, FACES[DIRECTION[face]]), neighbor, fluid=True)
                result = self.lava.reaction(_Context(world), ORIGIN)
                self.assertEqual((initial if result is None else result, result is None, int(result is not None)),
                                 (expected, spread, fizz))
        for face, expected, spread in NATIVE['ice']:
            with self.subTest(ice=face):
                world.reset_blocks()
                initial = self.put(world, ORIGIN, 'lava')
                self.put(world, (0, 63, 0), 'soul_soil')
                self.put(world, offset(ORIGIN, FACES[DIRECTION[face]]), 'blue_ice')
                result = self.lava.reaction(_Context(world), ORIGIN)
                self.assertEqual((initial if result is None else result, result is None), (expected, spread))
        for ice, water, expected in NATIVE['clash']:
            with self.subTest(ice=ice, water=water):
                world.reset_blocks()
                self.put(world, ORIGIN, 'lava')
                self.put(world, (0, 63, 0), 'soul_soil')
                self.put(world, offset(ORIGIN, FACES[DIRECTION[ice]]), 'blue_ice')
                self.put(world, offset(ORIGIN, FACES[DIRECTION[water]]), 'water')
                self.assertEqual(self.lava.reaction(_Context(world), ORIGIN), expected)

    def test_downward_contact_replaces_liquid_water_and_keeps_waterlogged_host(self):
        world = self.warm
        for old, new, effects in NATIVE['down']:
            with self.subTest(old=old):
                world.reset_blocks()
                self.put(world, ORIGIN, 'lava')
                world.set_block(0, 63, 0, old, fluid=True)
                plan, steam = self.lava.plan(world, ORIGIN)
                self.assertEqual(plan.changes.get((0, 63, 0), old), new)
                if new != old:
                    self.assertEqual([self.lava.data.fizz for _ in steam], effects)
                    self.assertEqual(steam, ((0, 63, 0),))
                else:
                    self.assertFalse(steam)

    def test_opt_in_source_conversion_checks_support(self):
        default = self.lava
        custom = LavaRules(self.water, source_conversion=True)
        for x in (-1, 1):
            self.put(self.warm, (x, 64, 0), 'lava')
        self.assertEqual(custom._new_level(_Context(self.warm), ORIGIN, 2), 2)
        self.put(self.warm, (0, 63, 0), 'stone')
        self.assertEqual(default._new_level(_Context(self.warm), ORIGIN, 2), 2)
        self.assertEqual(custom._new_level(_Context(self.warm), ORIGIN, 2), 0)

    def test_native_nearest_fall_route_with_existing_liquid_and_walls(self):
        for fast, terrain, expected in NATIVE['slope']:
            with self.subTest(fast=fast, terrain=terrain):
                world = self.fast if fast else self.warm
                world.generator = PlatformGenerator(radius=32)
                world.reset_blocks()
                self.put(world, ORIGIN, 'lava')
                gap = 2 if terrain in ('near_gap', 'flow_gate') else 4
                world.set_block(gap, 63, 0, 0)
                if terrain == 'flow_gate':
                    self.put(world, (1, 64, 0), 'lava', level=4)
                elif terrain == 'blocked':
                    self.put(world, (1, 64, 0), 'stone')
                plan, steam = self.lava.plan(world, ORIGIN)
                mask = sum(1 << face for face in range(2, 6) if offset(ORIGIN, FACES[face]) in plan.changes)
                self.assertEqual(mask, expected)
                self.assertFalse(steam)

    def test_native_delay_only_draws_for_rising_uncovered_nonfalling_lava(self):
        for fast, old, new, above, draw, ticks, calls in NATIVE['delay']:
            with self.subTest(fast=fast, old=old, new=new, covered=above, draw=draw):
                world = self.fast if fast else self.warm
                world.reset_blocks()
                self.put(world, ORIGIN, 'lava', level=old)
                if above:
                    self.put(world, (0, 65, 0), 'lava')
                ctx = _Context(world)
                ctx.put(ORIGIN, self.lava.first+new)
                rising = self.lava.rises(ctx, ORIGIN)
                self.assertEqual(int(rising), calls)
                seconds = self.lava.profile(world)[0] * (4 if rising and draw else 1)
                self.assertEqual(round(seconds*20), ticks)


class LavaScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(block_store_chunks=128))
        self.clock = Clock()
        self.fluid = WaterFlowModule(lava=True, auto_tick=False, clock=self.clock, work_ms=100)
        self.server.install(self.fluid)
        self.normal = self.server.create_instance('normal', PlatformGenerator(radius=32))
        self.fast = self.server.create_instance('fast', PlatformGenerator(radius=32), dimension='minecraft:the_nether')
        self.lava = self.fluid.lava_rules

    async def asyncTearDown(self):
        await self.server.shutdown()
        self.assertFalse(self.fluid._heap or self.fluid._tickets or self.fluid._worker)

    async def step(self, seconds):
        self.clock.advance(seconds)
        return await self.fluid.tick()

    async def settle(self, seconds=1.51):
        for _ in range(100):
            if not self.fluid.pending_count:
                return
            self.assertIsNone(self.fluid.paused_reason)
            await self.step(seconds)
        self.fail('liquid did not settle during the bounded test')

    def row(self, world, length=10):
        return [self.lava.level(world.get_block(x, 64, 0)) for x in range(length)]

    async def test_one_queue_honors_dimension_delays_and_native_reach(self):
        for world in (self.normal, self.fast):
            self.assertTrue(await self.fluid.set_block(world, ORIGIN, self.lava.first))
        self.assertEqual(await self.step(.49), 0)
        self.assertEqual(await self.step(.02), 1)
        self.assertEqual((self.row(self.normal, 2), self.row(self.fast, 2)), ([0, None], [0, 1]))
        await self.settle()
        self.assertEqual(self.row(self.normal, 5), [0, 2, 4, 6, None])
        self.assertEqual(self.row(self.fast), [*range(8), None, None])
        self.assertFalse(self.fluid._tickets)
        self.assertIsNone(self.fluid._worker)
        for world in (self.normal, self.fast):
            self.assertTrue(await self.fluid.set_block(world, ORIGIN, 0))
        await self.settle()
        self.assertEqual(self.row(self.normal), [None]*10)
        self.assertEqual(self.row(self.fast), [None]*10)

    async def test_old_water_deadline_cannot_run_new_lava_early(self):
        await self.fluid.set_block(self.normal, ORIGIN, self.fluid.rules.water.default)
        await self.step(.1)
        await self.fluid.set_block(self.normal, ORIGIN, self.lava.first)
        self.assertEqual(await self.step(.16), 1)
        self.assertEqual(self.row(self.normal, 2), [0, None])
        self.assertEqual(await self.step(1.3), 0)
        self.assertEqual(await self.step(.05), 1)
        self.assertEqual(self.row(self.normal, 2), [0, 2])

    async def test_falling_lava_reacts_with_water_below_then_stays_a_fluid(self):
        world = self.normal
        water = self.fluid.rules.water.default
        world.set_block(0, 64, 0, water, fluid=True)
        await self.fluid.set_block(world, (0, 66, 0), self.lava.first)
        await self.step(1.51)
        self.assertEqual(world.get_block(0, 65, 0), self.lava.first+8)
        self.assertEqual(world.get_block(0, 64, 0), water)
        await self.step(1.51)
        self.assertEqual(world.get_block(0, 64, 0), self.lava.stone)
        self.assertEqual(world.get_block(0, 65, 0), self.lava.first+8)

    async def test_water_spread_mixes_lava_in_the_same_commit(self):
        world = self.normal
        world.set_block(2, 64, 0, self.lava.first, fluid=True)
        await self.fluid.set_block(world, ORIGIN, self.fluid.rules.water.default)
        events = []
        self.server.events.on(FluidFlowEvent, lambda event: events.append(event.changes))
        await self.step(.251)
        self.assertEqual(world.get_block(2, 64, 0), self.lava.obsidian)
        self.assertIn(((2, 64, 0), self.lava.first, self.lava.obsidian), events[0])
        self.assertEqual(world.get_block(1, 64, 0), self.fluid.rules.water.default+1)

    async def test_instance_removal_releases_old_deadlines(self):
        await self.fluid.set_block(self.normal, ORIGIN, self.lava.first)
        await self.fluid.set_block(self.fast, ORIGIN, self.lava.first)
        self.server.remove_instance(self.normal)
        self.assertEqual(self.fluid.pending_count, 1)
        self.assertTrue(all(key[0] is self.fast for key in self.fluid._tickets))
        await self.step(.51)
        self.assertEqual(self.row(self.fast, 2), [0, 1])

    async def test_rising_lava_uses_its_slower_followup_deadline(self):
        world = self.normal
        world.set_block(0, 64, 0, self.lava.first+6, fluid=True)
        world.set_block(-1, 64, 0, self.lava.first, fluid=True)

        class Draw:
            def randrange(self, stop):
                if stop != 4:
                    raise AssertionError(stop)
                return 1

        self.fluid.rng = Draw()
        key = (world, *ORIGIN, 'lava')
        self.fluid._reserve((key,)).commit()
        await self.step(1.51)
        self.assertEqual(self.lava.level(world.get_block(*ORIGIN)), 2)
        deadline, = (deadline for deadline, _, saved in self.fluid._heap if saved == key)
        self.assertAlmostEqual(deadline-self.clock(), 6.)

    async def test_motionless_lava_requires_explicit_opt_in(self):
        server = Server()
        world = server.create_instance('dry', PlatformGenerator())
        fluid = WaterFlowModule(auto_tick=False, clock=self.clock)
        server.install(fluid)
        try:
            self.assertIsNone(fluid.lava_rules)
            self.assertTrue(await fluid.set_block(world, ORIGIN, self.lava.first))
            self.assertFalse(fluid.pending_count)
            self.assertEqual(await fluid.tick(), 0)
            self.assertEqual(world.get_block(1, 64, 0), 0)
        finally:
            await server.shutdown()


class LavaNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        self.world = self.server.create_instance('world', PlatformGenerator(radius=32), game_mode=0)
        self.isolated = self.server.create_instance('isolation', PlatformGenerator(radius=32), game_mode=0)
        self.server.default_instance = self.world
        self.inventory = PlayerInventoryModule(game_modes=(0, 2))
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False)
        self.server.install(self.items)
        self.server.install(SurvivalModule(self.inventory, self.items))
        self.clock = Clock()
        self.fluid = WaterFlowModule(self.items, lava=True, auto_tick=False, clock=self.clock, work_ms=100)
        self.handle = self.server.install(self.fluid)
        self.target, self.neighbor = (0, 64, 1), (1, 64, 1)
        self.water = self.fluid.rules.water.default
        self.world.set_block(*self.neighbor, self.water, fluid=True)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        self.server.events.on(PlayerLoginEvent, self.login)
        self.clients = []
        self.listener = await self.server.start()

    def login(self, event):
        if event.player.username == 'Isolated':
            event.instance = self.isolated

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections or self.server._tasks or self.listener.is_serving())
        self.assertFalse(hasattr(self.server, '_fluid_contacts'))

    async def client(self, name='Builder'):
        client = await RecordingClient.open(self.listener.sockets[0].getsockname()[1])
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client

    async def bucket(self, client, seq):
        await client.send(UseItem.ID, PacketWriter().write_varint(0).write_varint(seq)
                          .write_float(0.).write_float(60.).getvalue())
        await client.barrier()

    def fizz(self, client, start):
        parsed = []
        for name, body in client.packets[start:]:
            if name != 'world_event':
                continue
            r = PacketReader(body)
            parsed.append((r.read_int(), read_position(r), r.read_int(), r.read_bool()))
            self.assertFalse(r.remaining())
        return parsed

    async def test_bucket_atomic_obsidian_fizz_visibility_and_fluid_count(self):
        actor = await self.client()
        observer = await self.client('Observer')
        isolated = await self.client('Isolated')
        player = next(p for p in self.world.players if p.username == 'Builder')
        await self.inventory.set_item(player, 36, self.inventory.item('lava_bucket'))
        marks = {c:len(c.packets) for c in (actor, observer, isolated)}
        await self.bucket(actor, 1)
        await observer.barrier()
        await isolated.barrier()
        lava = self.fluid.lava_rules
        self.assertEqual(self.world.get_block(*self.target), lava.obsidian)
        self.assertEqual(self.inventory.inventories[player].slots[36], self.inventory.item('bucket'))
        for watcher in (actor, observer):
            start = marks[watcher]
            states = []
            for name, body in watcher.packets[start:]:
                if name == 'block_change':
                    reader = PacketReader(body)
                    if read_position(reader) == self.target:
                        states.append(reader.read_varint())
            self.assertEqual(states, [lava.obsidian])
            self.assertEqual(self.fizz(watcher, start), [(1501, self.target, 0, False)])
        self.assertFalse(self.fizz(isolated, marks[isolated]))
        later = await self.client('Later')
        for name, body in later.packets:
            if name == 'map_chunk' and (parsed:=section_biomes(body))[0] == (0, 0):
                self.assertEqual(parsed[1][8][:2], (2, 1))
                break
        else:
            self.fail('the reaction chunk was not sent to the late viewer')

    async def test_bucket_cancel_stale_contact_and_queue_limit_keep_item(self):
        client = await self.client()
        player = next(iter(self.world.players))
        item = self.inventory.item('lava_bucket')
        await self.inventory.set_item(player, 36, item)
        start = len(client.packets)
        off = self.server.events.on(BlockInteractEvent, lambda event: setattr(event, 'cancelled', True))
        await self.bucket(client, 1)
        off()
        self.assertFalse(self.fluid._tickets)
        self.assertEqual(self.inventory.inventories[player].slots[36], item)
        self.assertEqual(self.world.get_block(*self.target), 0)

        async def shift_water(event):
            await asyncio.sleep(0)
            self.world.set_block(*self.neighbor, 0)

        off = self.server.events.on(BlockInteractEvent, shift_water)
        await self.bucket(client, 2)
        off()
        self.assertEqual(self.world.get_block(*self.target), 0)
        self.assertEqual(self.inventory.inventories[player].slots[36], item)
        self.assertFalse(self.fluid._tickets)
        self.world.set_block(*self.neighbor, self.water, fluid=True)
        self.fluid.max_pending = 64
        reserved = self.fluid._reserve((self.world,n,70,10) for n in range(64))
        try:
            await self.bucket(client, 3)
        finally:
            reserved.abort()
        self.assertEqual(self.world.get_block(*self.target), 0)
        self.assertEqual(self.inventory.inventories[player].slots[36], item)
        self.assertFalse(self.fluid._tickets or self.fizz(client, start))

    async def test_flow_replaces_a_flower_with_fizz_and_leaves_no_item(self):
        client = await self.client()
        self.world.set_block(*self.neighbor, 0)
        flower = self.fluid.rules.data.by_name['poppy'].default
        target = (3, 64, 0)
        self.world.set_block(*target, flower)
        lava = self.fluid.lava_rules
        await self.fluid.set_block(self.world, (2, 64, 0), lava.first)
        start = len(client.packets)
        self.clock.advance(1.51)
        await self.fluid.tick()
        await client.barrier()
        self.assertEqual(self.world.get_block(*target), lava.first+2)
        self.assertEqual(self.fizz(client, start), [(1501, target, 0, False)])
        self.assertFalse(self.items._items)
