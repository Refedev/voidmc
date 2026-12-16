"""Java 26.1 BeaconMenu and effect timing over the real play connection."""
import asyncio
import unittest
from unittest.mock import patch

from mcserver import CommandEvent, EffectApplyEvent, PlatformGenerator, Server, ServerConfig
from mcserver.interaction_data import interaction_data
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.workstations_extra import AdvancedWorkstationsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ContainerClick, UseItemOn, write_position
from mcserver.protocol.packets.protocol_extra import SetBeaconEffect
from test_visibility import RecordingClient
from test_vitals import Clock

POS = (2, 64, 0)


class BeaconTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.server = Server(ServerConfig(host="127.0.0.1", port=0, view_distance=2, worker_cores=1))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance("beacon", PlatformGenerator(radius=32), game_mode=0)
        self.server.default_instance = self.world
        self.blocks = interaction_data().by_name
        self.inventory = PlayerInventoryModule(creative_starter=False)
        vitals = VitalsModule(clock=self.clock)
        self.effects = StatusEffectsModule(vitals, auto_tick=False)
        self.stations = AdvancedWorkstationsModule(self.inventory, effects=self.effects, max_beacons=1,
                                                   auto_tick=False, clock=self.clock)
        for module in (self.inventory, vitals, self.effects, self.stations):
            self.server.install(module)
        self.server.events.on(CommandEvent, lambda e: e.player.send_message("barrier"))

    def base(self, tier):
        changes = [(2 + dx, 64 - layer, dz, self.blocks["iron_block"].default, False)
                   for layer in range(1, tier + 1)
                   for dx in range(-layer, layer + 1) for dz in range(-layer, layer + 1)]
        for i in range(0, len(changes), 64):
            self.world.set_blocks(changes[i:i+64])

    async def open(self, tier=1, item="diamond", count=1):
        self.base(tier)
        self.world.set_block(*POS, self.blocks["beacon"].default)
        listener = await self.server.start()
        self.c = await RecordingClient.open(listener.sockets[0].getsockname()[1])
        self.addAsyncCleanup(self.c.close)
        await self.c.configure("Beacon")
        await self.c.load()
        await self.c.barrier()
        self.p = next(iter(self.world.players))
        await self.inventory.set_item(self.p, 36, self.inventory.item(item, count))
        w = PacketWriter().write_varint(0)
        write_position(w, POS)
        w.write_varint(1).write_float(.5).write_float(.5).write_float(.5)
        w.write_bool(False).write_bool(False).write_varint(1)
        await self.c.send(UseItemOn.ID, w.getvalue())
        await self.c.barrier()
        self.s = self.stations._sessions[self.p]
        r = PacketReader(await self.c.until("open_window"))
        self.assertEqual((r.read_varint(), r.read_varint()), (self.s.window, 9))
        self.assertEqual(self.properties(), {0: tier, 1: 0, 2: 0})

    def properties(self):
        props = {}
        for name, data in self.c.packets:
            if name == "craft_progress_bar":
                r = PacketReader(data)
                if r.read_varint() == self.s.window:
                    key = r.read_short()
                    props[key] = r.read_short()
        return props

    async def click(self, slot=28, mode=1):
        w = PacketWriter().write_varint(self.s.window).write_varint(self.s.state).write_short(slot)
        w.write_byte(0).write_varint(mode).write_varint(0).write_bool(False)
        await self.c.send(ContainerClick.ID, w.getvalue())
        await self.c.barrier()

    async def select(self, primary, secondary=None):
        w = PacketWriter()
        for effect in (primary, secondary):
            w.write_bool(effect is not None)
            if effect is not None:
                w.write_varint(effect)
        await self.c.send(SetBeaconEffect.ID, w.getvalue())
        await self.c.barrier()

    async def step(self, dt=4.1):
        self.clock.advance(dt)
        await self.stations.queue.step()

    async def test_payment_and_tier_validation(self):
        await self.open()
        await self.select(0)
        self.assertFalse(self.stations._beacons)
        await self.click()
        paid = self.s.slots[0]
        self.assertEqual(paid, self.inventory.item("diamond"))
        for primary, secondary in ((None, None), (999, None), (9, None), (4, None), (0, 9), (0, 0)):
            await self.select(primary, secondary)
            self.assertEqual(self.s.slots[0], paid)
            self.assertFalse(self.stations._beacons)
        self.world.set_block(2, 100, 0, self.blocks["stone"].default)
        await self.select(0)
        self.assertEqual(self.s.slots[0], paid)
        self.world.set_block(2, 100, 0, self.blocks["glass"].default)
        await self.select(0)
        self.assertIsNone(self.s.slots[0])
        self.assertEqual(self.properties(), {0: 1, 1: 1, 2: 0})
        effect = self.effects.get(self.p, "speed")
        self.assertEqual((effect.amplifier, effect.flags, effect.expires - self.clock()), (0, 7, 11.))

    async def test_level_four_and_native_window_values(self):
        await self.open(4)
        await self.click()
        await self.select(0, 2)
        self.assertIsNotNone(self.s.slots[0])
        await self.select(0, 9)
        self.assertEqual(self.properties(), {0: 4, 1: 1, 2: 10})
        self.assertEqual(self.effects.level(self.p, "regeneration"), 1)
        self.assertEqual(self.effects.get(self.p, "speed").expires - self.clock(), 17.)
        await self.inventory.set_item(self.p, 36, self.inventory.item("emerald"))
        await self.click()
        await self.select(0, 0)
        self.assertEqual(self.effects.level(self.p, "speed"), 2)

    async def test_beam_sleeps_and_recovers_across_chunk_border(self):
        await self.open(4)
        await self.click()
        await self.select(4)
        with patch.object(self.stations, "_beacon_tier", side_effect=AssertionError("unnecessary scan")):
            self.world.set_block(3, 100, 0, self.blocks["stone"].default)
            await self.step()
            self.assertEqual(self.effects.get(self.p, "strength").expires - self.clock(), 17.)
        self.world.set_block(2, 101, 0, self.blocks["stone"].default)
        await self.step()
        self.assertFalse(self.stations.queue.pending)
        self.world.set_block(2, 101, 0, self.blocks["bedrock"].default)
        await self.step(.06)
        self.assertTrue(self.stations.queue.pending)
        self.world.set_block(-1, 61, -3, 0)
        await self.step()
        self.assertFalse(self.stations.queue.pending)
        self.world.set_block(-1, 61, -3, self.blocks["gold_block"].default)
        await self.step(.06)
        self.assertTrue(self.stations.queue.pending)
        self.world.set_block(*POS, 0)
        self.assertFalse(self.stations.queue.pending)
        self.assertFalse(self.stations._beacons)

    async def test_quick_move_and_cursor_capacity(self):
        await self.open(item="diamond", count=2)
        await self.click()
        self.assertEqual(self.s.inventory.slots[9], self.inventory.item("diamond", 2))
        self.assertIsNone(self.s.slots[0])
        await self.click(1, 0)
        await self.click(0, 0)
        self.assertEqual(self.s.slots[0], self.inventory.item("diamond"))
        self.assertEqual(self.s.inventory.cursor, self.inventory.item("diamond"))

    async def test_wrong_item_and_last_viewer(self):
        await self.open(item="stone")
        await self.click()
        self.assertIsNone(self.s.slots[0])
        self.assertEqual(self.s.inventory.slots[9], self.inventory.item("stone"))
        await self.inventory.set_item(self.p, 36, self.inventory.item("iron_ingot"))
        await self.click()
        await self.select(2)
        self.assertTrue(self.stations.queue.pending)
        await self.c.close()
        for _ in range(100):
            if not self.server.connections:
                break
            await asyncio.sleep(.01)
        self.assertFalse(self.stations.queue.pending)

    async def test_limit_keeps_payment_until_first_beacon_is_removed(self):
        await self.open()
        await self.click()
        await self.select(0)
        await self.stations.close_player(self.p)
        other = (-1, 64, 0)
        self.world.set_blocks([(x, 63, z, self.blocks["gold_block"].default, False)
                               for x in range(-2, 1) for z in range(-1, 2)])
        self.world.set_block(*other, self.blocks["beacon"].default)
        await self.inventory.set_item(self.p, 36, self.inventory.item("diamond"))
        self.assertTrue(await self.stations.open_station(self.p, "beacon", other))
        self.s = self.stations._sessions[self.p]
        await self.click()
        await self.select(2)
        self.assertEqual(self.s.slots[0], self.inventory.item("diamond"))
        self.assertEqual(set(self.stations._beacons), {(self.world, POS)})
        self.world.set_block(*POS, 0)
        await self.select(2)
        self.assertIsNone(self.s.slots[0])
        self.assertEqual(set(self.stations._beacons), {(self.world, other)})

    async def test_block_change_during_effect_callback(self):
        await self.open()
        await self.click()

        async def obstruct(event):
            self.world.set_block(2, 82, 0, self.blocks["stone"].default)

        self.server.events.on(EffectApplyEvent, obstruct)
        await self.select(2)
        self.assertIsNone(self.effects.get(self.p, "haste"))
        await self.step()
        self.assertFalse(self.stations.queue.pending)
