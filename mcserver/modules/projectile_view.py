"""Replicate short-lived projectiles only in a player's confirmed chunk view."""
import asyncio
import math

from ..protocol.packets.entities import EntityPositionSync, RemoveEntities, SpawnEntity, angle_byte


def _visible(shot, player):
    return (player.instance is shot.instance and not player.connection.closing
            and player.connection.play_joined and player.has_chunk(math.floor(shot.x)//16, math.floor(shot.z)//16))


async def sync_projectile(module, shots, shot, player, update=None, *, yaw=0., pitch=0.):
    seen = player in shot.viewers
    if (not seen or update is None) and seen == _visible(shot, player):
        return

    # A world reset, another ACK or a hit may happen while waiting for the write lock.
    def packets():
        if not module._active or shots.get(shot.entity_id) is not shot:
            return ()
        if not _visible(shot, player):
            if player not in shot.viewers:
                return ()
            shot.viewers.discard(player)
            return (RemoveEntities((shot.entity_id,)),) if player.instance is shot.instance else ()
        if player not in shot.viewers:
            shot.viewers.add(player)
            spawn = SpawnEntity(shot.entity_id, shot.uuid, shot.entity_type, shot.x, shot.y, shot.z,
                                angle_byte(yaw), angle_byte(pitch), velocity=(shot.vx, shot.vy, shot.vz),
                                object_data=shot.owner_id)
            metadata = getattr(shot, "spawn_metadata", None)
            return (spawn, metadata()) if metadata is not None else (spawn,)
        return (update,) if update is not None else ()

    try:
        async with asyncio.timeout(module.write_timeout):
            await player.connection._send_current_packets(packets)
    except (ConnectionError, OSError, asyncio.TimeoutError):
        shot.viewers.discard(player)
        await player.connection.close()


async def publish_motion(module, shots, shot, crossed):
    # Only crossing a chunk boundary can introduce viewers between two view events.
    viewers = shot.instance.players if crossed else shot.viewers
    if not viewers:
        return
    update = (EntityPositionSync(shot.entity_id, shot.x, shot.y, shot.z, 0., 0., False,
                                 shot.vx, shot.vy, shot.vz) if shot.viewers else None)
    for player in tuple(viewers):
        await sync_projectile(module, shots, shot, player, update)
