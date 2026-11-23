"""Death loot on a loopback connection with real chunk ACKs and respawn requests."""
import asyncio
import random
import unittest

from mcserver import PlatformGenerator, PlayerLeaveEvent, PlayerLoginEvent, PlayerRespawnEvent
from mcserver.modules.crafting import CraftingModule
from mcserver.modules.death import PlayerDeathModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.vitals import ClientCommand
from test_containers import contents
from test_items import metadata, spawn
from test_visibility import RecordingClient
from test_vitals import health, respawn
import test_crafting as crafting_fixture
import test_player_motion_tcp as motion_fixture


def frames(client, start, name):
    return [body for packet, body in client.packets[start:] if packet == name]


def balance(body):
    reader = PacketReader(body)
    result = reader.read_float(), reader.read_varint(), reader.read_varint()
    if reader.remaining():
        raise AssertionError('unexpected XP fields')
    return result


class DeathTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await motion_fixture.PlayerMotionTCPTests.asyncSetUp(self)
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, physics=False, auto_tick=False, clock=self.clock)
        self.server.install(self.items)
        self.xp = ExperienceModule(self.vitals, physics=False, auto_tick=False, clock=self.clock,
                                   rng=random.Random(4))
        self.server.install(self.xp)
        self.death = PlayerDeathModule(self.vitals, self.items, experience=self.xp,
                                      auto_tick=False, rng=random.Random(42))
        self.server.install(self.death)

    asyncTearDown = motion_fixture.PlayerMotionTCPTests.asyncTearDown
    client = motion_fixture.PlayerMotionTCPTests.client
    move = motion_fixture.PlayerMotionTCPTests.move

    async def kill(self, player, client):
        self.assertTrue(await self.vitals.damage(player, 1000., bypass_immunity=True))
        await client.until('death_combat_event', lambda body: PacketReader(body).read_varint() == player.entity_id)
        await client.barrier()

    async def request_respawn(self, client):
        start = len(client.packets)
        await client.send(ClientCommand.ID, b'\x00')
        result = respawn(await client.until('respawn', start=start))
        chunks, sizes, _ = await client.load()
        self.assertEqual((len(chunks), sum(sizes)), (25, 25))
        await client.barrier()
        return start, result

    async def test_victim_and_neighbor_see_loot_only_in_their_instance(self):
        victim, player = await self.client()
        neighbor, _ = await self.client((4.5, 64., .5))
        arena = self.server.create_instance('arena', PlatformGenerator(radius=32))
        remove = self.server.events.on(PlayerLoginEvent, lambda event: setattr(event, 'instance', arena))
        remote = await RecordingClient.open(self.port)
        self.clients.append(remote)
        try:
            await remote.configure('Remote')
            await remote.load()
            await remote.barrier()
        finally:
            remove()
        self.assertEqual({p.username for p in arena.players}, {'Remote'})
        stone = self.inventory.item('stone', 7)
        await self.inventory.set_item(player, 36, stone)
        await self.vitals.set_experience(player, .25, 1, 8)
        await victim.barrier()
        starts = [len(c.packets) for c in (victim, neighbor, remote)]
        await self.kill(player, victim)
        await neighbor.barrier()
        await remote.barrier()
        self.assertEqual(health(frames(victim, starts[0], 'update_health')[-1])[0], 0.)
        for client, start in zip((victim, neighbor), starts):
            entities = [spawn(body) for body in frames(client, start, 'spawn_entity')]
            item, orb = sorted(entities, key=lambda entity: -entity['type'])
            self.assertEqual((item['type'], orb['type']), (71, 49))
            self.assertAlmostEqual(item['position'][1], 65.32, places=5)
            self.assertAlmostEqual(item['velocity'][1], .2, delta=.0001)
            by_id = {PacketReader(body).read_varint(): body for body in frames(client, start, 'entity_metadata')}
            self.assertEqual(metadata(by_id[item['id']])[1][8], (7, stone))
            reader = PacketReader(by_id[orb['id']])
            self.assertEqual((reader.read_varint(), reader.read_ubyte(), reader.read_varint(), reader.read_varint()),
                             (orb['id'], 8, 1, 7))
        self.assertEqual(frames(remote, starts[2], 'spawn_entity'), [])
        self.assertEqual(frames(remote, starts[2], 'entity_metadata'), [])

    async def test_respawn_resets_hud_inventory_and_loot_can_be_collected_after_delay(self):
        client, player = await self.client()
        self.server.events.on(PlayerRespawnEvent, lambda event: setattr(event, 'position', (5.5, 64., .5)))
        stone = self.inventory.item('stone', 7)
        await self.inventory.set_item(player, 36, stone)
        await self.vitals.set_experience(player, .25, 1, 8)
        await self.kill(player, client)
        item, = self.items.items
        self.clock.advance(1.99)
        start, result = await self.request_respawn(client)
        self.assertEqual(result['death'][1], (0, 64, 0))
        self.assertEqual(health(frames(client, start, 'update_health')[-1]), (20., 20, 5.))
        self.assertEqual(balance(frames(client, start, 'experience')[-1]), (0., 0, 0))
        _, _, slots, cursor = contents(frames(client, start, 'window_items')[-1])
        self.assertEqual(slots, (None,) * 46)
        self.assertIsNone(cursor)
        await self.move(client, (.5, 64., .5))
        await client.barrier()
        self.assertEqual(self.items.items, (item,))
        self.clock.advance(.011)
        start = len(client.packets)
        await self.move(client, (.6, 64., .5))
        await client.barrier()
        collect = await client.until('collect', lambda b: PacketReader(b).read_varint() == item.entity_id, start)
        reader = PacketReader(collect)
        self.assertEqual(tuple(reader.read_varint() for _ in range(3)), (item.entity_id, player.entity_id, 7))
        self.assertIn(stone, contents(frames(client, start, 'window_items')[-1])[2])
        self.assertFalse(self.items.items)

    async def test_keep_inventory_resends_original_inventory_and_xp_after_respawn(self):
        self.death.keep_inventory = True
        client, player = await self.client()
        sword = self.inventory.item('diamond_sword')
        await self.inventory.set_item(player, 45, sword)
        await self.vitals.set_experience(player, .5, 4, 51)
        await client.barrier()
        before_death = len(client.packets)
        await self.kill(player, client)
        start, _ = await self.request_respawn(client)
        self.assertEqual(contents(frames(client, start, 'window_items')[-1])[2][45], sword)
        self.assertEqual(balance(frames(client, start, 'experience')[-1]), (.5, 4, 51))
        self.assertEqual(frames(client, before_death, 'spawn_entity'), [])

    async def test_high_altitude_death_still_sends_respawn_and_chunks(self):
        client, player = await self.client()
        height = 29_999_999.5
        start = len(client.packets)
        await player.teleport(.5, height, .5)
        await motion_fixture.PlayerMotionTCPTests.correction(self, client, start)
        await client.barrier()
        await self.inventory.set_item(player, 36, self.inventory.item('stone'))
        await self.kill(player, client)
        self.assertEqual(len(self.items.items), 1)
        self.assertLess(self.items.items[0].y, 30_000_000.)
        _, result = await self.request_respawn(client)
        self.assertEqual(result['death'][1], (0, (int(height) + 2048) % 4096 - 2048, 0))
        self.assertEqual(player.position, (.5, 64., .5))

    async def test_curse_destroys_only_the_cursed_item_and_preserves_sword_wire_components(self):
        client, player = await self.client()
        sword = self.inventory.item('diamond_sword', enchantments={'sharpness': 3})
        cursed = self.inventory.item('diamond_boots', enchantments={'vanishing_curse': 1})
        await self.inventory.set_item(player, 8, cursed)
        await self.inventory.set_item(player, 36, sword)
        await client.barrier()
        start = len(client.packets)
        await self.kill(player, client)
        body, = frames(client, start, 'spawn_entity')
        entity = spawn(body)
        reader = PacketReader(await client.until('entity_metadata',
                              lambda b: PacketReader(b).read_varint() == entity['id'], start))
        self.assertEqual((reader.read_varint(), reader.read_ubyte(), reader.read_varint()), (entity['id'], 8, 7))
        self.assertEqual((reader.read_varint(), reader.read_varint()), (1, sword.item_id))
        self.assertEqual(tuple(reader.read_varint() for _ in range(4)), (1, 0, 13, 1))
        self.assertEqual((reader.read_varint(), reader.read_varint()), sword.enchantments[0])
        self.assertEqual(reader.read_rest(), b'\x05\x08\x01\xff')

    async def test_workbench_cursor_and_input_drop_without_result_duplication(self):
        self.module = CraftingModule(self.inventory)
        self.server.install(self.module)
        client, player = await self.client()
        log = self.inventory.item('oak_log', 3)
        dirt = self.inventory.item('dirt', 2)
        await self.inventory.set_item(player, 9, log)
        await self.inventory.set_item(player, 10, dirt)
        self.assertTrue(await self.module.open(player))
        await client.barrier()
        for slot in (10, 1, 11):
            await crafting_fixture.CraftingNetworkTests.click(self, client, player, slot)
        _, _, slots, cursor = contents(frames(client, 0, 'window_items')[-1])
        self.assertEqual((slots[0], slots[1], cursor), (self.inventory.item('oak_planks', 4), log, dirt))
        start = len(client.packets)
        await self.kill(player, client)
        ids = {spawn(body)['id'] for body in frames(client, start, 'spawn_entity')}
        drops = [metadata(body)[1][8][1] for body in frames(client, start, 'entity_metadata')
                 if PacketReader(body).read_varint() in ids]
        self.assertCountEqual(drops, [dirt, log])
        _, _, slots, cursor = contents(frames(client, start, 'window_items')[-1])
        self.assertEqual(slots, (None,) * 46)
        self.assertIsNone(cursor)

    async def test_pending_loot_reaches_observer_after_victim_disconnects(self):
        client, player = await self.client()
        observer, _ = await self.client((4.5, 64., .5))
        stone = self.inventory.item('stone', 3)
        await self.inventory.set_item(player, 36, stone)
        self.items.max_items = 0
        start = len(observer.packets)
        await self.kill(player, client)
        await observer.barrier()
        self.assertEqual(frames(observer, start, 'spawn_entity'), [])
        self.assertEqual(self.death.pending_count, 1)
        left = asyncio.Event()
        self.server.events.on(PlayerLeaveEvent, lambda event: left.set() if event.player is player else None)
        await client.close()
        self.clients.remove(client)
        await asyncio.wait_for(left.wait(), 2)
        self.items.max_items = 1
        self.clock.advance(.3)
        await self.death.tick()
        await observer.barrier()
        body, = frames(observer, start, 'spawn_entity')
        item_id = spawn(body)['id']
        body = await observer.until('entity_metadata', lambda b: PacketReader(b).read_varint() == item_id, start)
        self.assertEqual(metadata(body)[1][8], (7, stone))
        self.assertEqual((self.death.pending_count, self.death.pending_bytes), (0, 0))
