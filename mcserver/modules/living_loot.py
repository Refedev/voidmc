"""Shared bounded death-reward delivery for optional living loot policies."""
import random
from ..player import Player
from ..events import EntityDeathEvent, ExperienceAwardEvent
from ..gamerules import world_game_rule
from ..world.experience import split
from .world_loot import WorldLoot, WorldLootDelivery

_ITEMS, _XP = 1, 2

class LivingLootModule(WorldLootDelivery):
    def __init__(self, entities, *, items=None, experience=None, burning=None,
                 max_pending=64, max_pending_bytes=1048576, batch_size=16,
                 retry_interval=.25, auto_tick=True, rng=None):
        if items is None and experience is None:
            raise ValueError('install an item or XP provider')
        if burning is not None and not callable(burning):
            raise TypeError('burning must be a synchronous entity predicate')
        super().__init__(items,experience,max_pending=max_pending,max_pending_bytes=max_pending_bytes,
                         batch_size=batch_size,retry_interval=retry_interval,auto_tick=auto_tick,clock=entities.clock)
        self.entities, self.burning = entities, burning
        self.rng = random.Random() if rng is None else rng
        self.server = None
        self._credit, self._notices = {}, {}
        self.capacity_drops = 0

    def setup(self,context):
        if self._active or not self.queue.active:
            raise ValueError('create a fresh loot module')
        providers = [p for p in (self.entities,self.items,self.experience) if p is not None]
        if any(not p._active or p.server is not context.server or p._context._closed for p in providers):
            raise ValueError('install matching providers first')
        if getattr(self.entities,self._attribute,None) is not None:
            raise ValueError('loot policy already installed')
        registry = context.server.registries
        self._looting = registry.index_of('minecraft:enchantment','minecraft:looting')
        self._fire = registry.index_of('minecraft:enchantment','minecraft:fire_aspect')
        self._active, self.server = True, context.server
        setattr(self.entities,self._attribute,self)
        context.add_async_cleanup(self.close)
        context.add_cleanup(self._clear)
        for p in providers:
            context.add_cleanup(p._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_damage_commits(self._damage,include_direct=True))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.on(EntityDeathEvent,self._publish_death,priority=-200)

    def _clear(self):
        if getattr(self.entities,self._attribute,None) is self:
            delattr(self.entities,self._attribute)
        self._credit.clear()
        self._notices.clear()
        self.server = None

    def _forget(self,entity):
        self._credit.pop(entity,None)
        self._notices.pop(entity,None)

    def _specs(self,entity,attacker,player_kill,direct):
        from .attack_context import attack_weapon
        inventory = self.items.inventory
        inv = inventory.inventories.get(attacker)
        hand = attack_weapon(attacker,inv.held if inv is not None else None)
        enchants = dict(hand.enchantments) if hand is not None else {}
        smelt = bool((direct is attacker and enchants.get(self._fire)) or (self.burning and self.burning(entity)))
        specs = []
        for name,count in self._roll_items(entity,player_kill,enchants.get(self._looting,0),smelt):
            item_id = inventory.data.item_id(name)
            size = inventory.data.item_stacks[item_id]
            for start in range(0,count,size):
                velocity = (self.rng.random()*.2-.1,.2,self.rng.random()*.2-.1)
                specs.append((inventory.item(name,min(size,count-start)),entity.position,velocity))
        return tuple(specs)

    def _accept(self,record,when):
        """Commit without IO. A full entity pool transfers ownership to the queue."""
        now = self.clock()
        record.pickup_at = when + .5
        record.items_expire = when + self.items.lifetime if self.items is not None else when
        record.xp_expire = when + self.experience.lifetime if self.experience is not None else when
        if now >= record.items_expire:record.specs = ()
        if now >= record.xp_expire:record.values = ()
        if not record.specs and not record.values:return 0
        items = xp = None
        try:
            if record.specs:
                items = self.items.reserve(record.instance,record.specs,pickup_delay=max(0.,record.pickup_at-now),
                                           lifetime=record.items_expire-now,allow_outside_height=True)
                items.prepare()
            if record.values:
                xp = self.experience.reserve(record.instance,record.values,record.position,
                                             lifetime=record.xp_expire-now,allow_outside_height=True)
        except MemoryError:
            pass
        else:
            if items is not None:items.commit()
            if xp is not None:xp.commit()
            return (_ITEMS if items is not None else 0) | (_XP if xp is not None else 0)
        finally:
            if items is not None:items.abort()
            if xp is not None:xp.abort()
        lease = None
        try:
            lease = self.queue.reserve(record)
            self._charge(record)
            lease.commit(now+self.retry_interval)
            self._pending.add(record)
        except MemoryError:
            self._release(record)
            self.capacity_drops += 1
        finally:
            if lease is not None:lease.abort()
        return 0

    def _damage(self,entity,attacker,amount,direct):
        if not self._active or not self._eligible(entity):return
        # An orphaned arrow is the direct damage cause, not a player credit.
        if not isinstance(attacker,Player):attacker=None
        now = self.clock()
        if not entity.dead:
            if attacker is not None:
                self._credit[entity] = (attacker.uuid or attacker.entity_id, now+5.)
            elif entity in self._credit and now >= self._credit[entity][1]:
                del self._credit[entity]
            return
        credit = self._credit.pop(entity,None)
        if not world_game_rule(entity.instance, 'mob_drops', True):
            return
        recent = attacker is not None or (credit is not None and now < credit[1])
        record = WorldLoot(entity.instance,entity.position,self._epoch)
        if self.items is not None:
            player_kill = attacker is not None or (recent and any(
                (p.uuid or p.entity_id)==credit[0] and not p.connection.closing for p in entity.instance.players))
            record.specs = self._specs(entity,attacker,player_kill,direct)
        hook = False
        value = 0
        if self.experience is not None and recent:
            value = self._experience_value(entity)
            hook = self.server.events.has(ExperienceAwardEvent)
            if not hook:record.values = split(value)
        changed = self._accept(record,now)
        if changed or hook:
            self._notices[entity] = (record.instance,record.position,now,changed,hook,value)

    async def _publish_death(self,event):
        notice = self._notices.pop(event.entity,None)
        if notice is None or not self._active:return
        instance,pos,when,changed,hook,value = notice
        try:
            if hook:
                award = await self.server.events.emit(ExperienceAwardEvent(instance,pos,value))
                if (self._active and not award.cancelled and self.server.instances.get(instance.name) is instance
                        and award.instance is instance and award.position == pos):
                    try:
                        values = split(award.amount)
                    except MemoryError:
                        self.capacity_drops += 1
                    else:
                        record = WorldLoot(instance,pos,self._epoch,values=values)
                        changed |= self._accept(record,when)
        finally:
            if self._active and changed:
                try:
                    if changed & _ITEMS:await self.items.refresh(instance=instance)
                finally:
                    if self._active and changed & _XP:await self.experience._publish()
