import asyncio
import unittest
from unittest.mock import patch

from mcserver import Server,PlatformGenerator,PlayerJoinEvent,PacketReceiveEvent
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.processing import ProcessingModule
from mcserver.protocol.packets.crafting import RecipeBookAdd,RecipeBookSettings,RecipeBookState,RecipeProperties
from mcserver.protocol.packets.crafting import RecipeSeen
from mcserver.protocol.packets.protocol_extra import RecipeBookRemove
from mcserver.protocol.state import State
from processing_wire import Reader
from test_survival import Writer


class ProcessingBookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server();self.world=self.server.create_instance('world',PlatformGenerator(radius=4))
        self.inventory=PlayerInventoryModule();self.server.install(self.inventory)
        self.processing=ProcessingModule(self.inventory,auto_tick=False);self.ph=self.server.install(self.processing)
        self.c=Connection(self.server,asyncio.StreamReader(),Writer());self.c.set_state(State.PLAY)
        self.c.username='Books';self.c.uuid=offline_uuid('Books');self.c.entity_id=self.server.next_entity_id()
        h=self.c.play;h.instance=self.world;h.joined=True;h.player.game_mode=0;h.x,h.y,h.z=.5,64.,.5
        self.player=h.player;self.world.players.add(self.player)
        self.packets=[];original=Connection.send
        async def send(connection,packet):
            if connection is self.c:self.packets.append(packet)
            await original(connection,packet)
        self.patch=patch.object(Connection,'send',send);self.patch.start()
        await self.server.events.emit(PlayerJoinEvent(self.player))
    async def asyncTearDown(self):
        try:await self.server.shutdown()
        finally:self.patch.stop()
        self.assertFalse(self.processing.book.writers);self.assertFalse(self.processing.book.settings)
        self.assertFalse(self.processing.book._hidden)
        self.assertFalse(self.processing.book._highlights)
    def catalog(self):
        entries=[];resets=[]
        for packet in self.packets:
            if isinstance(packet,RecipeBookAdd):
                part,reset=Reader(packet.body).book()
                if reset:entries=[]
                entries.extend(part);resets.append(reset)
        return entries,resets
    def crafting(self):
        module=CraftingModule(self.inventory);handle=self.server.install(module)
        return module,handle
    async def test_all_catalog_deltas_are_bounded_and_round_trip_exact_displays(self):
        crafting, _ = self.crafting()
        book = crafting.book
        self.assertIs(book, self.processing.book)
        self.packets.clear()
        await book.refresh(self.player)
        original, _ = self.catalog()
        self.packets.clear()
        self.assertFalse(book._hidden or book._highlights)
        self.assertEqual(await book.take(self.player, '*'), 1137)
        removed = [p.recipe_ids for p in self.packets if isinstance(p, RecipeBookRemove)]
        self.assertTrue(all(1 <= len(batch) <= 64 for batch in removed))
        self.assertEqual([i for batch in removed for i in batch], list(range(1137)))
        self.packets.clear()
        self.assertEqual(await book.take(self.player, '*'), 0)
        self.assertFalse(self.packets)
        await book.refresh(self.player)
        self.assertEqual(self.catalog(), ([], [True]))
        self.packets.clear()
        self.assertEqual(await book.give(self.player, '*'), 1137)
        entries, resets = self.catalog()
        self.assertFalse(any(resets))
        self.assertEqual(entries, [dict(row, flags=2) for row in original])
        self.assertFalse(book._hidden)
        self.assertTrue(book.knows(self.player, '*'))

    async def test_cancelled_delta_cannot_leave_an_open_partially_updated_client(self):
        book = self.processing.book
        entered = asyncio.Event()
        async def block(connection, packet):
            if isinstance(packet, RecipeBookRemove):
                entered.set()
                await asyncio.Event().wait()
        with patch.object(Connection, 'send', block):
            job = asyncio.create_task(book.take(self.player, '*'))
            await asyncio.wait_for(entered.wait(), 1)
            job.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await job
        self.assertTrue(self.c.closing)
        self.assertFalse(book.writers)

    async def test_leave_releases_preferences_hidden_recipes_and_highlights(self):
        from mcserver import PlayerLeaveEvent
        book = self.processing.book
        await book.packet(self.player, RecipeBookState(2, True, False))
        await book.take(self.player, '*')
        await book.give(self.player, self.processing.processing.name(0))
        self.assertTrue(book._hidden and book._highlights and book.settings)
        await self.server.events.emit(PlayerLeaveEvent(self.player))
        self.assertFalse(book._hidden or book._highlights or book.settings)
        self.assertEqual(await book.take(self.player, '*'), 0)

    async def test_partial_refresh_provider_removal_and_seen_acknowledgement(self):
        crafting, handle = self.crafting()
        book = crafting.book
        data = self.processing.processing
        name = data.name(64)
        await book.take(self.player, 'oak_planks')
        await book.take(self.player, data.name(0))
        await book.take(self.player, name)
        self.assertEqual(await book.give(self.player, name), 1)
        self.assertEqual(await book.give(self.player, name), 0)
        with self.assertRaises(ValueError):
            await book.take(self.player, 'unknown_recipe')
        self.packets.clear()
        await book.refresh(self.player)
        entries, resets = self.catalog()
        self.assertEqual(len(entries), 1135)
        self.assertEqual(sum(resets), 1)
        self.assertEqual([e['index'] for e in entries if e['flags']], [1094])
        self.packets.clear()
        await handle.aclose()
        self.assertEqual(len(self.catalog()[0]), 106)
        for index in (-1, 2147483647, 1093):
            await self.server.events.emit(PacketReceiveEvent(self.c, RecipeSeen(index)))
        self.assertTrue(book._highlights)
        await self.server.events.emit(PacketReceiveEvent(self.c, RecipeSeen(1094)))
        self.assertFalse(book._highlights)
        self.packets.clear()
        await book.refresh(self.player)
        self.assertFalse(any(e['flags'] for e in self.catalog()[0]))
        self.assertEqual(await book.give(self.player, '*'), 1)
        self.assertFalse(book._hidden)

    async def test_standalone_book_contains_all_native_cooking_displays_and_input_sets(self):
        entries,resets=self.catalog();self.assertEqual(len(entries),107);self.assertEqual(resets,[True,False])
        self.assertEqual({entry['index'] for entry in entries},set(range(1030,1137)))
        data=self.processing.processing
        for entry in entries:
            recipe=data.recipe(entry['index']-1030);display=entry['display']
            self.assertEqual(display['kind'],2);self.assertEqual(display['fuel'],('fuel',))
            self.assertEqual(display['ticks'],recipe.ticks);self.assertEqual(display['experience'],recipe.experience)
            self.assertEqual(display['result'][:3],('stack',recipe.result.item_id,recipe.result.count))
        props=next(p for p in self.packets if isinstance(p,RecipeProperties))
        sets=Reader(props.body).properties()
        self.assertEqual(set(sets),{'minecraft:furnace_input','minecraft:blast_furnace_input','minecraft:smoker_input'})
        for kind,name in enumerate(('furnace','blast_furnace','smoker')):
            expected={item for i in range(107) if (recipe:=data.recipe(i)).kind==kind for item in data.options(recipe)}
            self.assertEqual(set(sets['minecraft:'+name+'_input']),expected)
    async def test_combined_join_resets_once_and_never_duplicates_display_ids(self):
        crafting,handle=self.crafting();self.packets.clear()
        await self.server.events.emit(PlayerJoinEvent(self.player))
        entries,resets=self.catalog();self.assertEqual(len(entries),1137)
        self.assertEqual({e['index'] for e in entries},set(range(1137)))
        self.assertEqual(sum(resets),1);self.assertTrue(resets[0])
    async def test_removing_crafting_keeps_processing_and_book_preferences(self):
        crafting,handle=self.crafting()
        await self.server.events.emit(PacketReceiveEvent(self.c,RecipeBookState(1,True,True)))
        self.packets.clear();await handle.aclose()
        entries,resets=self.catalog();self.assertEqual(len(entries),107);self.assertEqual(resets,[True,False])
        self.assertEqual([p.flags for p in self.packets if isinstance(p,RecipeBookSettings)], [12])
        self.packets.clear();await self.processing.refresh()
        self.assertEqual([p.flags for p in self.packets if isinstance(p,RecipeBookSettings)], [12])
    async def test_removing_processing_keeps_crafting_and_clears_processing_input_sets(self):
        crafting,handle=self.crafting();self.packets.clear();await self.ph.aclose()
        entries,resets=self.catalog();self.assertEqual(len(entries),1030);self.assertEqual(sum(resets),1)
        self.assertEqual([p.body for p in self.packets if isinstance(p,RecipeProperties)],[b'\x00\x00'])
    async def test_last_provider_removal_clears_client_catalog(self):
        self.packets.clear();await self.ph.aclose()
        self.assertEqual(self.catalog(),([],[True]));self.assertFalse(self.processing.book.providers)
    async def test_reentrant_processing_removal_during_combined_write_disconnects_without_deadlock(self):
        crafting,handle=self.crafting();original=Connection.send;triggered=False
        async def send(connection,packet):
            nonlocal triggered
            await original(connection,packet)
            if connection is self.c and isinstance(packet,RecipeBookAdd) and not triggered:
                triggered=True;await self.ph.aclose()
        with patch.object(Connection,'send',send):
            await asyncio.wait_for(crafting.refresh(),1)
        self.assertTrue(triggered);self.assertTrue(self.c.closing);self.assertFalse(self.processing.book.writers)
    async def test_external_removal_waits_for_old_writer_then_replaces_catalog(self):
        crafting,handle=self.crafting();original=Connection.send;entered=asyncio.Event();release=asyncio.Event();once=False
        async def send(connection,packet):
            nonlocal once
            if connection is self.c and isinstance(packet,RecipeBookAdd) and not once:
                once=True;entered.set();await release.wait()
            await original(connection,packet)
        self.packets.clear()
        with patch.object(Connection,'send',send):
            job=asyncio.create_task(crafting.refresh());await asyncio.wait_for(entered.wait(),1)
            close=asyncio.create_task(self.ph.aclose());await asyncio.sleep(0)
            self.assertFalse(close.done());release.set();await asyncio.wait_for(asyncio.gather(job,close),1)
        entries,resets=self.catalog();self.assertEqual(len(entries),1030)
        self.assertFalse(self.c.closing);self.assertFalse(self.processing.book.writers)
    async def test_standalone_invalid_book_number_restores_preferences(self):
        await self.server.events.emit(PacketReceiveEvent(self.c,RecipeBookState(3,True,False)))
        self.packets.clear();await self.server.events.emit(PacketReceiveEvent(self.c,RecipeBookState(9,False,False)))
        self.assertEqual([p.flags for p in self.packets if isinstance(p,RecipeBookSettings)],[64])
