import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from mcserver import ExplosionEvent, NaturalSpawnEvent
from mcserver.connection import Connection
from mcserver.game_data import game_data
from mcserver.interaction_data import interaction_data
from mcserver.modules.creepers import CreeperModule, CreeperLootModule, Fuse
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.entity_interaction import EntityInteractionModule
from mcserver.modules.explosions import ExplosionsModule
from mcserver.modules.gamerules import GameRulesModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.lighting import LightingModule
from mcserver.modules.lightning import LightningModule
from mcserver.modules.living_physics import LivingPhysicsModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.spawning import ZombieSpawningModule
from mcserver.modules.zombies import ZombieModule
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.effects import Explosion
from mcserver.protocol.packets.entities import EntityMetadata
from mcserver.protocol.packets.gameplay import EntityInteract
from mcserver.protocol.vectors import write_lp_vec3
from mcserver.world.blast import BlastScene, affected, blast_data, exposure, impact
from mcserver.world.loot import block_loot
import test_entities as fixtures
from test_spawning import Lottery


NATIVE = json.loads((Path(__file__).parent / 'data/creeper_blast_native.json').read_bytes())
ORIGIN = (.35,64.2,.6)


class NativeRandom:
    def __init__(self, seed=871):
        self.seed = seed ^ 0x5deece66d

    def randrange(self, high):
        if high != 1 << 24:
            raise ValueError('Expected a Java float draw')
        self.seed = (self.seed * 0x5deece66d + 11) & ((1 << 48)-1)
        return self.seed >> 24

    def random(self):
        return self.randrange(1 << 24)/(1 << 24)


class TestTerrain:
    encoder = SimpleNamespace(min_y=-64,height=384)
    generator = None

    def __init__(self, scenario):
        self.scenario = scenario
        self.states = {name:interaction_data().by_name[name].default for name in ('dirt','stone','water')}

    def get_block(self, x, y, z):
        if self.scenario==2 and (x,y,z)==(0,64,0):
            return self.states['water']
        if self.scenario==1 and x==2 and 64<=y<66 and abs(z)<=2:
            return self.states['stone']
        return self.states['dirt'] if y<64 else 0


def read_explosion(payload):
    reader = PacketReader(payload)
    point = tuple(reader.read_double() for _ in range(3))
    radius,count = reader.read_float(),reader.read_int()
    impulse = tuple(reader.read_double() for _ in range(3)) if reader.read_bool() else None
    return point,radius,count,impulse,reader.read_varint()


def read_swell(payload, identity):
    reader = PacketReader(payload)
    if reader.read_varint()!=identity:
        return {}
    keys = {}
    while (key := reader.read_ubyte())!=255:
        kind = reader.read_varint()
        keys[key] = {1:reader.read_varint,3:reader.read_float,8:reader.read_bool,20:reader.read_varint}[kind]()
    return keys


