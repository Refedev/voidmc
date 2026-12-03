import asyncio
from pathlib import Path
import tempfile
import unittest

from test_framework import Client

from mcserver import (
    ChunkBlocks,
    PersistenceModule,
    Server,
    ServerConfig,
    VanillaPreset,
    decode_chunk_blocks,
    decode_item_stack,
    encode_chunk_blocks,
    encode_item_stack,
)
from mcserver.game_data import game_data
from mcserver.interaction_data import interaction_data
from mcserver.protocol.packets.gameplay import ItemStack, SetHotbar
from mcserver.world.biomes import BiomeSection


class CodecTests(unittest.TestCase):
    def test_chunk_blocks_codec_round_trip_and_corruption(self):
        chunk = ChunkBlocks(-64, 384)
        # Uniform section + multi-bit sections (1, 2, 4, 8 bits) + fluids
        chunk.fill_section(0, 1)
        for i in range(25):
            chunk.set_block(i % 16, 0, i // 16, i + 1, fluid=(i % 3 == 0))
        chunk.set_block(4, 64, 4, 12, fluid=True)

        chunk.set_biomes(BiomeSection(5))
        cells = [5 if idx < 32 else 9 for idx in range(64)]
        chunk.set_biomes(BiomeSection(cells), section=4)

        raw = encode_chunk_blocks(chunk)
        restored = decode_chunk_blocks(raw)

        self.assertEqual((restored.min_y, restored.height), (-64, 384))
        self.assertEqual(restored.get_block(0, -64, 0), 1)
        for i in range(25):
            self.assertEqual(restored.get_block(i % 16, 0, i // 16), i + 1)
        self.assertEqual(restored.get_block(4, 64, 4), 12)
        # Verify fluid flag preserved
        si, idx = restored._position(4, 64, 4)
        self.assertEqual(restored._sections[si].value(idx), (12 << 1) | 1)
        self.assertEqual(restored.get_biome(0, -64, 0), 5)
        self.assertEqual(restored.get_biome(0, 8, 0), 9)

        with self.assertRaises(ValueError):
            decode_chunk_blocks(b"BAD!" + raw[4:])
        with self.assertRaises(ValueError):
            decode_chunk_blocks(raw[:-4])

    def test_item_stack_codec_round_trip(self):
        data = game_data()
        pick = ItemStack(data.item_id("diamond_pickaxe"), 1).with_damage(42).with_enchantments({"efficiency": 3})
        potion = ItemStack(data.item_id("potion"), 1).with_potion("water_breathing")
        chest_item = ItemStack(data.item_id("chest"), 4).with_block_state({"facing": "north"})
        for item in (None, pick, potion, chest_item):
            encoded = encode_item_stack(item)
            decoded = decode_item_stack(encoded, data=data)
            self.assertEqual(decoded, item)
        self.assertIsNone(decode_item_stack({"id": 99999999, "count": 1}, data=data))


class PersistenceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_server_restart_preserves_world_block_entities_and_player(self):
        idata = interaction_data()
        gdata = game_data()
        with tempfile.TemporaryDirectory() as tmp:
            # --- Server 1 ---
            s1 = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=4))
            r1 = VanillaPreset.survival(
                type="platform",
                save_dir=tmp,
                autosave_seconds=0,
                time=14000,
                real_time=False,
            ).install(s1, create_demo_zombie=False, build_demo_portals=False)
            await r1.prepare()
            listener1 = await s1.start()
            port1 = listener1.sockets[0].getsockname()[1]

            lobby1 = r1.lobby
            stone = idata.by_name["stone"].default
            chest_state = idata.by_name["chest"].default
            hopper_state = idata.by_name["hopper"].default
            furnace_state = idata.by_name["furnace"].default
            sign_state = idata.by_name["oak_sign"].default

            lobby1.set_block(2, 64, 2, stone)
            lobby1.set_block(3, 64, 2, chest_state)
            lobby1.set_block(4, 64, 2, hopper_state)
            lobby1.set_block(5, 64, 2, furnace_state)
            lobby1.set_block(6, 64, 2, sign_state)

            containers1 = s1.require_service("containers")
            chest = containers1.create(3, "Chest")
            chest.anchor = (lobby1, 3, 64, 2)
            chest.block_name = "chest"
            containers1._blocks[chest.anchor] = chest
            sword = ItemStack(gdata.item_id("diamond_sword"), 1).with_enchantments({"sharpness": 2})
            await containers1.set_item(chest, 0, sword)

            hoppers1 = s1.require_service("hoppers")
            hopper = hoppers1.create(lobby1, (4, 64, 2))
            await hoppers1.set_item(hopper, 1, ItemStack(gdata.item_id("coal"), 5))

            processing1 = s1.require_service("processing")
            furnace = processing1._machine_at(lobby1, (5, 64, 2), "furnace", create=True)
            await processing1.set_item(furnace, 0, ItemStack(gdata.item_id("raw_iron"), 3))
            furnace.used_recipes[0] = 2

            signs1 = s1.require_service("signs")
            await signs1.set_text(lobby1, (6, 64, 2), ["Hello", "VoidMC", "Line 3", "Line 4"], front=True)

            gamerules1 = s1.require_service("gamerules")
            await gamerules1.set(lobby1, "keep_inventory", True)
            lobby1.time_of_day = 14500

            client1 = await Client.open(port1)
            try:
                await client1.configure("Steve")
                await client1.load()

                steve = next(p for p in lobby1.players if p.username == "Steve")
                inv1 = s1.require_service("inventory")
                await inv1.set_item(steve, 36, ItemStack(gdata.item_id("oak_planks"), 12))
                await inv1.set_item(steve, 39, ItemStack(gdata.item_id("bread"), 4))
                inv1.inventories[steve].selected = 3
                await steve.connection.send(SetHotbar(3))

                # Populate Steve's Ender chest
                from mcserver.modules.containers import _EnderStorage
                ender = containers1._ender_profiles[steve.uuid] = _EnderStorage(containers1, steve.uuid)
                ender._apply_slots(((2, ItemStack(gdata.item_id("golden_apple"), 2)),))

                vitals1 = s1.require_service("vitals")
                await vitals1.damage(steve, 6.0)
                await vitals1.set_food(steve, 14, 2.5)
                await vitals1.set_experience(steve, 0.5, level=4, total=40)
                await steve.teleport(2.5, 65.0, 2.5, 90.0, 15.0)
            finally:
                await client1.close()
                await s1.shutdown()

            # --- Server 2 (restart from disk) ---
            s2 = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, chunk_batch_size=4))
            r2 = VanillaPreset.survival(
                type="platform",
                save_dir=tmp,
                autosave_seconds=0,
                real_time=False,
            ).install(s2, create_demo_zombie=False, build_demo_portals=False)
            await r2.prepare()
            listener2 = await s2.start()
            port2 = listener2.sockets[0].getsockname()[1]

            client2 = None
            try:
                lobby2 = r2.lobby
                self.assertEqual(lobby2.get_block(2, 64, 2), stone)
                self.assertEqual(lobby2.get_block(3, 64, 2), chest_state)
                self.assertEqual(lobby2.time_of_day, 14500)
                self.assertTrue(s2.require_service("gamerules").get(lobby2, "keep_inventory"))

                containers2 = s2.require_service("containers")
                restored_chest = containers2._blocks[(lobby2, 3, 64, 2)]
                self.assertEqual(restored_chest.get_item(0), sword)

                hoppers2 = s2.require_service("hoppers")
                restored_hopper = hoppers2._blocks[(lobby2, 4, 64, 2)]
                self.assertEqual(restored_hopper.get_item(1), ItemStack(gdata.item_id("coal"), 5))

                processing2 = s2.require_service("processing")
                restored_furnace = processing2._blocks[(lobby2, 5, 64, 2)]
                self.assertEqual(restored_furnace.get_item(0), ItemStack(gdata.item_id("raw_iron"), 3))
                self.assertEqual(restored_furnace.used_recipes, {0: 2})

                signs2 = s2.require_service("signs")
                restored_sign = signs2.get(lobby2, (6, 64, 2))
                self.assertEqual(restored_sign.front.lines, ("Hello", "VoidMC", "Line 3", "Line 4"))

                client2 = await Client.open(port2)
                await client2.configure("Steve")
                await client2.load()

                steve2 = next(p for p in lobby2.players if p.username == "Steve")
                self.assertEqual(steve2.position, (2.5, 65.0, 2.5))
                self.assertEqual(steve2.rotation, (90.0, 15.0))
                self.assertEqual(steve2.game_mode, 0)

                inv2 = s2.require_service("inventory")
                self.assertEqual(inv2.inventories[steve2].slots[36], ItemStack(gdata.item_id("oak_planks"), 12))
                self.assertEqual(inv2.inventories[steve2].slots[39], ItemStack(gdata.item_id("bread"), 4))
                self.assertEqual(inv2.inventories[steve2].selected, 3)

                self.assertEqual(
                    containers2.ender_items(steve2.uuid)[2],
                    ItemStack(gdata.item_id("golden_apple"), 2),
                )

                v2 = s2.require_service("vitals").get(steve2)
                self.assertAlmostEqual(v2.health, 14.0, places=3)
                self.assertEqual(v2.food, 14)
                self.assertAlmostEqual(v2.saturation, 2.5, places=3)
                self.assertEqual((v2.level, v2.experience), (4, 40))
            finally:
                if client2 is not None:
                    await client2.close()
                await s2.shutdown()

    async def test_custom_stores_and_autosave_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            s1 = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2))
            lobby1 = s1.create_instance("lobby")
            s1.default_instance = lobby1
            p1 = PersistenceModule(tmp, autosave_interval=0)
            s1.install(p1)
            p1.register_world_store("custom_world", lambda w: {"flag": 7}, lambda w, d: None)
            p1.register_block_entity_store("custom_be", lambda w: [{"id": "beacon"}], lambda w, items: None)
            p1.register_player_store("custom_player", lambda pl: {"coins": 99}, lambda pl, d: None)

            listener = await s1.start()
            port = listener.sockets[0].getsockname()[1]
            c = await Client.open(port)
            try:
                await c.configure("Alex")
                await c.load()
                self.assertIsNone(p1._autosave_task)
                await p1.save_all()
            finally:
                await c.close()
                await s1.shutdown()

            # Server 2 loads custom stores and exercises autosave_interval > 0
            s2 = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2))
            lobby2 = s2.create_instance("lobby")
            s2.default_instance = lobby2
            p2 = PersistenceModule(tmp, autosave_interval=60.0, load_on_setup=False)
            s2.install(p2)

            got_world = {}
            got_be = {}
            got_player = {}
            p2.register_world_store("custom_world", lambda w: None, lambda w, d: got_world.update(d))
            p2.register_block_entity_store("custom_be", lambda w: None, lambda w, items: got_be.setdefault("items", items))
            p2.register_player_store("custom_player", lambda pl: None, lambda pl, d: got_player.update(d))
            await p2.load_all()
            self.assertEqual(got_world, {"flag": 7})
            self.assertEqual(got_be, {"items": [{"id": "beacon"}]})

            listener2 = await s2.start()
            port2 = listener2.sockets[0].getsockname()[1]
            c2 = await Client.open(port2)
            try:
                await c2.configure("Alex")
                await c2.load()
                self.assertEqual(got_player, {"coins": 99})
                self.assertIsNotNone(p2._autosave_task)
            finally:
                await c2.close()
                await s2.shutdown()
            self.assertIsNone(p2._autosave_task)
            self.assertFalse(s2._tasks)
