#!/usr/bin/env python3
"""Reproducible Python allocation benchmark; this is not process RAM/player capacity.

python tools/benchmark_memory.py --count 1000 --radius 8
python tools/benchmark_memory.py --project-root /path/to/original --count 1000 --radius 8
Imports happen before tracing. Connections use mock writers and have no real sockets.
"""
import argparse
import asyncio
import gc
import json
from pathlib import Path
import platform
import sys
import tracemalloc

ap = argparse.ArgumentParser()
ap.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
ap.add_argument("--count", type=int, default=1000)
ap.add_argument("--radius", type=int, default=8)
a = ap.parse_args()
if a.count < 1 or a.radius < 0:
    ap.error("count must be positive; radius cannot be negative")
sys.path.insert(0, str(a.project_root.resolve()))
from mcserver.config import ServerConfig
from mcserver.server import Server
from mcserver.connection import Connection
from mcserver.world.chunk_tracker import ChunkTracker


class Writer:
    __slots__ = ()
    def get_extra_info(self, name): return ("127.0.0.1", 25565)


def current():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


async def main():
    tracemalloc.start()
    baseline = current()
    server = Server(ServerConfig(view_distance=8))
    if hasattr(server, "create_instance"):
        from mcserver.world.generator import PlatformGenerator
        server.default_instance = server.create_instance("lobby", PlatformGenerator())
    idle = current()
    connections = [Connection(server, asyncio.StreamReader(), Writer()) for _ in range(a.count)]
    connected = current()
    del connections
    after_connections = current()
    trackers = [ChunkTracker() for _ in range(a.count)]
    for tracker in trackers:
        tracker.update(0, 0, a.radius)
    tracked = current()
    out = {
        "python": platform.python_version(), "measurement": "tracemalloc retained Python allocations; excludes imports and real sockets",
        "count": a.count, "radius": a.radius,
        "server_and_one_instance_bytes": idle-baseline,
        "pending_connections_bytes_total": connected-idle,
        "per_pending_connection_bytes": round((connected-idle)/a.count, 1),
        "tracker_bytes_total": tracked-after_connections,
        "per_tracker_bytes": round((tracked-after_connections)/a.count, 1),
    }
    print(json.dumps(out, indent=2))


asyncio.run(main())
