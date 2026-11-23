"""Explicit demo commands and a nearby stationary target; no natural spawning."""
import math

from ..events import CommandEvent
from ..game_data import game_data
from ..interaction_data import interaction_data
from .entities import living_entity_types

# Demo policy, not a native classification or natural-spawn table.
_TERRESTRIAL=frozenset(('zombie','husk','drowned','pig','cow','sheep','chicken',
    'creeper','skeleton','stray','bogged','villager','wandering_trader'))


def _nearby_position(instance,origin,yaw,width=.6,height=1.95,*,dry=False):
    data=interaction_data();radians=math.radians(yaw)
    fluid=game_data().fluid if dry else None
    x,z=math.floor(origin[0]-math.sin(radians)*3),math.floor(origin[2]+math.cos(radians)*3)
    encoder=instance.encoder
    for y in range(min(encoder.min_y+encoder.height-3,math.floor(origin[1])+3),
                   max(encoder.min_y,math.floor(origin[1])-5),-1):
        ground=instance.get_block(x,y-1,z)
        if not data.supports(ground,1):continue
        radius=width/2;body=(x+.5-radius,y,z+.5-radius,x+.5+radius,y+height,z+.5+radius)
        feet=instance.get_block(x,y,z);head=instance.get_block(x,y+1,z)
        if fluid is not None and (fluid(feet) or fluid(head)):continue
        if not data.intersects(feet,(x,y,z),body) and not data.intersects(head,(x,y+1,z),body):
            return x+.5,float(y),z+.5
    raise ValueError('No clear supported target position nearby')


def create_demo_target(entities,instance):
    """Place one explicit zombie near spawn when a supported dry cell exists."""
    for yaw in (0., 45., -45., 90., -90., 135., -135., 180.):
        try:
            position = _nearby_position(instance, instance.spawn, yaw, dry=True)
        except ValueError:
            continue
        return entities.create(instance, 'zombie', position, max_health=20.)
    return None


class EntityCommandsModule:
    """Demo-only /spawn [zombie|pig|...|clear]; applications supply own policy.

    Commands spawn common small living types beside the player. Large types
    remain available through LivingEntitiesModule.create/spawn with explicit
    positions. This command policy does not install or configure mob AI.
    """
    def __init__(self,entities):self.entities=entities;self._active=False
    def setup(self,context):
        parent=self.entities._context
        if self._active or not self.entities._active or parent.server is not context.server:
            raise ValueError('install entity provider on this server first')
        self._active=True;context.add_cleanup(lambda:setattr(self,'_active',False))
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.on(CommandEvent,self.command)
    async def command(self,event):
        words=event.command.split()
        if not self._active or event.handled or not words or words[0]!='spawn':return
        event.handled=True;player=event.player
        if not player.can_interact:return
        if len(words)>2:
            await player.send_message('Usage: /spawn [zombie|pig|...|clear]');return
        name=words[1].removeprefix('minecraft:') if len(words)==2 else 'zombie'
        if name=='clear':
            await self.entities.clear(player.instance);await player.send_message('Demo entities removed.');return
        kind=living_entity_types().get(name)
        if kind is None or kind.width>1. or kind.height>1.95:
            await player.send_message('Choose a small living type such as zombie, pig or sheep.');return
        try:
            position=_nearby_position(player.instance,player.position,player.rotation[0],kind.width,kind.height)
            entity=self.entities.create(player.instance,name,position,max_health=20.)
            variants = getattr(self.entities, '_farm_variants', None)
            if variants is not None:
                try:
                    variants.initialize(entity)
                except BaseException:
                    self.entities._retire(entity)
                    raise
            motion=self.entities._motion
            if motion is not None and name in _TERRESTRIAL:
                try:motion.track(entity)
                except (ValueError,MemoryError):
                    await self.entities.remove(entity);raise
            await self.entities.refresh(instance=player.instance)
            zombies=getattr(self.entities,'_zombies',None)
            if name=='zombie' and zombies is not None:
                try:zombies.track(entity)
                except (ValueError,MemoryError):
                    await self.entities.remove(entity);raise
            grazing=getattr(self.entities,'_grazing',None)
            if name=='sheep' and grazing is not None:
                try:grazing.track(entity)
                except (ValueError,MemoryError):
                    await self.entities.remove(entity);raise
        except (ValueError,MemoryError) as error:await player.send_message(str(error));return
        await player.send_message(f'{name} spawned.')
