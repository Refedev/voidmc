"""Native 26.1 bucket targets and effects through the public interaction path."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import unittest

from mcserver import BlockInteractEvent, CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.events import BlocksChangedEvent
from mcserver.modules.block_rules import BlockInteractionRules, _Context
from mcserver.modules.creative import CreativeModule
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.survival import SurvivalModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import UseItem, read_untrusted_slot
from mcserver.world.bucket import bucket_data, water_evaporates
from mcserver.world.item_outline import boxes as outline_boxes
from test_visibility import RecordingClient


NATIVE = json.loads((Path(__file__).parent / 'data/buckets_native.json').read_bytes())
NETHER = 'minecraft:the_nether'
DIRECT = (-3, 66, 9)
TARGET = (0, 64, 1)


class BucketRuleTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.cold = self.server.create_instance('normal')
        self.hot = self.server.create_instance('hot', dimension=NETHER)
        self.rules = BlockInteractionRules()

    def put(self, instance, pos, state):
        instance.set_block(*pos, state, fluid=self.rules.basic.fluid(state))

    def test_static_target_data_and_native_dimensions(self):
        data = bucket_data()
        flags = Counter(data.flags(state) for state in range(NATIVE['states']))
        water_counts = [sum(count for flag, count in flags.items() if flag & 3 == key) for key in range(4)]
        self.assertEqual(NATIVE['tallies'], water_counts + [
            sum(count for flag, count in flags.items() if flag & 4),
            sum(count for flag, count in flags.items() if flag & 8)])
        self.assertEqual(len(data.targets), 14937)
        self.assertEqual(len(data.water_overrides), 84)
        for dimension, hot in NATIVE['dimensions'].items():
            with self.subTest(dimension=dimension):
                instance = self.server.create_instance(dimension.split(':')[1], dimension=dimension)
                self.assertIs(water_evaporates(instance), hot)

    def test_direct_states_and_sound_profiles_match_native(self):
        data = bucket_data()
        for hot, kind, before, fallback, accepted, after, above, writes, ticks, events, particles, particle, *audio in NATIVE['cases']:
            if fallback:
                continue
            with self.subTest(hot=hot, kind=kind, before=before):
                world = self.hot if hot else self.cold
                self.put(world, DIRECT, before)
                plan = self.rules._empty_fluid_bucket(_Context(world), DIRECT, DIRECT, kind == 'water', False)
                self.assertEqual(plan is not None, accepted)
                if not accepted:
                    continue
                self.assertEqual(plan.changes.get(DIRECT, before), after)
                self.assertEqual(plan.intent, (DIRECT,))
                self.assertEqual([list(data.sounds[cue]) for cue in plan.sounds],
                                 [[*sound[:3], sound[4]] for sound in audio[0]])
                if hot and kind == 'water':
                    self.assertEqual((plan.cause, plan.changes), ('bucket_evaporate', {}))
                    self.assertEqual((writes, ticks, events, particles, particle), (0, 0, 0, 8, 'minecraft:large_smoke'))

    def test_container_fallback_and_crouching_keep_the_correct_target(self):
        block = self.rules.data.by_name['oak_slab']
        clicked, adjacent = (2, 65, 2), (2, 65, 1)
        item = self.rules.data.items['water_bucket']
        origin = (2.5, 65.27, .5)
        for instance in (self.cold, self.hot):
            for kind, sneaking, target in (('bottom', False, clicked), ('bottom', True, adjacent),
                                           ('double', False, adjacent)):
                with self.subTest(instance=instance.name, kind=kind, sneaking=sneaking):
                    dry = block.state(type=kind, waterlogged=False)
                    self.put(instance, clicked, dry)
                    plan = self.rules.bucket(instance, origin, 0., 0., item, 4.5, lambda *_: True, sneaking=sneaking)
                    self.assertEqual(plan.intent, (target,))
                    if instance is self.hot:
                        self.assertFalse(plan.changes)
                    else:
                        after = block.state(dry, waterlogged=True) if target==clicked else self.rules.water
                        self.assertEqual(plan.changes, {target: after})
            self.put(instance, adjacent, self.rules.data.by_name['stone'].default)
            self.assertIsNone(self.rules._empty_fluid_bucket(_Context(instance), clicked, adjacent, True, False))

    def test_native_fence_rays(self):
        fence = self.rules.data.by_name['oak_fence'].default
        self.put(self.cold, (2, 64, 2), fence)
        for height, target, face in NATIVE['rays']:
            self.put(self.cold, (2, int(height), 3), self.rules.water)
            hit = self.rules._ray(_Context(self.cold), (2.5, height, .5), (0., 0., 1.), 6., True,
                                  lambda *_: True, outline=outline_boxes)
            self.assertEqual((hit[1], hit[2]), (tuple(target), 2))
            self.assertEqual(face, 'north')

    def test_unconfirmed_hit_cannot_evaporate(self):
        self.put(self.hot, (16, 65, 1), self.rules.data.by_name['stone'].default)
        args = (self.hot, (15.5, 65.62, 1.5), -90., 0., self.rules.data.items['water_bucket'], 4.5)
        self.assertIsNotNone(self.rules.bucket(*args, lambda *_: True))
        self.assertIsNone(self.rules.bucket(*args, lambda x, z: x == 0 and z == 0))


class BucketTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        self.hot = self.server.create_instance('hot', PlatformGenerator(radius=64), game_mode=0, dimension=NETHER)
        self.foreign = self.server.create_instance('foreign', PlatformGenerator(radius=64), game_mode=0, dimension=NETHER)
        self.cold = self.server.create_instance('cold', PlatformGenerator(radius=64), game_mode=0)
        self.server.default_instance = self.hot
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        items = ItemEntitiesModule(self.inventory, auto_tick=False)
        self.server.install(items)
        self.survival = SurvivalModule(self.inventory, items, auto_tick=False)
        self.server.install(self.survival)
        self.server.install(CreativeModule(inventory=self.inventory))
        self.fluids = WaterFlowModule(items, lava=True, auto_tick=False)
        self.fluid_handle = self.server.install(self.fluids)
        self.server.events.on(PlayerLoginEvent, self.login)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        self.listener = await self.server.start()
        self.clients = []

    def login(self, event):
        name = event.player.username
        if name in ('Builder', 'Watcher'):
            event.instance = self.cold
        elif name == 'Foreign':
            event.instance = self.foreign
        elif name == 'Far':
            event.spawn = (49.5, 64., .5)
        elif name == 'Creative':
            event.game_mode = 1

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections or self.server._tasks or self.listener.is_serving())

    async def client(self, name):
        client = await RecordingClient.open(self.listener.sockets[0].getsockname()[1])
        self.clients.append(client)
        await client.configure(name)
        world = self.cold if name in ('Builder', 'Watcher') else self.hot
        await client.load(sections=world.encoder.height // 16)
        await client.barrier()
        player = next(p for world in (self.cold, self.hot, self.foreign) for p in world.players if p.username == name)
        return client, player

    async def use(self, client, sequence=1, hand=0):
        offset = len(client.packets)
        writer = PacketWriter().write_varint(hand).write_varint(sequence).write_float(0.).write_float(60.)
        await client.send(UseItem.ID, writer.getvalue())
        await client.until('acknowledge_player_digging', lambda body: PacketReader(body).read_varint() == sequence, offset)
        await client.barrier()
        return client.packets[offset:]

    def sounds(self, packets):
        result = []
        for name, body in packets:
            if name != 'sound_effect':
                continue
            reader = PacketReader(body)
            self.assertEqual(reader.read_varint(), 0)
            sound = reader.read_string()
            self.assertFalse(reader.read_bool())
            category = reader.read_varint()
            pos = tuple(reader.read_int() / 8 for _ in range(3))
            volume, pitch = reader.read_float(), reader.read_float()
            reader.read_long()
            self.assertFalse(reader.remaining())
            self.assertEqual((category, pos), (4, (.5, 64.5, 1.5)))
            result.append((sound, volume, pitch))
        return result

    async def test_survival_evaporation_keeps_chunk_and_sends_offhand_and_peer_sound(self):
        actor, player = await self.client('Survivor')
        near, _ = await self.client('Nearby')
        far, _ = await self.client('Far')
        foreign, _ = await self.client('Foreign')
        await self.inventory.set_item(player, 45, self.inventory.item('water_bucket'))
        await actor.barrier()
        snapshots = {c: len(c.packets) for c in (near, far, foreign)}
        original = self.hot._snapshot(0, 0)[0]
        events, changes = [], []
        self.server.events.on(BlockInteractEvent, events.append)
        self.server.events.on(BlocksChangedEvent, changes.append)
        received = await self.use(actor, hand=1)
        self.assertEqual([(e.action, e.position, e.changes) for e in events], [('bucket_evaporate', TARGET, ())])
        self.assertFalse(changes or self.hot.modified_chunk_count or self.fluids.pending_count or self.fluids.reserved_count)
        self.assertIs(self.hot._snapshot(0, 0)[0], original)
        self.assertIsNone(self.fluids._worker)
        self.assertEqual(self.inventory.inventories[player].slots[45], self.inventory.item('bucket'))
        body, = (body for name, body in received if name == 'window_items')
        reader = PacketReader(body)
        self.assertEqual(reader.read_varint(), 0)
        reader.read_varint()
        slots = [read_untrusted_slot(reader) for _ in range(reader.read_varint())]
        self.assertEqual(slots[45], self.inventory.item('bucket'))
        self.assertFalse(self.sounds(received))
        self.assertNotIn('world_particles', [name for name, _ in received])
        await near.barrier()
        await far.barrier()
        await foreign.barrier()
        (sound, volume, pitch), = self.sounds(near.packets[snapshots[near]:])
        self.assertEqual((sound, volume), ('minecraft:block.fire.extinguish', .5))
        self.assertTrue(1.8 <= pitch <= 3.4)
        self.assertFalse(self.sounds(far.packets[snapshots[far]:]) or self.sounds(foreign.packets[snapshots[foreign]:]))

    async def test_creative_evaporation_works_without_a_fluid_worker(self):
        await self.fluid_handle.aclose()
        actor, player = await self.client('Creative')
        observer, _ = await self.client('Nearby')
        item = self.inventory.item('water_bucket')
        await self.inventory.set_item(player, 36, item)
        await actor.barrier()
        offset = len(observer.packets)
        self.assertFalse(self.sounds(await self.use(actor)))
        self.assertFalse(self.sounds(await self.use(actor, 2)))
        self.assertEqual(self.inventory.inventories[player].held, item)
        self.assertEqual(self.hot.get_block(*TARGET), 0)
        await observer.barrier()
        self.assertEqual([sound for sound, *_ in self.sounds(observer.packets[offset:])],
                         ['minecraft:block.fire.extinguish'] * 2)

    async def test_cancelled_and_stale_evaporations_keep_the_bucket(self):
        actor, player = await self.client('Survivor')
        observer, _ = await self.client('Nearby')
        item = self.inventory.item('water_bucket')
        await self.inventory.set_item(player, 36, item)
        offset = len(observer.packets)
        inv = self.inventory.inventories[player]

        async def stale_target(event):
            await asyncio.sleep(0)
            self.hot.set_block(*event.position, 1)

        async def stale_pose(event):
            await asyncio.sleep(0)
            inv.sneaking = True

        for number, callback in enumerate((lambda event: setattr(event, 'cancelled', True),
                                           stale_target, lambda event: setattr(event, 'position', (0, 64, 0)),
                                           stale_pose), 1):
            with self.subTest(case=number):
                off = self.server.events.on(BlockInteractEvent, callback)
                await self.use(actor, number)
                off()
                self.assertEqual(inv.held, item)
                self.assertFalse(self.fluids.pending_count or self.fluids.reserved_count)
                if number == 2:
                    self.assertEqual(self.hot.get_block(*TARGET), 1)
                    self.hot.set_block(*TARGET, 0)
        await observer.barrier()
        self.assertFalse(self.sounds(observer.packets[offset:]))

    async def test_lava_bucket_still_places_in_the_nether(self):
        actor, player = await self.client('Survivor')
        observer, _ = await self.client('Nearby')
        await self.inventory.set_item(player, 36, self.inventory.item('lava_bucket'))
        offset = len(observer.packets)
        await self.use(actor)
        await observer.barrier()
        self.assertEqual(self.hot.get_block(*TARGET), self.fluids.lava_rules.first)
        self.assertEqual(self.inventory.inventories[player].held, self.inventory.item('bucket'))
        self.assertGreater(self.fluids.pending_count, 0)
        self.assertEqual(self.sounds(observer.packets[offset:]), [('minecraft:item.bucket.empty_lava', 1., 1.)])

    async def test_overworld_lit_campfire_waterlogs_and_sends_both_native_sounds(self):
        block = self.survival.rules.data.by_name['campfire']
        self.cold.set_block(*TARGET, block.state(lit=True, waterlogged=False))
        actor, player = await self.client('Builder')
        observer, _ = await self.client('Watcher')
        await self.inventory.set_item(player, 36, self.inventory.item('water_bucket'))
        offset = len(observer.packets)
        received = await self.use(actor)
        await observer.barrier()
        final = self.cold.get_block(*TARGET)
        self.assertEqual(block.properties(final), block.properties(block.state(lit=False, waterlogged=True)))
        self.assertEqual(self.inventory.inventories[player].held, self.inventory.item('bucket'))
        douse = ('minecraft:entity.generic.extinguish_fire', 1., 1.)
        self.assertEqual(self.sounds(received), [douse])
        self.assertEqual(self.sounds(observer.packets[offset:]), [douse, ('minecraft:item.bucket.empty', 1., 1.)])

    async def test_nether_campfire_remains_lit_when_water_evaporates(self):
        block = self.survival.rules.data.by_name['campfire']
        original = block.state(lit=True, waterlogged=False)
        self.hot.set_block(*TARGET, original)
        actor, player = await self.client('Survivor')
        observer, _ = await self.client('Nearby')
        await self.inventory.set_item(player, 36, self.inventory.item('water_bucket'))
        offset = len(observer.packets)
        received = await self.use(actor)
        await observer.barrier()
        self.assertEqual(self.hot.get_block(*TARGET), original)
        self.assertEqual(self.inventory.inventories[player].held, self.inventory.item('bucket'))
        self.assertFalse(self.sounds(received))
        self.assertEqual([sound for sound, *_ in self.sounds(observer.packets[offset:])],
                         ['minecraft:block.fire.extinguish'])

    async def test_waterlogged_target_accepts_without_changing_or_invalidating(self):
        block = self.survival.rules.data.by_name['oak_slab']
        wet = block.state(type='bottom', waterlogged=True)
        self.cold.set_block(*TARGET, wet, fluid=True)
        actor, player = await self.client('Builder')
        watcher, _ = await self.client('Watcher')
        await self.inventory.set_item(player, 36, self.inventory.item('water_bucket'))
        offset = len(watcher.packets)
        before = self.cold._snapshot(0, 0)[0]
        changes = []
        self.server.events.on(BlocksChangedEvent, changes.append)
        await self.use(actor)
        await watcher.barrier()
        self.assertEqual(self.cold.get_block(*TARGET), wet)
        self.assertEqual(self.inventory.inventories[player].held, self.inventory.item('bucket'))
        self.assertFalse(changes or self.fluids.pending_count)
        self.assertIs(self.cold._snapshot(0, 0)[0], before)
        self.assertEqual(self.sounds(watcher.packets[offset:]), [('minecraft:item.bucket.empty', 1., 1.)])
