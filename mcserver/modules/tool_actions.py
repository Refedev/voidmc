"""Opt-in tool right-click actions: Flint & Steel / Fire Charge ignition, Axe stripping, Shovel flattening & extinguishing."""
from __future__ import annotations

import random

from ..interaction_data import interaction_data
from ..world.copper import prev_oxidation, unwax_state, wax_state
from ..world.durability import damage_stack
from .block_interaction import broadcast_block_event, broadcast_block_sound
from .block_rules import FACES, BlockPlan, _Context, offset
from .inventory import copy_inventory

_FLATTENABLE = frozenset((
    "grass_block",
    "dirt",
    "coarse_dirt",
    "rooted_dirt",
    "podzol",
    "mycelium",
))

_SOUL_BASES = frozenset(("soul_sand", "soul_soil"))

_AXE_NAMES = (
    "wooden_axe", "stone_axe", "copper_axe", "iron_axe",
    "golden_axe", "diamond_axe", "netherite_axe",
)
_SHOVEL_NAMES = (
    "wooden_shovel", "stone_shovel", "copper_shovel", "iron_shovel",
    "golden_shovel", "diamond_shovel", "netherite_shovel",
)


class ToolActionsModule:
    """Right-click actions for Flint & Steel, Fire Charge, Axes, and Shovels."""

    def __init__(self, inventory, *, rng=None) -> None:
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.rng = random.Random() if rng is None else rng
        self._context = None
        self._active = False
        self.interactions = None
        self._flint = -1
        self._charge = -1
        self._honeycomb = -1
        self._axes: frozenset[int] = frozenset()
        self._shovels: frozenset[int] = frozenset()
        self._unbreaking = -1
        self._fire_state = 0
        self._soul_fire_state = 0
        self._dirt_path_state = 0

    def setup(self, context) -> None:
        server = context.server
        if self._active or server.has_service("tool_actions"):
            raise ValueError("only one tool_actions module may be installed")
        parent = self.inventory._context
        if parent is None or parent._closed or parent.server is not server:
            raise ValueError("install matching PlayerInventoryModule first")
        self._context = context
        self._active = True
        self.interactions = interaction_data()
        gdata = self.inventory.data

        def _try_id(name: str) -> int | None:
            try:
                return gdata.item_id(name)
            except ValueError:
                return None

        self._flint = _try_id("flint_and_steel") or -1
        self._charge = _try_id("fire_charge") or -1
        self._honeycomb = _try_id("honeycomb") or -1
        self._axes = frozenset(i for n in _AXE_NAMES if (i := _try_id(n)) is not None)
        self._shovels = frozenset(i for n in _SHOVEL_NAMES if (i := _try_id(n)) is not None)
        self._unbreaking = server.registries.index_of("minecraft:enchantment", "minecraft:unbreaking")
        self._fire_state = self.interactions.by_name["fire"].default
        self._soul_fire_state = self.interactions.by_name["soul_fire"].default
        self._dirt_path_state = self.interactions.by_name["dirt_path"].default

        server._tool_actions = self
        context.provide("tool_actions", self)
        context.add_cleanup(self._clear)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))

    def _clear(self) -> None:
        self._active = False
        if self._context is not None and getattr(self._context.server, "_tool_actions", None) is self:
            delattr(self._context.server, "_tool_actions")
        self._context = None

    def _wear_tool(self, actions, inv, slot: int, item, mode: int):
        inv_plan = copy_inventory(inv)
        if mode == 0:
            maximum = actions.data.item_info(item.item_id)[0]
            if maximum > 0:
                inv_plan.slots[slot] = damage_stack(item, 1, maximum, self._unbreaking, self.rng)
        return inv_plan

    async def use(self, actions, player, inv, item, slot: int, pos, adjacent, face: int, hand: int) -> bool:
        if not self._active or item is None or player.game_mode not in (0, 1):
            return False
        world = player.instance
        if world is None or not actions.in_view(player, pos):
            return False
        state = world.get_block(*pos)
        block = self.interactions.block(state)
        bname = block.name
        mode = player.game_mode

        # 1. Flint & Steel / Fire Charge
        if item.item_id in (self._flint, self._charge):
            tnt = getattr(world.server, "_tnt", None)
            if tnt is not None and state in tnt.states:
                return False
            is_flint = item.item_id == self._flint
            sound = "minecraft:item.flintandsteel.use" if is_flint else "minecraft:item.firecharge.use"

            if bname in ("campfire", "soul_campfire"):
                props = block.properties(state)
                if props.get("lit") is False and props.get("waterlogged") is False:
                    new_state = block.state(state, lit=True)
                    ctx = _Context(world)
                    ctx.put(pos, new_state)
                    plan = BlockPlan(ctx, "interact", (pos,))
                    inv_plan = self._wear_tool(actions, inv, slot, item, mode) if is_flint else copy_inventory(inv)
                    if not is_flint and mode == 0:
                        inv_plan.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
                    await actions._commit_item_plan(player, inv, plan, inv_plan, None, "ignite_campfire")
                    if world.get_block(*pos) == new_state:
                        await broadcast_block_sound(world, pos, (sound, 8, 1.0, 1.0, 16.0))
                    return True
                return False

            if not actions.in_view(player, adjacent):
                return False
            e = world.encoder
            ax, ay, az = adjacent
            if not (abs(ax) < 30_000_000 and abs(az) < 30_000_000 and e.min_y <= ay < e.min_y + e.height):
                return False
            if world.get_block(ax, ay, az) != 0:
                return False
            fire_phys = getattr(world.server, "_fire_physics", None)
            if fire_phys is not None and fire_phys._active:
                fire_st = fire_phys.compute_fire_state(world, adjacent, age=0)
                if fire_st == 0:
                    return False
            else:
                below_state = world.get_block(ax, ay - 1, az) if ay > e.min_y else 0
                below_name = self.interactions.block(below_state).name
                supported = self.interactions.supports(below_state, 1) or any(
                    actions.in_view(player, offset(adjacent, d)) and self.interactions.full_cube(world.get_block(*offset(adjacent, d)))
                    for d in FACES
                )
                if not supported:
                    return False
                fire_st = self._soul_fire_state if below_name in _SOUL_BASES else self._fire_state
            ctx = _Context(world)
            ctx.put(adjacent, fire_st)
            plan = BlockPlan(ctx, "place", (adjacent,))
            inv_plan = self._wear_tool(actions, inv, slot, item, mode) if is_flint else copy_inventory(inv)
            if not is_flint and mode == 0:
                inv_plan.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
            await actions._commit_item_plan(player, inv, plan, inv_plan, None, "ignite")
            if world.get_block(*adjacent) == fire_st:
                await broadcast_block_sound(world, adjacent, (sound, 8, 1.0, 1.0, 16.0))
            return True

        # 2. Axe log/stem stripping, copper de-waxing & scraping
        if item.item_id in self._axes:
            if not bname.startswith("stripped_"):
                stripped_block = self.interactions.by_name.get("stripped_" + bname)
                if stripped_block is not None:
                    props = block.properties(state)
                    new_state = stripped_block.default
                    if "axis" in props and stripped_block.has("axis"):
                        new_state = stripped_block.state(new_state, axis=props["axis"])
                    ctx = _Context(world)
                    ctx.put(pos, new_state)
                    plan = BlockPlan(ctx, "interact", (pos,))
                    inv_plan = self._wear_tool(actions, inv, slot, item, mode)
                    await actions._commit_item_plan(player, inv, plan, inv_plan, None, "axe_strip")
                    if world.get_block(*pos) == new_state:
                        await broadcast_block_sound(world, pos, ("minecraft:item.axe.strip", 8, 1.0, 1.0, 16.0))
                    return True

            unwax = unwax_state(state)
            if unwax is not None:
                ctx = _Context(world)
                ctx.put(pos, unwax)
                plan = BlockPlan(ctx, "interact", (pos,))
                inv_plan = self._wear_tool(actions, inv, slot, item, mode)
                await actions._commit_item_plan(player, inv, plan, inv_plan, None, "axe_wax_off")
                if world.get_block(*pos) == unwax:
                    await broadcast_block_sound(world, pos, ("minecraft:item.axe.wax_off", 8, 1.0, 1.0, 16.0))
                    await broadcast_block_event(world, pos, 3004, 0)
                return True

            prev = prev_oxidation(state)
            if prev is not None:
                ctx = _Context(world)
                ctx.put(pos, prev)
                plan = BlockPlan(ctx, "interact", (pos,))
                inv_plan = self._wear_tool(actions, inv, slot, item, mode)
                await actions._commit_item_plan(player, inv, plan, inv_plan, None, "axe_scrape")
                if world.get_block(*pos) == prev:
                    await broadcast_block_sound(world, pos, ("minecraft:item.axe.scrape", 8, 1.0, 1.0, 16.0))
                    await broadcast_block_event(world, pos, 3005, 0)
                return True
            return False

        # 2b. Honeycomb copper waxing
        if item.item_id == self._honeycomb:
            waxed = wax_state(state)
            if waxed is None:
                return False
            ctx = _Context(world)
            ctx.put(pos, waxed)
            plan = BlockPlan(ctx, "interact", (pos,))
            inv_plan = copy_inventory(inv)
            if mode == 0:
                inv_plan.slots[slot] = item.with_count(item.count - 1) if item.count > 1 else None
            await actions._commit_item_plan(player, inv, plan, inv_plan, None, "wax_copper")
            if world.get_block(*pos) == waxed:
                await broadcast_block_sound(world, pos, ("minecraft:item.honeycomb.wax_on", 8, 1.0, 1.0, 16.0))
                await broadcast_block_event(world, pos, 3003, 0)
            return True

        # 3. Shovel campfire extinguish & dirt path flattening
        if item.item_id in self._shovels:
            if bname in ("campfire", "soul_campfire"):
                props = block.properties(state)
                if props.get("lit") is True:
                    new_state = block.state(state, lit=False)
                    ctx = _Context(world)
                    ctx.put(pos, new_state)
                    plan = BlockPlan(ctx, "interact", (pos,))
                    inv_plan = self._wear_tool(actions, inv, slot, item, mode)
                    await actions._commit_item_plan(player, inv, plan, inv_plan, None, "extinguish_campfire")
                    if world.get_block(*pos) == new_state:
                        await broadcast_block_sound(world, pos, ("minecraft:block.fire.extinguish", 8, 1.0, 1.0, 16.0))
                    return True
                return False

            if bname in _FLATTENABLE and face != 0:
                px, py, pz = pos
                e = world.encoder
                if py + 1 < e.min_y + e.height and world.get_block(px, py + 1, pz) == 0:
                    ctx = _Context(world)
                    ctx.put(pos, self._dirt_path_state)
                    plan = BlockPlan(ctx, "interact", (pos,))
                    inv_plan = self._wear_tool(actions, inv, slot, item, mode)
                    await actions._commit_item_plan(player, inv, plan, inv_plan, None, "flatten")
                    if world.get_block(*pos) == self._dirt_path_state:
                        await broadcast_block_sound(world, pos, ("minecraft:item.shovel.flatten", 8, 1.0, 1.0, 16.0))
                    return True

        return False
