import asyncio
import json
from pathlib import Path
import unittest

from mcserver import AdvancementCompletedEvent, CommandEvent, PlatformGenerator, PlayerJoinEvent, PlayerLeaveEvent, Server, ServerConfig
from mcserver.connection import Connection
from mcserver.events import PacketReceiveEvent
from mcserver.handlers.login import offline_uuid
from mcserver.modules.advancements import AdvancementsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, ProtocolError
from mcserver.protocol.packets.advancements import Advancement, AdvancementDisplay, SeenAdvancements, SelectAdvancementTab, UpdateAdvancements
from mcserver.protocol.packets.gameplay import ItemStack
from mcserver.protocol.state import State
from test_framework import Writer
from test_visibility import RecordingClient


NATIVE = json.loads((Path(__file__).parent / 'data/advancements_native.json').read_bytes())
ROOT = 'voidmc:field_log'
LEAF = ROOT + '/first_crop'
HEADLESS = ROOT + '/hidden_record'
FIRST, SECOND = NATIVE['instants']


def tree():
    paper, wheat_seeds = NATIVE['items']
    root = Advancement(ROOT, (('joined',),), display=AdvancementDisplay(
        'Field Notes', 'Record your visits.', ItemStack(paper, 2), background=NATIVE['background'], show_toast=False))
    leaf = Advancement(LEAF, (('planted',), ('watered', 'found')), parent=ROOT, display=AdvancementDisplay(
        'First Bed', 'Plant and tend a crop.', ItemStack(wheat_seeds), frame=2, hidden=True, x=1.25, y=-.5))
    return root, leaf, Advancement(HEADLESS, (('check_a', 'check_b'),), parent=LEAF)


def encode(packet):
    writer = PacketWriter()
    packet.write(writer)
    return writer.getvalue().hex()


def row(*, planted=FIRST, watered=None, found=None):
    return LEAF, (('planted', planted), ('watered', watered), ('found', found))


def toast_flags(writer):
    stream, flags = PacketReader(bytes(writer.data)), []
    while stream.remaining():
        frame = PacketReader(stream.read_bytes(stream.read_varint()))
        assert frame.read_varint() == UpdateAdvancements.ID
        flags.append(frame.read_rest()[-1])
    return flags


class AdvancementCodecTests(unittest.TestCase):
    def test_native_graph_progress_removal_and_tab_packets(self):
        self.assertEqual((UpdateAdvancements.ID, SelectAdvancementTab.ID, SeenAdvancements.ID),
                         tuple(NATIVE['packets'].values()))
        packets = {
            'tree': UpdateAdvancements(True, tree(), progress=(row(),), show_toasts=False),
            'grant': UpdateAdvancements(progress=(row(found=SECOND),)),
            'remove': UpdateAdvancements(removed=(LEAF,), show_toasts=False),
            'reset': UpdateAdvancements(reset=True, show_toasts=False),
            'select': SelectAdvancementTab(ROOT),
            'clear_tab': SelectAdvancementTab(None),
        }
        for label, packet in packets.items():
            self.assertEqual(encode(packet), NATIVE[label], label)
        for label, expected in (('opened', SeenAdvancements(0, ROOT)), ('closed', SeenAdvancements(1))):
            reader = PacketReader(bytes.fromhex(NATIVE[label]))
            self.assertEqual(SeenAdvancements.read(reader), expected)
            self.assertFalse(reader.remaining())

    def test_invalid_tabs_and_definitions_are_rejected_at_their_boundaries(self):
        with self.assertRaises(ProtocolError):
            SeenAdvancements.read(PacketReader(b'\x02'))
        bad_tab = PacketWriter().write_varint(0).write_string('bad^tab').getvalue()
        with self.assertRaises(ProtocolError):
            SeenAdvancements.read(PacketReader(bad_tab))
        for invalid in ('bare', 'VoidMC:uppercase', 'voidmc:' + 'f' * 260):
            with self.assertRaises(ValueError):
                Advancement(invalid, (('joined',),))
        with self.assertRaises(ValueError):
            Advancement(ROOT, ((),))
        with self.assertRaises(ValueError):
            Advancement(ROOT, (tuple(str(i) for i in range(65)),))
        with self.assertRaises(ValueError):
            encode(UpdateAdvancements(progress=(row(found=1 << 63),)))
        root, leaf, _ = tree()
        with self.assertRaises(ValueError):
            AdvancementsModule((leaf, root))
        with self.assertRaises(ValueError):
            AdvancementsModule((root, root))


class AdvancementSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.connections = []

    async def asyncTearDown(self):
        for connection in self.connections:
            await connection.play.on_close()
            await connection.close()
        await self.server.shutdown()

    async def player(self, name, writer=None):
        conn = Connection(self.server, asyncio.StreamReader(), writer if writer is not None else Writer())
        conn.set_state(State.PLAY)
        conn.username, conn.uuid = name, offline_uuid(name)
        conn.entity_id = self.server.next_entity_id()
        conn.play.joined = True
        self.connections.append(conn)
        await self.server.events.emit(PlayerJoinEvent(conn.play.player))
        return conn.play.player

    async def test_profile_and_criterion_limits_apply_without_tasks(self):
        initial_tasks = asyncio.all_tasks()
        module = AdvancementsModule(tree(), max_profiles=2, max_criteria=1, clock=lambda: FIRST)
        handle = self.server.install(module)
        active, soon_offline = await self.player('Active'), await self.player('Offline')
        duplicate, overflow = await self.player('Active'), await self.player('Overflow')
        self.assertTrue(await module.grant(active, ROOT, 'joined'))
        self.assertFalse(await module.grant(active, LEAF, 'planted'))
        self.assertFalse(await module.grant(duplicate, ROOT, 'joined'))
        self.assertFalse(await module.grant(overflow, ROOT, 'joined'))
        self.assertTrue(await module.grant(soon_offline, LEAF, 'planted'))
        await soon_offline.connection.play.on_close()
        self.assertTrue(await module.grant(overflow, ROOT, 'joined'))
        self.assertFalse(module._offline)
        self.assertTrue(await module.revoke(active, ROOT, 'joined'))
        self.assertTrue(await module.grant(active, LEAF, 'planted'))
        self.assertEqual(module.progress(active, LEAF), row()[1])
        self.assertEqual(asyncio.all_tasks(), initial_tasks)
        await handle.aclose()
        self.assertFalse(module._sessions or module._offline or hasattr(self.server, '_advancements_service'))

    async def test_progress_write_order_and_one_toast_for_concurrent_completion(self):
        class GateWriter(Writer):
            def __init__(self):
                super().__init__()
                self.entered, self.release = asyncio.Event(), asyncio.Event()

            async def drain(self):
                if self.stall:
                    self.entered.set()
                    await self.release.wait()

        module = AdvancementsModule(tree(), clock=lambda: FIRST)
        self.server.install(module)
        writer = GateWriter()
        owner = await self.player('Grower', writer)
        completed = asyncio.Event()
        self.server.events.on(AdvancementCompletedEvent, lambda event: completed.set())
        writer.data.clear()
        writer.stall = True
        first = asyncio.create_task(module.grant(owner, LEAF, 'planted'))
        await asyncio.wait_for(writer.entered.wait(), 1)
        second = asyncio.create_task(module.grant(owner, LEAF, 'found'))
        await asyncio.wait_for(completed.wait(), 1)
        writer.release.set()
        self.assertEqual(await asyncio.gather(first, second), [True, True])
        self.assertTrue(await module.grant(owner, LEAF, 'watered'))
        self.assertTrue(module.is_complete(owner, LEAF))
        self.assertFalse(module._session(owner).dirty)
        self.assertEqual(toast_flags(writer), [0, 1, 0])

    async def test_cancelled_publication_preserves_committed_progress_for_sync(self):
        module = AdvancementsModule(tree(), clock=lambda: FIRST)
        self.server.install(module)
        player = await self.player('Collector')
        writer = player.connection.writer
        await module.grant(player, LEAF, 'planted')
        writer.data.clear()
        writer.stall = True
        pending = asyncio.create_task(module.grant(player, LEAF, 'found'))
        async with asyncio.timeout(1):
            while not writer.data:
                await asyncio.sleep(0)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertEqual(module.progress(player, LEAF), row(found=FIRST)[1])
        self.assertTrue(module._session(player).dirty)
        writer.stall = False
        self.assertTrue(await module.sync(player))
        self.assertFalse(module._session(player).dirty)
        self.assertEqual(toast_flags(writer), [1, 0])


class AdvancementTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_awards_only_committed_meals_and_zombie_deaths(self):
        from mcserver import ItemConsumeEvent
        from mcserver.demo_advancements import MEAL, ROOT as DEMO_ROOT, ZOMBIE, install_demo_advancements
        from mcserver.modules.entities import LivingEntitiesModule
        from mcserver.modules.food import FoodModule
        from mcserver.modules.player_inventory import PlayerInventoryModule
        from mcserver.modules.vitals import VitalsModule
        from mcserver.protocol.packets.gameplay import UseItem
        from test_vitals import Clock

        server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2))
        world = server.create_instance('demo', PlatformGenerator(radius=16), game_mode=0)
        server.default_instance = world
        clock = Clock()
        inventory = PlayerInventoryModule()
        vitals = VitalsModule(clock=clock)
        entities = LivingEntitiesModule(clock=clock)
        food = FoodModule(inventory, vitals, auto_tick=False)
        for module in (inventory, vitals, entities, food):
            server.install(module)
        board = install_demo_advancements(server, meals=True, zombies=True)
        server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await server.start()
        self.addAsyncCleanup(server.shutdown)
        client = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(client.close)
        await client.configure('Explorer')
        await client.load()
        await client.barrier()
        player, = world.players
        self.assertTrue(board.is_complete(player, DEMO_ROOT))

        async def eat(sequence):
            payload = PacketWriter().write_varint(0).write_varint(sequence).write_float(0.).write_float(0.).getvalue()
            await client.send(UseItem.ID, payload)
            await client.barrier()
            clock.advance(1.601)
            await food.queue.step()
            await client.barrier()

        await vitals.set_food(player, 10, 0.)
        await inventory.set_item(player, 36, inventory.item('apple', 2))
        unsubscribe = server.events.on(ItemConsumeEvent, lambda event: setattr(event, 'cancelled', True))
        await eat(1)
        unsubscribe()
        self.assertFalse(board.is_complete(player, MEAL))
        self.assertEqual(inventory.inventories[player].held.count, 2)
        start = len(client.packets)
        await eat(2)
        self.assertTrue(board.is_complete(player, MEAL))
        self.assertEqual(inventory.inventories[player].held.count, 1)
        await client.until('advancements', lambda body: MEAL.encode() in body and body[-1] == 1, start=start)

        cow = await entities.spawn(world, 'cow', (2.5, 64., .5), max_health=1.)
        self.assertTrue(await entities.damage(cow, 2., attacker=player))
        self.assertFalse(board.is_complete(player, ZOMBIE))
        zombie = await entities.spawn(world, 'zombie', (3.5, 64., .5), max_health=1.)
        start = len(client.packets)
        self.assertTrue(await entities.damage(zombie, 2., attacker=player))
        self.assertTrue(board.is_complete(player, ZOMBIE))
        await client.until('advancements', lambda body: ZOMBIE.encode() in body and body[-1] == 1, start=start)

    async def test_tabs_progress_isolation_reconnect_and_live_removal(self):
        server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=8))
        world = server.create_instance('advancements', PlatformGenerator(radius=16), game_mode=0)
        server.default_instance = world
        now = FIRST
        entries = tree()
        module = AdvancementsModule(entries, clock=lambda: now)
        handle = server.install(module)
        completed = []
        server.events.on(AdvancementCompletedEvent,
                         lambda event: completed.append((event.player, event.advancement.id, event.criterion)))
        server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        listener = await server.start()
        self.addAsyncCleanup(server.shutdown)
        port = listener.sockets[0].getsockname()[1]

        async def connect(name):
            client = await RecordingClient.open(port)
            self.addAsyncCleanup(client.close)
            await client.configure(name)
            await client.load()
            await client.barrier()
            player = next(player for player in world.players if player.username == name)
            return client, player

        first, player = await connect('Grower')
        second, observer = await connect('Observer')
        initial = encode(UpdateAdvancements(True, entries, show_toasts=False))
        for client in (first, second):
            self.assertEqual((await client.until('advancements')).hex(), initial)

        await first.send(SeenAdvancements.ID, bytes.fromhex(NATIVE['opened']))
        self.assertEqual((await first.until('select_advancement_tab')).hex(), NATIVE['select'])
        start = len(first.packets)
        await first.send(SeenAdvancements.ID, bytes.fromhex(NATIVE['closed']))
        missing = PacketWriter().write_varint(0).write_string('voidmc:missing').getvalue()
        await first.send(SeenAdvancements.ID, missing)
        await first.barrier()
        self.assertFalse(any(name == 'select_advancement_tab' for name, _ in first.packets[start:]))
        child = PacketWriter().write_varint(0).write_string(LEAF).getvalue()
        await first.send(SeenAdvancements.ID, child)
        self.assertEqual((await first.until('select_advancement_tab', start=start)).hex(), NATIVE['clear_tab'])

        self.assertTrue(await module.grant(player, LEAF, 'planted'))
        partial = await first.until('advancements', start=start)
        self.assertFalse(partial[-1])
        now = SECOND
        self.assertTrue(await module.grant(player, LEAF, 'found'))
        granted = await first.until('advancements', lambda body: bool(body[-1]), start=start)
        self.assertEqual(granted.hex(), NATIVE['grant'])
        self.assertFalse(await module.grant(player, LEAF, 'found'))
        self.assertTrue(await module.grant(player, LEAF, 'watered'))
        self.assertEqual(completed, [(player, LEAF, 'found')])
        self.assertTrue(await module.revoke(player, LEAF, 'watered'))
        self.assertTrue(module.is_complete(player, LEAF))
        self.assertFalse(module.is_complete(observer, LEAF))
        await second.barrier()
        self.assertEqual([packet for name, packet in second.packets if name == 'advancements'], [bytes.fromhex(initial)])

        left = asyncio.Event()
        server.events.on(PlayerLeaveEvent, lambda event: left.set() if event.player is player else None)
        await first.close()
        await asyncio.wait_for(left.wait(), 3)
        again, returned = await connect('Grower')
        self.assertIsNot(returned, player)
        self.assertEqual((await again.until('advancements')).hex(),
                         encode(UpdateAdvancements(True, entries, progress=(row(found=SECOND),), show_toasts=False)))
        self.assertTrue(module.is_complete(returned, LEAF))
        starts = [len(client.packets) for client in (again, second)]
        await handle.aclose()
        for client, offset in zip((again, second), starts):
            self.assertEqual((await client.until('advancements', start=offset)).hex(), NATIVE['reset'])
        self.assertFalse(module._sessions or module._offline or hasattr(server, '_advancements_service'))
