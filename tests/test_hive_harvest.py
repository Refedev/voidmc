"""26.1 BeehiveBlock.useItemOn and harvest/beehive loot through loopback TCP."""
import unittest
from unittest.mock import patch

from mcserver import CommandEvent, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent, InventoryPacketEvent, ItemDropEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.mechanisms import MechanismsModule
from mcserver.modules.mob_abilities import MobAbilitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.gameplay import UseItemOn, read_position
from test_containers import contents
import test_respawn_anchors as fixtures


POS = fixtures.POS


def hive(level, name="bee_nest"):
    return interaction_data().by_name[name].state(facing="west", honey_level=level)


class HiveHarvestTests(unittest.IsolatedAsyncioTestCase):
    connect = fixtures.AnchorTests.connect
    click = fixtures.AnchorTests.click

    async def asyncSetUp(self):
        server = self.server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2))
        self.addAsyncCleanup(server.shutdown)
        self.home = server.create_instance("home", PlatformGenerator(radius=32), game_mode=0)
        server.default_instance = self.home
        self.inv = PlayerInventoryModule()
        self.items = ItemEntitiesModule(self.inv, auto_tick=False, physics=False)
        self.mech = MechanismsModule(self.inv, items=self.items, auto_tick=False)
        for mod in (self.inv, self.items, self.mech):
            server.install(mod)
        self.seq = 0
        server.events.on(CommandEvent, lambda e: e.player.send_message("barrier"))
        self.home.set_block(*POS, hive(5))
        self.port = (await server.start()).sockets[0].getsockname()[1]

    async def test_bee_fills_last_level_for_both_viewers_then_player_harvests(self):
        entities = LivingEntitiesModule(auto_tick=False)
        self.server.install(entities)
        abilities = MobAbilitiesModule(entities, auto_tick=False)
        self.server.install(abilities)
        self.home.set_block(*POS, hive(4))
        client, player = await self.connect()
        peer, _ = await self.connect("Bob")
        bee = entities.create(self.home, "bee", (1.5, 65., 2.5))
        abilities.on_spawn(bee)
        state = abilities._states[bee]
        state.bee_nectar = True
        observed = []
        self.server.events.on(BlocksChangedEvent, lambda e: observed.append((state.bee_nectar, e.changes)))
        starts = len(client.packets), len(peer.packets)
        with patch.object(abilities.rng, "randint", side_effect=(0, -1, 0)):
            await abilities.step()
        self.assertEqual(observed, [(False, ((POS, hive(4), hive(5)),))])
        for viewer, start in zip((client, peer), starts):
            body = PacketReader(await viewer.until("block_change", start=start))
            self.assertEqual((read_position(body), body.read_varint()), (POS, hive(5)))
        await self.inv.set_item(player, 36, self.inv.item("glass_bottle"))
        await self.click(client)
        self.assertEqual(self.home.get_block(*POS), hive(0))
        self.assertEqual(self.inv.inventories[player].held, self.inv.item("honey_bottle"))

    async def test_last_offhand_bottle_and_peer_see_same_committed_harvest(self):
        c, p = await self.connect()
        peer, _ = await self.connect("Bob")
        await self.inv.set_item(p, 45, self.inv.item("glass_bottle"))
        observed = []
        inv = self.inv.inventories[p]
        self.server.events.on(BlocksChangedEvent, lambda e: observed.append((inv.slots[45], e.changes)))
        start = len(peer.packets)
        frames = await self.click(c, hand=1)
        honey = self.inv.item("honey_bottle")
        self.assertEqual(observed, [(honey, ((POS, hive(5), hive(0)),))])
        slots = [contents(body)[2] for name, body in frames if name == "window_items"][-1]
        self.assertEqual(slots[45], honey)
        change = PacketReader(await peer.until("block_change", start=start))
        self.assertEqual((read_position(change), change.read_varint()), (POS, hive(0)))
        sound = PacketReader(await peer.until("sound_effect", start=start))
        self.assertEqual((sound.read_varint(), sound.read_string(), sound.read_bool(), sound.read_varint()),
                         (0, "minecraft:item.bottle.fill", False, 4))
        self.assertEqual(tuple(sound.read_int() for _ in range(3)), tuple(int(v*8) for v in p.position))
        self.assertFalse(self.items.items)

    async def test_stack_merges_and_immature_hive_passes(self):
        self.home.set_block(*POS, hive(5, "beehive"))
        c, p = await self.connect()
        await self.inv.set_item(p, 36, self.inv.item("glass_bottle", 3))
        await self.inv.set_item(p, 10, self.inv.item("honey_bottle", 2))
        await self.click(c)
        inv = self.inv.inventories[p]
        self.assertEqual(inv.held, self.inv.item("glass_bottle", 2))
        self.assertEqual(inv.slots[10], self.inv.item("honey_bottle", 3))
        self.assertEqual(self.home.get_block(*POS), hive(0, "beehive"))
        self.assertFalse(self.items.items)
        event = InventoryPacketEvent(p, inv, UseItemOn(0, POS, 1, (.5, 1., .5), False, False, 42))
        await self.mech.on_inventory_packet(event)
        self.assertFalse(event.handled)
        self.assertEqual(inv.held, self.inv.item("glass_bottle", 2))

    async def test_full_inventory_reserves_overflow_before_taking_bottle(self):
        c, p = await self.connect()
        inv = self.inv.inventories[p]
        inv.slots[9:45] = [self.inv.item("stone", 64)] * 36
        await self.inv.set_item(p, 36, self.inv.item("glass_bottle", 2))
        self.items.max_items = 0
        frames = await self.click(c)
        self.assertEqual(inv.held, self.inv.item("glass_bottle", 2))
        self.assertEqual(self.home.get_block(*POS), hive(5))
        self.assertFalse(any(n == "sound_effect" for n, _ in frames))
        self.items.max_items = 1
        await self.click(c)
        self.assertEqual(inv.held, self.inv.item("glass_bottle"))
        self.assertEqual(self.home.get_block(*POS), hive(0))
        product, = self.items.items
        self.assertEqual(product.stack, self.inv.item("honey_bottle"))
        self.assertEqual(self.items.reserved_count, 0)

    async def test_offhand_shears_break_and_drop_three_combs(self):
        c, p = await self.connect()
        shears = self.inv.item("shears")
        limit = self.inv.data.item_info(shears.item_id)[0]
        await self.inv.set_item(p, 45, shears.with_damage(limit-1))
        frames = await self.click(c, hand=1)
        self.assertIsNone(self.inv.inventories[p].slots[45])
        product, = self.items.items
        self.assertEqual(product.stack, self.inv.item("honeycomb", 3))
        self.assertEqual(self.home.get_block(*POS), hive(0))
        self.assertTrue(any(n == "entity_status" and b[-1] == 48 for n, b in frames))

    async def test_cancel_or_replace_hive_while_reserving_keeps_shears(self):
        c, p = await self.connect()
        tool = self.inv.item("shears", damage=7)
        await self.inv.set_item(p, 36, tool)
        remove = self.server.events.on(ItemDropEvent, lambda e: setattr(e, "cancelled", True), priority=200)
        await self.click(c)
        remove()
        self.assertEqual(self.home.get_block(*POS), hive(5))
        self.server.events.on(ItemDropEvent, lambda e: self.home.set_block(*POS, hive(2)), priority=200)
        await self.click(c)
        self.assertEqual(self.home.get_block(*POS), hive(2))
        self.assertEqual(self.inv.inventories[p].held, tool)
        self.assertEqual(self.items.reserved_count, 0)
        self.assertFalse(self.items.items)

    async def test_creative_shrinks_bottle_but_preserves_shears(self):
        c, p = await self.connect()
        await p.set_game_mode(1)
        await self.inv.set_item(p, 36, self.inv.item("glass_bottle"))
        await self.click(c)
        self.assertEqual(self.inv.inventories[p].held, self.inv.item("honey_bottle"))
        self.home.set_block(*POS, hive(5))
        shears = self.inv.item("shears", damage=8)
        await self.inv.set_item(p, 36, shears)
        await self.click(c)
        self.assertEqual(self.inv.inventories[p].held, shears)
        self.assertEqual(self.home.get_block(*POS), hive(0))

    async def test_dispenser_only_spends_after_reserving_comb_and_fills_last_bottle(self):
        pos = (1, 64, 1)
        dispenser = interaction_data().by_name["dispenser"].state(facing="south")
        self.home.set_block(*pos, dispenser)
        slots = self.mech._device_slots(self.home, pos)
        slots[0] = self.inv.item("shears")
        self.items.max_items = 0
        await self.mech._fire_dispenser(self.home, pos, dispenser)
        self.assertEqual(slots[0].damage, 0)
        self.assertEqual(self.home.get_block(*POS), hive(5))
        self.items.max_items = 1
        observed = []
        self.server.events.on(BlocksChangedEvent, lambda e: observed.append((slots[0], len(self.items.items))))
        await self.mech._fire_dispenser(self.home, pos, dispenser)
        self.assertEqual(observed, [(self.inv.item("shears", damage=1), 1)])
        self.assertEqual(self.items.items[0].stack, self.inv.item("honeycomb", 3))
        self.assertEqual(self.home.get_block(*POS), hive(0))
        self.home.set_block(*POS, hive(5))
        slots[0] = self.inv.item("glass_bottle")
        await self.mech._fire_dispenser(self.home, pos, dispenser)
        self.assertEqual(slots[0], self.inv.item("honey_bottle"))
        self.assertEqual(self.home.get_block(*POS), hive(0))
        self.assertEqual(self.items.reserved_count, 0)

    async def test_campfire_smoke_checks_central_post_and_only_one_cover(self):
        data = interaction_data().by_name
        fire = data["soul_campfire"].state(lit=True)
        smoke = self.mech._has_campfire_below
        pos = (1, 72, 2)
        self.home.set_block(1, 67, 2, fire)
        self.assertTrue(smoke(self.home, pos))
        self.home.set_block(1, 69, 2, data["stone"].default)
        self.assertFalse(smoke(self.home, pos))
        self.home.set_block(1, 69, 2, 0)
        self.home.set_block(1, 68, 2, data["white_carpet"].default)
        self.assertTrue(smoke(self.home, pos))
        self.home.set_block(1, 67, 2, data["soul_campfire"].state(lit=False))
        self.assertFalse(smoke(self.home, pos))
        self.home.set_block(1, 68, 2, 0)
        self.home.set_block(1, 66, 2, fire)
        self.home.set_block(1, 67, 2, 0)
        self.assertFalse(smoke(self.home, pos))
        self.home.set_block(1, 67, 2, data["white_carpet"].default)
        self.assertTrue(smoke(self.home, pos))
