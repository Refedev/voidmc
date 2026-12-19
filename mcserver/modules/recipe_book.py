"""One ordered recipe catalog per inventory provider; no background work."""
import asyncio
from bisect import bisect_left
from contextlib import contextmanager
from contextvars import ContextVar
from weakref import WeakValueDictionary

from ..protocol.packets.crafting import RecipeProperties,RecipeBookSettings,RecipeBookAdd,RecipeBookState,RecipeSeen
from ..protocol.packets.protocol_extra import RecipeBookRemove
from .recipe_batches import additions, batches, catalog_mask, first_id

_WRITING=ContextVar('recipe_book_writer',default=None)


class RecipeBook:
    def __init__(self,inventory):
        self.inventory=inventory;self.providers={};self.settings={};self.locks=WeakValueDictionary()
        self.writers={};self.generation=0
        self._hidden = {}
        self._highlights = {}

    def add(self,kind,provider):
        if kind in self.providers:raise ValueError('duplicate recipe book provider')
        self.providers[kind]=provider;self.generation+=1

    def detach(self,provider):
        for kind,value in tuple(self.providers.items()):
            if value is not provider:
                continue
            del self.providers[kind]
            self.generation += 1
            if self._hidden or self._highlights:
                keep = ~catalog_mask(provider.recipes if kind == 'crafting' else provider.processing)
                for states in (self._hidden, self._highlights):
                    for player in tuple(states):
                        self._store(states, player, states[player] & keep)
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

    def forget(self, player):
        self.settings.pop(player, None)
        self._hidden.pop(player, None)
        self._highlights.pop(player, None)

    @staticmethod
    def _store(states, player, mask):
        if mask:
            states[player] = mask
        else:
            states.pop(player, None)

    def _catalogs(self):
        crafting, processing = self.live('crafting'), self.live('processing')
        if crafting:
            yield crafting.recipes
        if processing:
            yield processing.processing

    def _resolve(self, name):
        if not isinstance(name, str):
            raise ValueError('invalid recipe name')
        selected = 0
        for data in self._catalogs():
            if name == '*':
                selected |= catalog_mask(data)
                continue
            try:
                recipe = data.by_name(name)
            except ValueError:
                continue
            return 1 << (first_id(data) + recipe.index)
        if not selected:
            raise ValueError('unknown or unavailable recipe')
        return selected

    def suggestions(self, prefix):
        """Search the sorted name banks without retaining a second name list."""
        qualified = prefix.startswith('minecraft:')
        key = prefix.removeprefix('minecraft:')
        result = ['*'] if prefix in ('', '*') else []
        for data in self._catalogs():
            count = data.metadata['recipes']
            start = bisect_left(range(count), 'minecraft:' + key, key=data.name)
            for i in range(start, count):
                name = data.name(i)
                if not name.startswith('minecraft:' + key):
                    break
                result.append(name if qualified else name.removeprefix('minecraft:'))
                if len(result) == 64:
                    return result
        return result

    def knows(self, player, name):
        """Whether an online player knows the named recipe (or all for '*')."""
        return (player in self.inventory.inventories and not player.connection.closing and
                (self._hidden.get(player, 0) & self._resolve(name)) == 0)

    def _allows(self, player, display_id):
        """Fast path after the owning menu has validated the display range."""
        return ((self._hidden.get(player, 0) >> display_id) & 1) == 0

    async def give(self, player, name):
        return await self._change(player, name, True)

    async def take(self, player, name):
        return await self._change(player, name, False)

    @contextmanager
    def _writer(self, player):
        token = _WRITING.set((self, player))
        self.writers[player] = asyncio.current_task()
        try:
            yield
        finally:
            self.writers.pop(player, None)
            _WRITING.reset(token)

    def _changes(self, changed, grant):
        for data in self._catalogs():
            if grant:
                for body in additions(data, changed, changed, False):
                    yield RecipeBookAdd(body)
            else:
                for base, _, _, mask in batches(data, changed):
                    yield RecipeBookRemove(tuple(base + i for i in range(mask.bit_length()) if mask & (1 << i)))

    async def _change(self, player, name, grant):
        if self.is_writing(player):
            raise RuntimeError('cannot change recipes during a recipe book write')
        async with self.lock(player):
            if player not in self.inventory.inventories or player.connection.closing:
                return 0
            selected = self._resolve(name)
            hidden = self._hidden.get(player, 0)
            changed = selected & (hidden if grant else ~hidden)
            if not changed:
                return 0
            highlights = self._highlights.get(player, 0)
            self._store(self._hidden, player, hidden ^ changed)
            self._store(self._highlights, player, highlights | changed if grant else highlights & ~changed)
            generation = self.generation
            timeout = getattr(self.live('crafting'), 'write_timeout', .25)
            with self._writer(player):
                try:
                    for packet in self._changes(changed, grant):
                        if generation != self.generation or player.connection.closing or player not in self.inventory.inventories:
                            break
                        if not await self.send(player, packet, timeout):
                            break
                except (asyncio.CancelledError, Exception):
                    # A partially delivered delta must not leave an open stale book.
                    await player.connection.close()
                    raise
            return changed.bit_count()

    async def refresh(self,player):
        if player not in self.inventory.inventories or player.connection.closing:return
        # A callback inside send cannot wait for the very catalog lock whose
        # writer is awaiting that callback. Close the transport in this case.
        if self.is_writing(player):await player.connection.close();return
        async with self.lock(player):
            generation=self.generation;crafting=self.live('crafting');processing=self.live('processing')
            timeout=crafting.write_timeout if crafting is not None else .25
            def current():
                return (generation==self.generation and not player.connection.closing and
                    player in self.inventory.inventories and self.live('crafting') is crafting and
                    self.live('processing') is processing)
            with self._writer(player):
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
                hidden = self._hidden.get(player, 0)
                highlights = self._highlights.get(player, 0)
                for data in self._catalogs():
                    for body in additions(data, ~hidden if hidden else None, highlights, reset):
                        if not current():return
                        reset = False
                        if not await self.send(player,RecipeBookAdd(body),timeout):return
                if reset and current():await self.send(player,RecipeBookAdd(b'\x00\x01'),timeout)

    async def packet(self,player,packet):
        if isinstance(packet, RecipeSeen):
            pending = self._highlights.get(player, 0)
            if 0 <= packet.recipe < pending.bit_length():
                self._store(self._highlights, player, pending & ~(1 << packet.recipe))
            return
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
