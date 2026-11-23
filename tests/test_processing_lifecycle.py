"""Lifecycle and failure boundaries for the optional cooking scheduler."""
import asyncio
import unittest
from unittest.mock import patch

from mcserver import (Server, PlatformGenerator, PlayerJoinEvent, PacketReceiveEvent,
                      FurnaceBurnEvent, FurnaceCookedEvent)
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule
from mcserver.protocol.packets.gameplay import ContainerClick, ContainerContent
from mcserver.protocol.state import State
from mcserver.world.instance import Instance
from test_survival import Clock, Writer


class ProcessingLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance('world', PlatformGenerator(radius=8), game_mode=0)
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        self.clock = Clock()
        self.processing = ProcessingModule(self.inventory, auto_tick=False, clock=self.clock)
        self.handle = self.server.install(self.processing)
        self.machine = self.processing.create()

    async def asyncTearDown(self):
        await self.server.shutdown()
        self.assertFalse(self.processing.queue.pending)
        self.assertFalse(self.processing.queue.running)
        self.assertFalse(self.processing.queue.slots)

    def item(self, name, count=1):
        return self.inventory.item(name, count)

    async def fuel(self):
        await self.processing.set_item(self.machine, 0, self.item('raw_iron', 2))
        await self.processing.set_item(self.machine, 1, self.item('coal'))

    async def at_tick(self, tick):
        self.clock.now = self.processing.origin + tick * .05
        await self.processing.queue.step()

    async def player(self):
        connection = Connection(self.server, asyncio.StreamReader(), Writer())
        connection.set_state(State.PLAY)
        connection.username = 'Lifecycle'
        connection.uuid = offline_uuid(connection.username)
        connection.entity_id = self.server.next_entity_id()
        handler = connection.play
        handler.instance = self.world
        handler.joined = True
        handler.player.game_mode = 0
        handler.x, handler.y, handler.z = .5, 64., .5
        handler.on_ground = True
        handler.tracker.update(0, 0, 2)
        handler._confirmed_center, handler._confirmed_radius = (0, 0), 2
        self.world.players.add(handler.player)
        await self.server.events.emit(PlayerJoinEvent(handler.player))
        return handler.player

    async def test_failed_lit_write_preserves_fuel_and_can_retry_after_capacity_recovers(self):
        pos = (2, 64, 0)
        block = self.processing.data.by_name['furnace']
        original = block.state(lit=False, facing='north')
        self.world.set_block(*pos, original)
        self.machine.anchor = (self.world, *pos)
        self.machine.block_name = 'furnace'
        await self.fuel()
        before = self.machine.items
        with patch.object(Instance, 'set_blocks', side_effect=MemoryError('world budget')):
            await self.at_tick(1)
        self.assertEqual(self.machine.items, before)
        self.assertEqual(self.machine.state.burn, 0)
        self.assertEqual(self.world.get_block(*pos), original)
        self.assertIn('world budget', self.processing.queue.error)
        self.assertIn(self.machine, self.processing.queue.pending)
        self.processing.resume(self.machine)
        await self.at_tick(2)
        self.assertIsNone(self.machine.items[1])
        self.assertIsNone(self.processing.queue.error)
        self.assertTrue(block.properties(self.world.get_block(*pos))['lit'])

    async def test_failed_postcommit_hook_does_not_repeat_output_or_consumption(self):
        def fail(event):
            raise RuntimeError('notification failed')
        remove = self.server.events.on(FurnaceCookedEvent, fail)
        await self.fuel()
        await self.at_tick(200)
        self.assertEqual(self.machine.items, (self.item('raw_iron'), None, self.item('iron_ingot')))
        self.assertEqual(sum(self.machine.used_recipes.values()), 1)
        self.assertIn('notification failed', self.processing.queue.error)
        self.assertFalse(self.machine.busy)
        remove()
        self.processing.resume()
        await self.at_tick(201)
        self.assertIsNone(self.processing.queue.error)
        self.assertEqual(self.machine.items, (self.item('raw_iron'), None, self.item('iron_ingot')))
        self.assertEqual(sum(self.machine.used_recipes.values()), 1)

    async def test_failed_lit_publication_retries_current_block_without_reburning_fuel(self):
        pos = (2, 64, 0)
        block = self.processing.data.by_name['furnace']
        self.world.set_block(*pos, block.state(lit=False, facing='north'))
        self.machine.anchor = (self.world, *pos)
        self.machine.block_name = 'furnace'
        await self.fuel()
        calls = []
        async def broadcast(world, changes):
            calls.append(dict(changes))
            if len(calls) == 1:
                raise RuntimeError('block publication interrupted')
        with patch('mcserver.modules.processing.broadcast_changes', broadcast):
            await self.at_tick(1)
            self.assertIsNone(self.machine.items[1])
            self.assertTrue(block.properties(self.world.get_block(*pos))['lit'])
            self.assertIn('block publication interrupted', self.processing.queue.error)
            self.processing.resume()
            await self.at_tick(2)
        self.assertIsNone(self.processing.queue.error)
        self.assertEqual(len(calls), 2, 'Committed lit state must be resent after interrupted publication')
        self.assertEqual(calls[1], {pos: self.world.get_block(*pos)})
        self.assertIsNone(self.machine.items[1])

    async def test_external_removal_cancels_waiting_burn_without_consuming(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def burn(event):
            entered.set()
            await release.wait()
        self.server.events.on(FurnaceBurnEvent, burn)
        await self.fuel()
        job = asyncio.create_task(self.at_tick(1))
        try:
            await asyncio.wait_for(entered.wait(), 1.)
            await asyncio.wait_for(self.handle.aclose(), 1.)
            await asyncio.wait_for(job, 1.)
            self.assertEqual(self.machine.items, (self.item('raw_iron', 2), self.item('coal'), None))
            self.assertFalse(self.machine.busy)
            self.assertFalse(self.processing.queue.active)
        finally:
            release.set()
            if not job.done():
                job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    async def test_cancelled_burn_allows_player_to_remove_fuel_from_paused_machine(self):
        self.server.events.on(FurnaceBurnEvent, lambda event: setattr(event, 'cancelled', True))
        await self.fuel()
        player = await self.player()
        await self.processing.open(player, self.machine)
        await self.at_tick(1)
        self.assertTrue(self.machine.paused)
        session = self.processing._sessions[player]
        packet = ContainerClick(session.window, session.state, 1, 0, 0)
        await self.server.events.emit(PacketReceiveEvent(player.connection, packet))
        self.assertIsNone(self.machine.items[1])
        self.assertEqual(self.inventory.inventories[player].cursor, self.item('coal'))

    async def test_cancelled_content_write_is_repaired_by_next_publication(self):
        player = await self.player()
        await self.processing.open(player, self.machine)
        entered = asyncio.Event()
        sent = []
        original = Connection.send
        async def send(connection, packet):
            if isinstance(packet, ContainerContent):
                entered.set()
            await original(connection, packet)
            sent.append(packet)
        await player.connection._send_lock.acquire()
        with patch.object(Connection, 'send', send):
            job = asyncio.create_task(self.processing.set_item(self.machine, 2, self.item('iron_ingot')))
            try:
                await asyncio.wait_for(entered.wait(), 1.)
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
                self.assertEqual(self.machine.items[2], self.item('iron_ingot'))
            finally:
                player.connection._send_lock.release()
                if not job.done():
                    job.cancel()
                await asyncio.gather(job, return_exceptions=True)
            await self.processing._publish(self.machine)
        contents = [packet for packet in sent if isinstance(packet, ContainerContent)]
        self.assertTrue(contents, 'An unwritten content snapshot must remain dirty for retry')


class AutomaticProcessingLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_fuel_returns_to_no_worker_after_energy_and_progress_expire(self):
        server = Server()
        inventory = PlayerInventoryModule()
        server.install(inventory)
        processing = ProcessingModule(inventory, block_access=False)
        server.install(processing)
        machine = processing.create()
        self.assertIsNone(processing.queue.worker)
        server.events.on(FurnaceBurnEvent, lambda event: setattr(event, 'ticks', 1))
        try:
            await processing.set_item(machine, 0, inventory.item('raw_iron'))
            await processing.set_item(machine, 1, inventory.item('coal'))
            worker = processing.queue.worker
            self.assertIsNotNone(worker)
            await asyncio.wait_for(asyncio.shield(worker), 2.)
            self.assertIsNone(processing.queue.worker)
            self.assertFalse(processing.queue.pending)
            self.assertFalse(processing.queue.running)
            self.assertEqual(processing.queue.slots, {machine: 1})
            self.assertEqual(machine.items, (inventory.item('raw_iron'), None, None))
            self.assertEqual((machine.state.burn, machine.state.progress), (0, 0))
        finally:
            await server.shutdown()
        self.assertIsNone(processing.queue.worker)
        self.assertFalse(processing.queue.slots)
