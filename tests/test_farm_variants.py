import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from mcserver import AnimalBreedEvent, PlayerSpawnEntityEvent, Server
from mcserver.connection import Connection
from mcserver.interaction_data import interaction_data
from mcserver.modules.animal_products import AnimalProductsModule
from mcserver.modules.entity_commands import EntityCommandsModule
from mcserver.modules.farm_variants import FarmVariantsModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.passive_spawning import PassiveSpawningModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.entities import EntityMetadata
from mcserver.protocol.packets.play import ChatCommand
from mcserver.world.farm_variants import farm_variant_data
import test_entities as entity_fixtures
import test_farm_animals as farm_fixtures
import test_passive as passive_fixtures
import test_spawn_eggs as egg_fixtures


NATIVE = json.loads((Path(__file__).parent/'data/farm_variants_native.json').read_bytes())


class ParentDraw:
    def __init__(self, first):
        self.first = first
        self.calls = 0

    def randrange(self, stop):
        if stop != 2:
            raise AssertionError(stop)
        self.calls += 1
        return int(self.first)


def metadata(client, entity):
    frames = []
    for name, body in client.packets:
        if name != 'entity_metadata':
            continue
        reader = PacketReader(body)
        if reader.read_varint() != entity.entity_id:
            continue
        entries = {}
        while (key := reader.read_ubyte()) != 255:
            serializer = reader.read_varint()
            if serializer == 0:
                value = reader.read_ubyte()
            elif serializer == 3:
                value = reader.read_float()
            elif serializer == 8:
                value = reader.read_bool()
            elif serializer in (20, 23, 28, 30):
                value = reader.read_varint()
            else:
                raise AssertionError((key, serializer))
            entries[key] = serializer, value
        if reader.remaining():
            raise AssertionError('unexpected metadata tail')
        frames.append(entries)
    return frames


class NativeFarmVariantTests(unittest.TestCase):
    def test_all_native_fields_match_codec_and_configuration_order(self):
        data = farm_variant_data()
        registries = Server().registries
        self.assertEqual(len(NATIVE['wire']), 9)
        for kind, name, index, binary in NATIVE['wire']:
            with self.subTest(kind=kind, name=name):
                key, serializer, registry = data.fields[kind]
                self.assertEqual(registries.index_of(registry, 'minecraft:'+name), index)
                writer = PacketWriter()
                EntityMetadata(300, ((key, serializer, index),)).write(writer)
                self.assertEqual(writer.getvalue().hex(), 'ac02'+binary+'ff')
        for value in (-1, 0x80000000, True, 1.0):
            with self.assertRaises(ValueError):
                EntityMetadata(300, ((19, 28, value),)).write(PacketWriter())

    def test_native_dye_mixing_and_fallback_draws(self):
        data = farm_variant_data()
        self.assertEqual(len(NATIVE['mix']), 512)
        self.assertEqual(len(data.mix), 256)
        for first, second, choose_first, color, calls in NATIVE['mix']:
            with self.subTest(first=first, second=second, choose_first=choose_first):
                rng = ParentDraw(choose_first)
                self.assertEqual(data.offspring_color(first, second, rng), color)
                self.assertEqual(rng.calls, calls)


class FarmVariantStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await entity_fixtures.EntityStoreTests.asyncSetUp(self)
        self.variants = FarmVariantsModule(self.module)
        self.variant_handle = self.server.install(self.variants)

    asyncTearDown = entity_fixtures.EntityStoreTests.asyncTearDown
    player = entity_fixtures.EntityStoreTests.player
    create = entity_fixtures.EntityStoreTests.create

    async def test_all_native_default_and_inherited_models(self):
        for kind, expected in NATIVE['defaults'].items():
            entity = self.create(kind=kind)
            self.assertEqual(self.variants.variant(entity), expected)
            self.assertFalse(self.variants._states)
            await self.module.remove(entity)
        self.assertEqual(len(NATIVE['inheritance']), 54)
        for kind, left, right, choose_left, expected in NATIVE['inheritance']:
            with self.subTest(kind=kind, left=left, right=right, choose_left=choose_left):
                first, second = self.create(kind=kind), self.create(kind=kind)
                await self.variants.set_variant(first, left)
                await self.variants.set_variant(second, right)
                child = self.create(kind=kind, baby=True)
                rng = self.variants.rng = ParentDraw(choose_left)
                self.variants.initialize(child, first, second)
                self.assertEqual(self.variants.variant(child), expected)
                self.assertEqual(rng.calls, 1)
                await self.module.clear(self.world)
                self.assertFalse(self.variants._states)

    async def test_default_budget_and_removal_need_no_worker(self):
        current_tasks = set(asyncio.all_tasks())
        animal = self.module.create(self.other, 'cow', (0.5, 64., .5))
        self.assertFalse(await self.variants.set_variant(animal, 'temperate'))
        self.assertFalse(self.variants._states)
        self.variants.max_changed = 0
        with self.assertRaises(MemoryError):
            await self.variants.set_variant(animal, 'warm')
        self.variants.max_changed = 1
        self.assertTrue(await self.variants.set_variant(animal, 'minecraft:warm'))
        self.server.remove_instance(self.other)
        self.assertFalse(self.variants._states)
        self.assertFalse(await self.variants.set_variant(animal, 'cold'))
        await self.handle.aclose()
        self.assertTrue(self.variant_handle._closed)
        self.assertFalse(hasattr(self.module, '_farm_variants'))
        self.assertFalse(hasattr(self.server, '_instance_removal_observers'))
        self.assertEqual(current_tasks, set(asyncio.all_tasks()))

    async def test_all_native_climate_selections_use_the_entities_biome(self):
        biomes = {'cold': 'taiga', 'temperate': 'plains', 'warm': 'savanna'}
        self.assertEqual(len(NATIVE['climates']), 9)
        for kind, climate, expected in NATIVE['climates']:
            with self.subTest(kind=kind, climate=climate):
                self.world.set_biome(2, 64, 0, self.world.encoder.biome_ids['minecraft:'+biomes[climate]])
                entity = self.create(kind=kind)
                self.variants.initialize(entity)
                self.assertEqual(self.variants.variant(entity), expected)
                await self.module.remove(entity)

    async def test_unload_during_metadata_send_releases_viewer_lock(self):
        entity = self.create(kind='cow')
        viewer = await self.player()
        original = Connection.send

        async def close(connection, packet):
            if connection is viewer.connection and isinstance(packet, EntityMetadata):
                await self.variant_handle.aclose()
            else:
                await original(connection, packet)

        with patch.object(Connection, 'send', close):
            await asyncio.wait_for(self.variants.set_variant(entity, 'warm'), 1.)
        self.assertTrue(viewer.connection.closing)
        self.assertTrue(self.module.contains(entity))
        self.assertFalse(self.module._viewers or self.variants._states or self.module._sending)


class FarmVariantTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await farm_fixtures.FarmTCPTests.asyncSetUp(self)
        self.products = AnimalProductsModule(self.inventory, self.entities)
        self.server.install(self.products)
        self.variants = FarmVariantsModule(self.entities)
        self.variant_handle = self.server.install(self.variants)

    asyncTearDown = farm_fixtures.FarmTCPTests.asyncTearDown
    client = farm_fixtures.FarmTCPTests.client
    player = farm_fixtures.FarmTCPTests.player
    click = farm_fixtures.FarmTCPTests.click
    animal = farm_fixtures.FarmTCPTests.animal
    food = farm_fixtures.FarmTCPTests.food
    advance = farm_fixtures.FarmTCPTests.advance
    equip = egg_fixtures.SpawnEggTCPTests.equip
    use_on = egg_fixtures.SpawnEggTCPTests.use_on

    def biome(self, x, z, name):
        self.world.set_biome(x, 64, z, self.world.encoder.biome_ids['minecraft:'+name])

    def check_model(self, frames, kind, variant):
        wire = next(bytes.fromhex(binary) for species, name, _, binary in NATIVE['wire']
                    if kind == species and variant == name)
        key, serializer, value = wire
        self.assertEqual(frames[key], (serializer, value))

    def check_wool(self, frame, value):
        self.assertEqual(frame[self.products.data['wool_key']], (0, value))

    async def test_ground_eggs_select_biome_in_first_and_late_frames(self):
        rows = (('pig', 'taiga', 'cold', -2, 0),
                ('cow', 'plains', 'temperate', 2, 0),
                ('chicken', 'savanna', 'warm', 0, -2))
        for _, biome, _, x, z in rows:
            self.biome(x, z, biome)
        client = await self.client()
        for kind, _, variant, x, z in rows:
            with self.subTest(kind=kind):
                await self.food(client, kind+'_spawn_egg', 3)
                await self.use_on(client, (x, 63, z))
                entity = self.entities.entities[-1]
                self.assertEqual(entity.kind.name, kind)
                self.assertEqual(self.variants.variant(entity), variant)
                self.assertEqual(self.inventory.inventories[self.player(client)].held.count, 2)
                self.check_model(metadata(client, entity)[0], kind, variant)
        observer = await self.client('Beta')
        for entity, (kind, _, variant, _, _) in zip(self.entities.entities, rows, strict=True):
            self.check_model(metadata(observer, entity)[0], kind, variant)
        self.assertEqual(len(self.variants._states), 2)

    async def test_natural_spawn_uses_cold_metadata_before_first_view(self):
        self.world.generator.state = interaction_data().by_name['grass_block'].default
        self.biome(30, 0, 'taiga')
        lighting = LightingModule(self.world)
        self.server.install(lighting)
        spawner = PassiveSpawningModule(self.entities, lighting, self.world, auto_tick=False,
                                       random_source=passive_fixtures.Draws([12]))
        self.server.install(spawner)
        client = await self.client()
        pig = await spawner.try_spawn(self.player(client), (30, 64, 0))
        self.assertIsNotNone(pig)
        await client.barrier()
        self.assertEqual((pig.kind.name, self.variants.variant(pig)), ('pig', 'cold'))
        self.check_model(metadata(client, pig)[0], 'pig', 'cold')

    async def test_spawn_command_and_matching_egg_keep_parent_model(self):
        self.biome(0, 3, 'savanna')
        self.server.install(EntityCommandsModule(self.entities))
        client, player = await self.equip(egg='pig')
        start = len(client.packets)
        await client.send(ChatCommand.ID, PacketWriter().write_string('spawn pig').getvalue())
        await client.until('system_chat', lambda body: b'pig spawned.' in body, start)
        parent, = self.entities.entities
        self.check_model(metadata(client, parent)[0], 'pig', 'warm')
        self.biome(0, 3, 'taiga')
        await self.click(client, parent.entity_id)
        self.assertEqual(len(self.entities.entities), 2)
        child = self.entities.entities[-1]
        first_frame = metadata(client, child)[0]
        self.check_model(first_frame, 'pig', 'warm')
        self.assertEqual(first_frame[child.kind.baby_key], (8, True))
        self.assertEqual(self.inventory.inventories[player].held.count, 2)

    async def test_ground_sheep_and_same_species_egg_keep_color_only(self):
        self.biome(2, 0, 'savanna')
        self.variants.rng = passive_fixtures.Draws([18, 0])
        client, player = await self.equip(egg='sheep')
        await self.use_on(client)
        parent, = self.entities.entities
        self.assertEqual(self.products.color(parent), 'brown')
        self.check_wool(metadata(client, parent)[0], 12)
        await self.products.set_sheared(parent, True)
        await self.click(client, parent.entity_id)
        self.assertEqual(len(self.entities.entities), 2)
        child = self.entities.entities[-1]
        self.assertTrue(child.baby)
        self.assertFalse(self.products.is_sheared(child))
        self.check_wool(metadata(client, child)[0], 12)
        self.assertEqual(self.inventory.inventories[player].held.count, 1)

    async def test_breeding_selects_parent_model_and_native_wool_mix(self):
        client = await self.client()
        for kind, food in (('pig', 'carrot'), ('sheep', 'wheat')):
            with self.subTest(kind=kind):
                await self.food(client, food)
                first = await self.animal(kind)
                second = await self.animal(kind, position=(4.5, 64., .5))
                if kind == 'pig':
                    await self.variants.set_variant(first, 'cold')
                    await self.variants.set_variant(second, 'warm')
                else:
                    await self.products.set_color(first, 'red')
                    await self.products.set_sheared(first, True)
                rng = self.variants.rng = ParentDraw(False)
                pairs = []
                stop = self.server.events.on(AnimalBreedEvent, lambda e: pairs.append((e.first, e.second)))
                await self.click(client, first.entity_id)
                await self.click(client, second.entity_id)
                await self.advance(61)
                stop()
                await client.barrier()
                child, = (e for e in self.entities.entities if e.baby)
                (_, chosen), = pairs
                if kind == 'pig':
                    self.check_model(metadata(client, child)[0], kind, self.variants.variant(chosen))
                    self.assertEqual(rng.calls, 1)
                else:
                    self.assertEqual(self.products.color(child), 'pink')
                    self.assertFalse(self.products.is_sheared(child))
                    self.check_wool(metadata(client, child)[0], 6)
                    self.assertEqual(rng.calls, 0)
                await self.entities.clear(self.world)

    async def test_rejected_offspring_does_not_consume_egg_or_retain_child(self):
        client, player = await self.equip(egg='cow')
        parent = await self.animal('cow')
        await self.variants.set_variant(parent, 'warm')
        self.variants.max_changed = 1
        await self.click(client, parent.entity_id)
        self.assertEqual(self.entities.entities, (parent,))
        self.assertEqual(self.inventory.inventories[player].held.count, 3)
        self.assertFalse(self.age.queue.slots)
        self.assertEqual(len(self.variants._states), 1)

        async def change_parent(event):
            await self.variants.set_variant(event.parent, 'cold')

        self.variants.max_changed = 3
        self.server.events.on(PlayerSpawnEntityEvent, change_parent)
        await self.click(client, parent.entity_id)
        self.assertEqual(self.entities.entities, (parent,))
        self.assertEqual(self.inventory.inventories[player].held.count, 3)
        self.assertEqual(self.variants.variant(parent), 'cold')
        self.assertFalse(self.age.queue.slots or self.eggs._pending)

    async def test_live_reset_and_unload_reset_current_observer_to_default(self):
        client = await self.client()
        cow = await self.animal('cow')
        self.assertTrue(await self.variants.set_variant(cow, 'cold'))
        self.assertTrue(await self.variants.set_variant(cow, 'temperate'))
        self.assertFalse(self.variants._states)
        self.assertTrue(await self.variants.set_variant(cow, 'warm'))
        observer = await self.client('Beta')
        self.check_model(metadata(observer, cow)[0], 'cow', 'warm')
        await self.variant_handle.aclose()
        for receiver in (client, observer):
            await receiver.barrier()
            self.check_model(metadata(receiver, cow)[-1], 'cow', 'temperate')
        self.assertTrue(self.entities.contains(cow))
        self.assertFalse(self.variants._states)
        self.assertFalse(await self.variants.set_variant(cow, 'cold'))
