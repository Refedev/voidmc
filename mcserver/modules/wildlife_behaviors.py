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
from .block_interaction import broadcast_changes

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
        self.server = None
        self._context = None

    async def close(self) -> None:
        self._active = False
        if self.queue is not None:
            await self.queue.close()

    def _remove_instance(self, inst) -> None:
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
        if self.queue is not None:
            for kind in ("sniffer_dig", "frog_hunt", "turtle_lay", "panda_sneeze", "trader_leash", "trader_despawn"):
                self.queue.discard((kind, entity))
        if rec is None:
            for trec in self._traders.values():
                if entity in trec.llamas:
                    trec.llamas.remove(entity)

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
        now = self.clock()
        if sp == "sniffer":
            self.queue.set(("sniffer_dig", entity), now + self.rng.uniform(45.0, 90.0))
        elif sp == "frog":
            self.queue.set(("frog_hunt", entity), now + self.rng.uniform(2.0, 4.0))
        elif sp == "panda" and entity.baby and (st.main_gene == 5 or st.hidden_gene == 5):
            self.queue.set(("panda_sneeze", entity), now + self.rng.uniform(15.0, 30.0))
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

        st = self._states.get(turtle)
        if st is not None:
            st.has_egg = False
        egg_blk = self._idata.by_name["turtle_egg"]
        old_st = world.get_block(*target)
        new_st = egg_blk.state(eggs=self.rng.randint(1, 4), hatch=0)
        world.set_blocks(((*target, new_st, False),), expected={target: old_st})
        await broadcast_changes(world, {target: new_st}, previous={target: old_st})
        await self._broadcast_sound(world, turtle.position, "minecraft:entity.turtle.lay_egg", 7, 1.0, 1.0)
        if self.queue is not None:
            self.queue.set(("turtle_egg", world, target), self.clock() + 30.0)
        return target

    async def step_egg(self, world, pos: tuple[int, int, int]) -> str:
        if not self._active:
            return "missing"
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
        if hatch < 2:
            new_st = blk.state(st, hatch=hatch + 1)
            world.set_blocks(((*pos, new_st, False),), expected={pos: st})
            await broadcast_changes(world, {pos: new_st}, previous={pos: st})
            await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:entity.turtle.egg_crack", 8, 1.0, 1.0)
            if self.queue is not None:
                self.queue.set(("turtle_egg", world, pos), self.clock() + 30.0)
            return "cracked"
        world.set_blocks(((*pos, 0, False),), expected={pos: st})
        await broadcast_changes(world, {pos: 0}, previous={pos: st})
        await self._broadcast_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), "minecraft:entity.turtle.egg_hatch", 8, 1.0, 1.0)
        for i in range(eggs):
            if len(self.entities._entities) >= self.entities.max_entities:
                break
            baby = await self.entities.spawn(
                world, "turtle",
                (pos[0] + 0.35 + 0.15 * (i % 2), float(pos[1]), pos[2] + 0.35 + 0.15 * (i // 2)),
                max_health=30.0, baby=True,
            )
            if self.age is not None and getattr(self.age, "_active", False):
                self.age.track(baby)
        return "hatched"

    async def on_baby_changed(self, event: EntityBabyChangedEvent) -> None:
        if not self._active or event.baby:
            return
        if event.entity.kind.name == "turtle":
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
        if self.queue is not None and panda.baby and (st.main_gene == 5 or st.hidden_gene == 5):
            self.queue.set(("panda_sneeze", panda), self.clock() + self.rng.uniform(15.0, 30.0))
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
    def register_trader(self, trader, llamas=()) -> None:
        if not self._active or trader is None or trader.kind.name != "wandering_trader":
            return
        self._states.setdefault(trader, _BehaviorState(trader, "wandering_trader"))
        self._traders[trader] = _TraderRecord(trader=trader, llamas=[l for l in llamas[:2] if l is not None])
        if self.queue is not None:
            now = self.clock()
            self.queue.set(("trader_leash", trader), now)
            self.queue.set(("trader_despawn", trader), now + 2400.0)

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
            await self._consume(player, event.hand, item)
            st = self._states.setdefault(ent, _BehaviorState(ent, "turtle"))
            if st.has_egg:
                return
            st.in_love = True
            await self._broadcast_status(ent, 18)
            for other in tuple(self.entities._entities.values()):
                if other is ent or other.instance is not ent.instance or other.dead or other.baby or other.kind.name != "turtle":
                    continue
                ost = self._states.get(other)
                if ost is not None and ost.in_love and not ost.has_egg and math.dist(other.position, ent.position) <= 8.0:
                    st.in_love = False
                    ost.in_love = False
                    st.has_egg = True
                    if self.queue is not None:
                        self.queue.set(("turtle_lay", ent), self.clock() + 1.5)
                    break
            return

        if sp == "panda" and not ent.baby and item.item_id == self._bamboo_id:
            event.handled = True
            await self._consume(player, event.hand, item)
            if ent.health < ent.max_health:
                await self.entities.heal(ent, 2.0)
            st = self._states.setdefault(ent, _BehaviorState(ent, "panda"))
            st.in_love = True
            await self._broadcast_status(ent, 18)
            for other in tuple(self.entities._entities.values()):
                if other is ent or other.instance is not ent.instance or other.dead or other.baby or other.kind.name != "panda":
                    continue
                ost = self._states.get(other)
                if ost is not None and ost.in_love and math.dist(other.position, ent.position) <= 8.0:
                    st.in_love = False
                    ost.in_love = False
                    if len(self.entities._entities) < self.entities.max_entities:
                        baby = await self.entities.spawn(ent.instance, "panda", ent.position, max_health=20.0, baby=True)
                        await self.assign_genes(baby, parent_a=ent, parent_b=other)
                        if self.age is not None and getattr(self.age, "_active", False):
                            self.age.track(baby)
                    break

    async def on_time_event(self, event: InstanceTimeEvent) -> None:
        if not self._active or not self._traders:
            return
        await self.update_trader_visibility(event.instance, event.instance.time_of_day)

    async def on_view(self, event: PlayerViewEvent) -> None:
        if not self._active or not self._traders:
            return
        for rec in tuple(self._traders.values()):
            if rec.trader.instance is event.player.instance:
                await self.sync_trader_leashes(rec.trader, player=event.player)

    async def _on_deadline(self, key: tuple) -> None:
        if not self._active:
            return
        kind = key[0]
        if kind == "sniffer_dig":
            ent = key[1]
            if self.entities.contains(ent) and not ent.dead:
                await self.dig_at(ent)
                if self.queue is not None:
                    self.queue.set(key, self.clock() + self.rng.uniform(45.0, 90.0))
        elif kind == "frog_hunt":
            ent = key[1]
            if self.entities.contains(ent) and not ent.dead:
                for prey in tuple(self.entities._entities.values()):
                    if prey.instance is ent.instance and not prey.dead and prey.kind.name in ("slime", "magma_cube"):
                        if math.dist(ent.position, prey.position) <= 2.5:
                            if await self.eat_prey(ent, prey) is not None:
                                break
                if self.queue is not None and self.entities.contains(ent):
                    self.queue.set(key, self.clock() + self.rng.uniform(2.0, 4.0))
        elif kind == "turtle_lay":
            await self.lay_eggs(key[1])
        elif kind == "turtle_egg":
            await self.step_egg(key[1], key[2])
        elif kind == "panda_sneeze":
            ent = key[1]
            if self.entities.contains(ent) and not ent.dead:
                await self.trigger_sneeze(ent)
                if self.queue is not None and ent.baby:
                    self.queue.set(key, self.clock() + self.rng.uniform(15.0, 30.0))
        elif kind == "trader_leash":
            await self.sync_trader_leashes(key[1])
        elif kind == "trader_despawn":
            await self.despawn_trader(key[1])