class NativeCreeperTests(unittest.IsolatedAsyncioTestCase):
    def test_native_wire_with_and_without_player_push(self):
        data,_,_ = blast_data()
        small,large = data['particles']
        cloud = tuple(tuple(row) for row in data['cloud'])
        sound = data['sound_holder']
        packets = (Explosion(ORIGIN,3.,173,(.2,.4,-.3),large,sound,cloud),
                   Explosion(ORIGIN,.5,0,None,small,sound))
        self.assertEqual([Connection._encode_packet(packet).hex() for packet in packets],NATIVE['packets'])

    def test_tracker_matches_native_and_fuse_reverses_without_losing_charge(self):
        swell,power,ignited = NATIVE['keys']
        metadata = EntityMetadata(312,((swell,1,1),(power,8,True),(ignited,8,False)))
        self.assertEqual(Connection._encode_packet(metadata).hex(),NATIVE['swell_wire'])
        for initial,dist,visible,_,expected in NATIVE['goal']:
            fuse = Fuse(direction=initial)
            fuse.aim(dist,visible)
            self.assertEqual(fuse.direction,expected,(initial,dist,visible))
        fuse = Fuse(direction=1,charged=True)
        self.assertEqual(fuse.advance(30),(True,False))
        for _ in range(9):
            self.assertEqual(fuse.advance(30),(False,False))
        fuse.aim(4.,False)
        for _ in range(11):
            fuse.advance(30)
        self.assertEqual(fuse.elapsed,0)
        self.assertTrue(fuse.charged)
        fuse.ignited = True
        fuse.aim(1000.,False)
        self.assertEqual(fuse.advance(30),(True,False))
        for _ in range(28):
            self.assertEqual(fuse.advance(30),(False,False))
        self.assertEqual(fuse.advance(30),(False,True))

    async def test_every_native_ray_position_for_ordinary_charged_wall_and_water(self):
        for scenario,radius,count,positions in NATIVE['rays']:
            terrain = TestTerrain(scenario)
            scene = BlastScene(terrain,ORIGIN,radius)
            actual,blocks = await affected(scene,ORIGIN,radius,NativeRandom())
            self.assertEqual(actual,count,(scenario,radius))
            self.assertEqual(sorted(blocks),list(map(tuple,positions)),(scenario,radius))

    async def test_native_collider_exposure_and_floating_damage(self):
        shapes = interaction_data()
        for scenario,x,seen,damage in NATIVE['impacts']:
            scene = BlastScene(TestTerrain(scenario),ORIGIN,3.)
            actual = await exposure(scene,shapes,ORIGIN,(x-.3,64.,.3,x+.3,65.8,.9))
            self.assertAlmostEqual(actual,seen,delta=1e-7,msg=(scenario,x))
            self.assertAlmostEqual(impact(ORIGIN,3.,(x,64.,.6),1.62,actual)[0],damage,delta=3e-6)

    def test_explosion_loot_applies_pool_survival_and_per_item_decay(self):
        class Draw:
            def __init__(self,*values):
                self.values = iter(values)
            def random(self):
                return next(self.values)
        loot = block_loot()
        by_name = interaction_data().by_name
        dirt = by_name['dirt'].default
        slab = by_name['oak_slab'].state(type='double',waterlogged=False)
        pos = (0,64,0)
        for sample,count in ((.1,1),(.9,0)):
            result = loot.roll(dirt,None,pos,lambda _:0,Draw(sample),explosion_radius=3.)
            self.assertEqual(sum(item.count for item in result),count)
        result = loot.roll(slab,None,pos,lambda _:0,Draw(.2,.7),explosion_radius=3.)
        self.assertEqual([(s.item_id,s.count) for s in result],[(game_data().item_id('oak_slab'),1)])
        self.assertEqual(loot.roll(slab,None,pos,lambda _:0,Draw())[0].count,2)


class CreeperTCPTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.EntityNetworkTests.asyncTearDown
    client = fixtures.EntityNetworkTests.client

    async def asyncSetUp(self):
        await fixtures.EntityNetworkTests.asyncSetUp(self)
        await self.entities.remove(self.entity)
        self.motion = LivingPhysicsModule(self.entities,auto_tick=False)
        self.server.install(self.motion)
        self.player_motion = PlayerMotionModule(self.vitals)
        self.server.install(self.player_motion)
        self.blasts = ExplosionsModule(self.vitals,entities=self.entities,rng=NativeRandom())
        self.blast_handle = self.server.install(self.blasts)
        self.creepers = CreeperModule(self.motion,self.blasts,auto_tick=False)
        self.creeper_handle = self.server.install(self.creepers)
        self.vitals.difficulty = 1

    async def test_ocelot_stops_path_search_but_not_explicit_ignition(self):
        from mcserver.modules.taming import TamingModule
        from mcserver.modules.player_inventory import PlayerInventoryModule
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        self.server.install(TamingModule(inventory, self.entities, auto_tick=False))
        actor = await self.creeper((5.,64.,.5))
        await self.client()
        self.entities.create(self.world,'ocelot',(4.,64.,.5))
        await self.advance(1)
        brain = self.creepers._brains[actor]
        self.assertIsNone(brain.search)
        self.assertEqual(brain.escape,(1.,0.))
        self.creepers.drive(actor)
        self.assertGreater(actor.velocity[0],0.)
        self.assertTrue(await self.creepers.ignite(actor))
        await self.advance(2)
        self.assertIsNone(brain.escape)
        self.assertGreater(brain.fuse.elapsed,0)

    async def creeper(self, pos=(2.5,64.,.5)):
        actor = self.entities.create(self.world,'creeper',pos)
        self.creepers.track(actor)
        await self.entities.refresh(instance=self.world)
        return actor

    async def advance(self, steps, *, motion=False):
        for _ in range(steps):
            await self.creepers.tick()
            if motion:
                await self.motion.step()
            self.clock.advance(.05)

    async def test_reversible_fuse_and_native_damage_packet(self):
        actor = await self.creeper()
        client = await self.client()
        player, = self.world.players
        await self.advance(30)
        self.assertTrue(actor.alive)
        self.assertEqual(self.creepers._brains[actor].fuse.elapsed,29)
        hiss = await client.until('sound_effect',lambda blob:b'minecraft:entity.creeper.primed' in blob)
        self.assertTrue(hiss)
        await self.advance(1)
        point,radius,count,vector,particle = read_explosion(await client.until('explosion'))
        self.assertEqual((point,radius,particle),(actor.position,3.,self.blasts.data['particles'][1]))
        self.assertGreater(count,0)
        self.assertLess(vector[0],0.)
        self.assertEqual(self.player_motion.velocity(player),vector)
        self.assertGreater(self.vitals.get(player).health,0.)
        self.assertLess(self.vitals.get(player).health,20.)
        damage = PacketReader(await client.until('damage_event'))
        expected = self.server.registries.index_of('minecraft:damage_type','minecraft:player_explosion')
        self.assertEqual(tuple(damage.read_varint() for _ in range(4)),
                         (player.entity_id,expected,actor.entity_id+1,actor.entity_id+1))
        await client.barrier()
        self.assertFalse(actor.alive)
        self.assertTrue(any(name=='entity_destroy' for name,_ in client.packets))
        self.assertEqual(self.blasts._pending,0)

    async def test_stone_wall_defuses_and_motion_path_resumes(self):
        actor = await self.creeper()
        client = await self.client()
        await self.advance(10)
        swell = self.blasts.data['keys'][0]
        updates = [read_swell(body,actor.entity_id) for name,body in client.packets if name=='entity_metadata']
        self.assertTrue(updates and updates[0][swell]==-1)
        for y in (64,65):
            self.world.set_block(1,y,0,1)
        await self.advance(16)
        await client.barrier()
        self.assertEqual(self.creepers._brains[actor].fuse.elapsed,0)
        self.assertEqual(self.creepers._brains[actor].fuse.direction,-1)
        self.assertFalse(any(name=='explosion' for name,_ in client.packets))
        self.world.set_block(1,65,0,0)
        self.world.set_block(1,64,0,0)
        await self.advance(31)
        self.assertTrue(await client.until('explosion'))

    async def test_charged_ignition_and_griefing_rule_preserve_dirt(self):
        rules = GameRulesModule(defaults={'mob_griefing':False})
        self.server.install(rules)
        actor = await self.creeper((7.5,64.,.5))
        client = await self.client()
        player, = self.world.players
        dirt = interaction_data().by_name['dirt'].default
        self.world.set_block(7,63,0,dirt)
        self.assertTrue(await self.creepers.charge(actor))
        self.assertTrue(await self.creepers.ignite(actor))
        await self.advance(30)
        _,radius,_,velocity,particle = read_explosion(await client.until('explosion'))
        self.assertEqual((radius,particle),(6.,self.blasts.data['particles'][0]))
        self.assertLess(velocity[0],0.)
        self.assertEqual(self.world.get_block(7,63,0),dirt)
        self.assertLess(self.vitals.get(player).health,20.)

    async def test_terrain_commit_and_non_griefing_water(self):
        client = await self.client()
        basic = interaction_data().by_name
        pos = (1,64,0)
        self.world.set_block(*pos,basic['dirt'].default)
        result = await self.blasts.explode(self.world,(1.5,64.5,.5),3.)
        self.assertGreater(result.destroyed_blocks,0)
        self.assertEqual(self.world.get_block(*pos),0)
        self.assertTrue(await client.until('explosion'))
        self.world.set_block(*pos,basic['water'].default,fluid=True)
        result = await self.blasts.explode(self.world,(1.5,64.5,.5),3.)
        self.assertEqual((result.destroyed_blocks,result.affected_positions),(0,0))
        self.assertEqual(self.world.get_block(*pos),basic['water'].default)

    async def test_veto_and_stale_terrain_leave_no_effects_or_observer(self):
        client = await self.client()
        pos = (2,64,0)
        dirt = interaction_data().by_name['dirt'].default
        self.world.set_block(*pos,dirt)
        remove = self.server.events.on(ExplosionEvent,lambda e:setattr(e,'cancelled',True))
        self.assertIsNone(await self.blasts.explode(self.world,(2.5,64.5,.5)))
        remove()
        baseline = getattr(self.server,'_chunk_invalidation_observers',())
        self.blasts.work_seconds = .00001
        task = asyncio.create_task(self.blasts.explode(self.world,(2.5,64.5,.5)))
        await asyncio.sleep(0)
        self.world.set_block(2,65,0,dirt)
        self.assertIsNone(await task)
        await client.barrier()
        self.assertFalse(any(name=='explosion' for name,_ in client.packets))
        self.assertEqual(self.world.get_block(*pos),dirt)
        self.assertEqual(getattr(self.server,'_chunk_invalidation_observers',()),baseline)
        self.assertEqual(self.blasts._pending,0)

    async def test_worker_is_lazy_and_parent_close_leaves_zombies_installed(self):
        zombies = ZombieModule(self.motion,self.vitals,auto_tick=False)
        self.server.install(zombies)
        await self.creeper()
        self.creepers.auto_tick = True
        self.creepers.resume()
        self.assertIsNone(self.creepers._worker)
        await self.blast_handle.aclose()
        self.assertFalse(self.creepers._active)
        self.assertFalse(self.creepers._brains)
        self.assertEqual(self.motion._drivers,{'zombie':zombies})

    async def test_natural_weight_uses_existing_light_and_shared_population(self):
        zombies = ZombieModule(self.motion,self.vitals,auto_tick=False)
        self.server.install(zombies)
        light = LightingModule(self.world)
        self.server.install(light)
        class CreeperLottery(Lottery):
            def randrange(self,total):
                return 31 if total==32 else weight
        spawn = ZombieSpawningModule(zombies,light,self.world,creepers=self.creepers,
                                      random_source=CreeperLottery(),auto_tick=False)
        self.server.install(spawn)
        weight = spawn.data.biomes['minecraft:plains'][0]
        self.world.time_of_day = 18000
        client = await self.client()
        player, = self.world.players
        kinds = []
        self.server.events.on(NaturalSpawnEvent,lambda e:kinds.append(e.kind))
        actor = await spawn.try_spawn(player,(30,64,0))
        self.assertEqual(kinds,['creeper'])
        self.assertIn(actor,self.creepers._brains)
        body = await client.until('spawn_entity')
        self.assertEqual(fixtures.parse_spawn(body)['id'],actor.entity_id)

    async def test_gunpowder_and_experience_on_credited_death(self):
        class Maximum:
            def randrange(self,count):return count-1
            def random(self):return .5
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        items = ItemEntitiesModule(inventory,auto_tick=False)
        xp = ExperienceModule(self.vitals,auto_tick=False)
        self.server.install(items)
        self.server.install(xp)
        self.server.install(CreeperLootModule(self.entities,items=items,experience=xp,rng=Maximum()))
        actor = await self.creeper()
        await self.client()
        player, = self.world.players
        self.assertTrue(await self.entities.damage(actor,20.,attacker=player))
        (item,) = items.items
        self.assertEqual((item.stack.item_id,item.stack.count),(inventory.item('gunpowder').item_id,2))
        self.assertEqual(sum(orb.value*orb.count for orb in xp.orbs),5)
        self.assertFalse(self.creepers._brains)

    async def test_flint_and_fire_charge_activate_the_native_interaction(self):
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        self.server.install(EntityInteractionModule(inventory,self.entities,vitals=self.vitals))
        actor = await self.creeper()
        client = await self.client()
        player, = self.world.players
        for hand,name,count in ((0,'flint_and_steel',1),(1,'fire_charge',2)):
            slot = 45 if hand else 36
            await inventory.set_item(player,slot,inventory.item(name,count))
            packet = PacketWriter().write_varint(actor.entity_id).write_varint(hand)
            write_lp_vec3(packet,(0.,0.,0.))
            packet.write_bool(False)
            await client.send(EntityInteract.ID,packet.getvalue())
            await client.barrier()
            used = inventory.inventories[player].slots[slot]
            self.assertEqual((used.count,used.damage),(1,1 if hand==0 else 0))
        self.assertTrue(self.creepers._brains[actor].fuse.ignited)
        key = self.blasts.data['keys'][2]
        self.assertTrue(any(read_swell(body,actor.entity_id).get(key) for name,body in client.packets if name=='entity_metadata'))

    async def test_real_lightning_charges_visible_creeper(self):
        lightning = LightningModule(vitals=self.vitals,entities=self.entities,clock=self.clock,auto=False)
        self.server.install(lightning)
        actor = await self.creeper((7.5,64.,.5))
        client = await self.client()
        await lightning.strike(self.world,actor.position)
        for _ in range(3):
            self.clock.advance(.051)
            await lightning.step()
        await client.barrier()
        self.assertTrue(self.creepers._brains[actor].fuse.charged)
        self.assertLess(actor.health,20.)
        key = self.blasts.data['keys'][1]
        self.assertTrue(any(read_swell(body,actor.entity_id).get(key) for name,body in client.packets if name=='entity_metadata'))

    async def test_explosion_commits_drops_with_blocks_and_protects_on_item_capacity(self):
        inventory = PlayerInventoryModule()
        self.server.install(inventory)
        items = ItemEntitiesModule(inventory,max_items=64,auto_tick=False)
        self.server.install(items)
        await self.blast_handle.aclose()
        service = ExplosionsModule(self.vitals,entities=self.entities,items=items,rng=NativeRandom())
        self.server.install(service)
        self.server.install(GameRulesModule(defaults={'block_explosion_drop_decay':False},
                                            extra_rules=('block_explosion_drop_decay',)))
        client = await self.client()
        dirt = interaction_data().by_name['dirt'].default
        first = (1,65,0)
        self.world.set_block(*first,dirt)
        result = await service.explode(self.world,(1.5,65.5,.5))
        self.assertGreater(result.destroyed_blocks,0)
        self.assertEqual(self.world.get_block(*first),0)
        self.assertTrue(await client.until('explosion'))
        self.assertTrue(any(item.stack.item_id==inventory.item('dirt').item_id for item in items.items))
        items.max_items = len(items.items)
        second = (-2,65,0)
        self.world.set_block(*second,dirt)
        result = await service.explode(self.world,(-1.5,65.5,.5))
        self.assertEqual(result.destroyed_blocks,0)
        self.assertEqual(self.world.get_block(*second),dirt)
        self.assertEqual(items._reserved,0)
