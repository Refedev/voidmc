"""Java 26.1 RespawnAnchorBlock and ServerPlayer revival, over loopback TCP."""
import asyncio
import unittest

from mcserver import CommandEvent, PlatformGenerator, PlayerRespawnEvent, Server, ServerConfig
from mcserver.events import BlocksChangedEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.end_portals import EndPortalModule
from mcserver.modules.mechanisms import MechanismsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.sleep import SleepModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import UseItemOn, read_position, write_position
from mcserver.protocol.packets.vitals import ClientCommand
from mcserver.world.redstone_diodes import DiodeData
from mcserver.world.sleep import sleep_rules
from test_end_portals import end_world
from test_sleep import bed_states, NATIVE, Room
from test_visibility import RecordingClient
from test_vitals import respawn


POS = (1, 64, 2)


def anchor(n):
    block = interaction_data().by_name['respawn_anchor']
    return block.state(block.default, charges=n)


class AnchorGeometryTests(unittest.TestCase):
    def test_java_26_1_standing_positions(self):
        rules = sleep_rules()
        self.assertEqual(len(NATIVE['anchor_cases']),30)
        for i,(cells,expected) in enumerate(NATIVE['anchor_cases']):
            with self.subTest(layout=i):
                room = Room()
                room.cells = {(x,y,z):state for x,y,z,state in cells}
                actual = rules.stand_at_anchor(room,(-1,64,16))
                self.assertEqual(actual,tuple(expected) if expected is not None else None)


class AnchorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server = self.server = Server(ServerConfig(host='127.0.0.1', port=0, view_distance=2, chunk_batch_size=8))
        self.home = server.create_instance('home', PlatformGenerator(radius=32), game_mode=0)
        self.nether = server.create_instance('hot', PlatformGenerator(radius=32), game_mode=0,
                                             dimension='minecraft:the_nether')
        server.default_instance = self.home
        self.inv = PlayerInventoryModule()
        self.vitals = VitalsModule()
        self.mech = MechanismsModule(self.inv, auto_tick=False, max_spawn_points=2)
        for mod in (self.inv, self.vitals, self.mech):
            server.install(mod)
        self.nether.set_block(*POS, anchor(1))
        self.seq = 0
        server.events.on(CommandEvent, lambda e: e.player.send_message('barrier'))
        self.port = (await server.start()).sockets[0].getsockname()[1]
        self.addAsyncCleanup(server.shutdown)

    async def connect(self, name='Alice'):
        c = await RecordingClient.open(self.port)
        self.addAsyncCleanup(c.close)
        await c.configure(name)
        await c.load()
        await c.barrier()
        return c, next(p for p in self.home.players if p.username == name)

    async def arrived(self, client, player, world, start):
        packet = respawn(await client.until('respawn', start=start))
        self.assertEqual(packet['dimension'], world.level_name)
        await client.load(sections=world.encoder.section_count)
        await client.barrier()
        self.assertIs(player.instance, world)
        return client.packets[start:]

    async def visit(self, c, p, world):
        start = len(c.packets)
        self.assertTrue(p.transfer(world, position=(.5, 64., .5)))
        await self.arrived(c, p, world, start)

    async def click(self, c, hand=0, pos=POS):
        self.seq += 1
        w = PacketWriter().write_varint(hand)
        write_position(w, pos)
        w.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
        start = len(c.packets)
        await c.send(UseItemOn.ID, w.write_bool(False).write_bool(False).write_varint(self.seq).getvalue())
        await c.barrier()
        frames = c.packets[start:]
        self.assertEqual([PacketReader(b).read_varint() for n,b in frames if n == 'acknowledge_player_digging'],
                         [self.seq])
        return frames

    async def die(self, c, p):
        start = len(c.packets)
        self.assertTrue(await self.vitals.damage(p, 1000., bypass_immunity=True))
        await c.send(ClientCommand.ID, b'\0')
        return start

    async def bound(self, name='Alice'):
        c,p = await self.connect(name)
        await self.visit(c,p,self.nether)
        self.assertTrue(any(b'block.minecraft.set_spawn' in b for _,b in await self.click(c)))
        return c,p

    async def test_charge_offhand_then_cross_dimension_respawn_and_peer_update(self):
        c,p = await self.connect()
        await self.visit(c,p,self.nether)
        await self.inv.set_item(p, 45, self.inv.item('glowstone'))
        frames = await self.click(c, hand=1)
        self.assertIsNone(self.inv.inventories[p].slots[45])
        self.assertEqual(self.nether.get_block(*POS), anchor(2))
        self.assertTrue(any(b'block.respawn_anchor.charge' in b for _,b in frames))
        self.assertNotIn(p.uuid, self.mech._anchor_spawns)
        await self.click(c)
        self.assertFalse(any(b'set_spawn' in b for _,b in await self.click(c)))
        await self.visit(c,p,self.home)
        other,q = await self.connect('Bob')
        await self.visit(other,q,self.nether)
        before = len(other.packets)
        changes = []
        self.server.events.on(BlocksChangedEvent, lambda e: changes.extend(e.changes))
        frames = await self.arrived(c,p,self.nether,await self.die(c,p))
        self.assertEqual(p.position, (1.5,64.,1.5))
        self.assertAlmostEqual(p.rotation[0], 0., places=4)
        self.assertEqual(self.nether.get_block(*POS), anchor(1))
        self.assertIn((POS,anchor(2),anchor(1)),changes)
        sound, = [b for n,b in frames if n == 'sound_effect' and b'block.respawn_anchor.deplete' in b]
        r = PacketReader(sound)
        self.assertEqual((r.read_varint(),r.read_string(),r.read_bool(),r.read_varint()),
                         (0,'minecraft:block.respawn_anchor.deplete',False,4))
        self.assertEqual(tuple(r.read_int() for _ in range(3)),tuple(v*8 for v in POS))
        update = PacketReader(await other.until('block_change', start=before))
        self.assertEqual((read_position(update), update.read_varint()),(POS,anchor(1)))

    async def test_cancelled_and_explicit_respawns_do_not_consume(self):
        c,p = await self.bound()
        off = self.server.events.on(PlayerRespawnEvent, lambda e: setattr(e,'cancelled',True), priority=200)
        start = await self.die(c,p)
        await c.barrier()
        if job := self.vitals._jobs.get(p):
            await job
        off()
        self.assertFalse(any(n == 'respawn' for n,_ in c.packets[start:]))
        self.assertEqual(self.nether.get_block(*POS),anchor(1))
        self.assertTrue(await self.vitals.respawn(p,instance=self.home))
        await self.arrived(c,p,self.home,start)
        self.assertEqual(self.nether.get_block(*POS),anchor(1))
        self.server.events.on(PlayerRespawnEvent,lambda e: setattr(e,'position',(5.,64.,6.)),priority=200)
        await self.arrived(c,p,self.home,await self.die(c,p))
        self.assertEqual(p.position,(5.,64.,6.))
        self.assertEqual(self.nether.get_block(*POS),anchor(1))

    async def test_removed_during_batch_wait_reverts_to_home(self):
        c,p = await self.bound()
        start = len(c.packets)
        await p.teleport(80.5,64.,80.5)
        await c.until('chunk_batch_finished', start=start)
        before = await self.die(c,p)
        await c.barrier()
        self.assertTrue(p._handler._chunk_reload and p._handler._awaiting_batch)
        self.assertEqual(self.nether.get_block(*POS),anchor(1))
        self.nether.set_block(*POS,0)
        await c.ack()
        frames = await self.arrived(c,p,self.home,before)
        self.assertEqual(p.position,p.spawn)
        self.assertIn(('game_state_change',bytes.fromhex(NATIVE['missing_hex'])),frames)
        self.assertNotIn(p.uuid,self.mech._anchor_spawns)

    async def test_blocked_anchor_fallback_and_search_order(self):
        c,p = await self.bound()
        rules = sleep_rules()
        stone = interaction_data().by_name['stone'].default
        world = self.nether
        world.set_block(1,64,1,stone)
        self.assertEqual(rules.stand_at_anchor(world,POS),(.5,64.,2.5))
        world.set_blocks((x,y,z,stone,False) for x in range(3) for z in range(1,4) if (x,z)!=(1,2)
                         for y in (64,65))
        self.assertEqual(rules.stand_at_anchor(world,POS),(1.5,65.,2.5))
        world.set_block(1,66,2,stone)
        self.assertIsNone(rules.stand_at_anchor(world,POS))
        frames = await self.arrived(c,p,self.home,await self.die(c,p))
        self.assertIn(('game_state_change',bytes.fromhex(NATIVE['missing_hex'])),frames)
        self.assertEqual(world.get_block(*POS),anchor(1))

    async def test_last_charge_is_not_spent_twice(self):
        a,p = await self.bound()
        b,q = await self.bound('Bob')
        starts = await asyncio.gather(self.die(a,p),self.die(b,q))
        clients = ((a,p),(b,q))
        packets = await asyncio.gather(*(c.until('respawn',start=i) for (c,_),i in zip(clients,starts)))
        self.assertCountEqual([respawn(body)['dimension'] for body in packets],
                              [self.home.level_name,self.nether.level_name])
        for (c,player),i in zip(clients,starts):
            frames = await self.arrived(c,player,player.instance,i)
            self.assertEqual(any(b'block.respawn_anchor.deplete' in b for _,b in frames),
                             player.instance is self.nether)
        self.assertEqual(self.nether.get_block(*POS),anchor(0))
        analog = DiodeData(interaction_data()).analog
        self.assertEqual([analog[anchor(n)] for n in range(5)],[0,3,7,11,15])

    async def test_last_successful_bed_or_anchor_wins(self):
        sleep = SleepModule(self.inv,self.vitals,auto_tick=False)
        self.server.install(sleep)
        head,foot = bed_states()
        self.home.set_block(*POS,head)
        self.home.set_block(1,64,1,foot)
        c,p = await self.connect()
        await self.click(c)
        self.assertIsNotNone(sleep.spawn_point(p))
        await self.visit(c,p,self.nether)
        await self.click(c)
        self.assertIsNone(sleep.spawn_point(p))
        await self.visit(c,p,self.home)
        await self.click(c)
        self.assertNotIn(p.uuid,self.mech._anchor_spawns)
        expected = sleep.resolve_bed_spawn(p,self.home)
        await self.visit(c,p,self.nether)
        await self.arrived(c,p,self.home,await self.die(c,p))
        self.assertEqual((p.position,p.rotation),expected)
        self.assertEqual(self.nether.get_block(*POS),anchor(1))

    async def test_end_return_preserves_charge(self):
        end = end_world(self.server)
        portals = EndPortalModule(self.home,end)
        self.server.install(portals)
        c,p = await self.bound()
        await self.visit(c,p,end)
        start = len(c.packets)
        self.assertTrue(portals._return(p))
        frames = await self.arrived(c,p,self.nether,start)
        self.assertEqual(p.position,(1.5,64.,1.5))
        self.assertEqual(self.nether.get_block(*POS),anchor(1))
        self.assertFalse(any(b'block.respawn_anchor.deplete' in b for _,b in frames))

    async def test_dispenser_charges_once_per_pulse_and_keeps_fuel_when_full(self):
        self.server.install(RedstoneModule(auto_tick=False))
        c,p = await self.bound()
        world = self.nether
        where, source = (1,64,3), (1,64,4)
        blocks = interaction_data().by_name
        dispenser = blocks['dispenser']
        world.set_block(*where,dispenser.state(dispenser.default,facing='north'))
        slots = self.mech._device_slots(world,where)
        slots[0] = self.inv.item('glowstone',4)
        key = ('redstone',world,where)
        for charge in (2,3,4,4):
            start = len(c.packets)
            world.set_block(*source,blocks['redstone_block'].default)
            await self.mech._tick(key)
            await self.mech._tick(key)
            await c.barrier()
            self.assertEqual(world.get_block(*POS),anchor(charge))
            self.assertEqual(slots[0].count,5-charge)
            world.set_block(*source,0)
            await self.mech._tick(key)
        self.assertTrue(any(b'block.dispenser.fail' in b for _,b in c.packets[start:]))
        self.assertFalse(any(b'block.respawn_anchor.charge' in b for _,b in c.packets[start:]))
        self.assertIn(p.uuid,self.mech._anchor_spawns)

    async def test_recharge_empty_anchor_after_last_use_without_rebinding(self):
        c,p = await self.bound()
        await self.arrived(c,p,self.nether,await self.die(c,p))
        self.assertEqual(self.nether.get_block(*POS),anchor(0))
        await self.inv.set_item(p,36,self.inv.item('glowstone',2))
        await self.click(c)
        self.assertEqual(self.inv.inventories[p].slots[36].count,1)
        await self.arrived(c,p,self.nether,await self.die(c,p))
        self.assertEqual(self.nether.get_block(*POS),anchor(0))

    async def test_creative_does_not_consume_and_overworld_use_removes_anchor(self):
        c,p = await self.connect()
        self.home.set_block(*POS,anchor(0))
        await p.set_game_mode(1)
        fuel = self.inv.item('glowstone',3)
        await self.inv.set_item(p,36,fuel)
        for i in range(1,5):
            await self.click(c)
            self.assertEqual(self.home.get_block(*POS),anchor(i))
            self.assertEqual(self.inv.inventories[p].slots[36],fuel)
        await self.click(c)
        self.assertEqual(self.home.get_block(*POS),0)
        self.assertEqual(self.inv.inventories[p].slots[36],fuel)
        self.assertFalse(self.mech._anchor_spawns)

    async def test_full_spawn_table_preserves_existing_players_and_bed(self):
        sleep = SleepModule(self.inv,self.vitals,auto_tick=False)
        self.server.install(sleep)
        await self.bound()
        await self.bound('Bob')
        c,p = await self.connect('Carol')
        head,foot = bed_states()
        self.home.set_block(*POS,head)
        self.home.set_block(1,64,1,foot)
        await self.click(c)
        bed = sleep.spawn_point(p)
        self.assertIsNotNone(bed)
        await self.visit(c,p,self.nether)
        self.assertFalse(any(b'set_spawn' in b for _,b in await self.click(c)))
        self.assertIs(sleep.spawn_point(p),bed)
        self.assertEqual(len(self.mech._anchor_spawns),2)
