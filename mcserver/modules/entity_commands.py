"""Explicit demo commands and a nearby stationary target; no natural spawning."""
import math

from ..events import CommandEvent
from ..game_data import game_data
from ..interaction_data import interaction_data
from .entities import living_entity_types

_FLOATING_MOBS = frozenset((
    'blaze', 'ghast', 'happy_ghast', 'phantom', 'bee', 'bat', 'parrot',
    'vex', 'allay', 'breeze', 'wither', 'squid', 'glow_squid',
    'guardian', 'elder_guardian',
))


def _nearby_position(instance,origin,yaw,width=.6,height=1.95,*,dry=False):
    data=interaction_data();radians=math.radians(yaw)
    fluid=game_data().fluid if dry else None
    dx,dz=-math.sin(radians),math.cos(radians)
    encoder=instance.encoder
    heights=range(min(encoder.min_y+encoder.height-3,math.floor(origin[1])+3),
                  max(encoder.min_y,math.floor(origin[1])-5),-1)
    radius=width/2
    for distance in (3,2,1):
        x,z=math.floor(origin[0]+dx*distance),math.floor(origin[2]+dz*distance)
        for y in heights:
            ground=instance.get_block(x,y-1,z)
            if not data.supports(ground,1):continue
            body=(x+.5-radius,y,z+.5-radius,x+.5+radius,y+height,z+.5+radius)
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
        if event.player.connection.server.has_service('commands'):return
        event.handled=True;player=event.player
        if not player.can_interact:return
        if len(words)>2:
            await player.send_message('Usage: /spawn [zombie|pig|...|clear]');return
        name=words[1].removeprefix('minecraft:') if len(words)==2 else 'zombie'
        if name=='clear':
            await self.entities.clear(player.instance);await player.send_message('Demo entities removed.');return
        kind=living_entity_types().get(name)
        if kind is None or not (0 < kind.width <= 4.0 and 0 < kind.height <= 8.0):
            await player.send_message('Choose a valid living entity type.');return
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
            activators = player.connection.server.service('mob_activators')
            ai=getattr(self.entities,{'zombie':'_zombies','skeleton':'_skeletons','creeper':'_creepers'}.get(name,''),None)
            motion=self.entities._motion
            grazing=getattr(self.entities,'_grazing',None)
            try:
                if activators is not None:
                    activators.activate(entity)
                else:
                    if ai is not None:ai.track(entity)
                    elif motion is not None and motion._active:
                        from ..world.living_physics import track_mob_physics
                        track_mob_physics(motion, entity)
                    if name=='sheep' and grazing is not None:grazing.track(entity)
            except (ValueError,MemoryError):
                await self.entities.remove(entity);raise
            await self.entities.refresh(instance=player.instance)
        except (ValueError,MemoryError) as error:await player.send_message(str(error));return
        await player.send_message(f'{name} spawned.')
