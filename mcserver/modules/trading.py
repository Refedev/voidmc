"""Opt-in 26.1 Villager & Wandering Trader trading UI (`merchant`, menu ID 19) with all 13 professions."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import random
import time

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

_LEVEL_THRESHOLDS = (0, 10, 70, 150, 250)
_RANK_TITLES = ("Novice", "Apprentice", "Journeyman", "Expert", "Master")

WORKSTATION_PROFESSIONS: dict[str, str] = {
    "composter": "farmer",
    "lectern": "librarian",
    "blast_furnace": "armorer",
    "grindstone": "weaponsmith",
    "smithing_table": "toolsmith",
    "fletching_table": "fletcher",
    "smoker": "butcher",
    "brewing_stand": "cleric",
    "loom": "shepherd",
    "stonecutter": "mason",
    "cartography_table": "cartographer",
    "barrel": "fisherman",
    "cauldron": "leatherworker",
}

# Tuple per offer: (in1, c1, in2, c2, out, oc, max_uses, xp[, ench_spec])
# ench_spec when out == "enchanted_book": (ench_name, level)
_PROFESSION_TIERS: dict[str, tuple[tuple[tuple, ...], ...]] = {
    "farmer": (
        (("wheat", 20, None, 0, "emerald", 1, 16, 2), ("potato", 26, None, 0, "emerald", 1, 16, 2), ("emerald", 1, None, 0, "bread", 6, 16, 1)),
        (("pumpkin", 6, None, 0, "emerald", 1, 12, 10), ("emerald", 1, None, 0, "pumpkin_pie", 4, 12, 5), ("emerald", 1, None, 0, "apple", 4, 16, 5)),
        (("melon", 4, None, 0, "emerald", 1, 12, 20), ("emerald", 3, None, 0, "cookie", 18, 12, 10)),
        (("emerald", 1, None, 0, "cake", 1, 12, 15), ("emerald", 1, None, 0, "suspicious_stew", 1, 12, 15)),
        (("emerald", 3, None, 0, "golden_carrot", 3, 12, 30), ("emerald", 4, None, 0, "melon_slice", 8, 12, 30)),
    ),
    "librarian": (
        (("paper", 24, None, 0, "emerald", 1, 16, 2), ("emerald", 9, None, 0, "bookshelf", 1, 12, 1), ("emerald", 14, "book", 1, "enchanted_book", 1, 12, 2, ("minecraft:unbreaking", 2))),
        (("book", 4, None, 0, "emerald", 1, 12, 10), ("emerald", 1, None, 0, "lantern", 1, 12, 5), ("emerald", 18, "book", 1, "enchanted_book", 1, 12, 10, ("minecraft:efficiency", 3))),
        (("emerald", 4, None, 0, "glass", 4, 12, 10), ("emerald", 1, None, 0, "compass", 1, 12, 10), ("emerald", 22, "book", 1, "enchanted_book", 1, 12, 20, ("minecraft:protection", 3))),
        (("emerald", 5, None, 0, "clock", 1, 12, 15), ("emerald", 24, "book", 1, "enchanted_book", 1, 12, 25, ("minecraft:fortune", 2))),
        (("emerald", 20, None, 0, "name_tag", 1, 12, 30), ("emerald", 26, "book", 1, "enchanted_book", 1, 12, 30, ("minecraft:mending", 1))),
    ),
    "armorer": (
        (("coal", 15, None, 0, "emerald", 1, 16, 2), ("emerald", 5, None, 0, "iron_helmet", 1, 12, 1), ("emerald", 9, None, 0, "iron_chestplate", 1, 12, 1)),
        (("iron_ingot", 4, None, 0, "emerald", 1, 12, 10), ("emerald", 36, None, 0, "bell", 1, 12, 5), ("emerald", 4, None, 0, "iron_boots", 1, 12, 5)),
        (("lava_bucket", 1, None, 0, "emerald", 1, 12, 20), ("diamond", 1, None, 0, "emerald", 1, 12, 20), ("emerald", 5, None, 0, "shield", 1, 12, 10)),
        (("emerald", 14, None, 0, "iron_leggings", 1, 12, 15), ("emerald", 12, None, 0, "chainmail_chestplate", 1, 12, 15)),
        (("emerald", 22, None, 0, "diamond_helmet", 1, 3, 30), ("emerald", 32, None, 0, "diamond_chestplate", 1, 3, 30)),
    ),
    "weaponsmith": (
        (("coal", 15, None, 0, "emerald", 1, 16, 2), ("emerald", 7, None, 0, "iron_sword", 1, 12, 1), ("emerald", 3, None, 0, "iron_axe", 1, 12, 1)),
        (("iron_ingot", 4, None, 0, "emerald", 1, 12, 10), ("emerald", 36, None, 0, "bell", 1, 12, 5)),
        (("flint", 24, None, 0, "emerald", 1, 12, 20), ("emerald", 8, None, 0, "iron_sword", 1, 12, 15)),
        (("diamond", 1, None, 0, "emerald", 1, 12, 30), ("emerald", 15, None, 0, "diamond_axe", 1, 3, 15)),
        (("emerald", 16, None, 0, "diamond_sword", 1, 3, 30),),
    ),
    "toolsmith": (
        (("coal", 15, None, 0, "emerald", 1, 16, 2), ("emerald", 1, None, 0, "iron_shovel", 1, 12, 1)),
        (("iron_ingot", 4, None, 0, "emerald", 1, 12, 10), ("emerald", 36, None, 0, "bell", 1, 12, 5)),
        (("flint", 30, None, 0, "emerald", 1, 12, 20), ("emerald", 4, None, 0, "iron_pickaxe", 1, 12, 10)),
        (("diamond", 1, None, 0, "emerald", 1, 12, 30), ("emerald", 10, None, 0, "diamond_shovel", 1, 3, 15)),
        (("emerald", 18, None, 0, "diamond_pickaxe", 1, 3, 30), ("emerald", 14, None, 0, "diamond_axe", 1, 3, 30)),
    ),
    "fletcher": (
        (("stick", 32, None, 0, "emerald", 1, 16, 2), ("emerald", 1, None, 0, "arrow", 16, 12, 1)),
        (("flint", 26, None, 0, "emerald", 1, 12, 10), ("emerald", 2, None, 0, "bow", 1, 12, 5)),
        (("string", 14, None, 0, "emerald", 1, 16, 20), ("emerald", 3, None, 0, "crossbow", 1, 12, 10)),
        (("feather", 24, None, 0, "emerald", 1, 16, 30), ("emerald", 1, "gravel", 10, "flint", 10, 12, 15)),
        (("emerald", 2, "arrow", 5, "spectral_arrow", 5, 12, 30),),
    ),
    "butcher": (
        (("porkchop", 7, None, 0, "emerald", 1, 16, 2), ("chicken", 14, None, 0, "emerald", 1, 16, 2)),
        (("coal", 15, None, 0, "emerald", 1, 16, 2), ("emerald", 1, None, 0, "cooked_porkchop", 5, 16, 5), ("emerald", 1, None, 0, "cooked_chicken", 8, 16, 5)),
        (("beef", 10, None, 0, "emerald", 1, 12, 20), ("emerald", 1, None, 0, "cooked_beef", 5, 16, 10)),
        (("dried_kelp_block", 10, None, 0, "emerald", 1, 12, 30),),
        (("sweet_berries", 10, None, 0, "emerald", 1, 12, 30),),
    ),
    "cleric": (
        (("rotten_flesh", 32, None, 0, "emerald", 1, 16, 2), ("emerald", 1, None, 0, "redstone", 2, 12, 1)),
        (("gold_ingot", 3, None, 0, "emerald", 1, 12, 10), ("emerald", 1, None, 0, "lapis_lazuli", 1, 12, 5)),
        (("emerald", 4, None, 0, "glowstone", 1, 12, 10),),
        (("emerald", 5, None, 0, "ender_pearl", 1, 12, 15),),
        (("emerald", 3, None, 0, "experience_bottle", 1, 12, 30),),
    ),
    "shepherd": (
        (("white_wool", 18, None, 0, "emerald", 1, 16, 2), ("emerald", 2, None, 0, "shears", 1, 12, 1)),
        (("emerald", 1, None, 0, "white_wool", 1, 16, 5), ("emerald", 1, None, 0, "white_bed", 1, 12, 5)),
        (("emerald", 2, None, 0, "painting", 3, 12, 15),),
        (("emerald", 3, None, 0, "white_bed", 2, 12, 15),),
        (("emerald", 4, None, 0, "painting", 4, 12, 30),),
    ),
    "mason": (
        (("clay_ball", 10, None, 0, "emerald", 1, 16, 2), ("emerald", 1, None, 0, "brick", 10, 16, 1)),
        (("stone", 20, None, 0, "emerald", 1, 16, 10), ("emerald", 1, None, 0, "stone_bricks", 4, 16, 5)),
        (("granite", 16, None, 0, "emerald", 1, 16, 20), ("diorite", 16, None, 0, "emerald", 1, 16, 20), ("andesite", 16, None, 0, "emerald", 1, 16, 20)),
        (("quartz", 12, None, 0, "emerald", 1, 12, 30),),
        (("emerald", 1, None, 0, "quartz_pillar", 1, 12, 30),),
    ),
    "cartographer": (
        (("paper", 24, None, 0, "emerald", 1, 16, 2), ("emerald", 7, None, 0, "map", 1, 12, 1)),
        (("glass_pane", 11, None, 0, "emerald", 1, 16, 10), ("emerald", 13, "compass", 1, "map", 1, 12, 5)),
        (("compass", 1, None, 0, "emerald", 1, 12, 20),),
        (("emerald", 7, None, 0, "item_frame", 1, 12, 15),),
        (("emerald", 12, None, 0, "map", 1, 12, 30),),
    ),
    "fisherman": (
        (("string", 20, None, 0, "emerald", 1, 16, 2), ("emerald", 2, None, 0, "campfire", 1, 12, 1), ("emerald", 1, "cod", 6, "cod", 6, 16, 1)),
        (("coal", 10, None, 0, "emerald", 1, 16, 10), ("cod", 15, None, 0, "emerald", 1, 16, 10)),
        (("salmon", 13, None, 0, "emerald", 1, 16, 20), ("emerald", 6, None, 0, "fishing_rod", 1, 12, 10)),
        (("tropical_fish", 6, None, 0, "emerald", 1, 12, 30),),
        (("pufferfish", 4, None, 0, "emerald", 1, 12, 30),),
    ),
    "leatherworker": (
        (("leather", 6, None, 0, "emerald", 1, 16, 2), ("emerald", 3, None, 0, "leather_chestplate", 1, 12, 1)),
        (("flint", 26, None, 0, "emerald", 1, 12, 10), ("emerald", 4, None, 0, "leather_boots", 1, 12, 5)),
        (("emerald", 5, None, 0, "leather_helmet", 1, 12, 10),),
        (("emerald", 6, None, 0, "leather_horse_armor", 1, 12, 15),),
        (("emerald", 6, None, 0, "saddle", 1, 12, 30),),
    ),
}

_PROFESSION_NAMES = tuple(_PROFESSION_TIERS)

_DEFAULT_WANDERING_OFFERS: tuple[tuple, ...] = (
    ("emerald", 5, None, 0, "oak_sapling", 1, 8, 1),
    ("emerald", 4, None, 0, "slime_ball", 1, 5, 1),
    ("emerald", 6, None, 0, "blue_ice", 1, 6, 1),
    ("emerald", 5, None, 0, "ender_pearl", 1, 5, 1),
    ("emerald", 2, None, 0, "glowstone", 1, 5, 1),
    ("emerald", 1, None, 0, "moss_block", 2, 5, 1),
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
    profession: str | None = None
    last_restock_time: float = 0.0
    last_restock_day: int = -1
    custom_offers: bool = False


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
    """Villager and Wandering Trader menu, 13 professions, level-ups, restock & atomic trades."""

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
        self._interactions = None
        self._merchants: dict[object, _MerchantData] = {}
        self._professions: dict[object, str] = {}
        self._sessions: dict[object, _MerchantSession] = {}
        self._watchers: list = []

    def setup(self, context) -> None:
        parent = self.inventory._context
        if self._active or parent is None or parent._closed or parent.server is not context.server:
            raise ValueError("install matching PlayerInventoryModule first")
        if not self.entities._active or self.entities.server is not context.server:
            raise ValueError("install matching LivingEntitiesModule first")
        from ..interaction_data import interaction_data

        self._interactions = interaction_data()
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
        self._professions.clear()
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
        self._professions.pop(entity, None)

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

    def _build_offer(self, row: tuple) -> _MutableOffer | None:
        in1, c1, in2, c2, out_n, oc, max_u, xp, *extra = row
        data = self.inventory.data
        try:
            in1_id = data.item_id(in1)
            out_id = data.item_id(out_n)
            in2_id = data.item_id(in2) if in2 is not None else None
        except ValueError:
            return None
        output = ItemStack(out_id, oc)
        if extra and self._context is not None:
            ench_name, ench_lvl = extra[0]
            eid = self._context.server.registries.index_of("minecraft:enchantment", ench_name)
            if eid >= 0:
                output = output.with_stored_enchantments(((eid, ench_lvl),))
        return _MutableOffer(
            TradeOffer(
                input1_id=in1_id,
                input1_count=c1,
                output=output,
                input2_id=in2_id,
                input2_count=c2,
                max_uses=max_u,
                xp=xp,
            )
        )

    def _detect_workstation_profession(self, entity) -> str | None:
        if self._interactions is None or entity.instance is None:
            return None
        world = entity.instance
        enc = world.encoder
        ex, ey, ez = (math.floor(v) for v in entity.position)
        best_prof = None
        best_d2 = 100
        for dy in range(-1, 3):
            wy = ey + dy
            if not enc.min_y <= wy < enc.min_y + enc.height:
                continue
            for dz in range(-4, 5):
                for dx in range(-4, 5):
                    wx, wz = ex + dx, ez + dz
                    if abs(wx) >= 30_000_000 or abs(wz) >= 30_000_000:
                        continue
                    bname = self._interactions.block(world.get_block(wx, wy, wz)).name
                    prof = WORKSTATION_PROFESSIONS.get(bname)
                    if prof is not None:
                        d2 = dx * dx + dy * dy + dz * dz
                        if d2 < best_d2:
                            best_d2 = d2
                            best_prof = prof
        return best_prof

    def set_profession(self, entity, profession: str) -> None:
        """Assign a villager profession (`farmer`, `librarian`, `armorer`, etc.)."""
        prof = profession.removeprefix("minecraft:").lower()
        if prof not in _PROFESSION_TIERS:
            raise ValueError(f"unknown villager profession: {profession!r}")
        self._professions[entity] = prof
        merchant = self._merchants.get(entity)
        if merchant is not None and not merchant.custom_offers and merchant.profession != prof:
            merchant.profession = prof
            tiers = _PROFESSION_TIERS[prof]
            merchant.offers = []
            for lvl in range(merchant.level):
                for row in tiers[lvl]:
                    built = self._build_offer(row)
                    if built is not None:
                        merchant.offers.append(built)

    def profession_of(self, entity) -> str | None:
        """Return a villager's assigned or detected profession, or None for wandering traders."""
        if entity.kind.name != "villager":
            return None
        prof = self._professions.get(entity)
        if prof is not None:
            return prof
        merchant = self._merchants.get(entity)
        if merchant is not None and merchant.profession is not None:
            return merchant.profession
        return self._detect_workstation_profession(entity) or _PROFESSION_NAMES[entity.uuid.int % len(_PROFESSION_NAMES)]

    def restock(self, entity) -> bool:
        """Refill all trade uses for a merchant entity."""
        merchant = self._merchants.get(entity)
        if merchant is None:
            return False
        for m_offer in merchant.offers:
            m_offer.uses = 0
        return True

    def _maybe_auto_restock(self, entity, merchant: _MerchantData) -> None:
        if not merchant.is_regular:
            return
        now = time.monotonic()
        day_half = -1
        if entity.instance is not None:
            day_half = int(entity.instance.time_of_day) // 12000
        if (day_half >= 0 and day_half != merchant.last_restock_day) or (now - merchant.last_restock_time >= 300.0):
            for m_offer in merchant.offers:
                m_offer.uses = 0
            merchant.last_restock_time = now
            merchant.last_restock_day = day_half

    def _merchant_for(self, entity) -> _MerchantData:
        merchant = self._merchants.get(entity)
        if merchant is not None:
            self._maybe_auto_restock(entity, merchant)
            return merchant
        is_regular = entity.kind.name == "villager"
        if is_regular:
            prof = self.profession_of(entity) or "farmer"
            self._professions[entity] = prof
            rows = _PROFESSION_TIERS[prof][0]
        else:
            prof = None
            rng = random.Random(entity.uuid.int)
            rows = rng.sample(_DEFAULT_WANDERING_OFFERS, k=min(5, len(_DEFAULT_WANDERING_OFFERS)))
        offers = [o for r in rows if (o := self._build_offer(r)) is not None]
        day_half = int(entity.instance.time_of_day) // 12000 if entity.instance is not None else -1
        merchant = _MerchantData(
            offers=offers,
            is_regular=is_regular,
            profession=prof,
            last_restock_time=time.monotonic(),
            last_restock_day=day_half,
        )
        self._merchants[entity] = merchant
        return merchant

    def set_offers(self, entity, offers: tuple[TradeOffer, ...] | list[TradeOffer]) -> None:
        """Replace a merchant entity's trade offer list."""
        merchant = _MerchantData(
            offers=[_MutableOffer(o) for o in offers],
            is_regular=entity.kind.name == "villager",
            profession=self._professions.get(entity),
            custom_offers=True,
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
        if merchant.is_regular and merchant.profession:
            rank = _RANK_TITLES[min(4, max(0, merchant.level - 1))]
            title = f"{merchant.profession.capitalize()} ({rank})"
        else:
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
        old_level = merchant.level
        gained_xp = offer.xp * trades_done
        merchant.xp += gained_xp
        if merchant.is_regular and not merchant.custom_offers and merchant.profession in _PROFESSION_TIERS:
            while merchant.level < 5 and merchant.xp >= _LEVEL_THRESHOLDS[merchant.level]:
                tier_rows = _PROFESSION_TIERS[merchant.profession][merchant.level]
                merchant.level += 1
                for row in tier_rows:
                    built = self._build_offer(row)
                    if built is not None:
                        merchant.offers.append(built)
        else:
            merchant.level = min(5, 1 + merchant.xp // 10)
        leveled_up = merchant.level > old_level

        session.slots[:] = plan.slots[:3]
        inv.slots[9:45] = plan.slots[3:39]
        inv.slots[45] = plan.slots[39]
        inv.cursor = plan.cursor
        inv.bump()

        snd = "minecraft:entity.villager.celebrate" if leveled_up else "minecraft:entity.villager.yes"
        await self._send(player, NamedSound(snd, 6, session.entity.position, 1.0, 1.0, 0))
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
        if not self.entities.contains(event.entity) or event.entity.dead:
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
        self._professions.pop(ent, None)
        for session in tuple(self._sessions.values()):
            if session.entity is ent:
                await self.close_player(session.player)

    async def close(self) -> None:
        self._active = False
        self._unwatch()
        for player in tuple(self._sessions):
            await self.close_player(player, send=False)
        self._merchants.clear()
        self._professions.clear()
        self._sessions.clear()
