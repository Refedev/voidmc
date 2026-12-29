"""Vehicle geometry, passenger packets, storage and ACK visibility at End gateways."""
import asyncio
import unittest

from mcserver import CommandEvent, EndGenerator, PlatformGenerator, Server, ServerConfig
from mcserver.events import BlocksChangedEvent, InventoryPacketEvent
from mcserver.interaction_data import interaction_data
from mcserver.modules.end_gateways import EndGatewayModule
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vehicles import VehiclesModule, _BOAT_TYPES, _BOAT_SIZE, _MINECART_SIZE
from mcserver.protocol.buffer import PacketReader, PacketWriter
from mcserver.protocol.packets.gameplay import ItemStack, UseItemOn
from mcserver.protocol.packets.protocol_extra import ClientboundVehicleMove, EntityTeleport, ServerboundVehicleMove, SetPassengers
from test_end_gateways import NATIVE, native_packet
from test_visibility import RecordingClient
from test_vitals import Clock


A, B = (3,75,5), (100,75,6)


def body(packet):
    reader = PacketReader(bytes.fromhex(native_packet(packet)))
    reader.read_varint()
    return reader.read_rest()


class GatewayVehicles(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.server = Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2,chunk_batch_size=8))
        self.addAsyncCleanup(self.server.shutdown)
        self.world = self.server.create_instance('end', PlatformGenerator(radius=160),
            dimension='minecraft:the_end', biome='minecraft:the_end', spawn=(3.5,75.,3.5), game_mode=1)
        self.server.default_instance = self.world
        self.inventory = PlayerInventoryModule(creative_starter=False)
        self.gates = EndGatewayModule(clock=self.clock)
        self.vehicles = VehiclesModule(self.inventory, auto_tick=False, clock=self.clock)
        for module in (self.inventory,self.gates,self.vehicles):
            self.server.install(module)
        self.server.events.on(CommandEvent, lambda event: event.player.send_message('barrier'))
        self.port = None
        self.assertTrue(await self.gates.open_pair(self.world,A,B))

    async def client(self,name):
        if self.port is None:
            self.port = (await self.server.start()).sockets[0].getsockname()[1]
        c = await RecordingClient.open(self.port)
        self.addAsyncCleanup(c.close)
        await c.configure(name)
        await self.load(c)
        return c, next(p for p in self.world.players if p.username==name)

    async def load(self,c):
        await c.load(sections=self.world.encoder.section_count)
        await c.barrier()

    async def steer(self,c):
        w = PacketWriter().write_double(3.5).write_double(75.).write_double(5.5)
        await c.send(ServerboundVehicleMove.ID,w.write_float(90.).write_float(12.).write_bool(False).getvalue())

    async def test_all_supported_vehicle_ids_dimensions_and_empty_cooldowns(self):
        expected = NATIVE['vehicles']
        self.assertEqual(set(expected)-set(_BOAT_TYPES), {'command_block_minecart','spawner_minecart'})
        for name, type_id in _BOAT_TYPES.items():
            with self.subTest(kind=name):
                size = _MINECART_SIZE if name.endswith('minecart') else _BOAT_SIZE
                self.assertEqual([type_id,*size], expected[name])
                v = await self.vehicles.spawn_vehicle(self.world,name,(3.5,75.,5.5),yaw=135.)
                self.assertGreater(v.x,90.)
                self.assertEqual((v.y,v.yaw),(64.,135.))
                self.assertEqual(self.gates._cooldowns[v.entity_id],self.clock()+.5)
                await self.vehicles.destroy_vehicle(v,drop_item=False)
                self.assertNotIn(v.entity_id,self.gates._cooldowns)
                self.clock.advance(2.)
        self.assertFalse(self.gates._pending)

    async def test_moving_unoccupied_boat_and_cart_keep_inventory(self):
        for kind, count in (('oak_chest_boat',27),('chest_minecart',27),('hopper_minecart',5)):
            with self.subTest(kind=kind):
                v = await self.vehicles.spawn_vehicle(self.world,kind,(3.5,75.,4.3))
                v.storage[-1] = ItemStack(1, 17)
                storage, identity = v.storage, v.uuid
                v.vz = .45
                await self.vehicles.step()
                self.assertGreater(v.x,90.)
                self.assertEqual(v.y,64.)
                self.assertGreater(v.vz,0.)
                self.assertIs(self.vehicles._vehicles[v.entity_id],v)
                self.assertEqual(v.uuid,identity)
                self.assertIs(v.storage,storage)
                self.assertEqual(len(storage),count)
                self.assertEqual(storage[-1],ItemStack(1,17))
                await self.vehicles.destroy_vehicle(v,drop_item=False)
                self.clock.advance(2.)

    async def test_tcp_two_seat_boat_source_removal_destination_and_passenger_packets(self):
        boat = await self.vehicles.spawn_vehicle(self.world,'oak_boat',(3.5,75.,3.5))
        c, driver = await self.client('Driver')
        d, passenger = await self.client('Passenger')
        source, old = await self.client('Source')
        target, new = await self.client('Target')
        await new.teleport(100.5,64.,6.5)
        await self.load(target)
        self.assertNotIn(new,boat.viewers)
        for rider in (driver,passenger):
            self.assertTrue(await self.vehicles.mount_vehicle(rider, boat))
        self.assertFalse(await self.vehicles.mount_vehicle(old, boat))
        for client in (c,d,source,target):
            await client.barrier()
        starts = [len(client.packets) for client in (c,d,source,target)]
        await self.steer(c)
        for client, rider, start in zip((c,d),(driver,passenger),starts):
            await self.load(client)
            self.assertEqual(rider.position,boat.position)
            self.assertGreater(boat.x,90.)
            self.assertEqual(self.vehicles._riders[rider],('vehicle',boat))
            packet = (EntityTeleport(boat.entity_id,*boat.position,flags=0x1f8) if rider is driver else
                      EntityTeleport(boat.entity_id,*boat.position,90.,12.,False,0.,0.,2.))
            self.assertIn(('entity_teleport',body(packet)),client.packets[start:])
            self.assertIn(('set_passengers',body(SetPassengers(boat.entity_id,
                          (driver.entity_id,passenger.entity_id)))),client.packets[start:])
        await source.barrier()
        await target.barrier()
        self.assertEqual(boat.viewers,{driver,passenger,new})
        changes = [name for name,_ in source.packets[starts[2]:]]
        self.assertEqual(changes.count('entity_destroy'),1)
        self.assertNotIn('sync_entity_position',changes)
        spawns = [msg for n,msg in target.packets[starts[3]:] if n=='spawn_entity']
        self.assertEqual(len(spawns),1)
        r = PacketReader(spawns[0])
        self.assertEqual((r.read_varint(),r.read_bytes(16)),(boat.entity_id,boat.uuid.bytes))
        self.assertEqual(r.read_varint(),NATIVE['vehicles']['oak_boat'][0])
        self.assertEqual(tuple(r.read_double() for _ in range(3)),boat.position)
        self.assertEqual(boat.velocity,(0.,0.,2.))

    async def test_tcp_rail_cart_passenger_receives_absolute_state(self):
        rail = interaction_data().by_name['rail'].default
        self.world.set_block(3,75,4,rail)
        cart = await self.vehicles.spawn_vehicle(self.world,'minecart',(3.5,75.0625,4.4),yaw=34.)
        c, rider = await self.client('Rider')
        self.assertTrue(await self.vehicles.mount_vehicle(rider,cart))
        start = len(c.packets)
        cart.vz = .4
        await self.vehicles.step()
        await self.load(c)
        self.assertGreater(cart.x,90.)
        self.assertAlmostEqual(cart.vz,.384)
        self.assertEqual(rider.position,cart.position)
        packet = EntityTeleport(cart.entity_id,*cart.position,*cart.rotation,False,*cart.velocity)
        self.assertIn(('entity_teleport',body(packet)),c.packets[start:])
        self.assertEqual(cart.passengers,[rider])

    async def test_tcp_chest_boat_one_seat_and_remote_menu_closure(self):
        boat = await self.vehicles.spawn_vehicle(self.world,'bamboo_chest_raft',(3.5,75.,3.5))
        c, driver = await self.client('Driver')
        d, viewer = await self.client('Viewer')
        self.assertTrue(await self.vehicles.mount_vehicle(driver,boat))
        self.assertFalse(await self.vehicles.mount_vehicle(viewer,boat))
        boat.storage[0] = ItemStack(1,9)
        self.assertTrue(await self.vehicles.open_vehicle_storage(viewer,boat))
        await d.barrier()
        self.assertIsNotNone(self.inventory.menu_token(viewer))
        start = len(d.packets)
        await self.steer(c)
        await self.load(c)
        await d.barrier()
        self.assertIn('close_window',[n for n,_ in d.packets[start:]])
        self.assertIsNone(self.inventory.menu_token(viewer))
        self.assertFalse(await self.vehicles.open_vehicle_storage(viewer,boat))
        self.assertEqual(boat.storage[0],ItemStack(1,9))
        self.assertEqual(boat.passengers,[driver])

    async def test_tcp_block_hoppers_transfer_to_and_from_shared_cart_storage(self):
        from mcserver.modules.hoppers import HopperModule
        from test_containers import contents
        w, v = self.world,self.vehicles
        hoppers = HopperModule(self.inventory,auto_tick=False,clock=self.clock)
        self.server.install(hoppers)
        block = interaction_data().by_name['hopper']
        w.set_block(3,74,3,block.state(facing='down',enabled=True))
        below = hoppers.create(w,(3,74,3))
        cart = await v.spawn_vehicle(w,'chest_minecart',(3.5,75.,3.5))
        cart.storage[0] = ItemStack(1,2)
        c, player = await self.client('Viewer')
        self.assertTrue(await v.open_vehicle_storage(player,cart))
        await c.barrier()
        start = len(c.packets)
        self.clock.advance(.06)
        await hoppers.tick()
        self.assertIsNone(hoppers.queue.error)
        self.assertEqual(below._slots[0],ItemStack(1))
        self.assertEqual(cart.storage[0],ItemStack(1))
        msg = contents(await c.until('window_items',start=start))
        self.assertEqual(msg[2][0],ItemStack(1))
        self.assertGreater(msg[1],0)
        w.set_block(3,74,3,block.state(facing='down',enabled=False))
        w.set_block(2,75,3,block.state(facing='east',enabled=True))
        side = hoppers.create(w,(2,75,3))
        side._apply_slots(((0,ItemStack(1,2)),))
        self.clock.advance(.06)
        await hoppers.tick()
        self.assertIsNone(hoppers.queue.error)
        self.assertEqual(side._slots[0],ItemStack(1))
        self.assertEqual(cart.storage[0],ItemStack(1,2))

    async def test_two_viewers_offhand_swap_and_stale_click_correction(self):
        from mcserver.protocol.packets.gameplay import ContainerClick
        from test_containers import contents
        v = self.vehicles
        cart = await v.spawn_vehicle(self.world,'chest_minecart',(3.5,75.,3.5))
        cart.storage[0] = ItemStack(1,5)
        c, alice = await self.client('Alice')
        d, bob = await self.client('Bob')
        for client, player in ((c,alice),(d,bob)):
            self.assertTrue(await v.open_vehicle_storage(player,cart))
            await client.barrier()
        first, second = v._storage_sessions[alice], v._storage_sessions[bob]
        before = len(d.packets)
        old_state = second.state
        async def click(client, window, state, button, mode):
            w = PacketWriter().write_varint(window).write_varint(state).write_short(0).write_byte(button)
            await client.send(ContainerClick.ID,w.write_varint(mode).write_varint(0).write_bool(False).getvalue())
            await client.barrier()
        await click(c, first.window, first.state, 40, 2)
        self.assertEqual(self.inventory.inventories[alice].slots[45], ItemStack(1,5))
        self.assertIsNone(cart.storage[0])
        _, current, slots, _ = contents(await d.until('window_items',start=before))
        self.assertEqual(len(slots),63)
        self.assertIsNone(slots[0])
        self.assertNotEqual(old_state,current)
        await click(c, first.window, first.state, 40, 2)
        self.assertEqual(cart.storage[0], ItemStack(1,5))
        await click(d, second.window, old_state, 0, 0)
        self.assertIsNone(self.inventory.inventories[bob].cursor)
        self.assertEqual(cart.storage[0], ItemStack(1,5))
        # No item provider can reserve the throw. The stack stays in the cart.
        await click(c, first.window, first.state, 1, 4)
        self.assertEqual(cart.storage[0], ItemStack(1,5))

    async def test_hopper_cart_lands_over_block_hopper_and_unloads(self):
        from mcserver.modules.hoppers import HopperModule
        hoppers = HopperModule(self.inventory,auto_tick=False,clock=self.clock)
        self.server.install(hoppers)
        w = self.world
        # A raised block supplies the unique highest landing next to the target.
        state = interaction_data().by_name['hopper'].state(facing='down',enabled=True)
        w.set_block(98,66,6,state)
        below = hoppers.create(w,(98,66,6))
        client, player = await self.client('Target')
        await player.teleport(100.5,68.,6.5)
        await self.load(client)
        self.clock.advance(.06)
        await hoppers.tick()
        self.assertFalse(hoppers.queue.pending)
        cart = await self.vehicles.spawn_vehicle(w,'hopper_minecart',(3.5,75.,4.3))
        cart.storage[0] = ItemStack(1,3)
        cart.vz = .45
        await self.vehicles.step()
        self.assertEqual(cart.position,(98.5,67.,6.5))
        self.assertTrue(hoppers.queue.pending)
        self.clock.advance(.06)
        await hoppers.tick()
        self.assertIsNone(hoppers.queue.error)
        self.assertEqual(below._slots[0],ItemStack(1))
        self.assertEqual(cart.storage[0],ItemStack(1,2))

    async def wait_for_rest(self):
        worker = self.vehicles._worker
        self.assertIsNotNone(worker)
        await asyncio.wait_for(asyncio.shield(worker), 2.)
        self.assertIsNone(self.vehicles._worker)
        self.assertFalse(self.vehicles._awake)

    async def test_parked_fleet_wakes_only_for_changed_support_and_cleans_up(self):
        v, w = self.vehicles, self.world
        v.auto_tick = True
        fleet = [await v.spawn_vehicle(w, 'minecart' if i%2 else 'oak_boat',
                                       (i+.5,64.,-1.5)) for i in range(100)]
        await self.wait_for_rest()
        self.assertEqual(sum(map(len,v._parked.values())),100)
        self.assertTrue(all(obj.parked_at is not None for obj in fleet))
        w.set_block(150,63,-2,0)
        self.assertIsNone(v._worker)
        w.set_block(0,62,-2,1)
        w.set_block(0,63,-2,0)
        self.assertEqual(list(v._awake.values()),[fleet[0]])
        await self.wait_for_rest()
        self.assertEqual(fleet[0].y,63.)
        self.assertTrue(all(m.y==64. for m in fleet[1:]))
        w.reset_blocks(0,-1)
        self.assertEqual(len(v._awake),16)
        await self.wait_for_rest()
        self.assertEqual(fleet[0].y,64.)
        for obj in fleet:
            await v.destroy_vehicle(obj,drop_item=False)
        self.assertFalse(v._parked)
        self.assertIsNone(v._unwatch_blocks)

    async def test_boat_and_cart_stop_on_lower_slab(self):
        block = interaction_data().by_name['stone_slab']
        slab = block.state(type='bottom',waterlogged=False)
        for index,kind in enumerate(('birch_boat','minecart')):
            x = -10-index
            self.world.set_block(x,64,0,slab)
            obj = await self.vehicles.spawn_vehicle(self.world,kind,(x+.5,64.8,.5))
            obj.vy = -.75
            await self.vehicles.step()
            await self.vehicles.step()
            self.assertEqual(obj.y,64.5)
            self.assertEqual(obj.vy,0.)

    async def test_powered_rail_wakes_parked_cart(self):
        v, w = self.vehicles, self.world
        v.auto_tick = True
        block = interaction_data().by_name['powered_rail']
        props = block.properties(block.default)
        props['powered'] = False
        w.set_block(15,64,-2,block.state(**props))
        cart = await v.spawn_vehicle(w,'minecart',(15.5,64.0625,-1.5))
        await self.wait_for_rest()
        props['powered'] = True
        w.set_block(15,64,-2,block.state(**props))
        self.assertIn(cart.entity_id, v._awake)
        await asyncio.sleep(0)
        self.assertGreater(abs(cart.vz)+abs(cart.vx),0.)
        self.assertIsNone(cart.parked_at)
        await v.destroy_vehicle(cart,drop_item=False)
        self.assertFalse(v._awake)

    async def test_parked_hopper_wakes_for_local_item_only_without_duplicating_busy_stack(self):
        from mcserver.modules.items import ItemEntitiesModule
        v, w = self.vehicles, self.world
        items = ItemEntitiesModule(self.inventory,clock=self.clock,auto_tick=False,physics=False)
        self.server.install(items)
        v.items = items
        v.auto_tick = True
        cart = await v.spawn_vehicle(w,'hopper_minecart',(15.8,64.,-1.5))
        await self.wait_for_rest()
        await items.spawn(w,ItemStack(1,3),(52.,64.,-1.5))
        self.assertIsNone(v._worker)
        drop = await items.spawn(w,ItemStack(1,7),(16.2,64.,-1.5))
        drop.picking = True
        await self.wait_for_rest()
        self.assertTrue(drop.alive)
        self.assertTrue(all(s is None for s in cart.storage))
        drop.picking = False
        await items.teleport(drop,(16.1,64.,-1.5))
        await self.wait_for_rest()
        self.assertFalse(drop.alive)
        self.assertEqual(cart.storage[0],ItemStack(1,7))
        self.assertEqual(len(items.items),1)
        await v.destroy_vehicle(cart, drop_item=False)
        self.assertFalse(hasattr(items,'_cart_contact'))
        self.assertIsNone(v._unwatch_blocks)

    async def test_driver_input_moves_boat_without_idle_worker(self):
        v = self.vehicles
        v.auto_tick = True
        # Start on a dock. An eleven-block ascent here would cross the bedrock frame.
        self.world.set_block(3,74,3,interaction_data().by_name['stone'].default)
        boat = await v.spawn_vehicle(self.world,'oak_boat',(3.5,75.,3.5))
        await self.wait_for_rest()
        c, rider = await self.client('Driver')
        self.assertTrue(await v.mount_vehicle(rider,boat))
        self.assertIsNone(v._worker)
        self.assertFalse(v._parked)
        await self.steer(c)
        await self.load(c)
        self.assertGreater(boat.x,90.)
        self.assertIsNone(v._worker)
        self.assertTrue(await v.dismount(rider))
        self.assertIsNotNone(v._worker)
        await v.destroy_vehicle(boat,drop_item=False)
        self.assertFalse(v._awake)

    async def test_tcp_driver_cannot_cross_solid_wall_or_move_passenger(self):
        boat = await self.vehicles.spawn_vehicle(self.world,'oak_boat',(3.5,75.,3.5))
        c, rider = await self.client('Helm')
        self.assertTrue(await self.vehicles.mount_vehicle(rider, boat))
        self.world.set_block(5,75,3,interaction_data().by_name['stone'].default)
        before = boat.position, boat.velocity, boat.rotation, rider.position
        start = len(c.packets)
        w = PacketWriter().write_double(7.5).write_double(75.).write_double(3.5)
        await c.send(ServerboundVehicleMove.ID,w.write_float(90.).write_float(0.).write_bool(False).getvalue())
        await c.barrier()
        self.assertEqual((boat.position, boat.velocity, boat.rotation, rider.position), before)
        correction = ClientboundVehicleMove(*boat.position, *boat.rotation)
        self.assertIn(('vehicle_move', body(correction)), c.packets[start:])

    async def test_survival_placement_at_capacity_preserves_stack(self):
        c, player = await self.client('Builder')
        await player.set_game_mode(0)
        inv = self.inventory.inventories[player]
        pos = (3,75,3)
        self.world.set_block(*pos, interaction_data().by_name['rail'].default)
        stack = ItemStack(self.inventory.data.item_id('minecart'), 1)
        inv.slots[36+inv.selected] = stack
        pkt = UseItemOn(0,pos,1,(.5,.5,.5),False,False,1)
        self.vehicles.max_vehicles = 1
        parked = await self.vehicles.spawn_vehicle(self.world, 'minecart', (1.5,64.,1.5))
        event = InventoryPacketEvent(player,inv,pkt)
        await self.vehicles.on_inventory_packet(event)
        self.assertTrue(event.handled)
        self.assertIs(inv.slots[36+inv.selected], stack)
        self.assertEqual(list(self.vehicles._vehicles.values()), [parked])
        await self.vehicles.destroy_vehicle(parked,drop_item=False)
        await self.vehicles.on_inventory_packet(InventoryPacketEvent(player,inv,pkt))
        await c.barrier()
        self.assertIsNone(inv.slots[36+inv.selected])
        self.assertEqual(len(self.vehicles._vehicles), 1)

    async def test_removed_while_creating_outer_gate_does_not_reappear(self):
        w = self.server.create_instance('islands', EndGenerator(42), dimension='minecraft:the_end',
                                      biome='minecraft:the_end')
        x,y,z = await self.gates.spawn_next(w)
        async def remove(event):
            v, = self.vehicles._vehicles.values()
            await self.vehicles.destroy_vehicle(v,drop_item=False)
        self.server.events.on(BlocksChangedEvent,remove)
        v = await self.vehicles.spawn_vehicle(w,'minecart',(x+.5,float(y),z+.5))
        self.assertIsNone(v)
        self.assertFalse(self.vehicles._vehicles)
        self.assertFalse(self.gates._pending)
        self.assertFalse(self.gates._cooldowns)
