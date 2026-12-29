"""Opt-in 26.1 Wildlife Behaviors: Sniffer digging, Frog prey & froglights, Turtle eggs & scutes,
Panda Mendelian genetics & sneezing, and Wandering Trader leashed llamas & dusk invisibility.
Zero idle tasks or threads when nothing is pending.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time

from ..deadlines import DeadlineQueue
from ..events import (
    EntityBabyChangedEvent,
    InstanceTimeEvent,
    PlayerEntityInteractEvent,
    PlayerViewEvent,
)
from ..interaction_data import interaction_data
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.gameplay import ItemStack
from ..protocol.packets.protocol_extra import AttachEntity
from ..protocol.packets.vitals import EntityStatus
from ..world.blocks import AIR_STATES
from ..world.item_physics import ItemPhysics
from .block_interaction import publish_changes
from .entities import baby_entity_types

_SNIFFER_DIG_BLOCKS = frozenset((
    "grass_block", "dirt", "podzol", "coarse_dirt", "rooted_dirt",
    "moss_block", "mud", "muddy_mangrove_roots",
))
_WARM_BIOMES = frozenset((
    "desert", "savanna", "badlands", "jungle", "warm_ocean", "mangrove_swamp",
))
_COLD_BIOMES = frozenset((
    "snowy_plains", "snowy_taiga", "taiga", "cold_ocean", "stony_peaks",
    "frozen_ocean", "ice_spikes", "grove",
))
_PANDA_GENES = ("normal", "lazy", "worried", "playful", "brown", "weak", "aggressive")
_RECESSIVE_GENES = frozenset((4, 5))  # brown, weak
_REPEATING = {"frog": "frog_hunt", "sniffer": "sniffer_dig", "panda": "panda_sneeze"}
_INTERVALS = {"frog_hunt": (2., 4.), "sniffer_dig": (45., 90.), "panda_sneeze": (15., 30.)}


@dataclass(slots=True)
class _BehaviorState:
    entity: object
    species: str
    in_love: bool = False
    has_egg: bool = False
    main_gene: int = 0
    hidden_gene: int = 0


@dataclass(slots=True)
class _TraderRecord:
    trader: object
    llamas: list = field(default_factory=list)
    invisible: bool = False


class WildlifeBehaviorsModule:
    """Lazy DeadlineQueue-driven species behaviors for Sniffer, Frog, Turtle, Panda & Wandering Trader."""

    def __init__(
        self,
        inventory,
        entities,
        *,
        items=None,
        age=None,
        activators=None,
        auto_tick: bool = True,
        clock=time.monotonic,
        rng=None,
        write_timeout: float = 0.25,
    ) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.entities = entities
        self.items = items
        self.age = age
        self.activators = activators
        self.auto_tick = bool(auto_tick)
        self.clock = clock
        self.rng = random.Random() if rng is None else rng
        self.write_timeout = float(write_timeout)
        self.queue: DeadlineQueue | None = DeadlineQueue(
            self._on_deadline, capacity=512, fanout=4, auto=auto_tick, clock=clock
        )

        self._context = None
        self.server = None
        self._active = False
        self._idata = None
        self._prev_flags = None
        self._removers: list = []

        self._states: dict[object, _BehaviorState] = {}
        self._traders: dict[object, _TraderRecord] = {}
        self._paused = {}
        self._unwatch_eggs = None
        self._seagrass_id = -1
        self._bamboo_id = -1

    def setup(self, context) -> None:
        server = context.server
        inv_ctx = getattr(self.inventory, "_context", None)
        if inv_ctx is None or inv_ctx._closed or inv_ctx.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        if not self.entities._active or self.entities.server is not server:
            raise ValueError("install matching LivingEntitiesModule first")
        if self._active or hasattr(server, "_wildlife_behaviors"):
            raise ValueError("only one WildlifeBehaviorsModule may be installed")

        self._context = context
        self.server = server
        self._active = True
        self._idata = interaction_data()
        data = self.inventory.data

        def _try(name: str) -> int:
            try:
                return data.item_id(name)
            except ValueError:
                return -1

        self._seagrass_id = _try("seagrass")
        self._bamboo_id = _try("bamboo")

        self._prev_flags = self.entities.extra_flags
        self.entities.extra_flags = self._combined_flags

        server._wildlife_behaviors = self
        context.provide("wildlife_behaviors", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(inv_ctx.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_metadata(self._metadata))
        context.add_cleanup(self.entities.observe_removals(self._on_entity_removed))
        context.add_cleanup(self.entities.observe_cell_changes(self._on_cell_change))
        context.add_cleanup(server.observe_instance_removals(self._remove_instance))

        if self.activators is not None:
            context.add_cleanup(self.activators.register_always(self.track))

        context.on(PlayerEntityInteractEvent, self.on_interact, priority=9)
        context.on(EntityBabyChangedEvent, self.on_baby_changed)
        context.on(InstanceTimeEvent, self.on_time_event)
        context.on(PlayerViewEvent, self.on_view)

    def _clear(self) -> None:
        self._active = False
        for r in self._removers:
            r()
        self._removers.clear()
        if self.entities is not None and getattr(self.entities, "extra_flags", None) == self._combined_flags:
            self.entities.extra_flags = self._prev_flags
        self._prev_flags = None
        if self.server is not None and getattr(self.server, "_wildlife_behaviors", None) is self:
            delattr(self.server, "_wildlife_behaviors")
        self._states.clear()
        self._traders.clear()
        self._paused.clear()
        self._stop_egg_watch()
        self.server = None
        self._context = None

    async def close(self) -> None:
        self._active = False
        if self.queue is not None:
            await self.queue.close()

    def _remove_instance(self, inst) -> None:
        for cell in tuple(self._paused):
            if cell[0] is inst:
                for reservation in self._paused.pop(cell).values():
                    reservation.abort()
        self._stop_egg_watch()
        if self.queue is not None:
            for key in tuple(self.queue.pending):
                if (len(key) >= 2 and getattr(key[1], "instance", key[1]) is inst):
                    self.queue.discard(key)
        for ent in tuple(self._states):
            if ent.instance is inst:
                self._states.pop(ent, None)
        for tr in tuple(self._traders):
            if tr.instance is inst:
                self._traders.pop(tr, None)

    def _on_entity_removed(self, entity) -> None:
        self._states.pop(entity, None)
        rec = self._traders.pop(entity, None)
        activity = _REPEATING.get(entity.kind.name)
        if activity:
            self._cancel_activity(entity, activity)
        elif entity.kind.name == "turtle":
            self.queue.discard(("turtle_lay", entity))
        elif entity.kind.name == "wandering_trader":
            self.queue.discard(("trader_leash", entity))
            self.queue.discard(("trader_despawn", entity))
        if rec is None and entity.kind.name in ("trader_llama", "llama"):
            for trec in self._traders.values():
                if entity in trec.llamas:
                    trec.llamas.remove(entity)

    @staticmethod
    def _visible(cell):
        world, cx, cz = cell
        return any(p.connection.play_joined and not p.connection.closing and p.has_chunk(cx, cz)
                   for p in world.players)

    def _pause_egg(self, cell, key):
        # An egg has no living entity in the cell index. Retain its bounded reservation.
        if key not in self._paused.get(cell, ()):
            slot = self.queue.reserve(key)
            self._paused.setdefault(cell, {})[key] = slot
            if self._unwatch_eggs is None:
                self._unwatch_eggs = self.server.observe_block_commits(self._egg_edits)

    def _stop_egg_watch(self):
        if self._unwatch_eggs is not None and not self._paused:
            self._unwatch_eggs()
            self._unwatch_eggs = None

    def _egg_edits(self, world, changes, reset):
        if changes is None:
            for cell in tuple(self._paused):
                if cell[0] is world and (reset is None or cell[1:] == reset):
                    for slot in self._paused.pop(cell).values():
                        slot.abort()
            self._stop_egg_watch()
        else:
            for x, y, z, state in changes:
                cell = world, x // 16, z // 16
                if cell in self._paused and self._idata.block(state).name != "turtle_egg":
                    slot = self._take_paused(cell, ("turtle_egg", world, (x, y, z)))
                    if slot is not None:
                        slot.abort()

    def _take_paused(self, cell, key):
        waiting = self._paused.get(cell)
        if waiting:
            slot = waiting.pop(key, None)
            if not waiting:
                del self._paused[cell]
                self._stop_egg_watch()
            return slot

    def _cancel_activity(self, entity, kind):
        key = kind, entity
        if key in self.queue.pending:
            self.queue.discard(key)

    def _activity_kind(self, entity):
        state = self._states.get(entity)
        if state is None or entity.dead:
            return None
        if state.species == "panda" and (not entity.baby or 5 not in (state.main_gene, state.hidden_gene)):
            return None
        return _REPEATING.get(state.species)

    def _on_cell_change(self, entity, old, new):
        kind = self._activity_kind(entity)
        if kind is None:
            return
        if self._visible(new):
            self._schedule_activity(entity, kind, visible=True)
        else:
            self._cancel_activity(entity, kind)

    def _schedule_activity(self, entity, kind, *, visible=False):
        if not self._active or not self.entities.contains(entity) or entity.dead:
            return
        key = kind, entity
        if key in self.queue.pending or not (visible or self._visible(self.entities._cell(entity))):
            return
        try:
            self.queue.set(key, self.clock() + self.rng.uniform(*_INTERVALS[kind]))
        except MemoryError:
            # Optional behaviour must not interrupt chunk acknowledgement.
            return

    def _combined_flags(self, entity) -> int:
        base = self._prev_flags(entity) if self._prev_flags is not None else 0
        rec = self._traders.get(entity)
        if rec is not None and rec.invisible:
            base |= 0x20
        return base

    def _metadata(self, entity) -> tuple:
        st = self._states.get(entity)
        if st is None or st.species != "panda":
            return ()
        return ((20, 0, st.main_gene), (21, 0, st.hidden_gene))

    async def _send_to(self, player, pkt) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(pkt), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return False

    async def _broadcast_sound(self, inst, pos, name: str, cat: int = 7, vol: float = 1.0, pitch: float = 1.0, radius: float = 24.0) -> None:
        pkt = NamedSound(name, cat, pos, vol, pitch)
        r2 = radius * radius
        for p in tuple(inst.players):
            if p.connection.play_joined and not p.connection.closing:
                if sum((a - b) ** 2 for a, b in zip(p.position, pos)) <= r2:
                    await self._send_to(p, pkt)

    async def _broadcast_status(self, entity, status: int) -> None:
        pkt = EntityStatus(entity.entity_id, status)
        inst = entity.instance
        for p in tuple(inst.players):
            if p.connection.play_joined and not p.connection.closing:
                await self._send_to(p, pkt)

    async def _consume(self, player, hand: int, item: ItemStack) -> None:
        if player.game_mode != 0:
            return
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return
        slot = 45 if hand else 36 + inv.selected
        if inv.slots[slot] is None:
            return
        inv.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
        inv.bump()
        await self.inventory.refresh_inventory(player)

    def _drop_item(self, name: str, count: int = 1) -> ItemStack | None:
        try:
            return ItemStack(self.inventory.data.item_id(name), count)
        except ValueError:
            return None

    async def _spawn_drop(self, world, name: str, pos: tuple[float, float, float]) -> bool:
        if self.items is None or not self.items._active:
            return False
        stack = self._drop_item(name, 1)
        if stack is None:
            return False
        try:
            await self.items.spawn(world, stack, pos, (0.0, 0.15, 0.0))
            return True
        except MemoryError:
            return False

    # ------------------------------------------------------------------ Tracking & Mendel Genetics
    def _pick_allele(self) -> int:
        if self.rng.randrange(16) == 0:
            return self.rng.randrange(1, len(_PANDA_GENES))
        return 0

    @staticmethod
    def _displayed_gene(g1: int, g2: int) -> int:
        if g1 in _RECESSIVE_GENES and g1 != g2:
            return g2 if g2 not in _RECESSIVE_GENES else 0
        return g1

    def track(self, entity) -> None:
        if not self._active or entity is None or entity.dead:
            return
        sp = entity.kind.name
        if sp not in ("sniffer", "frog", "turtle", "panda", "wandering_trader"):
            return
        st = self._states.get(entity)
        if st is None:
            st = self._states[entity] = _BehaviorState(entity, sp)
            if sp == "panda":
                g1, g2 = self._pick_allele(), self._pick_allele()
                st.main_gene = self._displayed_gene(g1, g2)
                st.hidden_gene = g2
        if self.queue is None:
            return
        if sp in ("sniffer", "frog") or (sp == "panda" and entity.baby and 5 in (st.main_gene, st.hidden_gene)):
            self._schedule_activity(entity, _REPEATING[sp])
        elif sp == "wandering_trader" and entity not in self._traders:
            self.register_trader(entity, ())

    # ------------------------------------------------------------------ Sniffer
    async def dig_at(self, entity) -> str | None:
        if not self._active or entity is None or entity.dead or not self.entities.contains(entity):
            return None
        if entity.kind.name != "sniffer":
            return None
        world = entity.instance
        bx, by, bz = math.floor(entity.position[0]), math.floor(entity.position[1]) - 1, math.floor(entity.position[2])
        enc = world.encoder
        if not (enc.min_y <= by < enc.min_y + enc.height):
            return None
        bname = self._idata.block(world.get_block(bx, by, bz)).name
        if bname not in _SNIFFER_DIG_BLOCKS:
            return None
        seed_name = self.rng.choice(("torchflower_seeds", "pitcher_pod"))
        await self._broadcast_sound(world, entity.position, "minecraft:entity.sniffer.digging", 7, 1.0, 1.0)
        await self._spawn_drop(world, seed_name, (entity.position[0], entity.position[1] + 0.3, entity.position[2]))
        return seed_name

    # ------------------------------------------------------------------ Frog
    def _biome_froglight(self, world, x: int, z: int) -> str:
        gen = getattr(world, "generator", None)
        bname = gen.biome_at(x, z) if gen is not None and hasattr(gen, "biome_at") else "plains"
        bname = bname.removeprefix("minecraft:")
        if bname in _WARM_BIOMES:
            return "pearlescent_froglight"
        if bname in _COLD_BIOMES:
            return "verdant_froglight"
        return "ochre_froglight"

    async def eat_prey(self, frog, prey) -> str | None:
        if (
            not self._active
            or frog is None or prey is None
            or frog.dead or prey.dead
            or not self.entities.contains(frog)
            or not self.entities.contains(prey)
            or frog.instance is not prey.instance
        ):
            return None
        if frog.kind.name != "frog" or prey.kind.name not in ("slime", "magma_cube"):
            return None
        if math.dist(frog.position, prey.position) > 2.5:
            return None
        mob_ab = getattr(self.server, "_mob_abilities", None)
        size = 1
        if mob_ab is not None and (ast := mob_ab._states.get(prey)) is not None:
            size = ast.slime_size
        if size != 1:
            return None

        world = frog.instance
        drop_pos = prey.position
        drop_name = "slime_ball" if prey.kind.name == "slime" else self._biome_froglight(world, math.floor(drop_pos[0]), math.floor(drop_pos[2]))
        await self.entities.remove(prey)
        await self._broadcast_sound(world, frog.position, "minecraft:entity.frog.eat", 7, 1.0, 1.0)
        await self._spawn_drop(world, drop_name, (drop_pos[0], drop_pos[1] + 0.25, drop_pos[2]))
        return drop_name

    # ------------------------------------------------------------------ Turtle
    async def lay_eggs(self, turtle) -> tuple[int, int, int] | None:
        if not self._active or turtle is None or turtle.dead or not self.entities.contains(turtle):
            return None
        if turtle.kind.name != "turtle":
            return None
        world = turtle.instance
        enc = world.encoder
        tx, ty, tz = math.floor(turtle.position[0]), math.floor(turtle.position[1]), math.floor(turtle.position[2])
        target: tuple[int, int, int] | None = None
        for dy in range(-2, 3):
            y = ty + dy
            if not (enc.min_y <= y < enc.min_y + enc.height - 1):
                continue
            for dz in range(-3, 4):
                for dx in range(-3, 4):
                    if self._idata.block(world.get_block(tx + dx, y, tz + dz)).name == "sand":
                        if world.get_block(tx + dx, y + 1, tz + dz) in AIR_STATES:
                            target = (tx + dx, y + 1, tz + dz)
                            break
                if target is not None:
                    break
            if target is not None:
                break
        if target is None:
            return None

        egg_blk = self._idata.by_name["turtle_egg"]
        old_st = world.get_block(*target)
        new_st = egg_blk.state(eggs=self.rng.randint(1, 4), hatch=0)
        try:
            slot = self.queue.reserve(("turtle_egg", world, target))
        except MemoryError:
            return None
        try:
            if not world.set_block(*target, new_st):
                return None
            slot.commit(self.clock() + 30.0)
        except MemoryError:
            return None
        finally:
            slot.abort()
        st = self._states.get(turtle)
        if st is not None:
            st.has_egg = False
        await publish_changes(world, {target: new_st}, {target: old_st})
        await self._broadcast_sound(world, turtle.position, "minecraft:entity.turtle.lay_egg", 7, 1.0, 1.0)
        return target

    def _hatch_positions(self, world, pos, count):
        """Plan a complete clutch inside the block that is about to disappear."""
        if len(self.entities._entities) + count > self.entities.max_entities:
            return ()
        kind = baby_entity_types()["turtle"][0]
        radius = kind.width * 0.5
        x, y, z = pos
        points = []
        collision = ItemPhysics()
        cache = {(world, x, y, z): 0}
        for dx, dz in ((.25, .25), (.75, .25), (.25, .75), (.75, .75)):
            px, pz = x + dx, z + dz
            body = (px-radius, y, pz-radius, px+radius, y+kind.height, pz+radius)
            if self.entities._intersects_body(world, body) or not collision.clear(world, body, cache):
                continue
            points.append((px, float(y), pz))
            if len(points) == count:
                return points
        return ()

    def _hatch(self, world, pos, count):
        points = self._hatch_positions(world, pos, count)
        if not points:
            return False
        babies = []
        committed = False
        try:
            for point in points:
                baby = self.entities.create(world, "turtle", point, max_health=30.0, baby=True)
                babies.append(baby)
                if self.age is not None and self.age._active:
                    self.age.track(baby)
            committed = world.set_block(*pos, 0)
            return committed
        except MemoryError:
            return False
        finally:
            if not committed:
                for baby in babies:
                    self.entities._retire(baby)

    async def step_egg(self, world, pos: tuple[int, int, int]) -> str:
        if not self._active or self.server.instances.get(world.name) is not world:
            return "missing"
        key = ("turtle_egg", world, pos)
        cell = world, pos[0] // 16, pos[2] // 16
        slot = self._take_paused(cell, key)
        if slot is not None:
            slot.abort()
        self.queue.discard(key)
        enc = world.encoder
        if not (enc.min_y <= pos[1] < enc.min_y + enc.height):
            return "missing"
        st = world.get_block(*pos)
        blk = self._idata.block(st)
        if blk.name != "turtle_egg":
            return "missing"
        props = blk.properties(st)
        hatch = int(props.get("hatch", 0))
        eggs = int(props.get("eggs", 1))
        # Register the next attempt before editing. A full store or occupied nest
        # leaves the egg intact and must not stop unrelated deadline callbacks.
        try:
            self.queue.set(key, self.clock() + 30.0)
        except MemoryError:
            return "blocked"
        if pos[1] == enc.min_y or self._idata.block(world.get_block(pos[0], pos[1]-1, pos[2])).name != "sand":
            return "blocked"
        if hatch < 2:
            new_st = blk.state(st, hatch=hatch + 1)
            try:
                if not world.set_block(*pos, new_st):
                    return "blocked"
            except MemoryError:
                return "blocked"
            sound = "minecraft:entity.turtle.egg_crack"
        else:
            if not self._hatch(world, pos, eggs):
                return "blocked"
            self.queue.discard(key)
            new_st = 0
            sound = "minecraft:entity.turtle.egg_hatch"
        await publish_changes(world, {pos: new_st}, {pos: st})
        if hatch >= 2:
            await self.entities.refresh(instance=world)
        await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), sound, 8, 1.0, 1.0)
        return "hatched" if hatch >= 2 else "cracked"

    async def on_baby_changed(self, event: EntityBabyChangedEvent) -> None:
        if not self._active or event.baby:
            return
        if event.entity.kind.name == "panda":
            self._cancel_activity(event.entity, "panda_sneeze")
        elif event.entity.kind.name == "turtle":
            await self._spawn_drop(event.entity.instance, "turtle_scute", event.entity.position)

    # ------------------------------------------------------------------ Panda
    async def assign_genes(self, panda, parent_a=None, parent_b=None) -> tuple[int, int]:
        st = self._states.get(panda)
        if st is None:
            st = self._states[panda] = _BehaviorState(panda, "panda")
        sa = self._states.get(parent_a) if parent_a is not None else None
        sb = self._states.get(parent_b) if parent_b is not None else None
        if sa is not None and sb is not None:
            g1 = self.rng.choice((sa.main_gene, sa.hidden_gene))
            g2 = self.rng.choice((sb.main_gene, sb.hidden_gene))
            if self.rng.randrange(32) == 0:
                g1 = self.rng.randrange(len(_PANDA_GENES))
            if self.rng.randrange(32) == 0:
                g2 = self.rng.randrange(len(_PANDA_GENES))
        else:
            g1, g2 = self._pick_allele(), self._pick_allele()
        st.main_gene = self._displayed_gene(g1, g2)
        st.hidden_gene = g2
        if self.entities.contains(panda):
            await self.entities.refresh_metadata(panda)
        if panda.baby and 5 in (st.main_gene, st.hidden_gene):
            self._schedule_activity(panda, "panda_sneeze")
        else:
            self._cancel_activity(panda, "panda_sneeze")
        return (st.main_gene, st.hidden_gene)

    async def trigger_sneeze(self, panda, *, force_drop: bool = False) -> bool:
        if not self._active or panda is None or panda.dead or not self.entities.contains(panda):
            return False
        if panda.kind.name != "panda":
            return False
        await self._broadcast_sound(panda.instance, panda.position, "minecraft:entity.panda.sneeze", 7, 1.0, 1.0)
        if force_drop or self.rng.randrange(700) == 0:
            await self._spawn_drop(panda.instance, "slime_ball", (panda.position[0], panda.position[1] + 0.3, panda.position[2]))
            return True
        return False

    # ------------------------------------------------------------------ Wandering Trader Lifecycle
    def register_trader(self, trader, llamas=()) -> bool:
        if (not self._active or trader is None or trader.kind.name != "wandering_trader"
                or not self.entities.contains(trader) or trader.dead):
            return False
        leash = expiry = None
        try:
            leash = self.queue.reserve(("trader_leash", trader))
            expiry = self.queue.reserve(("trader_despawn", trader))
            now = self.clock()
            leash.commit(now)
            expiry.commit(now + 2400.0)
        except MemoryError:
            return False
        finally:
            if leash is not None:
                leash.abort()
            if expiry is not None:
                expiry.abort()
        self._states.setdefault(trader, _BehaviorState(trader, "wandering_trader"))
        self._traders[trader] = _TraderRecord(trader=trader, llamas=[l for l in llamas[:2] if l is not None])
        return True

    async def sync_trader_leashes(self, trader, *, player=None) -> None:
        rec = self._traders.get(trader)
        if rec is None or not self.entities.contains(trader):
            return
        inst = trader.instance
        peers = (player,) if player is not None else tuple(inst.players)
        for llama in tuple(rec.llamas):
            if not self.entities.contains(llama) or llama.dead or llama.instance is not inst:
                continue
            pkt = AttachEntity(llama.entity_id, trader.entity_id)
            for peer in peers:
                if peer.instance is inst and peer.connection.play_joined and not peer.connection.closing:
                    await self._send_to(peer, pkt)

    async def update_trader_visibility(self, world, time_of_day: int) -> None:
        night = 12000 <= (time_of_day % 24000) < 23500
        for rec in tuple(self._traders.values()):
            tr = rec.trader
            if tr.instance is not world or tr.dead or not self.entities.contains(tr):
                continue
            if night and not rec.invisible:
                rec.invisible = True
                await self.entities.refresh_metadata(tr)
                await self._broadcast_sound(world, tr.position, "minecraft:entity.wandering_trader.drink_potion", 7, 1.0, 1.0)
            elif not night and rec.invisible:
                rec.invisible = False
                await self.entities.refresh_metadata(tr)
                await self._broadcast_sound(world, tr.position, "minecraft:entity.wandering_trader.drink_milk", 7, 1.0, 1.0)

    async def despawn_trader(self, trader) -> None:
        rec = self._traders.pop(trader, None)
        if rec is None:
            return
        for llama in rec.llamas:
            if self.entities.contains(llama):
                await self.entities.remove(llama)
        if self.entities.contains(trader):
            await self.entities.remove(trader)

    # ------------------------------------------------------------------ Interactions & Events
    def _mate(self, entity):
        # Select synchronously. An inventory or metadata write can move or retire a parent.
        if not self._active or not self.entities.contains(entity) or entity.dead or entity.baby:
            return None
        state = self._states.get(entity)
        if state is None or not state.in_love or state.has_egg:
            return None
        mate = None
        for other in self.entities._nearby_species(entity.instance, entity.position, 8., entity.kind.name):
            if other is entity or other.baby:
                continue
            partner = self._states.get(other)
            if partner is not None and partner.in_love and not partner.has_egg:
                if mate is None or other.entity_id < mate.entity_id:
                    mate = other
        return mate

    def _schedule_laying(self, turtle):
        key = ("turtle_lay", turtle)
        if key in self.queue.pending or key in self.queue.running:
            return
        try:
            self.queue.set(key, self.clock() + 1.5)
        except MemoryError:
            # Keep the clutch. A subsequent interaction can retry without spending food.
            return

    async def on_interact(self, event: PlayerEntityInteractEvent) -> None:
        if not self._active or event.cancelled or event.handled:
            return
        ent = event.entity
        if not self.entities.contains(ent) or ent.dead or ent.instance is not event.player.instance:
            return
        sp = ent.kind.name
        if sp not in ("turtle", "panda"):
            return
        player = event.player
        if player.game_mode == 3 or math.dist(player.position, ent.position) > 6.0:
            return
        inv = self.inventory.inventories.get(player)
        if inv is None:
            return
        slot = 45 if event.hand else 36 + inv.selected
        item = inv.slots[slot]
        if item is None or item != event.item:
            return

        if sp == "turtle" and not ent.baby and item.item_id == self._seagrass_id:
            event.handled = True
            st = self._states.get(ent)
            if st is None:
                st = self._states[ent] = _BehaviorState(ent, "turtle")
            if st.has_egg:
                self._schedule_laying(ent)
                return
            if st.in_love:
                return
            st.in_love = True
            await self._consume(player, event.hand, item)
            if not self._active or not self.entities.contains(ent) or ent.dead:
                return
            await self._broadcast_status(ent, 18)
            other = self._mate(ent)
            if other is not None:
                st.in_love = self._states[other].in_love = False
                st.has_egg = True
                self._schedule_laying(ent)
            return

        if sp == "panda" and not ent.baby and item.item_id == self._bamboo_id:
            event.handled = True
            await self._consume(player, event.hand, item)
            if not self._active or not self.entities.contains(ent) or ent.dead:
                return
            if ent.health < ent.max_health:
                await self.entities.heal(ent, 2.0)
                if not self._active or not self.entities.contains(ent) or ent.dead:
                    return
            st = self._states.setdefault(ent, _BehaviorState(ent, "panda"))
            st.in_love = True
            await self._broadcast_status(ent, 18)
            other = self._mate(ent)
            if other is not None and len(self.entities._entities) < self.entities.max_entities:
                st.in_love = self._states[other].in_love = False
                baby = self.entities.create(ent.instance, "panda", ent.position, max_health=20.0, baby=True)
                if self.age is not None and self.age._active:
                    self.age.track(baby)
                await self.assign_genes(baby, parent_a=ent, parent_b=other)
                await self.entities.refresh(instance=ent.instance)

    async def on_time_event(self, event: InstanceTimeEvent) -> None:
        if not self._active or not self._traders:
            return
        await self.update_trader_visibility(event.instance, event.instance.time_of_day)

    async def on_view(self, event: PlayerViewEvent) -> None:
        if not self._active:
            return
        if self._paused or self._states:
            for cx, cz in event.confirmed:
                cell = event.player.instance, cx, cz
                waiting = self._paused.pop(cell, None)
                if waiting:
                    for reservation in waiting.values():
                        reservation.commit(self.clock())
                    self._stop_egg_watch()
                # Only newly confirmed cells can wake recurring activities. Distant
                # entities keep no timers, reservations or second spatial index.
                for identity in self.entities._cells.get(cell, ()):
                    entity = self.entities.get(identity)
                    kind = self._activity_kind(entity)
                    if kind is not None and (kind, entity) not in self.queue.running:
                        self._schedule_activity(entity, kind, visible=True)
        if not self._traders:
            return
        for rec in tuple(self._traders.values()):
            if rec.trader.instance is event.player.instance:
                await self.sync_trader_leashes(rec.trader, player=event.player)

    async def _on_deadline(self, key: tuple) -> None:
        if not self._active:
            return
        kind = key[0]
        if kind in _INTERVALS:
            ent = key[1]
            if not self.entities.contains(ent) or ent.dead or (kind == "panda_sneeze" and not ent.baby):
                return
            cell = self.entities._cell(ent)
            if not self._visible(cell):
                return
            if kind == "sniffer_dig":
                await self.dig_at(ent)
            elif kind == "frog_hunt":
                nearby = (prey for species in ("slime", "magma_cube")
                          for prey in self.entities._nearby_species(ent.instance, ent.position, 2.5, species))
                for prey in sorted(nearby, key=lambda e: e.entity_id):
                    if await self.eat_prey(ent, prey) is not None:
                        break
            else:
                await self.trigger_sneeze(ent)
                if not ent.baby:
                    return
            self._schedule_activity(ent, kind)
        elif kind == "turtle_lay":
            await self.lay_eggs(key[1])
        elif kind == "turtle_egg":
            _, world, pos = key
            cell = world, pos[0] // 16, pos[2] // 16
            if not self._visible(cell):
                if self._idata.block(world.get_block(*pos)).name == "turtle_egg":
                    self._pause_egg(cell, key)
                return
            await self.step_egg(world, pos)
        elif kind == "trader_leash":
            await self.sync_trader_leashes(key[1])
        elif kind == "trader_despawn":
            await self.despawn_trader(key[1])
