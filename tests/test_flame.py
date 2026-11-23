import unittest

from mcserver import BlocksChangedEvent, PlayerDamageEvent, PlayerShootEvent
from mcserver.modules.fire import FireModule
from mcserver.modules.player_armor import PlayerArmorModule
from mcserver.modules.shields import ShieldModule
from mcserver.modules.zombie_loot import ZombieLootModule
from mcserver.protocol.buffer import PacketReader
from mcserver.protocol.packets.gameplay import read_position
from mcserver.world.arrow_physics import ArrowContext, crosses_water
import test_arrows as arrows
import test_bows as bows
from test_zombie_loot import Rolls


def metadata(client, identity):
    result = []
    for name, body in client.packets:
        if name == 'entity_metadata':
            reader = PacketReader(body)
            if reader.read_varint() == identity:
                result.append(reader.read_rest())
    return result


class FlameTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await bows.BowTCPTests.asyncSetUp(self)
        self.fire = FireModule(self.vitals, entities=self.entities,
                               equipment=self.inventory.equipment, auto_tick=False)
        self.fire_handle = self.server.install(self.fire)
        self.visibility.extra_flags = self.entities.extra_flags = self.fire.flags

    asyncTearDown = bows.BowTCPTests.asyncTearDown
    client = bows.BowTCPTests.client
    player = bows.BowTCPTests.player
    item = bows.BowTCPTests.item
    equipped = bows.BowTCPTests.equipped
    use = bows.BowTCPTests.use
    release = bows.BowTCPTests.release
    pair = arrows.ArrowTCPTests.pair
    advance = arrows.ArrowTCPTests.advance

    async def arrow(self, start=(.5,65.,.5), velocity=(3.,0.,0.), **options):
        return await self.arrows.spawn(self.world,start,velocity,flame=True,**options)

    async def test_flame_infinity_charge_and_live_clear_packet(self):
        c,p = await self.equipped(infinity=1,flame=1)
        await self.use(c)
        self.clock.advance(1)
        await self.release(c)
        arrow, = self.arrows.arrows
        self.assertTrue(arrow.burning)
        self.assertEqual(self.inventory.inventories[p].slots[9].count,8)
        self.assertEqual(metadata(c,arrow.entity_id)[-1],bytes.fromhex('00 00 01 08 00 01 0a 08 00 ff'))
        await self.fire_handle.aclose()
        await c.barrier()
        self.assertFalse(arrow.burning)
        self.assertEqual(metadata(c,arrow.entity_id)[-1],bytes.fromhex('00 00 00 08 00 01 0a 08 00 ff'))

    async def test_uninstall_during_release_preserves_ammo_and_weapon(self):
        c,p = await self.equipped(flame=1)
        await self.use(c)
        self.clock.advance(1)
        async def uninstall(event):await self.fire_handle.aclose()
        self.server.events.on(PlayerShootEvent,uninstall)
        await self.release(c)
        inv = self.inventory.inventories[p]
        self.assertEqual((inv.held.damage,inv.slots[9].count),(0,8))
        self.assertFalse(self.arrows.arrows)
        self.assertEqual(self.arrows._reserved,0)

    async def test_final_burning_tick_uses_pre_break_armor(self):
        a,b,p,q = await self.pair()
        self.server.install(PlayerArmorModule(self.vitals,self.inventory))
        await self.inventory.set_item(q,5,self.item('diamond_helmet',362,enchantments={'fire_protection':4}))
        arrow = await self.arrow(owner=p)
        arrow.age = 1999
        await self.advance()
        self.assertFalse(arrow.alive)
        self.assertIsNone(self.inventory.inventories[q].slots[5])
        self.assertEqual(self.fire.remaining_ticks(q),40)

    async def test_shield_preserves_earlier_burn_and_reflects(self):
        a,b,p,q = await self.pair()
        q._handler.yaw = 90.
        shield = ShieldModule(self.inventory,self.vitals,auto_tick=False)
        self.server.install(shield)
        await self.inventory.set_item(q,45,self.inventory.item('shield'))
        await shield.begin(q,1)
        self.clock.advance(.25)
        await self.fire.ignite(q,8.)
        arrow = await self.arrow(owner=p)
        await self.advance()
        self.assertEqual((self.vitals.get(q).health,self.fire.remaining_ticks(q)),(20,160))
        self.assertTrue(arrow.burning and arrow.vx<0)
        self.assertEqual(self.fire._prepared,0)

    async def test_water_crossing_before_contact_and_changed_water_retry(self):
        a,b,p,q = await self.pair()
        water = self.arrows.collision.rules.data.by_name['water'].default
        arrow = await self.arrow(owner=p)
        def flood(event):self.world.set_block(1,65,0,water,fluid=True)
        remove = self.server.events.on(PlayerDamageEvent,flood)
        await self.advance()
        remove()
        self.assertEqual((arrow.age,arrow.position),(0,(.5,65.,.5)))
        self.assertTrue(arrow.burning)
        await self.advance()
        self.assertFalse(arrow.alive)
        self.assertEqual((self.vitals.get(q).health,self.fire.remaining_ticks(q)),(14,0))

    async def test_lethal_zombie_arrow_loot_observes_ignition(self):
        c = await self.client()
        self.server.install(ZombieLootModule(self.entities,items=self.items,burning=self.fire.is_burning,
                                             rng=Rolls(0,0,2),auto_tick=False))
        mob = await self.entities.spawn(self.world,'zombie',(5.,64.,.5),max_health=1)
        await self.arrow((3.,65.,.5),owner=self.player(c))
        await self.advance()
        self.assertTrue(mob.dead)
        self.assertEqual([i.stack.item_id for i in self.items.items],[self.inventory.data.item_id('baked_potato')])
        self.assertFalse(self.fire.is_burning(mob))

    async def test_capacity_retry_then_enderman_and_immune_target(self):
        c = await self.client()
        p = self.player(c)
        mob = await self.entities.spawn(self.world,'zombie',(5.,64.,.5))
        arrow = await self.arrow((3.,65.,.5),owner=p)
        self.fire.queue.capacity = 1
        await self.fire.ignite(p,8.)
        await self.advance()
        self.assertEqual((mob.health,arrow.age,self.fire._prepared),(20,0,0))
        await self.fire.extinguish(p)
        await self.advance()
        self.assertEqual(self.fire.remaining_ticks(mob),100)
        await self.entities.remove(mob)
        for name in ('enderman','blaze'):
            mob = await self.entities.spawn(self.world,name,(5.,64.,.5))
            await self.arrow((3.,65.,.5),owner=p)
            await self.advance()
            self.assertFalse(self.fire.is_burning(mob))
            await self.entities.remove(mob)

    async def test_block_light_property_packet_and_embedded_water(self):
        c = await self.client()
        blocks = self.arrows.collision.rules.data.by_name
        pos = (6,70,5)
        for name in ('soul_campfire','blue_candle','red_candle_cake'):
            block = blocks[name]
            old = block.state(lit=False)
            self.world.set_block(*pos,old)
            arrow = await self.arrow((5.,70.13,5.5))
            start = len(c.packets)
            await self.advance()
            await c.barrier()
            self.assertTrue(arrow.in_ground and arrow.burning,name)
            self.assertEqual(self.world.get_block(*pos),block.state(old,lit=True))
            reader = PacketReader(next(body for kind,body in c.packets[start:] if kind=='block_change'))
            self.assertEqual((read_position(reader),reader.read_varint()),(pos,block.state(old,lit=True)))
            age = arrow.age
            await self.advance(1)
            self.assertEqual(arrow.age,age)
            if block.has('waterlogged'):
                wet = block.state(lit=False,waterlogged=True)
                self.world.set_block(*pos,wet,fluid=True)
                await self.server.events.emit(BlocksChangedEvent(self.world,((pos,block.state(old,lit=True),wet),)))
                await self.advance()
                self.assertTrue(arrow.in_ground)
                self.assertFalse(arrow.burning)
            await self.arrows.remove(arrow)

    async def test_diagonal_query_and_high_shot_clear_only_at_expiry(self):
        await self.client()
        water = self.arrows.collision.rules.data.by_name['water'].state(level=7)
        self.world.set_block(5,70,5,water,fluid=True)
        ctx = ArrowContext(self.world)
        self.assertFalse(crosses_water(ctx,(0.,70.2,0.),(20.,70.2,20.),self.fire.fluids))
        self.assertTrue(crosses_water(ctx,(0.,70.1,0.),(20.,70.1,20.),self.fire.fluids))
        self.assertLess(len(ctx.expected),160)
        arrow = await self.arrow((4.,70.2,5.5))
        arrow.age = 1998
        await self.advance()
        self.assertTrue(arrow.burning)
        await self.advance()
        self.assertFalse(arrow.burning)
