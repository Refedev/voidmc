import json
import math
from pathlib import Path
import unittest

from mcserver import (CommandEvent, FishingCastEvent, FishingReelEvent, PlatformGenerator,
    PlayerLoginEvent, Server, ServerConfig)
from mcserver.game_data import game_data
from mcserver.interaction_data import interaction_data
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.fishing import FishingModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.buffer import PacketReader, PacketWriter, ProtocolError
from mcserver.protocol.packets.entities import EntityMetadata
from mcserver.protocol.packets.gameplay import ItemStack, UseItem, read_untrusted_slot
from mcserver.protocol.vectors import read_lp_vec3
from mcserver.world.fishing import FishCycle, cast_motion, fishing_rules, pull_vector
from test_visibility import RecordingClient
from test_vitals import Clock


class Draws:
    def random(self):
        return .5

    def randrange(self, start, stop=None):
        return start if stop is not None else 15 if start >= 95 else 0


class Replay:
    def __init__(self, sequence):
        self.calls = iter(sequence)

    def random(self):
        kind, value = next(self.calls)
        assert not kind
        return value/(1<<24)

    def randrange(self, bound):
        actual, value = next(self.calls)
        assert bound == actual and 0 <= value < bound, (bound, actual)
        return value


def decode_spawn(body):
    r = PacketReader(body)
    entity = r.read_varint(); r.read_bytes(16); kind = r.read_varint()
    point = r.read_double(), r.read_double(), r.read_double()
    velocity = read_lp_vec3(r)
    angles = r.read_ubyte(), r.read_ubyte(), r.read_ubyte()
    owner = r.read_varint()
    assert not r.remaining()
    return entity, kind, point, velocity, angles, owner


def hook_metadata(client, hook):
    out = []
    for name, body in client.packets:
        if name != 'entity_metadata':
            continue
        reader = PacketReader(body)
        if reader.read_varint() != hook.entity_id:
            continue
        assert (reader.read_ubyte(), reader.read_varint()) == (8,1)
        hooked = reader.read_varint()
        assert (reader.read_ubyte(), reader.read_varint()) == (9,8)
        out.append((hooked,reader.read_bool()))
        assert reader.read_ubyte() == 255 and not reader.remaining()
    return out


class FishingRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads((Path(__file__).parent/'data/fishing_native.json').read_bytes())
        cls.rules = fishing_rules()
        cls.items = game_data()
        cls.water = interaction_data().by_name['water'].default

    def test_native_canonical_metadata_and_stored_enchantment_component(self):
        w = PacketWriter()
        EntityMetadata(1000, ((8,1,301), (9,8,True))).write(w)
        self.assertEqual(w.getvalue().hex(), self.fixture['metadata_hex'])
        book = ItemStack(self.items.item_id('enchanted_book')).with_stored_enchantments({'luck_of_the_sea':3,'mending':1})
        self.assertFalse(book.enchantments)
        kind, payload = book.components[0]
        self.assertEqual(kind, self.fixture['stored_component'])
        self.assertTrue(self.items.valid_item(book))
        untrusted = PacketWriter().write_varint(1).write_varint(book.item_id).write_varint(1).write_varint(0)
        untrusted.write_varint(kind).write_varint(len(payload)).write_bytes(payload)
        self.assertEqual(read_untrusted_slot(PacketReader(untrusted.getvalue())), book)
        broken = PacketWriter().write_varint(1).write_varint(book.item_id).write_varint(1).write_varint(0)
        broken.write_varint(kind).write_varint(3).write_bytes(b'\1\0\xff')
        with self.assertRaises(ProtocolError):
            read_untrusted_slot(PacketReader(broken.getvalue()))

    def test_native_open_water_layers_including_lilies_kelp_and_waterlogged_shapes(self):
        class Water:
            def get_block(self,x,y,z):
                return blocks.get((x,y,z),0)
        world = Water()
        for layer, state, full, expected in self.fixture['open_cases']:
            with self.subTest(layer=layer,state=state,full=full):
                blocks = {(x,y,z):self.water for x in range(-3,2) for z in range(14,19) for y in (63,64)}
                if full:
                    blocks.update({(x,64+layer,z):state for x in range(-3,2) for z in range(14,19)})
                else:
                    blocks[1,64+layer,14] = state
                self.assertEqual(self.rules.open_water(world,(-1,64,16)),expected)

    def test_native_level_30_treasure_choices_and_random_draw_bounds(self):
        for name, product, trace, expected in self.fixture['enchant_cases']:
            replay = Replay(trace)
            result = self.rules.enchant(ItemStack(self.items.item_id(name)),replay)
            self.assertEqual(result.item_id,self.items.item_id(product))
            reference = ItemStack(result.item_id).with_stored_enchantments(expected) if name == 'book' else ItemStack(result.item_id).with_enchantments(expected)
            self.assertEqual(result,reference)
            self.assertIsNone(next(replay.calls,None))

    def test_loot_weighted_boundaries_jungle_and_item_components(self):
        # Luck III adjusts 10/5/85 to 4/11/82. Closed water removes treasure.
        def catch(*draws, opened=True, jungle=False):
            return self.rules.catch(Replay(draws),open_water=opened,luck=3,jungle=jungle)
        values = ((97,4),(6,0))
        self.assertEqual(catch(*values).item_id,self.items.item_id('name_tag'))
        self.assertEqual(catch((86,4),(100,0),opened=False).item_id,self.items.item_id('cod'))
        self.assertEqual(catch((97,0),(100,99)).item_id,self.items.item_id('rotten_flesh'))
        self.assertEqual(catch((97,0),(110,109),jungle=True).item_id,self.items.item_id('bamboo'))
        self.assertTrue(catch((97,0),(100,47)).is_potion('water'))
        ink = catch((97,0),(100,79))
        self.assertEqual((ink.item_id,ink.count),(self.items.item_id('ink_sac'),10))
        boots = catch((97,0),(100,17),(0,1<<23))
        self.assertGreater(boots.damage,0)
        self.assertTrue(self.items.valid_item(boots))

    def test_lure_wait_dry_roof_and_rain_and_strike_window(self):
        cycle = FishCycle()
        cycle.advance(Draws(),0,raining=False,sky=True)
        self.assertEqual(cycle.wait,100)
        cycle.advance(Replay(((0,0),(0,0),(0,(1<<24)-1))),0,raining=False,sky=False)
        self.assertEqual(cycle.wait,100)
        cycle.advance(Replay(((0,0),(0,1<<23),(0,(1<<24)-1))),0,raining=True,sky=True)
        self.assertEqual(cycle.wait,98)
        cycle.approach = 1
        self.assertEqual(cycle.advance(Draws(),0,raining=False,sky=True),'bite')
        self.assertEqual(cycle.bite,20)
        for _ in range(19):
            self.assertIsNone(cycle.advance(Draws(),0,raining=False,sky=True))
        self.assertEqual(cycle.advance(Draws(),0,raining=False,sky=True),'miss')
        self.assertEqual((cycle.wait,cycle.approach,cycle.bite),(0,0,0))
        rod = ItemStack(self.items.item_id('fishing_rod')).with_enchantments({'lure':2,'luck_of_the_sea':3})
        self.assertEqual(self.rules.bonuses(rod),(200,3))

    def test_native_cast_offset_and_catch_pull_units(self):
        position, velocity = cast_motion((1.,64.,2.),1.62,0.,0.,Draws())
        self.assertAlmostEqual(position[0],1.,places=4)
        self.assertEqual(position[1:],(65.62,2.3))
        self.assertAlmostEqual(velocity[2],1.1,places=5)
        for yaw in (-180,-90,0,90,180):
            for pitch in (-90,-30,0,30,90):
                _, velocity = cast_motion((1.,64.,2.),1.62,yaw,pitch,Draws())
                self.assertTrue(all(math.isfinite(value) for value in velocity))
                if pitch:
                    self.assertGreater(velocity[1]*-pitch,0.)
        self.assertEqual(pull_vector((1.,0.,4.),(1.,0.,0.)),(0.,0.,.4))
        self.assertEqual(pull_vector((1.,0.,4.),(1.,0.,0.),catch=True),(0.,.16,.4))


class FishingTCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.world = self.server.create_instance('pond',PlatformGenerator(radius=32),game_mode=0)
        self.isolated = self.server.create_instance('empty',game_mode=0)
        self.world.spawn = (8.5,65.,3.5)
        self.server.default_instance = self.world
        water = interaction_data().by_name['water'].default
        for x in range(4,13):
            self.world.set_blocks((x,y,z,water,True) for y in (63,64) for z in range(4,15))
        self.inventory = PlayerInventoryModule(game_modes=(0,1,2)); self.server.install(self.inventory)
        self.vitals = VitalsModule(clock=self.clock); self.server.install(self.vitals)
        self.movement = PlayerMotionModule(self.vitals,equipment=self.inventory.equipment); self.server.install(self.movement)
        self.items = ItemEntitiesModule(self.inventory,physics=False,auto_tick=False,clock=self.clock); self.server.install(self.items)
        self.xp = ExperienceModule(self.vitals,physics=False,auto_tick=False,clock=self.clock); self.server.install(self.xp)
        self.entities = LivingEntitiesModule(auto_tick=False,clock=self.clock); self.server.install(self.entities)
        self.physics = LivingPhysicsModule(self.entities,auto_tick=False,clock=self.clock); self.server.install(self.physics)
        self.visibility = PlayerVisibilityModule(equipment=self.inventory.equipment); self.server.install(self.visibility)
        self.module = FishingModule(self.inventory,self.vitals,self.items,experience=self.xp,entities=self.entities,
                                    visibility=self.visibility,auto_tick=False,rng=Draws())
        self.handle = self.server.install(self.module)
        self.server.events.on(CommandEvent, lambda e:e.player.send_message('barrier'))
        def login(event):
            if event.player.username == 'Observer':
                event.spawn = (5.5,64.,2.5)
            if event.player.username == 'Target':
                event.spawn = (8.5,65.,5.65)
            if event.player.username == 'Outsider':
                event.instance = self.isolated
        self.server.events.on(PlayerLoginEvent,login)
        self.clients = []
        self.listener = await self.server.start()
        self.port = self.listener.sockets[0].getsockname()[1]
        self.sequence = 0

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.server.shutdown()
        self.assertFalse(self.listener.is_serving() or self.module.queue.slots or self.module.queue.worker)
        self.assertFalse(self.module._items or self.module._viewers or self.module._pending)
        self.assertFalse(self.server._tasks or self.items.reserved_count or self.xp.reserved_count)

    async def client(self,name='Angler'):
        client = await RecordingClient.open(self.port)
        self.clients.append(client)
        await client.configure(name)
        await client.load()
        await client.barrier()
        player = next(p for world in self.server.instances.values() for p in world.players if p.username == name)
        return client, player

    async def equipped(self,hand=0,damage=0):
        client, player = await self.client()
        await self.inventory.set_item(player,45 if hand else 36,self.inventory.item('fishing_rod',damage=damage))
        return client, player

    async def use(self,client,hand=0,pitch=35):
        self.sequence += 1
        payload = PacketWriter().write_varint(hand).write_varint(self.sequence).write_float(0.).write_float(pitch)
        await client.send(UseItem.ID,payload.getvalue())
        await client.barrier()
        acks = [PacketReader(body).read_varint() for name,body in client.packets if name=='acknowledge_player_digging']
        self.assertIn(self.sequence, acks)

    async def advance(self, predicate, maximum=170):
        for _ in range(maximum):
            if predicate():
                return
            self.clock.advance(.051)
            await self.module.tick()
            if self.module.queue.error:
                self.fail(self.module.queue.error)
        self.fail('fishing deadline did not reach the expected state')

    def spawn_for(self,client,hook):
        return next(values for name,body in client.packets if name=='spawn_entity'
                    and (values:=decode_spawn(body))[0]==hook.entity_id)

    async def test_cast_bite_reel_item_xp_and_observers_over_wire(self):
        a,p = await self.equipped()
        b,_ = await self.client('Observer')
        c,_ = await self.client('Outsider')
        self.assertIsNone(self.module.queue.worker)
        self.assertFalse(self.module.queue.slots or getattr(self.server,'_block_commit_observers',()))
        await self.use(a)
        hook = self.module.hook(p)
        self.assertIsNotNone(hook)
        await b.barrier()
        self.assertEqual(self.spawn_for(a,hook)[1::4],(156,p.entity_id))
        self.assertEqual(self.spawn_for(b,hook)[-1],p.entity_id)
        visible_spawns = [decode_spawn(body)[0] for name,body in b.packets if name=='spawn_entity']
        self.assertLess(visible_spawns.index(p.entity_id),visible_spawns.index(hook.entity_id))
        await self.advance(lambda:hook.bite > 0)
        await a.barrier();await b.barrier();await c.barrier()
        self.assertTrue(hook.open_water)
        self.assertEqual(hook_metadata(a,hook),[(0,False),(0,True)])
        self.assertEqual(hook_metadata(b,hook),[(0,False),(0,True)])
        self.assertFalse(any(decode_spawn(body)[0]==hook.entity_id for name,body in c.packets if name=='spawn_entity'))
        self.assertTrue(any(name=='world_particles' for name,_ in a.packets))
        self.assertTrue(any(name=='sound_effect' and b'fishing_bobber.splash' in body for name,body in b.packets))
        await self.use(a)
        self.assertEqual(self.inventory.inventories[p].held.damage,1)
        self.assertIsNone(self.module.hook(p))
        self.assertFalse(self.module.queue.slots or getattr(self.server,'_block_commit_observers',()))
        item, = self.items.items
        orb, = self.xp.orbs
        self.assertEqual(item.stack,self.inventory.item('cod'))
        self.assertEqual(item.velocity,pull_vector(p.position,hook.position,catch=True))
        self.assertEqual((orb.value,orb.position),(1,(p.position[0],p.position[1]+.5,p.position[2]+.5)))
        self.assertTrue(any(name=='spawn_entity' and decode_spawn(body)[0]==item.entity_id for name,body in a.packets))
        self.assertTrue(any(name=='world_particles' for name,_ in b.packets))
        self.assertTrue(any(name=='spawn_entity' and decode_spawn(body)[0]==orb.entity_id for name,body in a.packets))

    async def test_late_viewer_gets_bite_and_missed_window_clears_it(self):
        a,p = await self.equipped()
        await self.use(a)
        hook = self.module.hook(p)
        await self.advance(lambda:hook.bite > 0)
        b,_ = await self.client('Observer')
        self.assertEqual(self.spawn_for(b,hook)[-1],p.entity_id)
        self.assertEqual(hook_metadata(b,hook),[(0,True)])
        await self.advance(lambda:not hook.bite,maximum=60)
        await b.barrier()
        self.assertEqual(hook_metadata(b,hook)[-1],(0,False))
        await self.use(a)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
        self.assertFalse(self.items.items or self.xp.orbs)

    async def test_paused_or_rejected_reel_keeps_resources_and_rod(self):
        a,p = await self.equipped()
        await self.use(a)
        hook = self.module.hook(p)
        await self.advance(lambda:hook.bite > 0)
        remove = self.server.events.on(FishingReelEvent,lambda e:setattr(e,'cancelled',True))
        try:
            await self.use(a)
        finally:
            remove()
        self.assertIs(self.module.hook(p),hook)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
        self.assertFalse(self.items.items or self.xp.orbs or self.items.reserved_count or self.xp.reserved_count)
        maximum = self.xp.max_items
        self.xp.max_items = 0
        await self.use(a)
        self.assertIs(self.module.hook(p),hook)
        self.assertFalse(self.items.items or self.items.reserved_count or self.xp.orbs)
        self.xp.max_items = maximum
        await self.use(a)
        self.assertIsNone(self.module.hook(p))
        self.assertEqual(self.inventory.inventories[p].held.damage,1)

    async def test_offhand_hook_pulls_item_event_precedes_remove_and_rod_breaks(self):
        a,p = await self.equipped(hand=1,damage=self.module.maximum-2)
        target = await self.items.spawn(self.world,self.inventory.item('stick'),(8.5,66.54,5.2),pickup_delay=60.)
        await self.use(a,hand=1,pitch=0)
        hook = self.module.hook(p)
        await self.advance(lambda:hook.target is not None,maximum=10)
        await a.barrier()
        self.assertIs(hook.target,target)
        self.assertEqual(hook_metadata(a,hook)[-1],(target.entity_id+1,False))
        start = len(a.packets)
        await self.use(a,hand=1,pitch=0)
        self.assertIsNone(self.inventory.inventories[p].slots[45])
        self.assertIsNone(self.module.hook(p))
        self.assertLess(target.velocity[2],0.)
        events = [(name,body) for name,body in a.packets[start:] if name in ('entity_status','entity_destroy')]
        self.assertEqual([b[-1] for n,b in events if n=='entity_status'],[31,48])
        self.assertEqual(events[1][0],'entity_destroy')
        self.assertFalse(self.xp.orbs)

    async def test_nearer_blocks_stop_hook_and_ground_reel_costs_two(self):
        a,p = await self.equipped()
        stone = interaction_data().by_name['stone'].default
        self.world.set_blocks((x,y,4,stone,False) for x in (8,9) for y in (65,66,67))
        target = await self.entities.spawn(self.world,'zombie',(8.5,65.,6.2))
        self.physics.track(target)
        await self.use(a,pitch=35)
        hook = self.module.hook(p)
        await self.advance(lambda:hook.on_ground,maximum=30)
        self.assertLess(hook.z,4.)
        self.assertIsNone(hook.target)
        self.assertEqual(self.module.queue.pending[hook][0],hook.ground_until)
        await self.use(a)
        self.assertEqual(self.inventory.inventories[p].held.damage,2)

    async def test_player_pull_sends_native_event_without_double_owner_velocity(self):
        a,p = await self.equipped()
        b,target = await self.client('Target')
        await self.use(a,pitch=0)
        hook = self.module.hook(p)
        await self.advance(lambda:hook.target is target,maximum=10)
        await b.barrier()
        self.assertEqual(hook_metadata(b,hook)[-1],(target.entity_id+1,False))
        before = len(b.packets)
        await self.use(a,pitch=0)
        await b.barrier()
        tail = b.packets[before:]
        status = [PacketReader(body) for name,body in tail if name=='entity_status']
        self.assertIn((hook.entity_id,31),[(r.read_int(),r.read_ubyte()) for r in status])
        self.assertFalse(any(PacketReader(body).read_varint()==target.entity_id for name,body in tail if name=='entity_velocity'))
        self.assertEqual(self.movement.velocity(target),pull_vector(p.position,hook.position))
        self.assertEqual(self.inventory.inventories[p].held.damage,5)

    async def test_open_water_raw_edit_during_reel_aborts_old_reward(self):
        a,p = await self.equipped()
        await self.use(a)
        hook = self.module.hook(p)
        await self.advance(lambda:hook.bite > 0)
        x,y,z = map(math.floor,hook.position)
        stone = interaction_data().by_name['stone'].default
        def roof(event):
            self.world.set_block(x+2,y+2,z,stone)
        remove = self.server.events.on(FishingReelEvent,roof)
        try:
            await self.use(a)
        finally:
            remove()
        self.assertIs(self.module.hook(p),hook)
        self.assertFalse(self.items.items or self.xp.orbs or self.items.reserved_count or self.xp.reserved_count)
        self.assertEqual(self.inventory.inventories[p].held.damage,0)
        await self.use(a)
        self.assertIsNone(self.module.hook(p))
        self.assertEqual(self.inventory.inventories[p].held.damage,1)

    async def test_owner_disconnect_releases_bobber_cap_and_late_observer_removes(self):
        a,p = await self.equipped()
        b,observer = await self.client('Observer')
        await self.inventory.set_item(observer,36,self.inventory.item('fishing_rod'))
        self.module.max_items = 1
        await self.use(a)
        hook = self.module.hook(p)
        with self.subTest('full'):
            await self.use(b)
            self.assertIsNone(self.module.hook(observer))
        await a.close()
        def removes(body):
            reader = PacketReader(body)
            return hook.entity_id in [reader.read_varint() for _ in range(reader.read_varint())]
        await b.until('entity_destroy',removes)
        self.assertFalse(hook.alive or self.module.queue.slots)
        await self.use(b)
        self.assertIsNotNone(self.module.hook(observer))

    async def test_cast_veto_provider_and_disconnect_clear_hook_and_view(self):
        a,p = await self.equipped()
        remove = self.server.events.on(FishingCastEvent,lambda e:setattr(e,'cancelled',True))
        try:
            await self.use(a)
        finally:
            remove()
        self.assertFalse(self.module._items or self.module.queue.slots)
        await self.use(a)
        await self.inventory.set_item(p,36,None)
        self.assertIsNone(self.module.hook(p))
        await self.inventory.set_item(p,36,self.inventory.item('fishing_rod'))
        await self.use(a)
        hook = self.module.hook(p)
        await self.handle.aclose()
        self.assertFalse(hook.alive or self.module.queue.slots or getattr(self.server,'_block_commit_observers',()))
        await a.barrier()
        self.assertTrue(any(n=='entity_destroy' for n,_ in a.packets))
