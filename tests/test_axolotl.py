import unittest
from unittest.mock import patch

from mcserver import PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent, InventoryPacketEvent, PlayerEntityInteractEvent
from mcserver.interaction_data import interaction_data
from mcserver.protocol.packets.gameplay import UseItemOn
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.taming import TamingModule
from mcserver.modules.vitals import VitalsModule
from test_content_foundations import _make_player
from test_survival import Clock


class AxolotlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance('lake', PlatformGenerator(radius=16), game_mode=0)
        self.clock = Clock()
        self.entities = LivingEntitiesModule(auto_tick=False, clock=self.clock)
        self.inventory = PlayerInventoryModule()
        self.vitals = VitalsModule(clock=self.clock, auto_combat=False)
        self.effects = StatusEffectsModule(self.vitals, auto_tick=False)
        self.pets = TamingModule(self.inventory, self.entities, vitals=self.vitals, effects=self.effects,
                                 auto_tick=False, clock=self.clock)
        for module in (self.entities, self.inventory, self.vitals, self.effects, self.pets):
            self.server.install(module)
        self.player = await _make_player(self.server, self.world, 'Diver')
        self.ax = self.entities.create(self.world, 'axolotl', (.5, 64., .5))
        self.pet = self.pets._register_pet(self.ax, self.player, 'axolotl')

    async def kill_target(self):
        target = self.entities.create(self.world, 'drowned', (-4., 64., .5))
        await self.pets.step()
        self.assertIs(self.pet.target, target)
        self.assertEqual(target.health, target.max_health)
        await self.entities.damage(target, 50., attacker=self.player)
        self.assertIsNone(self.pet.target)

    async def release_bucket(self):
        inv = self.inventory.inventories[self.player]
        inv.slots[45] = self.inventory.item('axolotl_bucket').with_axolotl_variant(4)
        packet = UseItemOn(1, (1, 63, 0), 1, (.5, 1., .5), False, False, 7)
        request = await self.server.events.emit(InventoryPacketEvent(self.player, inv, packet))
        self.assertTrue(request.handled)
        return inv.slots[45]

    async def test_bucket_preserves_variant_empty_bucket_and_fluid_count(self):
        changes = []
        self.server.events.on(BlocksChangedEvent, lambda event: changes.extend(event.changes))
        result = await self.release_bucket()
        self.assertEqual(result, self.inventory.item('bucket'))
        water = interaction_data().by_name['water'].default
        self.assertEqual(changes, [((1, 64, 0), 0, water)])
        self.assertFalse(self.world.set_block(1, 64, 0, water, fluid=True))
        released, = [ent for ent in self.pets._pets if ent is not self.ax]
        self.assertEqual(self.pets.pet_state(released).variant, 4)
        inv = self.inventory.inventories[self.player]
        inv.slots[45] = self.inventory.item('water_bucket')
        await self.pets.on_interact(PlayerEntityInteractEvent(
            self.player, released, 1, (0., 0., 0.), False, inv.slots[45]))
        self.assertEqual(inv.slots[45].axolotl_variant, 4)
        self.assertFalse(self.entities.contains(released))

    async def test_bucket_limits_and_failed_water_commit_leave_no_partial_changes(self):
        for obj, attr in ((self.entities, 'max_entities'), (self.pets, 'max_pets')):
            with patch.object(obj, attr, 1):
                self.assertEqual((await self.release_bucket()).axolotl_variant, 4)
                self.assertEqual(self.world.get_block(1, 64, 0), 0)
        with patch.object(type(self.world), 'set_block', side_effect=MemoryError):
            self.assertEqual((await self.release_bucket()).axolotl_variant, 4)
        self.assertEqual(len(self.entities._entities), 1)
        self.assertEqual(len(self.pets._pets), 1)
        self.assertEqual(self.world.get_block(1, 64, 0), 0)

    async def test_support_before_first_bite_extends_and_caps_regeneration(self):
        await self.effects.apply(self.player, 'mining_fatigue', 2, 6000)
        await self.kill_target()
        self.assertEqual(self.effects.level(self.player, 'mining_fatigue'), 0)
        self.assertEqual(self.effects.get(self.player, 'regeneration').expires, self.clock()+5.)
        self.clock.advance(1.)
        await self.kill_target()
        self.assertEqual(self.effects.get(self.player, 'regeneration').expires, self.clock()+9.)
        await self.effects.apply(self.player, 'regeneration', 0, 2380)
        await self.kill_target()
        self.assertEqual(self.effects.get(self.player, 'regeneration').expires, self.clock()+120.)

    async def test_dead_helper_and_distant_killer_do_not_qualify(self):
        self.player._handler.x = 25.
        await self.kill_target()
        self.assertEqual(self.effects.level(self.player, 'regeneration'), 0)
        self.player._handler.x = .5
        victim = self.entities.create(self.world, 'guardian', (1., 64., .5))
        await self.pets.step()
        self.assertLess(victim.health, victim.max_health)
        await self.entities.remove(self.ax)
        await self.entities.damage(victim, 50., attacker=self.player)
        self.assertEqual(self.effects.level(self.player, 'regeneration'), 0)

    async def test_retarget_across_chunk_boundary_without_global_scan(self):
        class LocalOnly(dict):
            def values(self):
                raise AssertionError('scanned every living entity')

        target = self.entities.create(self.world, 'guardian', (-3., 64., .5))
        other = self.entities.create(self.world, 'squid', (8., 64., .5))
        await self.entities.move(target, (30., 64., .5))
        self.pet.target = target
        original = self.entities._entities
        try:
            self.entities._entities = LocalOnly(original)
            await self.pets.step()
        finally:
            self.entities._entities = original
        self.assertIs(self.pet.target, other)
