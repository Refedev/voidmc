"""Regression tests for 0.9.x memory, block/heightmap, physics, sync & mob AI optimizations."""
from __future__ import annotations

import asyncio
import random
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcserver import (
    ChunkEncoder,
    LandscapeGenerator,
    PlayerViewEvent,
    PlatformGenerator,
    Server,
    ServerConfig,
    install_vanilla_preset,
)
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.mob_abilities import MobAbilitiesModule
from mcserver.modules.wildlife import WildlifeSpawningModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.workers import _HAS_INTERP_POOL, _is_gil_enabled, generator_spec, resolve_worker_layout
from mcserver.world.weather_climate import MOTION_BLOCKING, WORLD_SURFACE, chunk_column_height, column_height


class EncoderAndWorkerLayoutTests(unittest.TestCase):
    def test_chunk_encoder_to_from_spec_roundtrip(self) -> None:
        srv = Server(ServerConfig())
        orig = ChunkEncoder(srv.registries, "minecraft:overworld", "minecraft:plains")
        spec = orig.to_spec()
        # Every element in spec must be primitive/tuple so subinterpreters can share it cleanly.
        self.assertIsInstance(spec, tuple)
        for item in spec:
            self.assertNotIsInstance(item, dict)
        rebuilt = ChunkEncoder.from_spec(spec)
        self.assertEqual(rebuilt.dimension, orig.dimension)
        self.assertEqual(rebuilt.dimension_type_id, orig.dimension_type_id)
        self.assertEqual(rebuilt.coordinate_scale, orig.coordinate_scale)
        self.assertEqual(rebuilt.biome_id, orig.biome_id)
        self.assertEqual(rebuilt.biome_ids, orig.biome_ids)
        self.assertEqual(rebuilt.biome_bits, orig.biome_bits)
        self.assertEqual(rebuilt.world_clock_id, orig.world_clock_id)
        self.assertEqual((rebuilt.min_y, rebuilt.height, rebuilt.has_skylight), (orig.min_y, orig.height, orig.has_skylight))
        self.assertEqual(rebuilt.empty_section, orig.empty_section)
        self.assertEqual(rebuilt.empty_data, orig.empty_data)
        self.assertEqual(rebuilt.light_data, orig.light_data)

    def test_resolve_worker_layout_caps_auto_subinterpreters(self) -> None:
        auto_cfg = ServerConfig(worker_cores=12, chunk_workers=0)
        layout = resolve_worker_layout(auto_cfg)
        if _HAS_INTERP_POOL and _is_gil_enabled():
            self.assertEqual(layout.chunk_backend, "subinterpreters")
            self.assertLessEqual(layout.chunk_workers, 4)
        explicit_cfg = ServerConfig(worker_cores=12, chunk_workers=6)
        self.assertEqual(resolve_worker_layout(explicit_cfg).chunk_workers, 6)


class HeightmapAndInstanceReadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.srv = Server(ServerConfig(worker_cores=1))
        self.gen = LandscapeGenerator(seed=42, structures=True)
        self.world = self.srv.create_instance("lobby", self.gen)
        self.lighting = LightingModule(self.world)
        self.srv.install(self.lighting)

    async def asyncTearDown(self) -> None:
        await self.srv.shutdown()

    async def test_column_height_uses_cached_lit_heightmaps_without_read_blocks(self) -> None:
        await self.lighting.chunk(self.world, 0, 0)
        blocks = self.gen.generate(0, 0, self.world.encoder)
        expected_surface = chunk_column_height(blocks, 5, 7, WORLD_SURFACE)
        expected_motion = chunk_column_height(blocks, 5, 7, MOTION_BLOCKING)
        with patch.object(type(self.world), "_read_blocks", side_effect=AssertionError("should not read_blocks")):
            self.assertEqual(column_height(self.world, 5, 7, WORLD_SURFACE), expected_surface)
            self.assertEqual(column_height(self.world, 5, 7, MOTION_BLOCKING), expected_motion)

    async def test_all_spawn_heightmaps_reuse_lit_and_packed_columns_after_eviction(self):
        from mcserver.world.weather_climate import MOTION_BLOCKING_NO_LEAVES
        kinds = (WORLD_SURFACE, MOTION_BLOCKING, MOTION_BLOCKING_NO_LEAVES)
        for cx, cz in ((-1, -1), (3, -3)):
            raw = self.gen.generate(cx, cz, self.world.encoder)
            lit = await self.lighting.chunk(self.world, cx, cz)
            self.world._remember_snapshot((cx, cz), lit.section_data, None)
            with patch.object(type(self.world), '_read_blocks', side_effect=AssertionError('regenerated')):
                for cached in (True, False):
                    if not cached:
                        self.lighting.cache.clear()
                    for kind in kinds:
                        for x in range(16):
                            for z in range(16):
                                self.assertEqual(column_height(self.world, cx*16+x, cz*16+z, kind),
                                                 chunk_column_height(raw, x, z, kind))
        x, z = cx*16+1, cz*16+1
        self.world.set_block(x, 99, z, interaction_data().by_name['oak_leaves'].default)
        self.assertEqual(column_height(self.world, x, z, WORLD_SURFACE), 100)
        self.assertLess(column_height(self.world, x, z, MOTION_BLOCKING_NO_LEAVES), 100)

    def test_instance_get_block_uses_generator_sampler_when_wire_cached(self) -> None:
        ch = self.gen.generate(0, 0, self.world.encoder)
        sections = self.world.encoder.encode_chunk(ch)
        self.world._remember_snapshot((0, 0), sections, None)
        with patch.object(type(self.world), "_read_blocks", side_effect=AssertionError("should not decode ChunkBlocks")):
            val = self.world.get_block(3, 64, 3)
            self.assertIsInstance(val, int)

    async def test_generator_spec_contains_no_data_dir_load_in_workers(self) -> None:
        spec = generator_spec(self.world)
        self.assertIsNotNone(spec)
        self.assertIsInstance(spec[1], tuple)


class PhysicsAndSyncOptimizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_80_moving_mobs_and_pushing_honey_shortcuts(self) -> None:
        srv = Server(ServerConfig(worker_cores=1))
        try:
            rt = install_vanilla_preset(srv, create_demo_zombie=False)
            world = rt.lobby
            entities = srv.service("entities")
            motion = srv.service("living_physics")
            motion.auto_tick = False
            idata = interaction_data()
            stone = idata.by_name["stone"].default
            for x in range(-16, 48):
                for z in range(-16, 48):
                    world.set_block(x, 63, z, stone)
                    world.set_block(x, 64, z, 0)
                    # A sheep also occupies the block above its feet.
                    world.set_block(x, 65, z, 0)

            for i in range(80):
                e = await entities.spawn(world, "sheep", ((i % 10) * 3.0 + 0.5, 64.0, (i // 10) * 3.0 + 0.5))
                motion.track(e)
                motion.velocity(e, (0.05, 0.0, 0.03))
            # This checks batching and queue fairness, not machine speed.
            # Stop the first step partway through the batch, then give the
            # second a full time slice. Only the solver sees this test clock.
            initial = tuple(motion._queue)
            self.assertEqual(len(initial), 80)
            with patch("mcserver.modules.living_physics.time") as clock:
                clock.perf_counter.side_effect = [0.] * 55 + [(motion.work_ms + 1.) / 1000]
                self.assertEqual(await motion.step(), 55)
                self.assertEqual(tuple(motion._queue)[:25], initial[55:])
                clock.perf_counter.side_effect = None
                clock.perf_counter.return_value = 1.
                self.assertEqual(await motion.step(), 80)
            self.assertTrue(all(e.position[0] != (i % 10) * 3.0 + .5
                                for i, e in enumerate(initial)))

            # Non-overlapping bodies must skip climbable block checks inside _apply_entity_pushing
            class _FarPlayer:
                entity_id = 9999
                game_mode = 0
                can_interact = True
                rotation = (0.0, 0.0)

                def __init__(self, inst):
                    self.instance = inst
                    self.position = (-10.0, 64.0, -10.0)

            far_player = _FarPlayer(world)
            with patch.object(motion, "_is_pushable", return_value=True) as mock_push:
                motion.on_player_position(SimpleNamespace(player=far_player))
                self.assertEqual(mock_push.call_count, 0)

            # Grounded horizontal movement skips _adjacent_honey queries
            e0 = next(iter(motion._bodies))
            b0 = motion._bodies[e0]
            e0._position = (5.5, 64.0, 5.5)
            e0._velocity = (0.08, 0.0, 0.0)
            e0._on_ground = True
            with patch.object(type(b0.solver), "_adjacent_honey", side_effect=AssertionError("grounded should not probe honey")):
                motion._queue.clear()
                for body in motion._bodies.values():
                    body.queued = False
                motion.wake(e0)
                await motion.step()
        finally:
            await srv.shutdown()

    async def test_living_entities_sync_batches_via_send_packets(self) -> None:
        srv = Server(ServerConfig(worker_cores=1))
        try:
            world = srv.create_instance("lobby", PlatformGenerator(radius=3, y=63, state=1))
            entities = LivingEntitiesModule()
            srv.install(entities)
            batch_calls = []

            class _BatchConn:
                state = None
                closing = False
                play_joined = True

                async def send(self, packet):
                    batch_calls.append(("single", type(packet).__name__))

                async def send_packets(self, packets):
                    batch_calls.append(("batch", [type(p).__name__ for p in packets]))

            from mcserver.protocol.state import State
            _BatchConn.state = State.PLAY

            class _MockViewPlayer:
                def __init__(self, conn_obj, inst):
                    self.connection = conn_obj
                    self.instance = inst
                    self.position = (0.5, 64.0, 0.5)

                @staticmethod
                def has_chunk(cx, cz):
                    return True

            conn = _BatchConn()
            player = _MockViewPlayer(conn, world)
            world.players.add(player)
            e1 = entities.create(world, "cow", (1.5, 64.0, 1.5))
            e2 = entities.create(world, "pig", (2.5, 64.0, 2.5))
            await entities.refresh(instance=world)
            self.assertEqual(len(batch_calls), 1)
            self.assertEqual(batch_calls[0][0], "batch")
            self.assertGreaterEqual(len(batch_calls[0][1]), 4)

            batch_calls.clear()
            e1._position = (2.0, 64.0, 1.5)
            e1._revision += 1
            e2._position = (3.0, 64.0, 2.5)
            e2._revision += 1
            await entities.refresh(instance=world)
            world.players.discard(player)
            self.assertEqual(len(batch_calls), 1)
            self.assertEqual(batch_calls[0][0], "batch")
            self.assertEqual(batch_calls[0][1], ["EntityPositionSync", "EntityPositionSync"])
        finally:
            await srv.shutdown()

    async def test_mob_abilities_bee_scan_bounded_and_idle_world_skipped(self) -> None:
        srv = Server(ServerConfig(worker_cores=1))
        try:
            world = srv.create_instance("lobby", PlatformGenerator(radius=2, y=63, state=1))
            inv = PlayerInventoryModule()
            srv.install(inv)
            entities = LivingEntitiesModule()
            srv.install(entities)
            abilities = MobAbilitiesModule(entities, auto_tick=False, rng=random.Random(1))
            srv.install(abilities)

            for i in range(10):
                b = await entities.spawn(world, "bee", (0.5 + i * 0.2, 65.0, 0.5))
                abilities.on_spawn(b)

            # Empty world (no players): 0 get_block reads
            with patch.object(type(world), "get_block", side_effect=AssertionError("empty world should skip bee scan")):
                await abilities.step()

            # With player nearby: bounded <= 16 reads per bee (160 total)
            class _BeePlayer:
                position = (0.5, 64.0, 0.5)
                game_mode = 0
                connection = SimpleNamespace(play_joined=True, closing=False)

            player = _BeePlayer()
            world.players.add(player)
            try:
                orig_get = type(world).get_block
                reads = 0

                def counted_get(self_w, x, y, z):
                    nonlocal reads
                    reads += 1
                    return orig_get(self_w, x, y, z)

                with patch.object(type(world), "get_block", counted_get):
                    await abilities.step()
                self.assertLessEqual(reads, 160)
            finally:
                world.players.discard(player)
        finally:
            await srv.shutdown()

    async def test_wildlife_on_view_respects_caps_across_confirmed_batch(self) -> None:
        srv = Server(ServerConfig(worker_cores=1))
        try:
            gen = LandscapeGenerator(seed=777, structures=False)
            world = srv.create_instance("lobby", gen)
            entities = LivingEntitiesModule()
            srv.install(entities)
            wildlife = WildlifeSpawningModule(entities, world, max_land=2, max_water_ambient=1, auto_tick=False)
            srv.install(wildlife)
            player = SimpleNamespace(
                instance=world,
                can_interact=True,
                game_mode=0,
                position=(0.5, 70.0, 0.5),
                has_chunk=lambda cx, cz: True,
                connection=SimpleNamespace(play_joined=True, closing=False),
            )
            # Confirm 32 chunks at once and force every pack spawn to create 2 entities
            confirmed = tuple((cx, cz) for cx in range(4) for cz in range(8))

            def fake_land_pack(p, w, ax, az, counts):
                if counts["land"] >= wildlife.max_land:
                    return 0
                entities.create(w, "cow", (float(ax), 70.0, float(az)))
                return 1

            with patch.object(wildlife, "_try_land_pack", side_effect=fake_land_pack):
                with patch.object(wildlife, "_try_aquatic_pack", return_value=0):
                    with patch.object(wildlife, "_spawn_nests_in_chunk", return_value=0):
                        await wildlife._on_view(PlayerViewEvent(player, confirmed))
            land_count = sum(1 for e in entities._entities.values() if e.kind.name == "cow")
            self.assertLessEqual(land_count, 2)
        finally:
            await srv.shutdown()


if __name__ == "__main__":
    unittest.main()
