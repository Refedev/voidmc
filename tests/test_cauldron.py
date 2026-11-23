"""Native 26.1 cauldron transactions and potion contents over the wire."""
import asyncio
import json
from pathlib import Path
import unittest

from mcserver import BlockInteractEvent, CommandEvent, PlatformGenerator, PlayerLoginEvent, Server, ServerConfig
from mcserver.events import BlocksChangedEvent, ItemDropEvent
from mcserver.game_data import game_data
from mcserver.modules.block_rules import BlockInteractionRules, INTERACTION_CONSUMED
from mcserver.modules.creative import CreativeModule
from mcserver.modules.fluids import WaterFlowModule
from mcserver.modules.inventory import PlayerInventory, fill_inventory
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.survival import SurvivalModule
from mcserver.potions import POTION_CONTENTS, canonical_potion_payload, potion_registry
from mcserver.protocol.buffer import PacketReader, PacketWriter, ProtocolError
from mcserver.protocol.packets.gameplay import (ItemStack, PlayerInput, SetCreativeSlot, UseItemOn,
    read_position, read_untrusted_slot, write_position, write_slot)
from test_visibility import RecordingClient
from test_worldgen_tcp import section_biomes


NATIVE = json.loads((Path(__file__).parent / 'data/cauldrons_native.json').read_bytes())
POTION = NATIVE['inputs']['7'][0]
POS = (0, 64, 1)
ABOVE = (0, 65, 1)
NETHER = 'minecraft:the_nether'


def native_slot(name):
    return read_untrusted_slot(PacketReader(bytes.fromhex(NATIVE['codec'][name][3])))


class PotionContentsTests(unittest.TestCase):
    def test_native_trusted_and_untrusted_slot_bytes(self):
        data = game_data()
        for name, (water, payload, trusted, untrusted) in NATIVE['codec'].items():
            with self.subTest(name=name):
                raw = bytes.fromhex(payload)
                self.assertEqual(canonical_potion_payload(raw), raw)
                reader = PacketReader(bytes.fromhex(untrusted))
                item = read_untrusted_slot(reader)
                self.assertFalse(reader.remaining())
                self.assertTrue(data.valid_item(item))
                self.assertIs(item.is_potion('water'), water)
                writer = PacketWriter()
                write_slot(writer, item)
                self.assertEqual(writer.getvalue().hex(), trusted)

    def test_all_registered_base_potions_round_trip_and_keep_components(self):
        names, effects = potion_registry()
        self.assertEqual(names, tuple(NATIVE['potions'][str(index)] for index in range(46)))
        self.assertEqual(effects, NATIVE['effects'])
        for identity, name in enumerate(names):
            with self.subTest(name=name):
                item = ItemStack(POTION).with_potion(name)
                self.assertTrue(item.is_potion(identity))
                self.assertTrue(item.with_count(1).same_item(item))
                self.assertTrue(game_data().valid_item(item))
                self.assertEqual(item.with_potion(None), ItemStack(POTION))
        self.assertFalse(native_slot('water').same_item(native_slot('healing')))
        with self.assertRaises(ValueError):
            ItemStack(POTION).with_potion('unknown')

    def test_canonical_copy_and_invalid_components(self):
        wire, canonical = map(bytes.fromhex, NATIVE['canonical'])
        self.assertNotEqual(wire, canonical)
        self.assertEqual(canonical_potion_payload(wire), canonical)
        self.assertFalse(game_data().valid_item(ItemStack(POTION, 1, ((POTION_CONTENTS, wire),))))
        # Forge the untrusted length prefix with the native hidden-effect body.
        writer = PacketWriter().write_varint(1).write_varint(POTION).write_varint(1).write_varint(0)
        writer.write_varint(POTION_CONTENTS).write_varint(len(wire)).write_bytes(wire)
        self.assertEqual(read_untrusted_slot(PacketReader(writer.getvalue())).components,
                         ((POTION_CONTENTS, canonical),))
        good = bytes.fromhex(NATIVE['codec']['water'][1])
        for payload in (good[:-1], good + b'\0', b'\x01\x7f\0\0\0', b'\0\0\x7f\0',
                        wire[:12], b'\0\0\1\x7f\0\0\0\0\0\0\0'):
            with self.subTest(payload=payload.hex()), self.assertRaises(ProtocolError):
                canonical_potion_payload(payload)


