import asyncio
import json
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

from mcserver import (Server,ServerConfig,PlatformGenerator,PlayerJoinEvent,PlayerLeaveEvent,
    PlayerMoveEvent,PlayerMotionEvent,PlayerPositionEvent,PlayerDamageEvent,PacketReceiveEvent,PlayerFlightEvent)
from mcserver.connection import Connection
from mcserver.modules.player_motion import PlayerMotionModule
from mcserver.modules.vitals import VitalsModule
from mcserver.protocol.state import State
from mcserver.protocol.packets.play import SetPlayerPosition,SetPlayerRotation,SetPlayerOnGround,ConfirmTeleportation
from mcserver.protocol.packets.gameplay import PlayerInput
from mcserver.world.player_collision import PlayerCollision
from test_framework import Writer
from test_living_physics import World
from test_vitals import Clock


class CollisionTests(unittest.TestCase):
    def test_empty_path_and_real_floor_support(self):
        solver=PlayerCollision(.6,1.8)
        self.assertEqual(solver.check(World(),(.5,64.,.5),(3.,64.,.5),{}),(True,False,None))
        self.assertEqual(solver.check(World([((0,63,0),1)]),(.5,65.,.5),(.5,64.,.5),{}),(True,True,None))

    def test_sweep_rejects_tunneling_through_wall_and_ceiling(self):
        solver=PlayerCollision(.6,1.8)
        wall=World([((1,y,0),1) for y in range(64,67)])
        self.assertFalse(solver.check(wall,(.5,64.,.5),(2.5,64.,.5),{})[0])
        self.assertFalse(solver.check(World([((0,66,0),1)]),(.5,64.,.5),(.5,67.,.5),{})[0])

    def test_client_step_up_uses_slab_shapes_and_negative_coordinates(self):
        solver=PlayerCollision(.6,1.8)
        slab=solver.data.by_name['oak_slab'].state(type='bottom',waterlogged=False)
        world=World([((-1,63,-1),slab)])
        self.assertEqual(solver.check(world,(-1.5,63.,-.5),(-.5,63.5,-.5),{}),(True,True,None))
        self.assertFalse(solver.check(world,(-1.5,63.,-.5),(-.5,63.,-.5),{})[0])

    def test_cell_limit_precedes_world_reads(self):
        world=World();solver=PlayerCollision(.6,1.8,max_cells=64)
        self.assertEqual(solver.check(world,(0.,64.,0.),(100.,64.,100.),{}),(False,False,'cells'))
        self.assertEqual(world.reads,0)

    def test_dense_shapes_are_bounded(self):
        world=World([((x,y,z),1) for x in range(-1,4) for y in range(63,68) for z in range(-1,3)])
        self.assertEqual(PlayerCollision(.6,1.8,max_boxes=16).check(world,(.5,64.,.5),(2.5,64.,.5),{})[2],'boxes')

    def test_existing_overlap_can_exit_but_not_enter_a_new_wall(self):
        solver=PlayerCollision(.6,1.8);world=World([((0,64,0),1)])
        self.assertTrue(solver.check(world,(.5,64.,.5),(1.5,64.,.5),{})[0])
        world.blocks[(1,64,0)]=1
        self.assertFalse(solver.check(world,(.5,64.,.5),(1.5,64.,.5),{})[0])

    def test_native_dimensions_are_float32_and_floor_formula_differs_from_ceil(self):
        data=json.loads((Path(__file__).parents[1]/'mcserver/data/movement.json').read_text())
        self.assertEqual(data['protocol'],775);self.assertEqual(data['attributes']['safe_fall_distance'],3.)
        self.assertEqual(data['poses']['standing'],[.6,1.8]);self.assertEqual(data['poses']['crouching'],[.6,1.5])
        solver=PlayerCollision(*data['poses']['standing'])
        self.assertEqual(solver.width,struct.unpack('>f',struct.pack('>f',.6))[0])


class PlayerMotionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server=Server(ServerConfig(view_distance=2))
        self.world=self.server.create_instance('world',PlatformGenerator(radius=64));self.server.default_instance=self.world
        self.clock=Clock();self.vitals=VitalsModule(clock=self.clock);self.vitals_handle=self.server.install(self.vitals)
        self.module=PlayerMotionModule(self.vitals);self.handle=self.server.install(self.module)
        self.players=[]

    async def player(self,position=(.5,64.,.5),mode=0):
        conn=Connection(self.server,asyncio.StreamReader(),Writer());conn.set_state(State.PLAY)
        conn.username='Mover';conn.entity_id=self.server.next_entity_id()
        h=conn.play;h.joined=True;h.instance=self.world;h.x,h.y,h.z=position
        h.tracker.update(0,0,2)
        h._confirmed_center=(0,0);h._confirmed_radius=2
        player=h.player;player.game_mode=mode;self.world.players.add(player);self.players.append(player)
        await self.server.events.emit(PlayerJoinEvent(player));return player

    async def move(self,player,position,ground=False):
        await player._handler.on_position(SetPlayerPosition(*position,int(ground)))

    async def ack(self,player):
        for identity in tuple(player._handler._pending_teleports):
            await player._handler.on_confirm_teleport(ConfirmTeleportation(identity))

    async def asyncTearDown(self):
        for player in self.players:
            await player.connection.close()
        await self.server.shutdown()
        self.assertFalse(self.module._states)

    async def test_no_worker_task_or_extra_block_cache_and_removal(self):
        before=set(asyncio.all_tasks());player=await self.player()
        self.assertEqual(before,set(asyncio.all_tasks()));self.assertFalse(hasattr(self.module,'_worker'))
        self.assertFalse(hasattr(self.module._states[player],'__dict__'))
        self.handle.uninstall();self.assertFalse(hasattr(self.server,'_player_motion'))
        self.assertFalse(self.server.events.has(PlayerMotionEvent))

    async def test_walk_and_ground_only_claim_are_validated(self):
        player=await self.player();await self.move(player,(.6,64.,.5),False)
        self.assertEqual(player.position,(.6,64.,.5));self.assertTrue(player.on_ground)
        await player._handler.on_ground_only(SetPlayerOnGround(0));self.assertTrue(player.on_ground)

    async def test_false_air_ground_claim_in_position_and_rotation(self):
        player=await self.player((.5,70.,.5))
        await self.move(player,(.6,70.,.5),True);self.assertFalse(player.on_ground)
        await player._handler.on_rotation(SetPlayerRotation(80.,10.,1));self.assertFalse(player.on_ground)
        await player._handler.on_ground_only(SetPlayerOnGround(1));self.assertFalse(player.on_ground)

    async def test_wall_sweep_corrects_to_last_accepted_position(self):
        player=await self.player()
        for y in range(64,67):self.world.set_block(1,y,0,1)
        await self.move(player,(2.5,64.,.5),True)
        self.assertEqual(player.position,(.5,64.,.5));self.assertEqual(len(player._handler._pending_teleports),1)
        self.assertEqual(self.module.rejections,1)

    async def test_long_displacement_rejected_before_world_reads(self):
        player=await self.player()
        with patch.object(type(self.world),'get_block',side_effect=AssertionError('must not sample')):
            await self.move(player,(100.5,64.,.5))
        self.assertEqual(player.position,(.5,64.,.5))

    async def test_unacknowledged_chunk_is_rejected_before_sampling(self):
        player=await self.player((31.,64.,.5));player._handler._confirmed_radius=1
        with patch.object(type(self.world),'get_block',side_effect=AssertionError('unloaded read')):
            await self.move(player,(33.,64.,.5))
        self.assertEqual(player.position,(31.,64.,.5))

    async def test_rotation_and_ground_are_ignored_until_teleport_ack(self):
        player=await self.player();await player.teleport(.5,70.,.5,30.,10.)
        await player._handler.on_rotation(SetPlayerRotation(90.,0.,1))
        await player._handler.on_ground_only(SetPlayerOnGround(1))
        self.assertEqual(player.rotation,(30.,10.));self.assertFalse(player.on_ground)
        await self.ack(player);await player._handler.on_rotation(SetPlayerRotation(90.,0.,1))
        self.assertEqual(player.rotation,(90.,0.));self.assertFalse(player.on_ground)

    async def test_native_floor_landing_damage_is_applied_once(self):
        player=await self.player((.5,68.9,.5))
        await self.move(player,(.5,67.,.5),True);self.assertEqual(self.vitals.get(player).health,20.)
        await self.move(player,(.5,64.,.5),False)
        self.assertTrue(player.on_ground);self.assertEqual(self.vitals.get(player).health,19.)
        await player._handler.on_ground_only(SetPlayerOnGround(1));self.assertEqual(self.vitals.get(player).health,19.)
        self.assertEqual(self.module.fall_distance(player),0.)

    async def test_three_block_fall_is_safe(self):
        player=await self.player((.5,67.,.5));await self.move(player,(.5,64.,.5))
        self.assertEqual(self.vitals.get(player).health,20.)

    async def test_cancelled_move_correction_does_not_erase_a_fall(self):
        player=await self.player((.5,71.,.5));await self.move(player,(.5,68.,.5))
        self.assertEqual(self.module.fall_distance(player),3.)
        remove=self.server.events.on(PlayerMoveEvent,lambda e:setattr(e,'cancelled',True))
        await self.move(player,(.6,68.,.5));remove();self.assertEqual(self.module.fall_distance(player),3.)
        await self.ack(player);await self.move(player,(.5,64.,.5))
        self.assertEqual(self.vitals.get(player).health,16.)

    async def test_same_position_application_teleport_resets_fall(self):
        player=await self.player((.5,71.,.5));await self.move(player,(.5,68.,.5))
        await player.teleport(*player.position);self.assertEqual(self.module.fall_distance(player),0.)
        await self.ack(player);await self.move(player,(.5,64.,.5));self.assertEqual(self.vitals.get(player).health,19.)

    async def test_damage_hook_teleport_cannot_commit_a_stale_landing(self):
        player=await self.player((.5,70.,.5))
        async def teleport(event):await player.teleport(.5,80.,.5)
        self.server.events.on(PlayerDamageEvent,teleport)
        await self.move(player,(.5,64.,.5));self.assertEqual(self.vitals.get(player).health,20.)
        self.assertEqual(player.position,(.5,80.,.5))

    async def test_damage_cancellation_consumes_landing_without_retry(self):
        player=await self.player((.5,70.,.5))
        remove=self.server.events.on(PlayerDamageEvent,lambda e:setattr(e,'cancelled',True))
        await self.move(player,(.5,64.,.5));remove()
        await player._handler.on_ground_only(SetPlayerOnGround(0));self.assertEqual(self.vitals.get(player).health,20.)

    async def test_water_resets_fall_and_creative_spectator_take_no_landing_damage(self):
        water=self.module._solvers['standing'].data.by_name['water'].default
        self.world.set_block(0,64,0,water)
        player=await self.player((.5,70.,.5));await self.move(player,(.5,64.,.5))
        self.assertEqual(self.module.fall_distance(player),0.);self.assertEqual(self.vitals.get(player).health,20.)
        self.world.set_block(0,64,0,0)
        for mode in (1,3):
            other=await self.player((.5,70.,.5),mode);await self.move(other,(.5,64.,.5))
            self.assertEqual(self.vitals.get(other).health,20.)

    async def test_crouching_passes_a_one_and_half_block_opening(self):
        player=await self.player()
        slab=self.module._solvers['standing'].data.by_name['oak_slab'].state(type='top',waterlogged=False)
        self.world.set_block(1,65,0,slab)
        await self.move(player,(1.5,64.,.5));self.assertEqual(player.position,(.5,64.,.5))
        await self.ack(player)
        self.module.on_input(PacketReceiveEvent(player.connection,PlayerInput(32)))
        await self.move(player,(1.5,64.,.5));self.assertEqual(player.position,(1.5,64.,.5))
        self.assertEqual(self.module._states[player].pose,'crouching')

    async def test_application_teleport_from_move_hook_wins_over_stale_packet(self):
        player=await self.player()
        async def teleport(event):await player.teleport(.5,75.,.5)
        self.server.events.on(PlayerMoveEvent,teleport)
        await self.move(player,(.6,64.,.5));self.assertEqual(player.position,(.5,75.,.5))

    async def test_application_teleport_from_motion_hook_wins_over_stale_packet(self):
        player=await self.player()
        async def teleport(event):await player.teleport(.5,75.,.5)
        self.server.events.on(PlayerMotionEvent,teleport,priority=200)
        await self.move(player,(.6,64.,.5));self.assertEqual(player.position,(.5,75.,.5))

    async def test_provider_remove_closes_child_and_reinstallation_is_clean(self):
        player=await self.player();await self.vitals_handle.aclose()
        self.assertFalse(self.module._active);self.assertFalse(self.module._states)
        self.assertFalse(hasattr(self.server,'_player_motion'))
        module=PlayerMotionModule();handle=self.server.install(module);handle.uninstall()

    async def test_capacity_fails_closed_and_duplicate_setup_does_not_replace_owner(self):
        player=await self.player()
        with self.assertRaises(ValueError):self.server.install(PlayerMotionModule(self.vitals))
        self.assertIs(self.server._player_motion,self.module)
        self.module.max_players=1
        other=await self.player();self.assertTrue(other.connection.closing)
        self.assertEqual(len(self.module._states),1);self.assertIn(player,self.module._states)

    async def test_collision_can_be_installed_without_a_health_provider(self):
        await self.handle.aclose();module=PlayerMotionModule();self.server.install(module)
        player=await self.player((.5,70.,.5));await self.move(player,(.5,64.,.5))
        self.assertTrue(player.on_ground);self.assertEqual(self.vitals.get(player).health,20.)

    async def test_constructor_rejects_unbounded_limits(self):
        for args in ({'max_players':0},{'max_distance':float('nan')},{'max_distance':1000},
                     {'max_cells':999999},{'max_boxes':999999}):
            with self.assertRaises(ValueError):PlayerMotionModule(**args)

    async def test_cancelled_teleport_publication_still_commits_movement_reset(self):
        player=await self.player((.5,72.,.5));await self.move(player,(.5,68.,.5))
        self.assertEqual(self.module.fall_distance(player),4.)
        async def cancel(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(Connection,'send',cancel):
            with self.assertRaises(asyncio.CancelledError):await player.teleport(*player.position)
        self.assertEqual(self.module.fall_distance(player),0.)
        await self.ack(player);await self.move(player,(.5,64.,.5));self.assertEqual(self.vitals.get(player).health,19.)

    async def test_authorized_flight_resets_fall(self):
        player=await self.player((.5,72.,.5));await self.move(player,(.5,68.,.5))
        self.module.on_flight(PlayerFlightEvent(player,True));await self.move(player,(.5,64.,.5))
        self.assertEqual(self.vitals.get(player).health,20.)

    async def test_core_without_motion_module_remains_unrestricted(self):
        self.handle.uninstall();player=await self.player()
        await self.move(player,(100.5,64.,.5),True);self.assertEqual(player.position,(100.5,64.,.5))

    async def test_cancelled_damage_publication_cannot_duplicate_landing(self):
        player=await self.player((.5,70.,.5))
        async def cancel(*args,**kwargs):raise asyncio.CancelledError()
        with patch.object(self.vitals,'_health',cancel):
            with self.assertRaises(asyncio.CancelledError):await self.move(player,(.5,64.,.5))
        self.assertEqual(self.vitals.get(player).health,17.)
        await player._handler.on_ground_only(SetPlayerOnGround(0));self.assertEqual(self.vitals.get(player).health,17.)

    async def test_live_block_edits_are_visible_without_a_retained_collision_cache(self):
        player=await self.player()
        for y in range(64,67):self.world.set_block(1,y,0,1)
        await self.move(player,(2.5,64.,.5));self.assertEqual(player.position,(.5,64.,.5))
        await self.ack(player)
        for y in range(64,67):self.world.set_block(1,y,0,0)
        await self.move(player,(2.5,64.,.5));self.assertEqual(player.position,(2.5,64.,.5))
