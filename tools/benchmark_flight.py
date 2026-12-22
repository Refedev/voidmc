"""Exercise the demo over loopback TCP, including lighting, framing, ACKs and view events."""
import argparse
import asyncio
import json
import math
from pathlib import Path
import struct
import sys
from time import perf_counter as now
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    # Subinterpreters inherit the startup search path.
    import subprocess
    raise SystemExit(subprocess.call([sys.executable, "-B", "-m", "tools.benchmark_flight",
                                      *sys.argv[1:]], cwd=ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_framework import Client
from mcserver import Server
from mcserver.__main__ import _resolve_app_config
from mcserver.connection import Connection
from mcserver.handlers.play import PlayHandler
from mcserver.presets import install_vanilla_preset
from mcserver.protocol.buffer import encode_varint
from mcserver.protocol.packet_ids import PACKET_NAMES
from mcserver.protocol.packets.play import (ConfirmTeleportation, PlayerLoaded, SetPlayerPosition,
    KeepAliveResponse, ChunkBatchFinished)


async def run(args):
    config = _resolve_app_config(["--host", "127.0.0.1", "--gamemode", str(args.mode),
        "--view-distance", str(args.radius), "--batch-size", str(args.batch),
        "--chunk-workers", str(args.workers)])
    config.server.port = 0
    server = Server(config.server)
    runtime = install_vanilla_preset(server, world=config.world, gameplay=config.gameplay,
                                     permissions=config.permissions, build_demo_portals=False)
    await runtime.prepare()
    listener = await server.start()
    client = await Client.open(listener.sockets[0].getsockname()[1])
    sends, views, stalls, arrivals, ack = [], [], [], [], []
    original_send, original_notify = Connection.send_packets, PlayHandler._notify_view
    written = None

    async def send(conn, packets, *, on_written=None):
        nonlocal written
        if on_written is None or not isinstance(packets[-1], ChunkBatchFinished):
            return await original_send(conn, packets, on_written=on_written)
        start = now()
        def ready():
            nonlocal written
            written = now()
            sends.append(written - start)
            on_written()
        await original_send(conn, packets, on_written=ready)

    async def notify(handler, confirmed=()):
        start = now()
        if confirmed and written is not None:
            ack.append(start - written)
        await original_notify(handler, confirmed)
        views.append(now() - start)

    async def monitor():
        while True:
            t = now()
            await asyncio.sleep(.02)
            stalls.append(now() - t - .02)

    delivered = set()
    samples = []
    nearby = []
    coverage = []
    pending = []
    radius = min(args.radius, 16)
    duplicates = 0
    settled = None

    def target_at(tick):
        along = args.speed * tick / 20
        half = args.speed * args.seconds / 2
        if tick > args.seconds * 10:
            if args.route == "return":
                return x + 2 * half - along, z
            if args.route == "corner":
                return x + half, z + along - half
        return x + along, z

    async def move():
        for tick in range(1, args.seconds * 20 + 1):
            await asyncio.sleep(max(0, start + (tick - 1) / 20 - now()))
            tx, tz = target_at(tick)
            cx, cz = math.floor(tx) >> 4, math.floor(tz) >> 4
            samples.append((cx, cz) in delivered)
            nearby.append(all((cx + dx, cz + dz) in delivered
                              for dx in (-1, 0, 1) for dz in (-1, 0, 1)))
            coverage.append(sum(abs(px - cx) <= radius and abs(pz - cz) <= radius
                                for px, pz in delivered) / (2 * radius + 1)**2)
            await client.send(SetPlayerPosition.ID, struct.pack(">dddB", tx, y, tz, 0))

    moving = None
    watcher = asyncio.create_task(monitor())
    start = login = now()
    count = warm = 0
    error = None
    try:
        with patch.object(Connection, "send_packets", send), patch.object(PlayHandler, "_notify_view", notify):
            await client.configure("Flight", view_distance=16)
            while True:
                remaining = (login + 60 if moving is None else start + args.seconds + args.settle) - now()
                if remaining <= 0:
                    break
                if args.settle and moving is not None and moving.done() and not pending:
                    tx, tz = target_at(args.seconds * 20)
                    cx, cz = math.floor(tx) >> 4, math.floor(tz) >> 4
                    if (len(delivered) == (2 * radius + 1)**2
                            and all(abs(px - cx) <= radius and abs(pz - cz) <= radius
                                    for px, pz in delivered)):
                        settled = max(0., now() - start - args.seconds)
                        break
                try:
                    packet, reader = await asyncio.wait_for(client.recv(), min(10, remaining))
                except TimeoutError:
                    if moving is None or remaining > 10:
                        error = "receive timeout"
                    break
                except (asyncio.IncompleteReadError, ConnectionError) as exc:
                    error = type(exc).__name__
                    break
                name = PACKET_NAMES["play"]["clientbound"].get(packet)
                if name == "position":
                    await client.send(ConfirmTeleportation.ID, encode_varint(reader.read_varint()))
                    if moving is None:
                        x, y, z = reader.read_double(), reader.read_double(), reader.read_double()
                elif name == "keep_alive":
                    await client.send(KeepAliveResponse.ID, reader.read_rest())
                elif name == "map_chunk":
                    pos = reader.read_int(), reader.read_int()
                    if pos in delivered or pos in pending:
                        duplicates += 1
                    pending.append(pos)
                elif name == "unload_chunk":
                    cz, cx = reader.read_int(), reader.read_int()
                    delivered.discard((cx, cz))
                elif packet == ChunkBatchFinished.ID:
                    n = reader.read_varint()
                    if n != len(pending):
                        raise ValueError("inconsistent batch length")
                    delivered.update(pending)
                    pending.clear()
                    if args.ack_ms:
                        await asyncio.sleep(args.ack_ms / 1000)
                    await client.ack()
                    if moving is None:
                        warm += n
                        if warm >= args.warm:
                            await client.send(PlayerLoaded.ID)
                            start = now()
                            moving = asyncio.create_task(move())
                    elif not args.settle or now() - start <= args.seconds:
                        count += n
                        arrivals.append(now() - start)
                elif name == "kick_disconnect":
                    error = "disconnect"
                    break
    finally:
        elapsed = now() - start
        if moving is not None and args.settle:
            elapsed = min(elapsed, args.seconds)
        player = next(iter(runtime.lobby.players), None)
        if moving is not None and moving.done() and not moving.cancelled() and moving.exception():
            error = type(moving.exception()).__name__
        if player is None and error is None:
            error = "session ended"
        if error is None and args.settle and settled is None:
            error = "final view incomplete"
        if error is None and duplicates:
            error = "duplicate chunk before unload"
        def ms(seconds):
            return round(1000 * seconds, 2)
        print(json.dumps(dict(mode=args.mode, speed=args.speed, radius=args.radius, ack_ms=args.ack_ms,
            workers=server.workers.layout.chunk_workers, warm=warm,
            warm_ms=ms(start - login), flight_s=round(elapsed, 2), chunks=count,
            center_received_pct=round(100 * sum(samples) / max(1, len(samples)), 1),
            complete_3x3_pct=round(100 * sum(nearby) / max(1, len(nearby)), 1),
            mean_view_pct=round(100 * sum(coverage) / max(1, len(coverage)), 1),
            chunks_s=round(count / elapsed, 2), prepared=server.workers.chunks_offloaded,
            max_gap_ms=ms(max((b-a for a,b in zip([0]+arrivals, arrivals+[elapsed])), default=0)),
            mean_frame_write_ms=ms(sum(sends)/max(1,len(sends))),
            mean_ack_flush_ms=ms(sum(ack)/max(1,len(ack))),
            max_view_ms=ms(max(views, default=0)), max_loop_delay_ms=ms(max(stalls, default=0)),
            route=args.route, duplicates=duplicates, settled_ms=None if settled is None else ms(settled),
            distance=round(math.hypot(player.position[0]-x, player.position[2]-z), 2)
            if player and moving else None, error=error)), flush=True)
        tasks = [watcher] + ([moving] if moving else [])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await client.close()
        finally:
            await server.shutdown()
    return int(error is not None or moving is None or (args.speed and not count))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--route", choices=("straight", "corner", "return"), default="straight",
                        help="fly straight or turn 90 or 180 degrees halfway through")
    parser.add_argument("--settle", type=int, default=0,
                        help="wait up to this many extra seconds for the complete destination view")
    for key, default in dict(seconds=10, radius=8, batch=16, workers=2, speed=64,
                             mode=3, warm=16, ack_ms=0).items():
        parser.add_argument("--" + key.replace("_", "-"), type=int, default=default)
    args = parser.parse_args()
    if args.seconds < 1 or not 1 <= args.warm <= (2 * min(16, args.radius) + 1)**2 or args.ack_ms < 0 or args.settle < 0:
        parser.error("invalid duration, initial chunk count or ACK delay")
    raise SystemExit(asyncio.run(run(args)))
