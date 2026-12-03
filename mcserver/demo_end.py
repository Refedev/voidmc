"""The demo's trial ring and open exit, independent of the portal module."""
from math import floor

from .events import PlayerJoinEvent
from .interaction_data import interaction_data
from .world.blocks import AIR_STATES
from .world.end_portal import EndPortalSquare


async def prepare_end_demo(portals,inventory):
    lobby = portals.overworld
    start_x,start_y,start_z = map(floor,lobby.spawn)
    stone = interaction_data().by_name['end_stone'].default
    for up in (0,1):
        for dx,dz in ((4,-3),(-4,-3),(4,4),(-4,4),(0,-5)):
            x,y,z = start_x+dx,start_y+up,start_z+dz
            square = EndPortalSquare((x,y,z))
            frame = tuple(square.frame())
            # Leave headroom around the ring so players can reach the empty frame.
            if any(lobby.get_block(x+i,y+h,z+j) not in AIR_STATES
                   for i in range(-2,3) for j in range(-2,3) for h in (0,1)):
                continue
            support = [(x+i,y-1,z+j,stone,False) for i in range(-3,4) for j in range(-3,4)
                       if lobby.get_block(x+i,y-1,z+j) in AIR_STATES]
            missing = x,y,z+2
            updates = [(*cell,portals.geometry.frames[face][int(inventory is None or cell!=missing)],False)
                       for cell,face in frame]
            if not lobby.set_blocks((*support,*updates)):
                continue
            if inventory is None:
                await portals.open_ring(square.center)
            else:
                async def starter(event):
                    player = event.player
                    if player.instance is lobby and player.game_mode in (0,1):
                        await inventory.set_item(player,44,inventory.item('ender_eye'))

                lobby.server.events.on(PlayerJoinEvent,starter,priority=30)
            await portals.open_exit((92,49,0))
            return square.center
    return None
