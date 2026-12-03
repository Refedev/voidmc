"""Middle-click selection for the supported 26.1 inventory and entity types."""
from functools import lru_cache
from pathlib import Path
from struct import Struct, unpack_from

from ..protocol.packets.gameplay import PickBlock, ItemStack
from ..world.experience import f32


@lru_cache(maxsize=1)
def _living_items():
    return (Path(__file__).parents[1] / 'data/living_pick_items.bin').read_bytes()


_BLOCK_RANGE = Struct('>6H')

@lru_cache(maxsize=1)
def _block_overrides():
    raw = (Path(__file__).parents[1]/'data/block_pick_overrides.bin').read_bytes()
    return raw,unpack_from('>H',raw)[0]


def block_stack(data,state,include_data):
    raw,count = _block_overrides()
    lo,hi = 0,count
    while lo<hi:
        mid = (lo+hi)//2
        first,last,item,props,rich_item,rich_props = _BLOCK_RANGE.unpack_from(raw,2+mid*_BLOCK_RANGE.size)
        if state<first:hi=mid
        elif state>last:lo=mid+1
        else:
            if include_data:item,props=rich_item,rich_props
            if not item:return None
            if not props:return ItemStack(item)
            offset=2+count*_BLOCK_RANGE.size+props
            payload=raw[offset+1:offset+1+raw[offset]]
            return ItemStack(item,1,((76,payload),))  # minecraft:block_state
    item=data.item_for_state(state)
    return ItemStack(item) if item is not None else None


def _in_range(eye, box, reach):
    distance = sum(max(lo-value, value-hi, 0.)**2
                   for value,lo,hi in zip(eye,box[:3],box[3:]))
    return distance < reach*reach


def target_stack(inventory, player, inv, packet):
    server = player.connection.server
    motion = getattr(server,'_player_motion',None)
    state = motion._states.get(player) if motion is not None else None
    pose = state.pose if state is not None else 'crouching' if inv.sneaking else 'standing'
    x,y,z = player.position
    eye = x,y+f32(.4 if pose=='swimming' else 1.27 if pose=='crouching' else 1.62),z
    creative = player.game_mode==1
    if isinstance(packet,PickBlock):
        pos = packet.location
        if not inventory.in_view(player,pos):return None
        box = (*pos,pos[0]+1,pos[1]+1,pos[2]+1)
        if not _in_range(eye,box,6. if creative else 5.5):return None
        return block_stack(inventory.data,player.instance.get_block(*pos),creative and packet.include_data)
    frames = getattr(server, '_item_frames', None)
    if frames is not None and (frame := frames.get(packet.entity_id)) is not None:
        return frames.pick(player, frame, eye, creative)
    for source in getattr(server,'_living_pick_sources',()):
        entity = source.get(packet.entity_id)
        if entity is None:continue
        if entity.dead or not source.visible_to(player,entity):return None
        x,y,z = entity.position
        radius = f32(entity.width)*.5
        if not _in_range(eye,(x-radius,y,z-radius,x+radius,y+f32(entity.height),z+radius),8. if creative else 6.):
            return None
        kind = unpack_from('>H',_living_items(),entity.kind.id*2)[0]
        return ItemStack(kind) if kind else None
    return None


_MAIN = (*range(36,45),*range(9,36))  # native inventory order, excluding equipment


def select_stack(inv, stack, creative):
    """Commit the selection without yielding. Return whether slot contents changed."""
    matched = next((slot for slot in _MAIN if stack.same_item(inv.slots[slot])),None)
    if matched is not None and matched>=36:
        inv.selected = matched-36
        return False
    if matched is None and not creative:return False
    hot = tuple(36+(inv.selected+i)%9 for i in range(9))
    target = next((slot for slot in hot if inv.slots[slot] is None),None)
    if target is None:
        target = next((slot for slot in hot if not inv.slots[slot].enchantments),hot[0])
    if matched is not None:
        inv.slots[matched],inv.slots[target] = inv.slots[target],inv.slots[matched]
    else:
        if inv.slots[target] is not None:
            free = next((slot for slot in _MAIN if inv.slots[slot] is None),None)
            if free is not None:inv.slots[free] = inv.slots[target]
        inv.slots[target] = stack
    inv.selected = target-36
    inv.bump()
    return True
