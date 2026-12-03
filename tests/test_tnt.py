import json
from pathlib import Path
import unittest
from uuid import UUID

from mcserver import BlockInteractEvent, PlatformGenerator, Server
from mcserver.connection import Connection
from mcserver.interaction_data import interaction_data
from mcserver.modules.arrows import ArrowsModule
from mcserver.modules.explosions import ExplosionsModule
from mcserver.modules.fire import FireModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.redstone import RedstoneModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.tnt import TntModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.entities import EntityMetadata, SpawnEntity
from mcserver.protocol.packets.gameplay import PlayerDigging, UseItemOn, write_position
from mcserver.world.experience import f32
from mcserver.world.item_physics import ItemPhysics
from mcserver.world.tnt import initial_velocity, move_tnt, tnt_data
from test_creepers import read_explosion
import test_entities as fixtures
from test_visibility import RecordingClient


NATIVE = json.loads((Path(__file__).parent/'data/tnt_native.json').read_bytes())


class FixedRandom:
    def random(self):
        return .25

    def randrange(self, n):
        return n-1


def read_tnt_metadata(body, identity):
    reader = PacketReader(body)
    if reader.read_varint()!=identity:
        return None
    rows = {}
    while (key := reader.read_ubyte())!=255:
        kind = reader.read_varint()
        if kind not in (1,14):
            raise AssertionError(kind)
        rows[key] = reader.read_varint()
    return rows


class NativeTntTests(unittest.TestCase):
    def test_jvm_spawn_and_fuse_metadata_bytes(self):
        data = tnt_data()
        packet = SpawnEntity(261,UUID('d41e6c5a-7b40-4a43-9a6a-fcdf3fd94cf0'),
                             data['type'],*NATIVE['start'],0,0,tuple(NATIVE['velocity']))
        key,kind,state_key,state_kind = data['metadata']
        metadata = EntityMetadata(261,((key,kind,23),(state_key,state_kind,data['states'][0])))
        self.assertEqual([Connection._encode_packet(p).hex() for p in (packet,metadata)],NATIVE['wire'])

    def test_airborne_and_floor_motion_matches_native_trace(self):
        server = Server()
        data = tnt_data()
        physics = ItemPhysics(*(f32(value) for value in data['dimensions']))
        for floor,trace in zip((False,True),NATIVE['traces']):
            world = server.create_instance(str(floor),PlatformGenerator(radius=12) if floor else None)
            point,velocity = tuple(NATIVE['start']),tuple(NATIVE['velocity'])
            cache = {}
            for _,coords,motion,on_ground in trace:
                point,velocity,grounded = move_tnt(physics,world,point,velocity,data['gravity'],cache)
                self.assertEqual(grounded,on_ground)
                for actual,expected in zip((*point,*velocity),(*coords,*motion)):
                    self.assertAlmostEqual(actual,expected,delta=1e-12)
        velocity = initial_velocity(FixedRandom())
        self.assertAlmostEqual(velocity[0],-.02,delta=1e-9)
        self.assertEqual(velocity[1],f32(.2))


class TntTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.EntityNetworkTests.asyncTearDown
    client = fixtures.EntityNetworkTests.client

    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        await self.entities.remove(self.entity)
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.items = ItemEntitiesModule(self.inventory,auto_tick=False,physics=False)
        self.actions = SurvivalModule(self.inventory,self.items,auto_tick=False,clock=self.clock)
        self.blasts = ExplosionsModule(self.vitals,entities=self.entities,items=self.items,rng=FixedRandom())
        self.tnt = TntModule(self.blasts,auto_tick=False,rng=FixedRandom())
        self.rules = GameRulesModule(extra_rules=('tnt_explodes','tnt_explosion_drop_decay'))
        self.vitals.difficulty = 1
        for module in (self.inventory,self.items,self.actions,self.blasts,self.rules):
            self.server.install(module)
        self.handle = self.server.install(self.tnt)

    def block(self, position=(3,64,0), *, unstable=False):
        state = self.tnt._data['states'][unstable]
        self.world.set_block(*position,state)
        return position,state

    async def advance(self, ticks):
        for _ in range(ticks):
            self.clock.advance(.05)
            await self.tnt.tick()

    async def use(self, client, position, hand=0, sequence=1):
        payload = PacketWriter().write_varint(hand)
        write_position(payload,position)
        payload.write_varint(1).write_float(.5).write_float(1.).write_float(.5)
        payload.write_bool(False).write_bool(False).write_varint(sequence)
        await client.send(UseItemOn.ID,payload.getvalue())
        await client.barrier()

    async def test_flint_primes_once_then_owner_and_tnt_ids_reach_native_damage_packet(self):
        pos,_ = self.block((3,64,0))
        client = await self.client()
        player, = self.world.players
        await self.inventory.set_item(player,36,self.inventory.item('flint_and_steel'))
        await self.use(client,pos)
        actor, = self.tnt.primed
        self.assertEqual((actor.fuse,actor.owner_id),(80,player.entity_id))
        self.assertEqual(self.inventory.inventories[player].held.damage,1)
        self.assertEqual(self.world.get_block(*pos),0)
        self.assertTrue(await client.until('sound_effect',lambda b:b'minecraft:entity.tnt.primed' in b))
        key,_,state_key,_ = self.tnt._data['metadata']
        body = await client.until('entity_metadata',lambda b:read_tnt_metadata(b,actor.entity_id) is not None)
        self.assertEqual(read_tnt_metadata(body,actor.entity_id),{key:80,state_key:self.tnt._data['states'][0]})
        await self.advance(79)
        self.assertEqual(actor.fuse,1)
        await client.barrier()
        self.assertFalse(any(name=='explosion' for name,_ in client.packets))
        await self.advance(1)
        center,radius,_,push,_ = read_explosion(await client.until('explosion'))
        self.assertEqual((center,radius),((actor.x,actor.y+self.tnt.height*.0625,actor.z),4.))
        self.assertIsNotNone(push)
        damage = PacketReader(await client.until('damage_event'))
        actual = tuple(damage.read_varint() for _ in range(4))
        expected = self.server.registries.index_of('minecraft:damage_type','minecraft:player_explosion')
        self.assertEqual(actual,(player.entity_id,expected,player.entity_id+1,actor.entity_id+1))
        self.assertFalse(self.tnt.contains(actor))

    async def test_fire_charge_offhand_consumes_once_and_refusal_preserves_item(self):
        pos,state = self.block((2,64,0))
        client = await self.client()
        player, = self.world.players
        await self.inventory.set_item(player,45,self.inventory.item('fire_charge',3))
        await self.rules.set(self.world,'tnt_explodes',False)
        await self.use(client,pos,hand=1)
        self.assertEqual(self.world.get_block(*pos),state)
        self.assertEqual(self.inventory.inventories[player].slots[45].count,3)
        self.assertFalse(self.tnt.primed)
        await self.rules.set(self.world,'tnt_explodes',True)
        await self.use(client,pos,hand=1,sequence=2)
        self.assertEqual(self.inventory.inventories[player].slots[45].count,2)
        self.assertEqual(len(self.tnt.primed),1)
        await self.use(client,pos,hand=1,sequence=3)
        self.assertEqual(self.inventory.inventories[player].slots[45].count,2)

    async def test_existing_signal_and_neighbor_updates_both_prime(self):
        redstone = RedstoneModule(auto_tick=False,clock=self.clock)
        self.server.install(redstone)
        client = await self.client()
        signal = interaction_data().by_name['redstone_block'].default
        self.world.set_block(2,64,1,signal)
        a,_ = self.block((2,64,2))
        b,_ = self.block((4,64,2))
        self.world.set_block(4,64,1,signal)
        await self.advance(1)
        self.assertEqual([self.world.get_block(*pos) for pos in (a,b)],[0,0])
        self.assertEqual([actor.fuse for actor in self.tnt.primed],[80,80])
        self.assertTrue(all(actor.owner_id==0 for actor in self.tnt.primed))
        await client.barrier()
        self.assertEqual(sum(name=='spawn_entity' for name,_ in client.packets),2)

    async def test_chain_is_shortened_quiet_and_never_deletes_unreserved_tnt(self):
        self.tnt.max_items = 1
        client = await self.client()
        player, = self.world.players
        a,_ = self.block((3,65,0))
        b,state = self.block((3,65,1))
        result = await self.blasts.explode(self.world,(3.5,65.5,.5),4.,source=player)
        self.assertGreater(result.destroyed_blocks,0)
        actor, = self.tnt.primed
        self.assertEqual(actor.fuse,29)
        self.assertEqual(actor.owner_id,player.entity_id)
        self.assertEqual(self.world.get_block(*a),0)
        self.assertEqual(self.world.get_block(*b),state)
        self.assertFalse(any(item.stack.item_id==self.inventory.item('tnt').item_id for item in self.items.items))
        await client.barrier()
        self.assertFalse(any(name=='sound_effect' and b'minecraft:entity.tnt.primed' in body for name,body in client.packets))

    async def test_primed_tnt_push_and_normal_subsequent_chain(self):
        a,_ = self.block((11,65,2))
        b,_ = self.block((12,65,2))
        c,_ = self.block((11,65,4))
        old = await self.tnt.prime(self.world,a)
        neighbor = await self.tnt.prime(self.world,c)
        before = neighbor.velocity
        old.fuse = 1
        await self.advance(1)
        self.assertFalse(old.alive)
        self.assertGreater(neighbor.velocity[2],before[2])
        self.assertEqual(self.world.get_block(*b),0)
        chain_actor = next(actor for actor in self.tnt.primed if actor is not neighbor)
        self.assertEqual(chain_actor.fuse,29)
        await self.advance(29)
        self.assertFalse(chain_actor.alive)

    async def test_late_join_metadata_contains_current_fuse(self):
        pos,_ = self.block((13,64,2))
        actor = await self.tnt.prime(self.world,pos)
        await self.advance(24)
        late = await RecordingClient.open(self.port)
        self.clients.append(late)
        await late.configure('Beta')
        await late.load()
        data = await late.until('entity_metadata',lambda b:read_tnt_metadata(b,actor.entity_id) is not None)
        self.assertEqual(read_tnt_metadata(data,actor.entity_id)[self.tnt._data['metadata'][0]],56)

    async def test_gamerule_before_expiry_removes_charge_without_explosion(self):
        pos,_ = self.block((2,64,0))
        client = await self.client()
        actor = await self.tnt.prime(self.world,pos)
        await self.advance(79)
        await self.rules.set(self.world,'tnt_explodes',False)
        await self.advance(1)
        await client.barrier()
        self.assertFalse(actor.alive)
        self.assertFalse(any(name=='explosion' for name,_ in client.packets))
        self.assertTrue(any(name=='entity_destroy' for name,_ in client.packets))

    async def test_flaming_arrow_uses_the_same_atomic_ignition(self):
        fire = FireModule(self.vitals,entities=self.entities,auto_tick=False)
        self.server.install(fire)
        arrows = ArrowsModule(self.inventory,self.vitals,entities=self.entities,auto_tick=False)
        self.server.install(arrows)
        pos,_ = self.block((3,65,0))
        client = await self.client()
        player, = self.world.players
        arrow = await arrows.spawn(self.world,(1.5,65.45,.5),(2.5,0.,0.),owner=player,flame=True)
        self.clock.advance(.05)
        await arrows.tick()
        actor, = self.tnt.primed
        self.assertEqual((actor.fuse,actor.owner_id),(80,player.entity_id))
        self.assertEqual(self.world.get_block(*pos),0)
        self.assertTrue(arrow.in_ground)
        self.assertTrue(await client.until('sound_effect',lambda b:b'minecraft:entity.tnt.primed' in b))

    async def test_unstable_survival_mining_primes_without_awarding_tnt(self):
        pos,_ = self.block((2,64,0),unstable=True)
        client = await self.client()
        for status,sequence in ((0,1),(2,2)):
            writer = PacketWriter().write_varint(status)
            write_position(writer,pos)
            writer.write_byte(1).write_varint(sequence)
            await client.send(PlayerDigging.ID,writer.getvalue())
            await client.barrier()
        actor, = self.tnt.primed
        self.assertEqual(actor.owner_id,0)
        self.assertEqual(self.world.get_block(*pos),0)
        self.assertFalse(self.items.items)

    async def test_cancelled_interaction_and_full_capacity_keep_block_and_fuel(self):
        pos,state = self.block((2,64,0))
        client = await self.client()
        player, = self.world.players
        await self.inventory.set_item(player,36,self.inventory.item('fire_charge',3))
        remove = self.server.events.on(BlockInteractEvent,lambda event:setattr(event,'cancelled',True))
        await self.use(client,pos)
        remove()
        self.assertFalse(self.tnt.primed)
        self.tnt.max_items = 1
        distant,_ = self.block((20,64,0))
        await self.tnt.prime(self.world,distant)
        await self.use(client,pos,sequence=2)
        self.assertEqual(self.world.get_block(*pos),state)
        self.assertEqual(self.inventory.inventories[player].held.count,3)
        self.assertEqual((len(self.tnt.primed),self.tnt._reserved),(1,0))

    async def test_disconnected_owner_keeps_tnt_direct_identity(self):
        first = await self.client()
        owner, = self.world.players
        pos,_ = self.block((4,64,0))
        actor = await self.tnt.prime(self.world,pos,source=owner)
        await first.close()
        late = await RecordingClient.open(self.port)
        self.clients.append(late)
        await late.configure('Beta')
        await late.load()
        await late.barrier()
        self.assertIsNone(self.tnt.owner(actor))
        player, = self.world.players
        actor.fuse = 1
        await self.advance(1)
        damage = PacketReader(await late.until('damage_event'))
        kind = self.server.registries.index_of('minecraft:damage_type','minecraft:explosion')
        self.assertEqual(tuple(damage.read_varint() for _ in range(4)),
                         (player.entity_id,kind,0,actor.entity_id+1))

    async def test_empty_service_is_idle_and_parent_close_clears_frames(self):
        self.tnt.auto_tick = True
        self.tnt.resume()
        self.assertIsNone(self.tnt._worker)
        pos,_ = self.block()
        client = await self.client()
        await self.tnt.prime(self.world,pos)
        self.assertIsNotNone(self.tnt._worker)
        await self.handle.aclose()
        await client.barrier()
        self.assertTrue(any(name=='entity_destroy' for name,_ in client.packets))
        self.assertFalse(self.tnt._viewers or self.tnt._cells or self.tnt.primed)
        self.assertIsNone(self.tnt._worker)
