import asyncio
import unittest

from mcserver import (
    BlockInteractEvent,
    BlocksChangedEvent,
    GameplayOptions,
    MobDefinition,
    MobRegistryModule,
    PacketReceiveEvent,
    PlayerJoinEvent,
    Server,
    VanillaPreset,
    WorkstationsModule,
    WorldOptions,
)
from mcserver.connection import Connection
from mcserver.game_data import game_data
from mcserver.handlers.login import offline_uuid
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.entity_interaction import EntityInteractionModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import (
    CloseContainer,
    ContainerButtonClick,
    ContainerClick,
    ContainerContent,
    EntityInteract,
    ItemStack,
    NameItem,
    OpenScreen,
    UseItemOn,
    read_untrusted_slot,
)
from mcserver.protocol.packets.processing import WindowProperty
from mcserver.protocol.state import State
from mcserver.world import PlatformGenerator
from test_survival import Clock, Writer


async def _make_player(server, world, username: str, *, game_mode: int = 0, pos=(0.5, 64.0, 0.5)):
    conn = Connection(server, asyncio.StreamReader(), Writer())
    conn.set_state(State.PLAY)
    conn.username = username
    conn.uuid = offline_uuid(username)
    conn.entity_id = server.next_entity_id()
    h = conn.play
    h.instance = world
    h.joined = True
    h.player.game_mode = game_mode
    h.x, h.y, h.z = pos
    h.on_ground = True
    h.tracker.update(0, 0, 2)
    h._confirmed_center = (0, 0)
    h._confirmed_radius = 2
    world.players.add(h.player)
    await server.events.emit(PlayerJoinEvent(h.player))
    return h.player


class CustomNameCodecTests(unittest.TestCase):
    def test_custom_name_component_round_trip_and_validation(self):
        gdata = game_data()
        sword = ItemStack(gdata.item_id("diamond_sword"), 1).with_custom_name("Excalibur")
        self.assertEqual(sword.custom_name, "Excalibur")
        self.assertTrue(gdata.valid_item(sword))

        trusted = PacketWriter()
        sword.write(trusted)
        self.assertGreater(len(trusted.getvalue()), 0)

        w = (
            PacketWriter()
            .write_varint(sword.count)
            .write_varint(sword.item_id)
            .write_varint(len(sword.components))
            .write_varint(0)
        )
        for kind, payload in sword.components:
            w.write_varint(kind).write_varint(len(payload)).write_bytes(payload)
        decoded = read_untrusted_slot(PacketReader(w.getvalue()))
        self.assertEqual(decoded.custom_name, "Excalibur")
        self.assertEqual(decoded, sword)

        cleared = sword.with_custom_name(None)
        self.assertIsNone(cleared.custom_name)

        bad = ItemStack(gdata.item_id("diamond_sword"), 1, ((6, b"\x01\x00"),))
        self.assertFalse(gdata.valid_item(bad))


class MobRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance("lobby", PlatformGenerator(radius=16), game_mode=0)
        self.server.default_instance = self.world
        self.entities = LivingEntitiesModule(auto_tick=False)
        self.server.install(self.entities)
        self.motion = LivingPhysicsModule(self.entities, auto_tick=False)
        self.server.install(self.motion)
        self.vitals = VitalsModule(hurt_interval=0.0)
        self.server.install(self.vitals)
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False)
        self.server.install(self.items)
        self.experience = ExperienceModule(self.vitals, auto_tick=False)
        self.server.install(self.experience)
        self.interactions = EntityInteractionModule(self.inventory, self.entities, vitals=self.vitals)
        self.server.install(self.interactions)
        self.registry = MobRegistryModule(
            self.entities,
            motion=self.motion,
            vitals=self.vitals,
            items=self.items,
            experience=self.experience,
            auto_tick=False,
        )
        self.server.install(self.registry)

    async def asyncTearDown(self):
        await self.server.shutdown()

    async def test_hostile_neutral_drops_xp_villager_and_custom_mob(self):
        player = await _make_player(self.server, self.world, "Steve", game_mode=0)
        await self.entities.refresh(instance=self.world)

        # Spider: default registration, 16 HP, hostile pursuit/attack
        spider = await self.entities.spawn(self.world, "spider", (0.5, 64.0, 0.8))
        self.assertTrue(self.registry.track(spider))
        self.assertEqual(spider.max_health, 16.0)
        self.assertEqual(spider.health, 16.0)

        await self.registry.tick()
        self.assertLess(self.vitals.get(player).health, 20.0)

        # Enderman: neutral until provoked, 40 HP, drops ender_pearl + XP
        enderman = await self.entities.spawn(self.world, "enderman", (0.8, 64.0, 0.5))
        self.assertTrue(self.registry.track(enderman))
        self.assertEqual(enderman.max_health, 40.0)
        health_before = self.vitals.get(player).health
        await self.registry.tick()
        self.assertEqual(self.vitals.get(player).health, health_before)  # passive before hit

        # Player hits enderman -> enderman retaliates
        await self.entities.damage(enderman, 2.0, attacker=player)
        await self.registry.tick()
        self.assertLess(self.vitals.get(player).health, health_before)

        # Kill enderman -> XP orb spawned (respects mob_drops default True)
        await self.entities.damage(enderman, 100.0, attacker=player, bypass_immunity=True)
        self.assertTrue(enderman.dead)
        self.assertTrue(self.experience.orbs)

        # Villager right-click triggers default dialogue
        villager = await self.entities.spawn(self.world, "villager", (1.2, 64.0, 0.5))
        self.registry.track(villager)
        await self.entities.refresh(instance=self.world)
        before_pkts = len(player.connection.writer.data)
        await self.server.events.emit(
            PacketReceiveEvent(
                player.connection,
                EntityInteract(villager.entity_id, 0, (0.0, 0.5, 0.0), False),
            )
        )
        new_pkts = player.connection.writer.data[before_pkts:]
        self.assertTrue(any(b"Villager: Hmm" in body for body in new_pkts))

        # Dynamic custom mob registration
        interacted = []
        self.registry.register(
            MobDefinition(
                name="pig",
                max_health=30.0,
                hostile=False,
                neutral=False,
                drops=(("cooked_porkchop", 2, 2),),
                xp=3,
                on_interact=lambda p, e, item, hand: bool(interacted.append(p.username) or True),
            )
        )
        pig = await self.entities.spawn(self.world, "pig", (1.5, 64.0, 0.5))
        self.registry.track(pig)
        self.assertEqual(pig.max_health, 30.0)
        await self.server.events.emit(
            PacketReceiveEvent(
                player.connection,
                EntityInteract(pig.entity_id, 0, (0.0, 0.5, 0.0), False),
            )
        )
        self.assertEqual(interacted, ["Steve"])

    async def test_preset_installs_hud_mob_registry_and_workstations(self):
        preset_server = Server()
        try:
            runtime = VanillaPreset.creative().install(preset_server)
            self.assertIsNotNone(runtime.server.service("hud"))
            self.assertIsNotNone(runtime.server.service("mob_registry"))
            self.assertIsNotNone(runtime.server.service("workstations"))
            spider = runtime.server.service("entities").create(
                runtime.lobby, "spider", (0.5, 64.0, 0.5)
            )
            runtime.mob_activators.activate(spider)
            self.assertEqual(spider.max_health, 16.0)
        finally:
            await preset_server.shutdown()


class WorkstationsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.world = self.server.create_instance("world", PlatformGenerator(radius=16), game_mode=0)
        self.server.default_instance = self.world
        self.clock = Clock()
        self.vitals = VitalsModule(clock=self.clock)
        self.server.install(self.vitals)
        self.inventory = PlayerInventoryModule()
        self.server.install(self.inventory)
        self.items = ItemEntitiesModule(self.inventory, auto_tick=False, clock=self.clock)
        self.server.install(self.items)
        self.experience = ExperienceModule(self.vitals, auto_tick=False, clock=self.clock)
        self.server.install(self.experience)
        self.workstations = WorkstationsModule(
            self.inventory,
            items=self.items,
            experience=self.experience,
            campfire_cook_seconds=10.0,
            auto_tick=False,
            clock=self.clock,
        )
        self.server.install(self.workstations)
        self.player = await _make_player(self.server, self.world, "Crafter", game_mode=0)
        self.inv = self.inventory.inventories[self.player]
        self.idata = interaction_data()
        self.seq = 0

    async def asyncTearDown(self):
        await self.server.shutdown()

    async def _use_on(self, pos: tuple[int, int, int]):
        self.seq += 1
        pkt = UseItemOn(0, pos, 1, (0.5, 0.5, 0.5), False, False, self.seq)
        await self.server.events.emit(PacketReceiveEvent(self.player.connection, pkt))

    async def test_campfire_cooking_and_extinguish_drop(self):
        pos = (1, 64, 1)
        lit_campfire = self.idata.by_name["campfire"].state(lit=True)
        self.world.set_block(*pos, lit_campfire)
        beef_id = self.inventory.data.item_id("beef")
        cooked_beef_id = self.inventory.data.item_id("cooked_beef")
        await self.inventory.set_item(self.player, 36, ItemStack(beef_id, 3))

        await self._use_on(pos)
        self.assertEqual(self.inv.slots[36].count, 2)
        self.assertEqual(len(self.workstations.campfire_items(self.world, pos)), 1)

        # Advance clock past cook duration and step deadline queue
        self.clock.now += 10.5
        await self.workstations.queue.step()
        self.assertEqual(len(self.workstations.campfire_items(self.world, pos)), 0)
        self.assertTrue(any(e.stack.item_id == cooked_beef_id for e in self.items.items))

        # Place another raw beef then break campfire -> drops raw beef
        await self._use_on(pos)
        self.assertEqual(len(self.workstations.campfire_items(self.world, pos)), 1)
        await self.server.events.emit(
            BlocksChangedEvent(self.world, ((pos, lit_campfire, 0),))
        )
        self.world.set_block(*pos, 0)
        self.assertEqual(len(self.workstations.campfire_items(self.world, pos)), 0)
        self.assertTrue(any(e.stack.item_id == beef_id for e in self.items.items))

    async def test_anvil_rename_and_repair(self):
        pos = (2, 64, 1)
        self.world.set_block(*pos, self.idata.by_name["anvil"].default)
        await self.vitals.set_experience(self.player, 0.0, level=10, total=200)
        pick_id = self.inventory.data.item_id("diamond_pickaxe")
        damaged1 = ItemStack(pick_id, 1).with_damage(500)
        damaged2 = ItemStack(pick_id, 1).with_damage(500)
        await self.inventory.set_item(self.player, 36, damaged1)
        await self.inventory.set_item(self.player, 37, damaged2)

        await self._use_on(pos)
        session = self.workstations._sessions[self.player]
        self.assertEqual(session.kind, "anvil")

        # Shift-click both pickaxes into anvil slots 0 & 1
        # Slot mapping: [0, 1, 2 (out), *inv[9:45]] -> hotbar 36 is slot 30, 37 is slot 31
        await self.server.events.emit(
            PacketReceiveEvent(self.player.connection, ContainerClick(session.window, session.state, 30, 0, 1))
        )
        await self.server.events.emit(
            PacketReceiveEvent(self.player.connection, ContainerClick(session.window, session.state, 31, 0, 1))
        )
        self.assertIsNotNone(session.slots[2])
        self.assertEqual(session.cost, 2)  # repair only
        self.assertLess(session.slots[2].damage, 500)

        # Rename via NameItem packet
        await self.server.events.emit(PacketReceiveEvent(self.player.connection, NameItem("Miner")))
        self.assertEqual(session.cost, 3)
        self.assertEqual(session.slots[2].custom_name, "Miner")

        # Take output via normal click on slot 2 -> goes to cursor and deducts XP levels
        await self.server.events.emit(
            PacketReceiveEvent(self.player.connection, ContainerClick(session.window, session.state, 2, 0, 0))
        )
        self.assertIsNotNone(self.inv.cursor)
        self.assertEqual(self.inv.cursor.custom_name, "Miner")
        self.assertEqual(self.vitals.get(self.player).level, 7)
        self.assertIsNone(session.slots[0])
        self.assertIsNone(session.slots[1])

        await self.server.events.emit(PacketReceiveEvent(self.player.connection, CloseContainer(session.window)))
        self.assertNotIn(self.player, self.workstations._sessions)

    async def test_stonecutter_select_and_cut(self):
        pos = (3, 64, 1)
        self.world.set_block(*pos, self.idata.by_name["stonecutter"].default)
        stone_id = self.inventory.data.item_id("stone")
        slab_id = self.inventory.data.item_id("stone_slab")
        stairs_id = self.inventory.data.item_id("stone_stairs")
        await self.inventory.set_item(self.player, 36, ItemStack(stone_id, 4))

        await self._use_on(pos)
        session = self.workstations._sessions[self.player]
        self.assertEqual(session.kind, "stonecutter")

        # Shift-click hotbar slot 36 -> station slots [0, 1(out), *inv[9:45]] => slot 29
        await self.server.events.emit(
            PacketReceiveEvent(self.player.connection, ContainerClick(session.window, session.state, 29, 0, 1))
        )
        self.assertEqual(session.slots[0], ItemStack(stone_id, 4))
        self.assertEqual(session.slots[1], ItemStack(slab_id, 2))  # first option: 2 stone_slabs

        # Select option 1 (stone_stairs) via ContainerButtonClick
        await self.server.events.emit(
            PacketReceiveEvent(self.player.connection, ContainerButtonClick(session.window, 1))
        )
        self.assertEqual(session.slots[1], ItemStack(stairs_id, 1))

        # Take 1 stair via click on slot 1
        await self.server.events.emit(
            PacketReceiveEvent(self.player.connection, ContainerClick(session.window, session.state, 1, 0, 0))
        )
        self.assertEqual(self.inv.cursor, ItemStack(stairs_id, 1))
        self.assertEqual(session.slots[0], ItemStack(stone_id, 3))

        # Close returns remaining 3 stone to player inventory
        await self.server.events.emit(PacketReceiveEvent(self.player.connection, CloseContainer(session.window)))
        self.assertTrue(any(s == ItemStack(stone_id, 3) for s in self.inv.slots))

    async def test_custom_block_handler_hook(self):
        calls = []
        self.workstations.register_block_handler(
            "cartography_table",
            lambda player, inv, inst, pos, state, pkt: calls.append((player.username, pos)),
        )
        pos = (4, 64, 1)
        self.world.set_block(*pos, self.idata.by_name["cartography_table"].default)
        await self._use_on(pos)
        self.assertEqual(calls, [("Crafter", pos)])