class CauldronRuleTests(unittest.TestCase):
    def test_all_native_exchanges_include_dimension_stack_and_mode_rules(self):
        server = Server()
        worlds = server.create_instance('normal'), server.create_instance('hot', dimension=NETHER)
        rules = BlockInteractionRules()
        basics = [ItemStack(identity, count) for identity, _, count in NATIVE['inputs'].values()][:7]
        items = basics + [native_slot(name) for name in ('water', 'healing', 'tinted', 'added_effect', 'empty', 'no_base')]
        data = rules.basic

        def identity(stack):
            return ('-', 0) if stack is None else (data.item_name(stack.item_id), stack.count)

        for hot, submerged, creative, old, index, outcome, state, hand, count, reward, amount, _, _, sound in NATIVE['cases']:
            with self.subTest(hot=hot, submerged=submerged, creative=creative, state=old, input=index):
                world = worlds[hot]
                world.set_block(*POS, old)
                world.set_block(*ABOVE, rules.water if submerged else 0, fluid=submerged)
                item = items[index]
                plan = rules.interact(world, POS, 0., item=item)
                self.assertFalse(data.fluid(old) or data.fluid(state))
                if outcome == 'consume':
                    self.assertIs(plan, INTERACTION_CONSUMED)
                elif outcome == 'TryEmptyHandInteraction':
                    self.assertIsNone(plan)
                else:
                    self.assertEqual(plan.changes.get(POS, old), state)
                    self.assertEqual(plan.sound, tuple(sound))
                    inventory = PlayerInventory()
                    inventory.slots[45] = item
                    prepared, overflow = fill_inventory(inventory, 45, item, plan.product, creative, data)
                    self.assertIsNone(overflow)
                    self.assertEqual(identity(prepared.slots[45]), (hand, count))
                    products = [stack for stack in prepared.slots[9:45] if stack is not None]
                    self.assertEqual(len(products), int(reward != '-'))
                    self.assertEqual(identity(products[0] if products else None), (reward, amount))
                    if plan.product.item_id == POTION:
                        self.assertEqual(plan.product, native_slot('water'))

    def test_waterlogged_and_flowing_water_block_the_lava_exchange(self):
        world = Server().create_instance('world')
        rules = BlockInteractionRules()
        dry = rules.data.by_name['cauldron'].default
        water = rules.data.by_name['water'].state(level=6)
        slab = rules.data.by_name['oak_slab'].state(waterlogged=True, type='bottom')
        lava = ItemStack(rules.data.items['lava_bucket'])
        world.set_block(*POS, dry)
        for above in (water, slab):
            world.set_block(*ABOVE, above, fluid=True)
            self.assertIs(rules.interact(world, POS, 0., item=lava), INTERACTION_CONSUMED)
        world.set_block(*ABOVE, rules.lava, fluid=True)
        self.assertEqual(rules.interact(world, POS, 0., item=lava).expected[ABOVE], rules.lava)


class CauldronTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        self.cold = self.server.create_instance('normal', PlatformGenerator(radius=64), game_mode=0)
        self.hot = self.server.create_instance('nether', PlatformGenerator(radius=64), game_mode=0, dimension=NETHER)
        self.foreign = self.server.create_instance('isolated', PlatformGenerator(radius=64), game_mode=0, dimension=NETHER)
        self.server.default_instance = self.cold
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False)
        self.server.install(self.items)
        self.survival = SurvivalModule(self.inventory, self.items, auto_tick=False)
        self.server.install(self.survival)
        self.server.install(CreativeModule(inventory=self.inventory))
        self.fluids = WaterFlowModule(self.items, lava=True, auto_tick=False)
        self.server.install(self.fluids)
        self.server.events.on(PlayerLoginEvent, self.login)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        self.listener = await self.server.start()
        self.clients = []

    def login(self, event):
        name = event.player.username
        if name.startswith('Hot'):
            event.instance = self.hot
        elif name == 'Foreign':
            event.instance = self.foreign
        if name == 'Creative':
            event.game_mode = 1

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.server.connections or self.server._tasks or self.listener.is_serving())

    async def client(self, name='Miner'):
        client = await RecordingClient.open(self.listener.sockets[0].getsockname()[1])
        self.clients.append(client)
        await client.configure(name)
        world = self.hot if name.startswith('Hot') else self.foreign if name == 'Foreign' else self.cold
        await client.load(sections=world.encoder.section_count)
        await client.barrier()
        player = next(p for p in world.players if p.username == name)
        return client, player, self.inventory.inventories[player]

    async def use(self, client, sequence=1, hand=0, position=POS):
        mark = len(client.packets)
        writer = PacketWriter().write_varint(hand)
        write_position(writer, position)
        writer.write_varint(1).write_float(.5).write_float(.75).write_float(.5)
        writer.write_bool(False).write_bool(False).write_varint(sequence)
        await client.send(UseItemOn.ID, writer.getvalue())
        await client.until('acknowledge_player_digging', lambda body: PacketReader(body).read_varint() == sequence, mark)
        await client.barrier()
        return client.packets[mark:]

    def sounds(self, packets):
        sounds = []
        for name, body in packets:
            if name != 'sound_effect':
                continue
            reader = PacketReader(body)
            self.assertEqual(reader.read_varint(), 0)
            sounds.append(reader.read_string())
            self.assertFalse(reader.read_bool())
            self.assertEqual(reader.read_varint(), 4)
            self.assertEqual(tuple(reader.read_int() / 8 for _ in range(3)), (.5, 64.5, 1.5))
            self.assertEqual((reader.read_float(), reader.read_float()), (1., 1.))
            reader.read_long()
            self.assertFalse(reader.remaining())
        return sounds

    async def test_nether_bucket_and_bottle_round_trip_with_isolated_sounds(self):
        self.hot.set_block(*POS, 9460)
        actor, player, inv = await self.client('HotBuilder')
        observer, _, _ = await self.client('HotObserver')
        foreign, _, _ = await self.client('Foreign')
        off = len(observer.packets)
        iso = len(foreign.packets)
        await self.inventory.set_item(player, 45, self.inventory.item('water_bucket'))
        first = await self.use(actor, hand=1)
        self.assertEqual(inv.slots[45], self.inventory.item('bucket'))
        self.assertEqual(self.hot.get_block(*POS), 9463)
        self.assertEqual(self.sounds(first), ['minecraft:item.bucket.empty'])
        await observer.barrier()
        await foreign.barrier()
        self.assertEqual(self.sounds(observer.packets[off:]), ['minecraft:item.bucket.empty'])
        self.assertFalse(self.sounds(foreign.packets[iso:]))
        states = []
        for name, body in observer.packets[off:]:
            if name == 'block_change':
                reader = PacketReader(body)
                if read_position(reader) == POS:
                    states.append(reader.read_varint())
        self.assertEqual(states, [9463])
        self.assertFalse(self.fluids.pending_count or self.fluids.reserved_count)

        await self.inventory.set_item(player, 45, self.inventory.item('glass_bottle'))
        await actor.barrier()
        second = await self.use(actor, 2, hand=1)
        self.assertEqual(self.hot.get_block(*POS), 9462)
        self.assertEqual(inv.slots[45], native_slot('water'))
        native_bytes = bytes.fromhex(NATIVE['codec']['water'][2])
        self.assertTrue(any(name == 'window_items' and native_bytes in body for name, body in second))
        self.assertEqual(self.sounds(second), ['minecraft:item.bottle.fill'])
        third = await self.use(actor, 3, hand=1)
        self.assertEqual(inv.slots[45], self.inventory.item('glass_bottle'))
        self.assertEqual(self.hot.get_block(*POS), 9463)
        self.assertEqual(self.sounds(third), ['minecraft:item.bottle.empty'])

        late, _, _ = await self.client('HotLater')
        for name, body in late.packets:
            if name == 'map_chunk' and (chunk := section_biomes(body, self.hot.encoder.section_count))[0] == (0, 0):
                self.assertEqual(chunk[1][4][:2], (1, 0))
                break
        else:
            self.fail('late client did not receive the cauldron chunk')

    async def test_partial_layers_and_repeated_full_fill(self):
        self.cold.set_block(*POS, 9462)
        client, player, inv = await self.client()
        await self.inventory.set_item(player, 36, self.inventory.item('bucket'))
        self.assertFalse(self.sounds(await self.use(client)))
        self.assertEqual((self.cold.get_block(*POS), inv.held), (9462, self.inventory.item('bucket')))
        self.cold.set_block(*POS, 9463)
        self.assertEqual(self.sounds(await self.use(client, 2)), ['minecraft:item.bucket.fill'])
        self.assertEqual((self.cold.get_block(*POS), inv.held), (9460, self.inventory.item('water_bucket')))
        self.cold.set_block(*POS, 9463)
        changes = []
        self.server.events.on(BlocksChangedEvent, changes.append)
        snapshot = self.cold._snapshot(0, 0)[0]
        self.assertEqual(self.sounds(await self.use(client, 3)), ['minecraft:item.bucket.empty'])
        self.assertEqual((self.cold.get_block(*POS), inv.held), (9463, self.inventory.item('bucket')))
        self.assertFalse(changes)
        self.assertIs(self.cold._snapshot(0, 0)[0], snapshot)

    async def test_lava_and_powder_snow_place_replace_and_collect(self):
        self.cold.set_block(*POS, 9460)
        client, player, inv = await self.client()
        sequence = 0
        for item, state, suffix in (('lava_bucket', 9464, '_lava'), ('powder_snow_bucket', 9467, '_powder_snow')):
            await self.inventory.set_item(player, 36, self.inventory.item(item))
            sequence += 1
            self.assertEqual(self.sounds(await self.use(client, sequence)), ['minecraft:item.bucket.empty' + suffix])
            self.assertEqual((self.cold.get_block(*POS), inv.held), (state, self.inventory.item('bucket')))
            sequence += 1
            self.assertEqual(self.sounds(await self.use(client, sequence)), ['minecraft:item.bucket.fill' + suffix])
            self.assertEqual((self.cold.get_block(*POS), inv.held), (9460, self.inventory.item(item)))

    async def test_creative_native_potion_payloads_and_one_product(self):
        self.cold.set_block(*POS, 9460)
        client, _, inv = await self.client('Creative')
        for sequence, name in enumerate(('added_effect', 'tinted', 'tinted', 'tinted', 'tinted'), 1):
            raw = bytes.fromhex(NATIVE['codec'][name][3])
            await client.send(SetCreativeSlot.ID, PacketWriter().write_short(36).write_bytes(raw).getvalue())
            await client.barrier()
            self.assertEqual(inv.held, native_slot(name))
            received = await self.use(client, sequence)
            audible = ['minecraft:item.bottle.empty'] if 2 <= sequence <= 4 else []
            self.assertEqual(self.sounds(received), audible)
            self.assertEqual(self.cold.get_block(*POS), 9460 + min(3, sequence - 1))
            bottles = [item for item in inv.slots if self.inventory.item('glass_bottle').same_item(item)]
            self.assertEqual(sum(item.count for item in bottles), int(sequence >= 2))

    async def test_crouch_and_submerged_guard_do_not_consume_the_hand(self):
        self.cold.set_block(*POS, 9460)
        client, player, inv = await self.client()
        await self.inventory.set_item(player, 36, self.inventory.item('water_bucket'))
        await client.send(PlayerInput.ID, b'\x20')
        await client.barrier()
        self.assertTrue(inv.sneaking)
        self.assertFalse(self.sounds(await self.use(client)))
        self.assertEqual(self.cold.get_block(*POS), 9460)
        self.assertEqual(inv.held, self.inventory.item('water_bucket'))
        await client.send(PlayerInput.ID, b'\0')
        await client.barrier()
        self.cold.set_block(*ABOVE, 86, fluid=True)
        for sequence, item in enumerate(('lava_bucket', 'powder_snow_bucket'), 2):
            await self.inventory.set_item(player, 36, self.inventory.item(item))
            self.assertFalse(self.sounds(await self.use(client, sequence)))
            self.assertEqual((self.cold.get_block(*POS), inv.held), (9460, self.inventory.item(item)))

    async def test_async_plan_cancel_and_water_dependency_leave_inventory_intact(self):
        self.cold.set_block(*POS, 9460)
        client, player, inv = await self.client()
        lava = self.inventory.item('lava_bucket')
        await self.inventory.set_item(player, 36, lava)

        async def add_water(event):
            self.assertEqual(event.action, 'cauldron')
            await asyncio.sleep(0)
            self.cold.set_block(*ABOVE, 86, fluid=True)

        for sequence, callback in enumerate((lambda event: setattr(event, 'cancelled', True), add_water), 1):
            off = self.server.events.on(BlockInteractEvent, callback)
            self.assertFalse(self.sounds(await self.use(client, sequence)))
            off()
            self.assertEqual((self.cold.get_block(*POS), inv.held), (9460, lava))
            self.assertFalse(self.fluids.pending_count or self.fluids.reserved_count)

    async def test_full_inventory_overflow_reserves_the_native_water_stack(self):
        self.cold.set_block(*POS, 9463)
        client, _, inv = await self.client()
        inv.slots[9:45] = [self.inventory.item('stone', 64)] * 36
        inv.slots[36] = self.inventory.item('glass_bottle', 16)
        inv.bump()

        def veto(event):
            self.assertEqual((event.reason, event.stacks), ('cauldron_overflow', (native_slot('water'),)))
            event.cancelled = True

        off = self.server.events.on(ItemDropEvent, veto)
        self.assertFalse(self.sounds(await self.use(client)))
        off()
        self.assertEqual((self.cold.get_block(*POS), inv.held.count), (9463, 16))
        self.assertFalse(self.items.items)
        self.assertEqual(self.sounds(await self.use(client, 2)), ['minecraft:item.bottle.fill'])
        self.assertEqual((self.cold.get_block(*POS), inv.held.count), (9462, 15))
        self.assertEqual(tuple(entity.stack for entity in self.items.items), (native_slot('water'),))
