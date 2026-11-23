from types import SimpleNamespace
import unittest

from mcserver import Server, ServerConfig
from mcserver.handlers.play import PlayHandler
from mcserver.protocol.packets.gameplay import BlockUpdate, SectionBlocksUpdate


class DeferredBlockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server(ServerConfig(pending_block_updates=2))
        self.world = self.server.create_instance('world')
        self.sent = []

        async def send(packet):
            self.sent.append(packet)

        self.conn = SimpleNamespace(cfg=self.server.cfg, server=self.server, send=send)
        self.handler = PlayHandler(self.conn)
        self.handler.instance = self.world
        self.handler.joined = True
        self.handler.tracker.update(0, 0, 2)

    async def test_queue_is_lazy_coalesces_positions_and_refuses_overflow_atomically(self):
        h = self.handler
        self.assertIsNone(h._pending_block_updates)
        self.assertTrue(h.defer_block_updates({(0, 64, 0): 1, (1, 64, 0): 2}))
        self.assertTrue(h.defer_block_updates({(0, 64, 0): 3}))
        self.assertFalse(h.defer_block_updates({(2, 64, 0): 4}))
        self.assertEqual(len(h._pending_block_updates), 2)
        self.world.set_block(0, 64, 0, 5)
        self.world.set_block(1, 64, 0, 6)
        h._chunk_watermark = h.tracker.order_key(0, 0, (0, 0), 2)
        await h._flush_block_updates()
        self.assertIsNone(h._pending_block_updates)
        self.assertIsInstance(self.sent[0], SectionBlocksUpdate)
        self.assertEqual(self.sent[0].records, ((0, 0, 0, 5), (1, 0, 0, 6)))

    async def test_later_packet_reads_latest_state_after_an_earlier_write_yields(self):
        h = self.handler
        first, second = (0, 0, 0), (0, 16, 0)
        self.world.set_block(*first, 1)
        self.world.set_block(*second, 1)
        h.defer_block_updates({first: 1, second: 1})
        h._chunk_watermark = h.tracker.order_key(0, 0, (0, 0), 2)

        async def send(packet):
            self.sent.append(packet)
            if len(self.sent) == 1:
                self.world.set_block(*second, 2)

        self.conn.send = send
        await h._flush_block_updates()
        self.assertEqual([(packet.location, packet.state) for packet in self.sent], [(first, 1), (second, 2)])

    async def test_full_acked_views_never_allocate_and_moved_views_drop_stale_positions(self):
        h = self.handler
        h._confirmed_center, h._confirmed_radius = (0, 0), 2
        self.assertTrue(h.defer_block_updates({(0, 64, 0): 1}))
        self.assertIsNone(h._pending_block_updates)
        h._confirmed_center = None
        h.defer_block_updates({(0, 64, 0): 1})
        h.tracker.update(100, 100, 2)
        h._prune_block_updates()
        self.assertIsNone(h._pending_block_updates)
        h.defer_block_updates({(1600, 64, 1600): 1})
        await h.on_close()
        self.assertIsNone(h._pending_block_updates)

    async def test_pending_limit_configuration_rejects_unbounded_or_noninteger_values(self):
        for value in (0, -1, True, 1.5, 65537):
            with self.assertRaises(ValueError):
                ServerConfig(pending_block_updates=value)
