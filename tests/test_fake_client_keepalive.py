import socket
import struct
import unittest
from unittest.mock import patch
import zlib

from mcserver.protocol.buffer import encode_varint
from mcserver.protocol.packets.play import KeepAlive, KeepAliveResponse
from tools.fake_client import Client


class FakeClientKeepaliveTests(unittest.TestCase):
    def test_play_replies_in_any_read_phase_preserving_body_and_compression(self):
        for threshold in (-1, 0):
            for keepalive_id in (-7, 1234567):
                with self.subTest(threshold=threshold, keepalive=keepalive_id):
                    left, right = socket.socketpair()
                    with left, right:
                        left.settimeout(1)
                        right.settimeout(1)
                        with patch('tools.fake_client.socket.create_connection', side_effect=(left, right)):
                            client, peer = Client('unused', 0), Client('unused', 0)
                        client.threshold = peer.threshold = threshold
                        raw = encode_varint(KeepAlive.ID) + struct.pack('>q', keepalive_id)
                        payload = raw if threshold < 0 else encode_varint(len(raw)) + zlib.compress(raw)
                        frame = encode_varint(len(payload)) + payload
                        right.sendall(frame)
                        packet_id, body = client.recv()
                        self.assertEqual((packet_id, body.read_long()), (KeepAlive.ID, keepalive_id))
                        self.assertEqual(client.keepalives, 0)  # Outside PLAY, do not interpret IDs.
                        client.play_state = True
                        right.sendall(frame)
                        packet_id, body = client.recv()
                        self.assertEqual((packet_id, body.read_long()), (KeepAlive.ID, keepalive_id))
                        self.assertEqual((client.keepalives, client.last_keepalive), (1, keepalive_id))
                        packet_id, reply = peer.recv()
                        self.assertEqual((packet_id, reply.read_long()), (KeepAliveResponse.ID, keepalive_id))
                        self.assertEqual(reply.remaining(), 0)
