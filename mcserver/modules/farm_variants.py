"""Opt-in visual variants prepared before spawn or updated on live actors."""
import asyncio
import math
import random

from ..protocol.packets.entities import FARM_VARIANT_SERIALIZERS
from ..world.farm_variants import farm_variant_data
from ..world.sheep import sheep_spawn_colors, roll_spawn_color


_MODELS = ('cold', 'temperate', 'warm')
_DEFAULT = 1


class FarmVariantsModule:
    """Climate-based cow/pig/chicken models and sheep wool inheritance.

    Only non-default models have a record. Sheep wool belongs to the optional
    animal products provider. The module has no simulation loop.
    """

    def __init__(self, entities, *, max_changed=None, rng=None):
        if max_changed is None:
            max_changed = entities.max_entities
        if type(max_changed) is not int or not 0 <= max_changed <= 4096:
            raise ValueError('invalid farm variant budget')
        self.entities = entities
        self.max_changed = max_changed
        self.rng = rng if rng is not None else random.Random()
        self._states = {}
        self._context = None
        self._active = False

    def setup(self, context):
        parent = self.entities._context
        if (self._context is not None or not self.entities._active or parent is None
                or parent._closed or parent.server is not context.server):
            raise ValueError('install matching living entities first')
        if getattr(self.entities, '_farm_variants', None) is not None:
            raise ValueError('farm variants are already installed')
        self.data = farm_variant_data()
        self._sheep_colors = sheep_spawn_colors()
        indices = context.server.registries
        self._packets = {}
        for kind, (key, serializer, registry) in self.data.fields.items():
            if serializer not in FARM_VARIANT_SERIALIZERS:
                raise ValueError('unsupported farm variant serializer')
            self._packets[kind] = tuple(((key, serializer, indices.index_of(registry, 'minecraft:'+name)),)
                                        for name in _MODELS)
        biome_ids = indices.indices('minecraft:worldgen/biome')
        self._biomes = {biome_ids[name]: _MODELS.index(climate) for name, climate in self.data.biomes.items()
                        if name in biome_ids}
        self._context = context
        self._active = True
        self.entities._farm_variants = self
        context.add_cleanup(self._release)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._forget))
        context.add_cleanup(context.server.observe_instance_removals(self._forget_world))
        context.add_cleanup(self.entities.observe_metadata(self._metadata))

    def _release(self):
        self._active = False
        if getattr(self.entities, '_farm_variants', None) is self:
            del self.entities._farm_variants

    def _live(self, entity):
        return self._active and not self._context._closed and self.entities.contains(entity) and not entity.dead

    def _forget(self, entity):
        self._states.pop(entity, None)
        if not self._states:
            self._states.clear()

    def _forget_world(self, world):
        for entity in tuple(self._states):
            if entity.instance is world:
                self._forget(entity)

    def _metadata(self, entity):
        variants = self._packets.get(entity.kind.name) if self._active else None
        return variants[self._states.get(entity, _DEFAULT)] if variants is not None else ()

    def variant(self, entity):
        """Read the effective model name, or None for an unsupported species."""
        if self._context is None or entity.kind.name not in self._packets:
            return None
        return _MODELS[self._states.get(entity, _DEFAULT)]

    def _put(self, entity, model):
        if self._states.get(entity, _DEFAULT) == model:
            return False
        if model == _DEFAULT:
            self._forget(entity)
        else:
            if entity not in self._states and len(self._states) >= self.max_changed:
                raise MemoryError('farm variant limit reached')
            self._states[entity] = model
        entity._revision += 1
        return True

    async def set_variant(self, entity, variant):
        """Change a live model and publish its current value to viewers."""
        if not isinstance(variant, str) or (variant := variant.removeprefix('minecraft:')) not in _MODELS:
            raise ValueError('farm variant must be cold, temperate or warm')
        if not self._live(entity) or entity.kind.name not in self._packets:
            return False
        if not self._put(entity, _MODELS.index(variant)):
            return False
        await self.entities.refresh_metadata(entity)
        return True

    def _climate(self, entity):
        position = tuple(map(math.floor, entity.position))
        return self._biomes.get(entity.instance.get_biome(*position), _DEFAULT)

    def initialize(self, entity, first=None, second=None):
        """Prepare appearance before the first spawn publication.

        Pass one parent for a same-species egg offspring, two for breeding, or
        neither for a spawn at the entity's biome. No network writes here.
        """
        if not self._live(entity):
            return False
        kind = entity.kind.name
        products = getattr(self.entities, '_animal_products', None) if kind == 'sheep' else None
        if kind not in self._packets and products is None:
            return False
        if second is not None and first is None:
            raise ValueError('first parent required')
        for parent in (first, second):
            if parent is not None and (not self._live(parent) or parent is entity
                                       or parent.kind.name != kind or parent.instance is not entity.instance):
                raise ValueError('parent must be a live member of the same world and species')
        if products is not None:
            if first is None:
                color = roll_spawn_color(self._sheep_colors[_MODELS[self._climate(entity)]], self.rng)
            else:
                color = products.wool_state(first) & 15
                if second is not None:
                    color = self.data.offspring_color(color, products.wool_state(second) & 15, self.rng)
            return products._set_local(entity, color | (products.wool_state(entity) & 16))
        if first is None:
            return self._put(entity, self._climate(entity))
        parent = first if second is None or self.rng.randrange(2) else second
        return self._put(entity, self._states.get(parent, _DEFAULT))

    async def close(self):
        self._active = False
        changed = tuple(self._states)
        self._states.clear()
        if not changed:
            return
        error = None
        sender = self.entities._sending.get(asyncio.current_task())
        if sender is not None:
            self.entities._viewers.pop(sender, None)
            try:
                await sender.connection.close()
            except BaseException as failure:
                error = failure
        for entity in changed:
            if not self.entities.contains(entity):
                continue
            entity._revision += 1
            try:
                await self.entities.refresh_metadata(entity, defaults=self._packets[entity.kind.name][_DEFAULT])
            except BaseException as failure:
                if error is None:
                    error = failure
        if error is not None:
            raise error
