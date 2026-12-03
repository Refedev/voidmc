"""One ordered recipe catalog per inventory provider; no background work."""
import asyncio
from contextvars import ContextVar
from weakref import WeakValueDictionary

from ..protocol.packets.crafting import RecipeProperties,RecipeBookSettings,RecipeBookAdd,RecipeBookState

_WRITING=ContextVar('recipe_book_writer',default=None)


class RecipeBook:
    def __init__(self,inventory):
        self.inventory=inventory;self.providers={};self.settings={};self.locks=WeakValueDictionary()
        self.writers={};self.generation=0

    def add(self,kind,provider):
        if kind in self.providers:raise ValueError('duplicate recipe book provider')
        self.providers[kind]=provider;self.generation+=1

    def detach(self,provider):
        for kind,value in tuple(self.providers.items()):
            if value is provider:del self.providers[kind];self.generation+=1
        if not self.providers:self.settings.clear()

    def live(self,kind):
        provider=self.providers.get(kind)
        context=getattr(provider,'_context',None)
        return provider if context is not None and not context._closed else None

    def primary(self,provider):return (self.live('crafting') or self.live('processing')) is provider
    def is_writing(self,player):return _WRITING.get()==(self,player)

    def lock(self,player):
        lock=self.locks.get(player)
        if lock is None:lock=self.locks[player]=asyncio.Lock()
        return lock

    async def send(self,player,packet,timeout=.25):
        try:
            await asyncio.wait_for(player.connection.send(packet),timeout);return True
        except (ConnectionError,OSError,asyncio.TimeoutError):
            await player.connection.close();return False

    async def refresh(self,player):
        if player not in self.inventory.inventories or player.connection.closing:return
        # A callback inside send cannot wait for the very catalog lock whose
        # writer is awaiting that callback. Close the transport in this case.
        if self.is_writing(player):await player.connection.close();return
        async with self.lock(player):
            generation=self.generation;crafting=self.live('crafting');processing=self.live('processing')
            timeout=crafting.write_timeout if crafting is not None else .25
            token=_WRITING.set((self,player));self.writers[player]=asyncio.current_task()
            def current():
                return (generation==self.generation and not player.connection.closing and
                    player in self.inventory.inventories and self.live('crafting') is crafting and
                    self.live('processing') is processing)
            try:
                base_props = processing.processing.properties if processing is not None else b'\x00\x00'
                workstations = player.connection.server.service('workstations')
                if workstations is not None and workstations._active and workstations._stonecutter_recipes and base_props.endswith(b'\x00'):
                    properties = base_props[:-1] + workstations.stonecutter_wire_bytes()
                else:
                    properties = base_props
                packets=(RecipeProperties(properties),RecipeBookSettings(self.settings.get(player,0)))
                for packet in packets:
                    if not current() or not await self.send(player,packet,timeout):return
                reset=True
                for provider,bank in ((crafting,crafting.recipes.book if crafting else None),
                                      (processing,processing.processing.book if processing else None)):
                    if provider is None:continue
                    for i in range(bank.count):
                        if not current():return
                        body=bank.get(i)
                        # Both generated catalogs end in the protocol reset
                        # boolean. Exactly the first batch replaces old data.
                        body=body[:-1]+bytes((reset,));reset=False
                        if not await self.send(player,RecipeBookAdd(body),timeout):return
                if reset and current():await self.send(player,RecipeBookAdd(b'\x00\x01'),timeout)
            finally:
                self.writers.pop(player,None);_WRITING.reset(token)

    async def packet(self,player,packet):
        if not isinstance(packet,RecipeBookState):return
        flags=self.settings.get(player,0)
        if 0<=packet.book<4:
            mask=3<<(packet.book*2)
            flags=(flags&~mask)|((int(packet.open)|int(packet.filtering)<<1)<<(packet.book*2))
            if flags:self.settings[player]=flags
            else:self.settings.pop(player,None)
        else:
            async with self.lock(player):
                token=_WRITING.set((self,player))
                try:await self.send(player,RecipeBookSettings(flags))
                finally:_WRITING.reset(token)


def recipe_book(inventory):
    book=getattr(inventory,'_recipe_book',None)
    if book is None:book=inventory._recipe_book=RecipeBook(inventory)
    return book
