"""Exercise interactions and movement with the complete demo module stack."""
import asyncio
import struct
import unittest
from itertools import product
from unittest.mock import patch

from test_visibility import RecordingClient

from mcserver import (
    CommandEvent,
    PlayerEntityInteractEvent,
    PlayerSpawnEntityEvent,
    Server,
    ServerConfig,
    VanillaPreset,
)
from mcserver.events import (
    BlockLootEvent,
    BlocksChangedEvent,
    InventoryScreenEvent,
    PlayerPositionEvent,
)
from mcserver.interaction_data import interaction_data
from mcserver.modules.item_frames import ItemFrame
from mcserver.modules.sculk_conduit import _CONDUIT_FRAME_OFFSETS
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import (
    ContainerButtonClick,
    EntityInteract,
    UseItemOn,
    write_position,
)
from mcserver.protocol.packets.play import ConfirmTeleportation, SetPlayerPosition
from mcserver.protocol.packets.protocol_extra import SetPassengers
from mcserver.protocol.vectors import write_lp_vec3


class DemoInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        runtime = VanillaPreset.creative(type='platform').install(self.server, create_demo_zombie=False)
        self.runtime = runtime
        self.world = runtime.lobby
        self.entities = self.server.require_service('entities')
        self.inventory = self.server.require_service('inventory')
        self.wildlife = self.server.require_service('wildlife_behaviors')
        await runtime.prepare()

    async def connect(self, name):
        async def barrier(event):
            if event.command == 'barrier':
                event.handled = True
                await event.player.send_message('barrier')

        self.server.events.on(CommandEvent, barrier, priority=-100)
        listener = await self.server.start()
        client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure(name)
        await client.load()
        await client.barrier()
        return client, next(iter(self.world.players))

    async def test_pig_egg_on_pig_through_demo_tcp(self):
        client, player = await self.connect('PigFamily')
        inv = self.inventory.inventories[player]
        egg = self.inventory.item('pig_spawn_egg', 3)
        await self.inventory.set_item(player, 36 + inv.selected, egg)
        # Use the egg on a block first so the parent gets all demo activators.
        before = set(self.entities.entities)
        block = PacketWriter().write_varint(0)
        write_position(block, (1, 63, 0))
        block.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
        block.write_bool(False).write_bool(False).write_varint(1)
        await client.send(UseItemOn.ID, block.getvalue())
        await client.barrier()
        parent, = [e for e in self.entities.entities if e not in before and e.kind.name == 'pig']
        self.assertFalse(parent.baby)
        parents = []
        self.server.events.on(PlayerSpawnEntityEvent, lambda event: parents.append(event.parent))
        packet = PacketWriter().write_varint(parent.entity_id).write_varint(0)
        write_lp_vec3(packet, (0., .4, 0.))
        packet.write_bool(False)
        await client.send(EntityInteract.ID, packet.getvalue())
        await client.barrier()
        self.assertEqual(parents, [parent])
        babies = [e for e in self.entities.entities if e not in before and e.kind.name == 'pig' and e.baby]
        self.assertEqual(len(babies), 1)
        self.assertTrue(self.entities.visible_to(player, babies[0]))
        self.assertGreater(self.server.require_service('entity_age').remaining_ticks(babies[0]), 0)
        self.assertEqual(inv.held, egg)
        self.assertFalse(player.connection.closing)

    async def test_allay_sample_and_note_block_through_demo_tcp(self):
        client, player = await self.connect('Conductor')
        await player.set_game_mode(0)
        taming = self.server.require_service('taming')
        taming.auto_tick = False
        inv = self.inventory.inventories[player]
        sample = self.inventory.item('apple')
        await self.inventory.set_item(player, 36 + inv.selected, sample)
        allay = await self.entities.spawn(self.world, 'allay', (2.5, 64., .5))
        packet = PacketWriter().write_varint(allay.entity_id).write_varint(0)
        write_lp_vec3(packet, (0., .2, 0.))
        packet.write_bool(False)
        await client.send(EntityInteract.ID, packet.getvalue())
        await client.barrier()
        self.assertIsNone(inv.held)
        pos = (-2, 63, 0)
        self.world.set_block(*pos, interaction_data().by_name['note_block'].default)
        block = PacketWriter().write_varint(0)
        write_position(block, pos)
        block.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
        block.write_bool(False).write_bool(False).write_varint(1)
        await client.send(UseItemOn.ID, block.getvalue())
        await client.barrier()
        self.assertEqual(taming.pet_state(allay).note_block_pos, pos)
        drop = await taming.items.spawn(self.world, sample.with_count(3), allay.position, pickup_delay=0.)
        await client.barrier()
        start = len(client.packets)
        await taming.step()
        await client.barrier()
        self.assertFalse(drop.alive)
        collect, = [PacketReader(data) for name, data in client.packets[start:] if name == 'collect']
        self.assertEqual(tuple(collect.read_varint() for _ in range(3)), (drop.entity_id, allay.entity_id, 3))
        self.assertTrue(any(name == 'entity_destroy' and PacketReader(data).read_varint() == 1
                            for name, data in client.packets[start:]))
        start = len(client.packets)
        for _ in range(16):
            if drop.alive:
                break
            await taming.step()
        self.assertTrue(drop.alive)
        await client.barrier()
        self.assertEqual(sum(name == 'spawn_entity' and PacketReader(data).read_varint() == drop.entity_id
                             for name, data in client.packets[start:]), 1)
        self.assertEqual(drop.position, (-1.5, 64., .5))
        await client.send(EntityInteract.ID, packet.getvalue())
        await client.barrier()
        self.assertEqual(inv.held, sample)
        self.assertIsNone(taming.pet_state(allay))

    async def test_axolotl_bucket_round_trip_through_demo_tcp(self):
        client, player = await self.connect('Axolotl')
        await player.set_game_mode(0)
        inv = self.inventory.inventories[player]
        bucket = self.inventory.item('axolotl_bucket').with_axolotl_variant(4)
        await self.inventory.set_item(player, 36 + inv.selected, bucket)
        block = PacketWriter().write_varint(0)
        write_position(block, (1, 63, 0))
        block.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
        block.write_bool(False).write_bool(False).write_varint(1)
        await client.send(UseItemOn.ID, block.getvalue())
        await client.barrier()
        self.assertEqual(inv.held, self.inventory.item('bucket'))
        pet, = [e for e in self.entities.entities if e.kind.name == 'axolotl']
        self.assertTrue(self.entities.visible_to(player, pet))
        taming = self.server.require_service('taming')
        self.assertIs(taming.effects, self.server.require_service('effects'))
        await self.inventory.set_item(player, 36 + inv.selected, self.inventory.item('water_bucket'))
        packet = PacketWriter().write_varint(pet.entity_id).write_varint(0)
        write_lp_vec3(packet, (0., .2, 0.))
        packet.write_bool(False)
        await client.send(EntityInteract.ID, packet.getvalue())
        await client.barrier()
        self.assertEqual(inv.held, bucket)
        self.assertFalse(self.entities.contains(pet))
        self.assertIsNone(taming.pet_state(pet))

    async def test_turtle_feeding_and_hatching_through_demo_tcp(self):
        client, player = await self.connect('TurtleFamily')
        await player.set_game_mode(0)
        inv = self.inventory.inventories[player]
        await self.inventory.set_item(player, 36 + inv.selected, self.inventory.item('seagrass', 4))
        parents = [self.entities.create(self.world, 'turtle', (x, 64., .5)) for x in (-1.5, 2.5)]
        await self.entities.refresh(instance=self.world)
        self.world.set_block(2, 63, 2, interaction_data().by_name['sand'].default)
        behavior = self.wildlife
        behavior.queue.auto = False
        for turtle in (parents[0], parents[0], parents[1], parents[1]):
            packet = PacketWriter().write_varint(turtle.entity_id).write_varint(0)
            write_lp_vec3(packet, (0., .2, 0.))
            await client.send(EntityInteract.ID, packet.write_bool(False).getvalue())
            await client.barrier()
        self.assertEqual(inv.held.count, 2)
        self.assertTrue(behavior._states[parents[1]].has_egg)
        behavior.queue.set(('turtle_lay', parents[1]), behavior.clock())
        await behavior.queue.step()
        key = ('turtle_egg', self.world, (2, 64, 2))
        self.assertIn(key, behavior.queue.pending)
        egg = self.world.get_block(2, 64, 2)
        count = int(interaction_data().by_name['turtle_egg'].properties(egg)['eggs'])
        for _ in range(3):
            behavior.queue.set(key, behavior.clock())
            await behavior.queue.step()
            self.assertIsNone(behavior.queue.error)
        await client.barrier()
        babies = [e for e in self.entities.entities if e.kind.name == 'turtle' and e.baby]
        self.assertEqual(len(babies), count)
        self.assertTrue(all(self.entities.visible_to(player, e) for e in babies))
        self.assertEqual(self.world.get_block(2, 64, 2), 0)
        self.assertNotIn(key, behavior.queue.slots)
        self.assertFalse(player.connection.closing)

    async def test_lectern_book_menu_and_take_through_demo_tcp(self):
        client, player = await self.connect('Reader')
        await player.set_game_mode(0)
        inv = self.inventory.inventories[player]
        book = self.inventory.item('writable_book').with_writable_book_pages(('one', 'two'))
        await self.inventory.set_item(player, 36 + inv.selected, book)
        pos = (1, 64, 0)
        block = interaction_data().by_name['lectern']
        self.world.set_block(*pos, block.default)
        decor = self.server.require_service('decor_blocks')

        async def click(sequence):
            packet = PacketWriter().write_varint(0)
            write_position(packet, pos)
            packet.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
            packet.write_bool(False).write_bool(False).write_varint(sequence)
            await client.send(UseItemOn.ID, packet.getvalue())
            await client.barrier()

        await click(1)
        self.assertIsNone(inv.held)
        await click(2)
        owner, window = self.inventory.menu_token(player)
        self.assertIs(owner, decor)
        for button in (2, 3):
            packet = PacketWriter().write_varint(window).write_varint(button)
            await client.send(ContainerButtonClick.ID, packet.getvalue())
            await client.barrier()
            if button == 2:
                self.assertEqual(decor._lecterns[self.world, pos].page, 1)
        self.assertEqual(inv.slots.count(book), 1)
        self.assertIsNone(self.inventory.menu_token(player))
        self.assertFalse(block.properties(self.world.get_block(*pos))['has_book'])
        self.assertFalse(player.connection.closing)

    async def test_lectern_loses_claim_when_another_menu_opens(self):
        _, player = await self.connect('Menu')
        decor = self.server.require_service('decor_blocks')
        pos = (1, 64, 0)
        block = interaction_data().by_name['lectern']
        state = block.state(has_book=True)
        self.world.set_block(*pos, state)
        inv = self.inventory.inventories[player]
        await decor._interact_lectern(player, inv, 36, None, self.world, pos, state, block)
        self.assertIn(player, decor._lectern_sessions)
        other = object()
        window = await self.inventory.open_menu(player, other)
        self.assertNotIn(player, decor._lectern_sessions)
        self.assertEqual(self.inventory.menu_token(player), (other, window))
        self.inventory.release_menu(player, other, window)

        async def steal(event: InventoryScreenEvent):
            if event.owner is decor:
                await self.inventory.open_menu(player, other)

        self.server.events.on(InventoryScreenEvent, steal)
        await decor._interact_lectern(player, inv, 36, None, self.world, pos, state, block)
        self.assertNotIn(player, decor._lectern_sessions)
        self.assertIs(self.inventory.menu_token(player)[0], other)

    async def test_loot_keeps_contents_until_commit_and_preserves_silk_honey(self):
        _, player = await self.connect('Miner')
        decor = self.server.require_service('decor_blocks')
        pos = (1, 64, 0)
        blocks = interaction_data().by_name
        state = blocks['decorated_pot'].default
        self.world.set_block(*pos, state)
        item = self.inventory.item('emerald', 2)
        decor._pots[self.world, pos] = item
        cancel = self.server.events.on(BlockLootEvent, lambda e: setattr(e, 'cancelled', True), priority=100)
        for cancelled in (True, False):
            event = await self.server.events.emit(BlockLootEvent(player, pos, state, None, ()))
            self.assertEqual(event.cancelled, cancelled)
            self.assertEqual(event.stacks, (item,))
            self.assertEqual(decor._pots[self.world, pos], item)
            cancel()
        self.world.set_block(*pos, 0)
        await self.server.events.emit(BlocksChangedEvent(self.world, ((pos, state, 0),)))
        self.assertNotIn((self.world, pos), decor._pots)
        silk = self.server.registries.index_of('minecraft:enchantment', 'minecraft:silk_touch')
        tool = self.inventory.item('diamond_axe').with_enchantments(((silk, 1),))
        state = blocks['beehive'].state(honey_level=4)
        event = await self.server.events.emit(BlockLootEvent(player, pos, state, tool, ()))
        self.assertEqual(event.stacks, (self.inventory.item('beehive').with_block_state({'honey_level': '4'}),))

    async def test_conduit_target_effect_and_shrieker(self):
        _, player = await self.connect('Diver')
        sculk = self.server.require_service('sculk_conduit')
        effects = self.server.require_service('effects')
        blocks = interaction_data().by_name
        pos = (0, 64, 0)
        for x, y, z in product(range(-1, 2), repeat=3):
            self.world.set_block(x, y + 64, z, blocks['water'].default)
        for x, y, z in _CONDUIT_FRAME_OFFSETS:
            self.world.set_block(x, y + 64, z, blocks['prismarine'].default)
        self.world.set_block(*pos, blocks['conduit'].state(waterlogged=True))
        self.assertEqual(sculk.evaluate_conduit(self.world, pos), 42)
        pig = self.entities.create(self.world, 'pig', (1., 64., 0.))
        drowned = self.entities.create(self.world, 'drowned', (1., 64., 0.))
        await sculk._tick_conduit(self.world, pos)
        self.assertEqual(pig.health, pig.max_health)
        self.assertEqual(drowned.health, drowned.max_health - 4)
        self.assertEqual(effects.level(player, 'conduit_power'), 1)
        shrieker = (3, 64, 0)
        self.world.set_block(*shrieker, blocks['sculk_shrieker'].default)
        self.assertTrue(await sculk.trigger_shrieker(self.world, shrieker, player=player))
        self.assertEqual(effects.level(player, 'darkness'), 1)

    async def test_vibrations_without_nearby_listeners_skip_tasks_and_world_reads(self):
        _, player = await self.connect('Quiet')
        await player.set_game_mode(0)
        sculk = self.server.require_service('sculk_conduit')
        abilities = self.server.require_service('mob_abilities')
        other = self.server.create_instance('other', self.world.generator)
        for world, x in ((other, 1.), (self.world, 32.)):
            entity = self.entities.create(world, 'warden', (x, 64., 0.))
            abilities.on_spawn(entity)
        before = asyncio.all_tasks()
        with patch.object(type(self.world), 'get_block', side_effect=AssertionError('unnecessary terrain read')):
            for i in range(1000):
                sculk.emit_vibration(self.world, (float(i % 2), 64., .5), 1, source=player, player=player)
        self.assertEqual(before, asyncio.all_tasks())

    async def test_movement_at_build_limits_with_active_sensor_through_tcp(self):
        client, player = await self.connect('Limits')
        blocks = interaction_data().by_name
        enc = self.world.encoder
        bottom, top = enc.min_y, enc.min_y + enc.height - 1
        self.world.set_block(2, 64, 0, blocks['sculk_sensor'].default)
        sculk = self.server.require_service('sculk_conduit')
        for y in (bottom, top):
            self.world.set_block(3, y, 0, blocks['conduit'].state(waterlogged=True))
            self.assertEqual(sculk.evaluate_conduit(self.world, (3, y, 0)), 0)
        for y in (bottom, top + 6, 64.):
            start = len(client.packets)
            await player.teleport(.5, float(y), .5)
            teleport = PacketReader(await client.until('position', start=start))
            await client.send(ConfirmTeleportation.ID, PacketWriter().write_varint(teleport.read_varint()).getvalue())
            await client.send(SetPlayerPosition.ID, struct.pack('>dddB', 1.5, y, .5, 0))
            await client.barrier()
            self.assertEqual(player.position, (1.5, y, .5))
        self.assertFalse(player.connection.closing)

    async def test_shrieker_warden_activates_and_hears_only_unobstructed_vibrations(self):
        client, player = await self.connect('Warden')
        await player.set_game_mode(0)
        world = self.world
        sculk = self.server.require_service('sculk_conduit')
        abilities = self.server.require_service('mob_abilities')
        registry = self.server.require_service('mob_registry')
        blocks = interaction_data().by_name
        for x in range(3, 7):
            pos = (x, 64, 0)
            world.set_block(*pos, blocks['sculk_shrieker'].state(can_summon=True))
            self.assertTrue(await sculk.trigger_shrieker(world, pos, player=player))
        await sculk._try_summon_warden(world, pos)
        warden, = [e for e in self.entities.entities if e.kind.name == 'warden']
        self.assertIn(warden, registry._brains)
        self.assertTrue(abilities.has_vibration_listener(world, player.position, player))
        self.assertFalse(abilities.should_target_player(warden, player))
        world.set_block(0, 63, 0, blocks['white_wool'].default)
        sculk.emit_vibration(world, player.position, 1, source=player)
        await client.barrier()
        self.assertFalse(abilities._states[warden].anger)
        world.set_block(0, 63, 0, blocks['stone'].default)
        for _ in range(3):
            sculk.emit_vibration(world, player.position, 1, source=player)
        await client.barrier()
        self.assertTrue(abilities.should_target_player(warden, player))
        await self.entities.remove(warden)
        self.assertFalse(abilities.has_vibration_listener(world, player.position, player))

    async def test_failed_warden_activation_rolls_back_without_a_listener(self):
        def reject(entity):
            raise MemoryError('activation limit')

        self.addCleanup(self.runtime.mob_activators.register_always(reject))
        before = self.entities.entities
        await self.server.require_service('sculk_conduit')._try_summon_warden(self.world, (2, 64, 0))
        self.assertEqual(self.entities.entities, before)
        self.assertFalse(self.server.require_service('mob_abilities')._wardens)

    async def test_saddled_camel_without_vehicles(self):
        await self.runtime.handles['vehicles'].aclose()
        client, player = await self.connect('Rider')
        camel = await self.entities.spawn(self.world, 'camel', (1., 64., 0.))
        taming = self.server.require_service('taming')
        taming._register_pet(camel, player, 'camel', saddled=True)
        event = PlayerEntityInteractEvent(player, camel, 0, (0., 0., 0.), False, None)
        start = len(client.packets)
        await taming.on_interact(event)
        self.assertTrue(event.handled)
        await client.barrier()
        expected = PacketWriter()
        SetPassengers(camel.entity_id, (player.entity_id,)).write(expected)
        self.assertIn(('set_passengers', expected.getvalue()), client.packets[start:])
        self.assertFalse(player.connection.closing)

    async def test_leather_and_sneaking_use_the_registered_inventory(self):
        _, player = await self.connect('Snow')
        await player.set_game_mode(0)
        hazards = self.server.require_service('hazards')
        sculk = self.server.require_service('sculk_conduit')
        inv = self.inventory.inventories[player]
        self.world.set_block(0, 64, 0, interaction_data().by_name['powder_snow'].default)
        await hazards._step_freeze('player', player)
        self.assertGreater(hazards._frozen_ticks[player], 0)
        await self.inventory.set_item(player, 8, self.inventory.item('leather_boots'))
        await hazards._step_freeze('player', player)
        self.assertNotIn(player, hazards._frozen_ticks)
        sculk._last_pos.pop(player, None)
        inv.sneaking = True
        await sculk._on_player_move(PlayerPositionEvent(player))
        self.assertNotIn(player, sculk._last_pos)
        inv.sneaking = False
        await sculk._on_player_move(PlayerPositionEvent(player))
        self.assertEqual(sculk._last_pos[player], player.position)

    async def test_removing_world_only_discards_its_own_work(self):
        other = self.server.create_instance('other', self.world.generator)
        frog = self.entities.create(other, 'frog', (1., 64., 0.))
        pig = self.entities.create(self.world, 'pig', (1., 64., 0.))
        queue = self.wildlife.queue
        queue.set(('frog_hunt', frog), queue.clock() + 60)
        sculk = self.server.require_service('sculk_conduit')
        decor = self.server.require_service('decor_blocks')
        pos = (1, 64, 0)
        for world in (other, self.world):
            queue.set(('turtle_egg', world, pos), queue.clock() + 60)
            decor._pots[world, (2, 64, 0)] = self.inventory.item('apple')
            world.set_block(*pos, interaction_data().by_name['sculk_sensor'].default)
            sculk.emit_vibration(world, (2, 64, 0), 4)
            self.assertIn((world, pos), sculk._sensor_phase)
        self.server.remove_instance(other)
        self.assertIsNone(self.entities.get(frog.entity_id))
        self.assertIs(self.entities.get(pig.entity_id), pig)
        self.assertNotIn(('frog_hunt', frog), queue.pending)
        self.assertNotIn(('turtle_egg', other, pos), queue.pending)
        self.assertIn(('turtle_egg', self.world, pos), queue.pending)
        self.assertNotIn((other, (2, 64, 0)), decor._pots)
        self.assertIn((self.world, (2, 64, 0)), decor._pots)
        for records in (sculk._sensor_phase, sculk._sensor_freq):
            self.assertNotIn((other, pos), records)
            self.assertIn((self.world, pos), records)
        self.assertNotIn(('sensor', other, pos), sculk._queue.pending)
        self.assertIn(('sensor', self.world, pos), sculk._queue.pending)

    async def test_living_handlers_leave_item_frame_interaction_unclaimed(self):
        frame = ItemFrame(42, self.world, (0, 64, 0), 2, False, (.5, .5, .5), None, 0)
        event = PlayerEntityInteractEvent(object(), frame, 0, (0., 0., 0.), False,
                                         self.inventory.item('pig_spawn_egg'))
        await self.server.events.emit(event)
        self.assertFalse(event.cancelled or event.handled)

    async def test_trader_observes_time_changes_from_instance(self):
        trader = self.entities.create(self.world, 'wandering_trader', (.5, 64., .5))
        self.wildlife.register_trader(trader)
        await self.world.set_time(18000)
        self.assertTrue(self.wildlife._traders[trader].invisible)
        await self.world.set_time(1000)
        self.assertFalse(self.wildlife._traders[trader].invisible)
