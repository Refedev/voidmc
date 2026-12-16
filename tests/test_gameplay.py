import asyncio
import json
import math
import struct
import unittest
from pathlib import Path
from unittest.mock import patch
from mcserver import Server, ServerConfig, LandscapeGenerator, BlockPlaceEvent, BlockBreakEvent
from mcserver.modules.creative import CreativeModule
from mcserver.modules.inventory import CreativeInventory
from mcserver.game_data import game_data
from mcserver.protocol.buffer import PacketReader,PacketWriter,ProtocolError,encode_varint
from mcserver.protocol.packets.gameplay import (ItemStack,SetCreativeSlot,ContainerClick,UseItemOn,PlayerDigging,
    BlockAck,BlockUpdate,SelectHotbar,write_position,read_position)
from mcserver.world.blocks import ChunkBlocks
from test_framework import Client
from test_blocks import read_states


class GameplayCodecTests(unittest.TestCase):
    def test_signed_position_roundtrip(self):
        for pos in ((0,0,0),(-33554432,-2048,33554431),(-1,-64,-17),(16,319,16)):
            w=PacketWriter(); write_position(w,pos)
            self.assertEqual(read_position(PacketReader(w.getvalue())),pos)

    def test_untrusted_components_are_length_prefixed_and_canonicalized(self):
        w=PacketWriter().write_short(36).write_varint(4).write_varint(1).write_varint(1).write_varint(1)
        w.write_varint(5).write_byte_array(b'\x08\0\x03abc').write_varint(6)
        r=PacketReader(w.getvalue()); packet=SetCreativeSlot.read(r)
        self.assertEqual(packet.item,ItemStack(1,4)); self.assertEqual(r.remaining(),0)
        with self.assertRaises(ProtocolError): SetCreativeSlot.read(PacketReader(b'\0\x24\x64'))

    def test_block_place_26_1_border_hit_and_sequence(self):
        w=PacketWriter().write_varint(0); write_position(w,(-1,63,2))
        w.write_varint(1).write_float(.5).write_float(1).write_float(.5).write_bool(False).write_bool(True).write_varint(13)
        r=PacketReader(w.getvalue()); p=UseItemOn.read(r)
        self.assertEqual((p.location,p.border_hit,p.sequence),((-1,63,2),True,13)); self.assertEqual(r.remaining(),0)

    def test_bulk_palette_matches_individual_writes(self):
        raw=bytes([i%3 for i in range(4096)])
        c=ChunkBlocks(); c.set_section(0,(0,1,86),raw,fluid_states=(86,))
        for i in range(4096): self.assertEqual(c.get_block(i%16,-64+i//256,(i//16)%16),(0,1,86)[i%3])
        self.assertEqual(c._sections[0].fluids,1365)
        with self.assertRaises(ValueError): c.set_section(0,(0,1),raw)


class InventoryTests(unittest.TestCase):
    def setUp(self): self.i=CreativeInventory(); self.d=game_data()
    def click(self,s,b=0,m=0): return self.i.click(s,b,m,self.d)
    def test_pickup_split_merge_swap_and_drop(self):
        self.i.slots[36]=ItemStack(1,9)
        self.click(36,1); self.assertEqual(self.i.cursor.count,5); self.assertEqual(self.i.slots[36].count,4)
        self.click(37,1); self.assertEqual(self.i.slots[37].count,1); self.assertEqual(self.i.cursor.count,4)
        self.click(36); self.assertIsNone(self.i.cursor); self.assertEqual(self.i.slots[36].count,8)
        self.click(36,0,2); self.assertEqual(self.i.slots[36].count,8)
        self.click(36,1,4); self.assertIsNone(self.i.slots[36])
    def test_shift_move_does_not_duplicate_items(self):
        self.i.slots[36]=ItemStack(1,64); self.i.slots[9]=ItemStack(1,60)
        self.click(36,0,1)
        self.assertIsNone(self.i.slots[36]); self.assertEqual(self.i.slots[9].count,64); self.assertEqual(self.i.slots[10].count,60)
    def test_drag_left_right_middle_and_double_click(self):
        self.i.cursor=ItemStack(1,10)
        self.assertFalse(self.click(-999,0,5)); self.click(9,1,5); self.click(10,1,5); self.click(-999,2,5)
        self.assertEqual((self.i.slots[9].count,self.i.slots[10].count),(5,5)); self.assertIsNone(self.i.cursor)
        self.i.cursor=ItemStack(1,1); self.click(-999,8,5); self.click(11,9,5); self.click(-999,10,5)
        self.assertEqual(self.i.slots[11].count,64); self.assertEqual(self.i.cursor.count,1)
        self.click(9,0,6); self.assertEqual(self.i.cursor.count,64)
    def test_hotbar_offhand_clone(self):
        self.i.slots[9]=ItemStack(1,3)
        self.click(9,40,2); self.assertEqual(self.i.slots[45],ItemStack(1,3))
        self.click(45,2,3); self.assertEqual(self.i.cursor,ItemStack(1,64))


class LandscapeTests(unittest.TestCase):
    def setUp(self):
        self.s=Server(); self.g=LandscapeGenerator(42); self.i=self.s.create_instance('terrain',self.g)
    def test_deterministic_independent_order_and_seed(self):
        first=self.i.chunk(-1,0).section_data
        self.i.chunk(0,0); self.i.invalidate()
        self.assertEqual(self.i.chunk(-1,0).section_data,first)
        other=LandscapeGenerator(43).generate(-1,0,self.i.encoder)
        self.assertNotEqual(first,self.i.encoder.encode_chunk(other))
    def test_ground_layers_fluid_counts_and_spawn(self):
        m=self.g.materials
        for cx,cz in ((0,0),(-3,-2),(2,4)):
            c=self.g.generate(cx,cz,self.i.encoder)
            stone_count = 0
            for z in range(16):
                for x in range(16):
                    y=self.g.height_at(cx*16+x,cz*16+z)
                    self.assertEqual(c.get_block(x,-64,z),m['bedrock'])
                    # Rock pockets, veins and open caves interrupt this layer.
                    state = c.get_block(x,y-8,z)
                    self.assertEqual(state,self.g.get_block(cx*16+x,y-8,cz*16+z,self.i.encoder))
                    stone_count += state == m['stone']
                    if y<self.g.sea_level: self.assertEqual(c.get_block(x,self.g.sea_level,z),m['water'])
            self.assertGreater(stone_count,128)
            # Every encoded section retains both 26.1 shorts, including water.
            encoded=self.i.encoder.encode_chunk(c); decoded=self.i.encoder.decode_chunk(encoded)
            self.assertEqual(sum(s.fluids for s in c._sections.values()),sum(decoded._unknown_fluids.values()))
        self.assertGreater(self.g.spawn()[1],self.g.height_at(0,0))

    def test_dry_spawn_finds_land_without_generating_chunks(self):
        self.assertIsNone(self.g.find_dry_spawn(self.i.encoder, radius=0))
        with patch.object(LandscapeGenerator, 'generate', side_effect=AssertionError('chunk build')):
            spawn = self.g.find_dry_spawn(self.i.encoder)
            self.assertEqual(spawn, self.g.find_dry_spawn(self.i.encoder))
            x, y, z = map(math.floor, spawn)
            self.assertEqual(y, self.g.height_at(x, z) + 1)
            self.assertGreater(y - 1, self.g.sea_level)
            data = game_data()
            self.assertTrue(data.solid(self.i.get_block(x, y - 1, z)))
            for dy in (0, 1):
                state = self.i.get_block(x, y + dy, z)
                self.assertFalse(data.fluid(state))
                self.assertFalse(data.solid(state))
        self.assertNotEqual(spawn[::2], self.g.spawn()[::2])

    def test_tree_crowns_cross_chunk_boundaries(self):
        m=self.g.materials
        # Fixed seed42 fixtures cover both sides of positive/negative chunk
        # boundaries and each crown shape, rather than searching a coastline.
        for tx,tz,base,tree,trunk in ((-47,-157,66,'birch',5),
                                     (158,-158,69,'spruce',6),
                                     (-143,-163,71,'oak',4)):
            with self.subTest(tree=tree):
                self.assertEqual(self.g.height_at(tx,tz),base)
                root=self.g.generate(tx//16,tz//16,self.i.encoder)
                self.assertEqual(root.get_block(tx%16,base+1,tz%16),m[tree+'_log'])
                edge=tx//16*16+(-1 if tx%16==1 else 15)
                for x in (edge,edge+1):
                    native=self.g.generate(x//16,tz//16,self.i.encoder)
                    self.assertEqual(native.get_block(x%16,base+trunk-2,tz%16),m[tree+'_leaves'])
                    self.assertEqual(self.g.get_block(x,base+trunk-2,tz,self.i.encoder),m[tree+'_leaves'])


class CreativeNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from mcserver import PlatformGenerator
        self.s=Server(ServerConfig(host='127.0.0.1',port=0,view_distance=2))
        self.i=self.s.create_instance('lobby',PlatformGenerator(radius=8)); self.s.default_instance=self.i
        self.module=CreativeModule(); self.handle=self.s.install(self.module)
        listener=await self.s.start(); self.port=listener.sockets[0].getsockname()[1]; self.clients=[]
    async def client(self,name):
        c=await Client.open(self.port); self.clients.append(c); await c.configure(name); await c.load(); return c
    async def asyncTearDown(self):
        for c in self.clients: await c.close()
        await self.s.shutdown(); self.assertFalse(self.module.inventories)
    async def recv(self,c,name):
        from mcserver.protocol.packet_ids import PACKET_NAMES
        while True:
            pid,r=await asyncio.wait_for(c.recv(),3)
            if PACKET_NAMES['play']['clientbound'].get(pid)==name: return r
    def body(self,pos):
        w=PacketWriter(); write_position(w,pos); return w
    async def dig(self,c,pos,sequence=1):
        w=PacketWriter().write_varint(0); write_position(w,pos)
        w.write_byte(1).write_varint(sequence)
        await c.send(PlayerDigging.ID,w.getvalue())
    async def place(self,c,pos,sequence=2):
        w=PacketWriter().write_varint(0); write_position(w,pos)
        w.write_varint(1).write_float(.5).write_float(1).write_float(.5).write_bool(False).write_bool(False).write_varint(sequence)
        await c.send(UseItemOn.ID,w.getvalue())
    async def test_creative_break_place_ack_and_two_player_update(self):
        a=await self.client('Builder'); b=await self.client('Viewer')
        await self.dig(a,(2,63,0),7)
        r=await self.recv(a,'block_change'); self.assertEqual((read_position(r),r.read_varint()),((2,63,0),0))
        self.assertEqual((await self.recv(a,'acknowledge_player_digging')).read_varint(),7)
        r=await self.recv(b,'block_change'); self.assertEqual((read_position(r),r.read_varint()),((2,63,0),0))
        self.assertEqual(self.i.get_block(2,63,0),0)
        await self.place(a,(2,62,0),8)  # adjacent into removed block; air at clicked pos is replaceable
        await self.recv(a,'block_change'); await self.recv(a,'acknowledge_player_digging')
        self.assertEqual(self.i.get_block(2,62,0),1)
    async def test_cancel_and_reach_correction(self):
        a=await self.client('Protected')
        self.s.events.on(BlockBreakEvent,lambda e:setattr(e,'cancelled',True))
        await self.dig(a,(2,63,0),3)
        r=await self.recv(a,'block_change'); read_position(r); self.assertEqual(r.read_varint(),1)
        await self.recv(a,'acknowledge_player_digging'); self.assertEqual(self.i.get_block(2,63,0),1)
        await self.dig(a,(1000000,63,0),4)
        self.assertEqual((await self.recv(a,'acknowledge_player_digging')).read_varint(),4)
        self.assertEqual(self.i.modified_chunk_count,0)
    async def test_creative_slot_select_and_placement(self):
        a=await self.client('Items')
        dirt=self.module.data.items['dirt']
        w=PacketWriter().write_short(37).write_varint(12).write_varint(dirt).write_varint(0).write_varint(0)
        await a.send(SetCreativeSlot.ID,w.getvalue()); await self.recv(a,'set_slot')
        await a.send(SelectHotbar.ID,PacketWriter().write_short(1).getvalue())
        await self.place(a,(2,63,0),11)
        r=await self.recv(a,'block_change'); self.assertEqual(read_position(r),(2,64,0)); self.assertEqual(r.read_varint(),self.module.data.materials['dirt'])
        await self.recv(a,'acknowledge_player_digging')
        self.assertEqual(self.i.get_block(2,64,0),self.module.data.materials['dirt'])
    async def test_player_body_collision_and_module_uninstall(self):
        a=await self.client('Self')
        await self.place(a,(0,63,0),12)
        await self.recv(a,'block_change'); await self.recv(a,'acknowledge_player_digging')
        self.assertEqual(self.i.get_block(0,64,0),0)
        self.handle.uninstall(); self.assertFalse(self.module.inventories)
