"""Turtle clutch limits, visible chunks and growth deadlines."""
import unittest
from itertools import combinations
from types import SimpleNamespace
from unittest.mock import patch

from mcserver import Server, ServerConfig
from mcserver.events import BlocksChangedEvent, PlayerViewEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.entity_age import EntityAgeModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.wildlife_behaviors import WildlifeBehaviorsModule
from test_survival import Clock


class TurtleEggTests(unittest.IsolatedAsyncioTestCase):
    pos = (-1, 64, 16)

    def setUp(self):
        self.clock = Clock()
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance("beach")
        self.entities = LivingEntitiesModule(max_entities=8, auto_tick=False, clock=self.clock)
        self.age = EntityAgeModule(self.entities, auto_tick=False)
        inv = PlayerInventoryModule()
        self.behavior = WildlifeBehaviorsModule(inv, self.entities, age=self.age,
                                                auto_tick=False, clock=self.clock)
        for module in (self.entities, self.age, inv, self.behavior):
            self.server.install(module)
        self.queue = self.behavior.queue
        self.key = ("turtle_egg", self.world, self.pos)
        self.blocks = interaction_data().by_name
        self.egg = self.blocks["turtle_egg"].state(eggs=4, hatch=2)
        self.world.set_block(-1, 63, 16, self.blocks["sand"].default)
        self.changes = []
        self.server.events.on(BlocksChangedEvent, self.changes.append)

    async def test_full_clutch_waits_for_room_then_hatches_without_overlaps(self):
        self.world.set_block(*self.pos, self.egg)
        blockers = [self.entities.create(self.world, "cod", (10.+i, 64., 16.)) for i in range(5)]
        self.assertEqual(await self.behavior.step_egg(self.world, self.pos), "blocked")
        self.assertEqual(self.world.get_block(*self.pos), self.egg)
        self.assertIn(self.key, self.queue.pending)
        self.assertEqual(len(self.entities.entities), 5)
        await self.entities.remove(blockers.pop())
        await self.entities.move(blockers[0], (-.5, 64., 16.5))
        self.assertEqual(await self.behavior.step_egg(self.world, self.pos), "blocked")
        self.assertFalse(self.changes)
        await self.entities.remove(blockers.pop(0))
        with patch.object(self.entities, "refresh") as refresh:
            self.assertEqual(await self.behavior.step_egg(self.world, self.pos), "hatched")
            refresh.assert_awaited_once_with(instance=self.world)
        babies = [e for e in self.entities.entities if e.baby]
        self.assertEqual(len(babies), 4)
        self.assertTrue(all(self.age.remaining_ticks(e) > 0 for e in babies))
        for a, b in combinations(babies, 2):
            separation = max(abs(a.position[i]-b.position[i]) for i in (0, 2))
            self.assertGreaterEqual(separation, (a.width + b.width) / 2)
        self.assertEqual(self.changes[0].changes, ((self.pos, self.egg, 0),))
        self.assertFalse(self.queue.slots)
        self.assertEqual(await self.behavior.step_egg(self.world, self.pos), "missing")

    async def test_failed_hatch_edit_releases_babies_and_age_records(self):
        self.world.set_block(*self.pos, self.egg)
        with patch.object(type(self.world), 'set_block', side_effect=MemoryError("edit limit")):
            self.assertEqual(await self.behavior.step_egg(self.world, self.pos), "blocked")
        self.assertFalse(self.entities.entities or self.age._ages or self.changes)
        self.assertEqual(self.world.get_block(*self.pos), self.egg)
        self.assertEqual(set(self.queue.pending), {self.key})

    async def test_removed_or_reset_unloaded_egg_releases_reserved_timer(self):
        for reset in (False, True):
            self.world.set_block(*self.pos, self.egg)
            self.queue.set(self.key, self.clock())
            await self.queue.step()
            self.assertEqual(self.queue.slots, {self.key: 1})
            self.assertIsNotNone(self.behavior._unwatch_eggs)
            if reset:
                self.world.reset_blocks(-1, 1)
            else:
                self.world.set_block(*self.pos, 0)
            self.assertFalse(self.behavior._paused or self.queue.slots)
            self.assertIsNone(self.behavior._unwatch_eggs)

    async def test_laying_reserves_timer_before_edit_and_pauses_when_unseen(self):
        turtle = self.entities.create(self.world, 'turtle', (1.5, 64., 16.5))
        self.behavior.track(turtle)
        state = self.behavior._states[turtle]
        state.has_egg = True
        self.queue.capacity = 1
        self.queue.set(("busy",), self.clock() + 300.)
        self.assertIsNone(await self.behavior.lay_eggs(turtle))
        self.assertEqual(self.world.get_block(*self.pos), 0)
        self.assertTrue(state.has_egg)
        self.queue.discard(("busy",))
        with patch.object(type(self.world), 'set_block', side_effect=MemoryError):
            self.assertIsNone(await self.behavior.lay_eggs(turtle))
        self.assertFalse(self.queue.slots or self.changes)
        self.assertTrue(state.has_egg)
        self.assertEqual(await self.behavior.lay_eggs(turtle), self.pos)
        self.assertFalse(state.has_egg)
        self.clock.advance(30.)
        self.assertEqual(await self.queue.step(), 1)
        self.assertIsNone(self.queue.error)
        self.assertFalse(self.queue.pending)
        self.assertEqual(self.queue.slots, {self.key: 1})
        self.clock.advance(300.)
        self.assertEqual(await self.queue.step(), 0)
        viewer = SimpleNamespace(instance=self.world)
        await self.behavior.on_view(PlayerViewEvent(viewer, ((0, 1),)))
        self.assertFalse(self.queue.pending)
        await self.behavior.on_view(PlayerViewEvent(viewer, ((-1, 1),)))
        self.assertIn(self.key, self.queue.pending)
        self.assertFalse(self.behavior._paused)
        for hatch in (1, 2):
            self.assertEqual(await self.behavior.step_egg(self.world, self.pos), "cracked")
            block = self.world.get_block(*self.pos)
            self.assertEqual(int(self.blocks["turtle_egg"].properties(block)["hatch"]), hatch)
        self.assertEqual(len(self.changes), 3)
        await self.queue.step()
        self.clock.advance(30.)
        await self.queue.step()
        self.assertTrue(self.behavior._paused)
        self.server.remove_instance(self.world)
        self.assertFalse(self.behavior._paused or self.queue.slots)
