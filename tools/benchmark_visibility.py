"""Visibility allocation/wire microbenchmark, not real-player capacity.

Connections use a discard writer; no sockets, client rendering or game modules.
All participants share one ACKed view. No code imports are traced.
"""
import argparse
import asyncio
import gc
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcserver import Server, ServerConfig
from mcserver.connection import Connection
from mcserver.handlers.login import offline_uuid
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.protocol.packets.play import SetPlayerPosition
from mcserver.protocol.state import State


class Writer:
    __slots__ = ('bytes', 'packets')
    def __init__(self): self.bytes = self.packets = 0
    def get_extra_info(self, name): return ('127.0.0.1', 25565)
    def write(self, data): self.bytes += len(data); self.packets += 1
    async def drain(self): pass
    def close(self): pass
    async def wait_closed(self): pass


def current():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def run(count, steps):
    s = Server(ServerConfig(max_players=count, view_distance=8))
    instance = s.create_instance('empty')
    connections = []
    for index in range(count):
        c = Connection(s, asyncio.StreamReader(), Writer()); c.set_state(State.PLAY)
        c.username = f'Bench{index}'; c.uuid = offline_uuid(c.username); c.entity_id = s.next_entity_id()
        h = c.play; h.instance = instance; h.joined = True
        h.x, h.y, h.z, h.on_ground = .5, 64., .5, True
        h.tracker.update(0, 0, 8); h._confirmed_center = (0, 0); h._confirmed_radius = 8
        instance.players.add(h.player); connections.append(c)
    tracemalloc.start()
    baseline = current()
    module = PlayerVisibilityModule(); handle = s.install(module); await module.refresh()
    retained = current() - baseline
    links = sum(len(view.visible) for view in module._players.values())
    tracemalloc.stop()
    for c in connections: c.writer.bytes = c.writer.packets = 0
    samples = []
    tasks_before = len(asyncio.all_tasks())
    for step in range(steps):
        start = time.perf_counter_ns()
        await connections[0].play.on_position(SetPlayerPosition(.51+step*.001, 64., .5, 1))
        samples.append((time.perf_counter_ns()-start)/1e6)
    tasks_after = len(asyncio.all_tasks())
    out = {'python': platform.python_version(), 'participants': count, 'visible_links': links,
           'measurement': 'mock writers; no real sockets, client rendering or gameplay; tracemalloc retained Python allocations, not RSS or player capacity',
           'visibility_retained_bytes': retained, 'moves': steps,
           'mean_move_ms': round(statistics.mean(samples), 3),
           'p95_move_ms': round(sorted(samples)[max(0,int(len(samples)*.95)-1)], 3),
           'wire_packets': sum(c.writer.packets for c in connections),
           'wire_bytes': sum(c.writer.bytes for c in connections),
           'tasks_before': tasks_before, 'tasks_after': tasks_after}
    await handle.aclose()
    for c in connections: await c.play.on_close(); await c.close()
    await s.shutdown()
    print(json.dumps(out, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=20)
    parser.add_argument('--steps', type=int, default=100)
    args = parser.parse_args()
    if not 2 <= args.count <= 1000 or not 1 <= args.steps <= 1000:
        parser.error('count must be 2..1000 and steps 1..1000')
    asyncio.run(run(args.count, args.steps))
