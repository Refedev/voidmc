"""Opt-in 26.1 Villager & Wandering Trader trading UI (`merchant`, menu ID 19)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random

from ..events import (
    EntityDeathEvent,
    InventoryChangeEvent,
    InventoryPacketEvent,
    InventoryScreenEvent,
    PacketReceiveEvent,
    PlayerDeathEvent,
    PlayerEntityInteractEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
    PlayerWorldResetEvent,
)
from ..protocol import nbt
from ..protocol.packets.effects import NamedSound
from ..protocol.packets.gameplay import (
    CloseContainer,
    CloseScreen,
    ContainerClick,
    ContainerContent,
    ItemStack,
    OpenScreen,
)
from ..protocol.packets.protocol_extra import SelectTrade, TradeList, TradeOffer
from .inventory import InventoryClicks, prepare_drops, snapshot

MERCHANT_MENU_ID = 19

_DEFAULT_VILLAGER_OFFERS: tuple[tuple[str, int, str | None, int, str, int, int, int], ...] = (
    ("wheat", 20, None, 0, "emerald", 1, 16, 2),
    ("coal", 15, None, 0, "emerald", 1, 16, 2),
    ("iron_ingot", 4, None, 0, "emerald", 1, 12, 5),
    ("emerald", 1, None, 0, "bread", 6, 16, 1),
    ("emerald", 1, None, 0, "arrow", 16, 12, 2),
    ("emerald", 3, None, 0, "golden_carrot", 3, 12, 5),
    ("emerald", 5, None, 0, "ender_pearl", 1, 8, 10),
    ("emerald", 18, None, 0, "diamond_pickaxe", 1, 3, 15),
)

_DEFAULT_WANDERING_OFFERS: tuple[tuple[str, int, str | None, int, str, int, int, int], ...] = (
    ("emerald", 5, None, 0, "oak_sapling", 1, 8, 1),
    ("emerald", 4, None, 0, "slime_ball", 1, 5, 1),
    ("emerald", 6, None, 0, "blue_ice", 1, 6, 1),
    ("emerald", 5, None, 0, "ender_pearl", 1, 5, 1),
    ("emerald", 2, None, 0, "glowstone", 1, 5, 1),
)


@dataclass(slots=True)
class _MutableOffer:
    offer: TradeOffer
    uses: int = 0

    def to_wire(self) -> TradeOffer:
        return TradeOffer(
            input1_id=self.offer.input1_id,
            input1_count=self.offer.input1_count,
            output=self.offer.output,
            input2_id=self.offer.input2_id,
            input2_count=self.offer.input2_count,
            disabled=self.uses >= self.offer.max_uses,
            uses=self.uses,
            max_uses=self.offer.max_uses,
            xp=self.offer.xp,
            special_price=self.offer.special_price,
            price_multiplier=self.offer.price_multiplier,
            demand=self.offer.demand,
        )


@dataclass(slots=True)
class _MerchantData:
    offers: list[_MutableOffer] = field(default_factory=list)
    level: int = 1
    xp: int = 0
    is_regular: bool = True


@dataclass(slots=True, eq=False)
class _MerchantSession:
    player: object
    inventory: object
    entity: object
    window: int
    instance: object
    merchant: _MerchantData
    slots: list
    selected_trade: int = 0
    state: int = 0
    drag: int = -1
    drag_slots: int = 0
    closed: bool = False


class _MerchantPlan(InventoryClicks):
    __slots__ = ("slots", "cursor", "state", "drag", "drag_slots", "creative")

    def __init__(self, session: _MerchantSession) -> None:
        inv = session.inventory
        self.creative = session.player.game_mode == 1 if hasattr(session, "player") else inv.creative
        self.slots = [*session.slots, *inv.slots[9:45], inv.slots[45]]
        self.cursor = inv.cursor
        self.state = session.state
        self.drag = session.drag
        self.drag_slots = session.drag_slots

    def slot_range(self):
        return range(39)

    def quick_move_targets(self, slot: int):
        if slot < 3:
            return range(38, 2, -1)
        return range(2)

    def hotbar_slot(self, button: int) -> int:
        return 39 if button == 40 else 30 + button

    def capacity(self, slot: int, item: ItemStack, data) -> int:
        if slot == 2:
            return 0
        return data.item_stacks[item.item_id]

    def bump(self) -> None:
        self.state = (self.state + 1) & 0x7FFFFFFF


class TradingModule:
    """Villager and Wandering Trader menu, offer selection, and atomic trades."""

    def __init__(
        self,
        inventory,
        entities,
        *,
        experience=None,
        max_screens: int = 256,
        write_timeout: float = 0.25,
    ) -> None:
        if type(max_screens) is not int or not 1 <= max_screens <= 4096:
            raise ValueError("max_screens must be 1..4096")
        self.inventory = getattr(inventory, "inventory_owner", inventory)
        self.entities = entities
        self.experience = experience
        self.max_screens = max_screens
        self.write_timeout = float(write_timeout)
        self._context = None
        self._active = False
        self._merchants: dict[object, _MerchantData] = {}
        self._sessions: dict[object, _MerchantSession] = {}
        self._watchers: list = []

    def setup(self, context) -> None:
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not context.server:
            raise ValueError("install matching PlayerInventoryModule first")
        if not self.entities._active or self.entities.server is not context.server:
            raise ValueError("install matching LivingEntitiesModule first")
        self._context = context
        self._active = True
        context.provide("trading", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.add_cleanup(parent.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities._context.add_async_cleanup(context.aclose))
        context.add_cleanup(self.entities.observe_removals(self._on_entity_removed))

        context.on(PlayerEntityInteractEvent, self.on_entity_interact, priority=-10)
        context.on(InventoryPacketEvent, self.on_inventory_packet, priority=-45)
        context.on(PacketReceiveEvent, self.on_packet_receive, priority=-20)
        context.on(InventoryScreenEvent, self.on_screen)
        context.on(InventoryChangeEvent, self.on_inventory_change)
        context.on(PlayerLeaveEvent, self.on_leave, priority=-10)
        context.on(PlayerWorldResetEvent, self.on_reset, priority=-50)
        context.on(PlayerDeathEvent, self.on_reset, priority=-50)
        context.on(EntityDeathEvent, self.on_entity_death)

    def _clear(self) -> None:
        self._active = False
        self._unwatch()
        self._merchants.clear()
        self._sessions.clear()
        self._context = None

    def _watch(self) -> None:
        if self._sessions and not self._watchers and self._context is not None and not self._context._closed:
            self._watchers.append(self._context.server.events.on(PlayerPositionEvent, self.on_move))
        elif not self._sessions:
            self._unwatch()

    def _unwatch(self) -> None:
        for remove in self._watchers:
            remove()
        self._watchers.clear()

    def _on_entity_removed(self, entity) -> None:
        self._merchants.pop(entity, None)

    def _live(self, player) -> bool:
        return (
            self._active
            and self._context is not None
            and not self._context._closed
            and self.inventory.inventories.get(player) is not None
            and player.game_mode in (0, 1, 2)
            and player.can_interact
        )

    def _valid_session(self, session: _MerchantSession) -> bool:
        p = session.player
        ent = session.entity
        if (
            session.closed
            or self._sessions.get(p) is not session
            or not self._live(p)
            or self.inventory.menu_token(p) != (self, session.window)
            or not self.entities.contains(ent)
            or ent.dead
            or ent.instance is not p.instance
        ):
            return False
        px, py, pz = p.position
        ex, ey, ez = ent.position
        return (px - ex) ** 2 + (py + 1.62 - (ey + ent.height * 0.5)) ** 2 + (pz - ez) ** 2 <= 64.0

    async def _send(self, player, packet) -> bool:
        if player.connection.closing or not player.connection.play_joined:
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    def _merchant_for(self, entity) -> _MerchantData:
        merchant = self._merchants.get(entity)
        if merchant is not None:
            return merchant
        data = self.inventory.data
        is_regular = entity.kind.name == "villager"
        pool = _DEFAULT_VILLAGER_OFFERS if is_regular else _DEFAULT_WANDERING_OFFERS
        rng = random.Random(entity.uuid.int)
        chosen = list(pool) if not is_regular else rng.sample(pool, k=min(6, len(pool)))
        offers = []
        for in1, c1, in2, c2, out_n, oc, max_u, xp in chosen:
            try:
                in1_id = data.item_id(in1)
                out_id = data.item_id(out_n)
                in2_id = data.item_id(in2) if in2 is not None else None
            except ValueError:
                continue
            offers.append(
                _MutableOffer(
                    TradeOffer(
                        input1_id=in1_id,
                        input1_count=c1,
                        output=ItemStack(out_id, oc),
                        input2_id=in2_id,
                        input2_count=c2,
                        max_uses=max_u,
                        xp=xp,
                    )
                )
            )
        merchant = _MerchantData(offers=offers, is_regular=is_regular)
        self._merchants[entity] = merchant
        return merchant

    def set_offers(self, entity, offers: tuple[TradeOffer, ...] | list[TradeOffer]) -> None:
        """Replace a merchant entity's trade offer list."""
        merchant = _MerchantData(
            offers=[_MutableOffer(o) for o in offers],
            is_regular=entity.kind.name == "villager",
        )
        self._merchants[entity] = merchant

    @staticmethod
    def _matches_offer(offer: TradeOffer, slot0: ItemStack | None, slot1: ItemStack | None) -> bool:
        if slot0 is None or slot0.item_id != offer.input1_id or slot0.count < offer.input1_count:
            return False
        if offer.input2_id is None:
            return True
        return slot1 is not None and slot1.item_id == offer.input2_id and slot1.count >= offer.input2_count

    def _matching_offer(self, session: _MerchantSession) -> _MutableOffer | None:
        offers = session.merchant.offers
        if not offers:
            return None
        if 0 <= session.selected_trade < len(offers):
            sel = offers[session.selected_trade]
            if sel.uses < sel.offer.max_uses and self._matches_offer(sel.offer, session.slots[0], session.slots[1]):
                return sel
        for idx, m_offer in enumerate(offers):
            if m_offer.uses < m_offer.offer.max_uses and self._matches_offer(m_offer.offer, session.slots[0], session.slots[1]):
                session.selected_trade = idx
                return m_offer
        return None

    def _recompute_output(self, session: _MerchantSession) -> None:
        match = self._matching_offer(session)
        session.slots[2] = match.offer.output if match is not None else None

    async def _send_offers(self, session: _MerchantSession) -> None:
        m = session.merchant
        await self._send(
            session.player,
            TradeList(
                window_id=session.window,
                trades=tuple(o.to_wire() for o in m.offers),
                villager_level=m.level,
                experience=m.xp,
                is_regular_villager=m.is_regular,
                can_restock=m.is_regular,
            ),
        )

    async def _sync_session(self, session: _MerchantSession) -> None:
        if not self._valid_session(session):
            return
        self._recompute_output(session)
        inv = session.inventory
        session.state = (session.state + 1) & 0x7FFFFFFF
        wire_slots = (*session.slots, *inv.slots[9:45])
        await self._send(
            session.player,
            ContainerContent(session.state, wire_slots, inv.cursor, session.window),
        )

    async def open_trade(self, player, entity) -> bool:
        if not self._live(player) or not self.entities.contains(entity) or entity.dead:
            return False
        if len(self._sessions) >= self.max_screens:
            return False
        if player in self._sessions:
            return False
        await self.inventory.flush_returns(player)
        if self.inventory.pending_items(player):
            return False
        window = await self.inventory.open_menu(player, self)
        if window is None:
            return False
        merchant = self._merchant_for(entity)
        title = "Villager" if merchant.is_regular else "Wandering Trader"
        session = _MerchantSession(
            player=player,
            inventory=self.inventory.inventories[player],
            entity=entity,
            window=window,
            instance=player.instance,
            merchant=merchant,
            slots=[None, None, None],
        )
        self._sessions[player] = session
        self._watch()
        sent = await self._send(player, OpenScreen(window, MERCHANT_MENU_ID, nbt.text_component(title)))
        if not sent:
            await self.close_player(player, send=False)
            return False
        await self._send_offers(session)
        await self._sync_session(session)
        return self._valid_session(session)

    async def close_player(self, player, *, send: bool = True) -> None:
        session = self._sessions.pop(player, None)
        if session is None:
            return
        session.closed = True
        leftover = tuple(item for item in session.slots[:2] if item is not None)
        session.slots[:] = [None, None, None]
        self.inventory.release_menu(player, self, session.window)
        self._watch()
        if leftover:
            self.inventory.hold_returns(player, leftover)
        await self.inventory.flush_returns(player)
        inv = self.inventory.inventories.get(player)
        if inv is not None:
            if inv.cursor is not None:
                await self.inventory.return_cursor(player, inv, "inventory_close")
            if send and not player.connection.closing:
                await self._send(player, CloseScreen(session.window))
                await self.inventory.refresh_inventory(player)

    async def _select_trade(self, session: _MerchantSession, index: int) -> None:
        offers = session.merchant.offers
        if not 0 <= index < len(offers):
            return
        session.selected_trade = index
        plan = _MerchantPlan(session)
        inv_targets = range(3, 39)
        data = self.inventory.data

        for slot in (0, 1):
            cur = plan.slots[slot]
            if cur is not None:
                if plan._merge(cur, inv_targets, data) is not None:
                    await self._sync_session(session)
                    return
                plan.slots[slot] = None

        offer = offers[index].offer

        def _pull(item_id: int, dst_slot: int) -> None:
            max_stack = data.item_stacks[item_id]
            need = max_stack
            collected = 0
            for src in inv_targets:
                it = plan.slots[src]
                if it is not None and it.item_id == item_id and not it.components:
                    take = min(need, it.count)
                    need -= take
                    collected += take
                    plan.slots[src] = it.with_count(it.count - take) if it.count > take else None
                    if need == 0:
                        break
            if collected > 0:
                plan.slots[dst_slot] = ItemStack(item_id, collected)

        _pull(offer.input1_id, 0)
        if offer.input2_id is not None:
            _pull(offer.input2_id, 1)

        inv = session.inventory
        session.slots[:] = plan.slots[:3]
        inv.slots[9:45] = plan.slots[3:39]
        inv.slots[45] = plan.slots[39]
        inv.bump()
        await self._sync_session(session)
        await self.inventory._notify_changes(session.player)

    async def _take_output(self, session: _MerchantSession, packet: ContainerClick) -> bool:
        m_offer = self._matching_offer(session)
        if m_offer is None:
            return False
        offer = m_offer.offer
        output = offer.output
        player, inv = session.player, session.inventory
        plan = _MerchantPlan(session)
        data = self.inventory.data

        def _consume_once() -> bool:
            s0, s1 = plan.slots[0], plan.slots[1]
            if not self._matches_offer(offer, s0, s1) or m_offer.uses >= offer.max_uses:
                return False
            plan.slots[0] = s0.with_count(s0.count - offer.input1_count) if s0.count > offer.input1_count else None
            if offer.input2_id is not None and s1 is not None:
                plan.slots[1] = s1.with_count(s1.count - offer.input2_count) if s1.count > offer.input2_count else None
            m_offer.uses += 1
            return True

        trades_done = 0
        if packet.mode == 0 and packet.button in (0, 1):
            cursor = plan.cursor
            if cursor is not None and (
                not output.same_item(cursor) or cursor.count + output.count > data.item_stacks[output.item_id]
            ):
                return False
            if not _consume_once():
                return False
            plan.cursor = output.with_count(cursor.count + output.count) if cursor is not None else output
            trades_done = 1
        elif packet.mode == 1:
            targets = range(38, 2, -1)
            while m_offer.uses < offer.max_uses and self._matches_offer(offer, plan.slots[0], plan.slots[1]):
                saved = list(plan.slots)
                if plan._merge(output, targets, data) is not None:
                    plan.slots = saved
                    break
                if not _consume_once():
                    plan.slots = saved
                    break
                trades_done += 1
            if trades_done == 0:
                return False
        else:
            return False

        merchant = session.merchant
        gained_xp = offer.xp * trades_done
        merchant.xp += gained_xp
        merchant.level = min(5, 1 + merchant.xp // 10)

        session.slots[:] = plan.slots[:3]
        inv.slots[9:45] = plan.slots[3:39]
        inv.slots[45] = plan.slots[39]
        inv.cursor = plan.cursor
        inv.bump()

        await self._send(
            player,
            NamedSound("minecraft:entity.villager.yes", 6, session.entity.position, 1.0, 1.0, 0),
        )
        await self._send_offers(session)
        await self._sync_session(session)
        await self.inventory._notify_changes(player)

        if self.experience is not None and self.experience._active and gained_xp > 0:
            ex, ey, ez = session.entity.position
            await self.experience.award(session.instance, gained_xp, (ex, ey + 0.5, ez))
        return True

    async def _handle_click(self, session: _MerchantSession, packet: ContainerClick) -> None:
        if packet.slot == 2:
            if not await self._take_output(session, packet):
                await self._sync_session(session)
            return
        player, inv = session.player, session.inventory
        plan = _MerchantPlan(session)
        drops: list[ItemStack] = []
        before = snapshot(inv)
        if not plan.click(packet.slot, packet.button, packet.mode, self.inventory.data, drops=drops):
            session.drag, session.drag_slots = plan.drag, plan.drag_slots
            return
        if drops:
            batch = await prepare_drops(player, inv, tuple(drops), "merchant_drop")
            if batch is None or not self._valid_session(session) or snapshot(inv) != before:
                await self._sync_session(session)
                return
            batch.commit()
            try:
                await self._commit_click(session, plan)
            finally:
                await batch.publish()
        else:
            await self._commit_click(session, plan)

    async def _commit_click(self, session: _MerchantSession, plan: _MerchantPlan) -> None:
        inv = session.inventory
        session.slots[:] = plan.slots[:3]
        session.drag, session.drag_slots = plan.drag, plan.drag_slots
        inv.slots[9:45] = plan.slots[3:39]
        inv.slots[45] = plan.slots[39]
        inv.cursor = plan.cursor
        inv.bump()
        await self._sync_session(session)
        await self.inventory._notify_changes(session.player)

    # ------------------------------------------------------------------ Events
    async def on_entity_interact(self, event: PlayerEntityInteractEvent) -> None:
        if event.cancelled or event.handled or not self._active:
            return
        if event.entity.kind.name not in ("villager", "wandering_trader"):
            return
        event.handled = True
        if event.hand == 0:
            await self.open_trade(event.player, event.entity)

    async def on_inventory_packet(self, event: InventoryPacketEvent) -> None:
        if event.handled:
            return
        player, inv, packet = event.player, event.inventory, event.packet
        if self.inventory.inventories.get(player) is not inv:
            return
        if not isinstance(packet, (ContainerClick, CloseContainer)):
            return
        menu = self.inventory.menu_token(player)
        if menu is not None and menu[0] is not self:
            return
        session = self._sessions.get(player)
        if session is None:
            return
        event.handled = True
        if not self._valid_session(session):
            await self.close_player(player)
            return
        if isinstance(packet, CloseContainer):
            if packet.window == session.window:
                await self.close_player(player)
        elif isinstance(packet, ContainerClick) and packet.window == session.window:
            await self._handle_click(session, packet)

    async def on_packet_receive(self, event: PacketReceiveEvent) -> None:
        if event.cancelled or not self._active or not isinstance(event.packet, SelectTrade):
            return
        conn = event.connection
        if not conn.play_joined or conn.play is None:
            return
        player = conn.play.player
        session = self._sessions.get(player)
        if session is None:
            return
        if not self._valid_session(session):
            await self.close_player(player)
            return
        await self._select_trade(session, event.packet.slot)

    async def on_screen(self, event: InventoryScreenEvent) -> None:
        if event.owner is not self:
            await self.close_player(event.player)

    async def on_inventory_change(self, event: InventoryChangeEvent) -> None:
        session = self._sessions.get(event.player)
        if session is not None and self._valid_session(session):
            await self._sync_session(session)

    async def on_reset(self, event) -> None:
        await self.close_player(event.player)

    async def on_leave(self, event: PlayerLeaveEvent) -> None:
        await self.close_player(event.player, send=False)

    async def on_move(self, event: PlayerPositionEvent) -> None:
        session = self._sessions.get(event.player)
        if session is not None and not self._valid_session(session):
            await self.close_player(event.player)

    async def on_entity_death(self, event: EntityDeathEvent) -> None:
        ent = event.entity
        self._merchants.pop(ent, None)
        for session in tuple(self._sessions.values()):
            if session.entity is ent:
                await self.close_player(session.player)

    async def close(self) -> None:
        self._active = False
        self._unwatch()
        for player in tuple(self._sessions):
            await self.close_player(player, send=False)
        self._merchants.clear()
        self._sessions.clear()
