"""Explicit subscriptions and ordered inline dispatch; no task per event."""
from dataclasses import dataclass,field
from inspect import isawaitable
from typing import TYPE_CHECKING, Any, Callable, TypeVar

if TYPE_CHECKING:
    from .player import Player
    from .world.instance import Instance

E = TypeVar("E")


class EventBus:
    __slots__ = ("_listeners",)

    def __init__(self) -> None:
        self._listeners: dict[type, tuple] = {}

    def on(self, event_type: type[E], callback: Callable[[E], Any], *, priority=0) -> Callable[[], None]:
        if type(priority) is not int:raise TypeError('event priority must be an integer')
        entry = (priority, object(), callback)
        self._listeners[event_type] = tuple(sorted(self._listeners.get(event_type, ()) + (entry,),key=lambda e:e[0]))
        active = True

        def unsubscribe() -> None:
            nonlocal active
            if not active:
                return
            active = False
            callbacks = list(self._listeners.get(event_type, ()))
            callbacks.remove(entry)
            if callbacks:
                self._listeners[event_type] = tuple(callbacks)
            else:
                self._listeners.pop(event_type, None)

        return unsubscribe

    def has(self, event_type: type) -> bool:
        return event_type in self._listeners

    async def emit(self, event: E) -> E:
        for _, _, callback in self._listeners.get(type(event), ()):
            result = callback(event)
            if isawaitable(result):
                await result
        return event


@dataclass(slots=True)
class PlayerLoginEvent:
    player: "Player"
    instance: "Instance | None"
    spawn: tuple[float, float, float] | None = None
    game_mode: int | None = None
    cancelled: bool = False
    reason: str = "Login cancelled"


@dataclass(slots=True)
class PlayerJoinEvent:
    player: "Player"


@dataclass(slots=True)
class PlayerLeaveEvent:
    player: "Player"


@dataclass(slots=True)
class AdvancementCompletedEvent:
    """A player's committed transition from partial to complete progress."""
    player: "Player"
    advancement: object
    criterion: str


@dataclass(slots=True)
class PlayerMoveEvent:
    player: "Player"
    previous: tuple[float, float, float]
    position: tuple[float, float, float]
    cancelled: bool = False


@dataclass(slots=True)
class ChatEvent:
    player: "Player"
    message: str
    cancelled: bool = False


@dataclass(slots=True)
class CommandEvent:
    player: "Player"
    command: str
    handled: bool = False


@dataclass(slots=True)
class PacketReceiveEvent:
    """Optional hook before a decoded packet reaches the core handler."""
    connection: object
    packet: object
    cancelled: bool = False


@dataclass(slots=True)
class RawPacketEvent:
    """Extension point for packets with no registered decoder; IDs are state-specific."""
    connection: object
    packet_id: int
    body: bytes
    handled: bool = False


@dataclass(slots=True)
class BlockBreakEvent:
    player: "Player"
    position: tuple[int, int, int]
    previous_state: int
    cancelled: bool = False


@dataclass(slots=True)
class BlockPlaceEvent:
    player: "Player"
    position: tuple[int, int, int]
    previous_state: int
    state: int
    cancelled: bool = False


@dataclass(slots=True)
class PlayerPositionEvent:
    """Notification after accepted position/rotation/ground state is committed."""
    player: "Player"
    teleported: bool = False
    reset_movement: bool = True


@dataclass(slots=True)
class PlayerMotionEvent:
    """Final proposal for every position, rotation or ground-only packet.

    Optional policies may validate/replace position and ground before commit.
    Preserve movement when only correcting accepted client motion.
    Application teleports use Player.teleport instead of this client-input path.
    """
    player: "Player"
    previous: tuple[float, float, float]
    position: tuple[float, float, float]
    rotation: tuple[float, float]
    on_ground: bool
    cancelled: bool = False
    preserve_movement: bool = False


@dataclass(frozen=True, slots=True)
class ServerDistancesChangedEvent:
    """Server limits after a live change. Client requests are per-player."""
    view_distance: int
    simulation_distance: int

    @property
    def active_radius(self):
        return min(self.view_distance, self.simulation_distance)


@dataclass(slots=True)
class PlayerViewEvent:
    """Confirmed chunk visibility changed; query player.has_chunk()."""
    player: "Player"
    confirmed: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ChunkPreparedEvent:
    """Read-only block and biome bytes about to be streamed to this player."""
    player: "Player"
    instance: "Instance"
    cx: int
    cz: int
    section_data: bytes


@dataclass(slots=True)
class PlayerSettingsEvent:
    player: "Player"


@dataclass(slots=True)
class PlayerEquipmentEvent:
    player: "Player"
    equipment: tuple


@dataclass(slots=True)
class PlayerFlightEvent:
    player: "Player"
    flying: bool


@dataclass(slots=True)
class PlayerGameModeEvent:
    """Cancellable event emitted before a player's game mode changes."""
    player: "Player"
    previous_mode: int
    game_mode: int
    cancelled: bool = False


@dataclass(slots=True)
class PlayerGameModeChangedEvent:
    """Notification emitted after a player's game mode change is committed."""
    player: "Player"
    previous_mode: int
    game_mode: int


@dataclass(slots=True)
class BlockInteractEvent:
    """Final bounded plan before atomic commit.

    Changes are (position, old, new). Evaporation and accepted item uses
    on an already full cauldron can carry an empty tuple.
    """
    player: "Player"
    position: tuple[int, int, int]
    action: str
    changes: tuple
    cancelled: bool = False
    _effects: object = field(default=None,repr=False)

    def add_effect(self,effect):
        """Attach a prepared synchronous side effect to the final world commit.

        valid/commit/abort are synchronous; publish is awaitable after commit.
        Effects must preallocate resources and commit without yielding/failing.
        """
        if self._effects is None:self._effects=[]
        if len(self._effects)>=64:raise ValueError('block side-effect limit reached')
        if not all(callable(getattr(effect,name,None)) for name in ('valid','commit','abort','publish')):
            raise TypeError('invalid block side effect')
        self._effects.append(effect)

    @property
    def effects(self):return tuple(self._effects) if self._effects else ()


@dataclass(slots=True)
class InventoryPacketEvent:
    """An inventory provider delegates decoded gameplay packets to optional UIs."""
    player: "Player"
    inventory: object
    packet: object
    handled: bool = False


@dataclass(slots=True)
class InventoryChangeEvent:
    player: "Player"
    inventory: object


@dataclass(slots=True)
class BlocksChangedEvent:
    """Committed gameplay edits, not emitted by the synchronous storage API."""
    instance: "Instance"
    changes: tuple


@dataclass(slots=True)
class ContainerOpenEvent:
    player: "Player"
    container: object
    cancelled: bool = False


@dataclass(slots=True)
class ContainerClickEvent:
    player: "Player"
    container: object
    slot: int
    button: int
    mode: int
    changes: tuple
    previous_cursor: object
    cursor: object
    cancelled: bool = False


@dataclass(slots=True)
class ItemDropEvent:
    """Cancellable drop request. The item service reserves batch; caller commits."""
    player: "Player"
    inventory: object
    instance: "Instance"
    stacks: tuple
    reason: str
    batch: object = None
    cancelled: bool = False
    origin: tuple | None = None
    velocity: tuple | None = None


@dataclass(slots=True)
class ItemPickupEvent:
    player: "Player"
    entity: object
    count: int
    cancelled: bool = False


@dataclass(slots=True)
class PlayerWorldResetEvent:
    """Respawn was sent; this client's world/entity view must be rebuilt."""
    player: "Player"
    timeout: float = .25
    previous_instance: "Instance | None" = None
    preserve_data: bool = False


@dataclass(frozen=True, slots=True)
class PlayerWorldChangedEvent:
    """Membership and teleport have committed. Chunk acknowledgement follows."""
    player: "Player"
    previous_instance: "Instance"
    instance: "Instance"


@dataclass(slots=True)
class PlayerEntityEvent:
    """Optional visibility service sends these packets only to spawned viewers."""
    player: "Player"
    packets: tuple
    timeout: float = .25
    guard: object = None


@dataclass(slots=True)
class PlayerVitalsEvent:
    """Authoritative health/food/XP state changed, after commit."""
    player: "Player"
    timeout: float = .25


@dataclass(slots=True)
class PlayerFlagsEvent:
    """Recompute current combined appearance under each viewer's write lock."""
    player: "Player"
    timeout: float = .25


@dataclass(slots=True)
class PlayerDamageEvent:
    """Damage input; raw before armor when PlayerArmorModule owns reduction."""
    player: "Player"
    amount: float
    damage_type: str
    attacker: object = None
    cancelled: bool = False


@dataclass(slots=True)
class PlayerHealEvent:
    player: "Player"
    amount: float
    cancelled: bool = False


@dataclass(slots=True)
class PlayerDeathEvent:
    """Committed death. Message may be customized; inventory policy is external."""
    player: "Player"
    damage_type: str
    attacker: object
    message: str


@dataclass(slots=True)
class PlayerDeathLootEvent:
    """Cancellable ownership plan after fatal health commit, before loot commit.

    Cancelling/keep_inventory preserves inventory and XP; it does not undo death.
    Stacks exclude derived crafting previews and native vanishing-cursed items.
    """
    player: "Player"
    stacks: tuple
    experience: int
    keep_inventory: bool = False
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class WorldArrival:
    """A destination resolved after draining the last batch of the old view."""
    instance: "Instance"
    position: tuple
    rotation: tuple
    notice: object = None
    publish: Callable | None = None  # async, once the old view is detached


@dataclass(slots=True)
class PlayerRespawnEvent:
    """Cancellable respawn plan before a transport reset."""
    player: "Player"
    position: tuple
    rotation: tuple
    cancelled: bool = False
    uses_default_spawn: bool = True
    resolve: object = None  # (position, rotation) -> (position, rotation, notice) or WorldArrival
    instance: "Instance | None" = None


@dataclass(frozen=True,slots=True)
class InstanceTimeEvent:
    instance: object


@dataclass(frozen=True, slots=True)
class GameRulesChangedEvent:
    """The listed native rules changed together in this instance."""
    instance: "Instance"
    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WeatherChangedEvent:
    """A world's effective rain or thunder changed at a weather threshold."""

    instance: "Instance"
    raining: bool
    thundering: bool


@dataclass(slots=True)
class PlayerBedUseEvent:
    """Cancel before spawn and occupancy changes for a valid bed use."""
    player: "Player"
    position: tuple
    save_spawn: bool
    sleep: bool
    cancelled: bool = False


@dataclass(slots=True)
class PlayerRespawnedEvent:
    player: "Player"
    timeout: float = .25


@dataclass(slots=True)
class PlayerAttackEvent:
    """Melee input; player targets use raw damage with PlayerArmorModule."""
    player: "Player"
    target: object
    damage: float
    cancelled: bool = False


@dataclass(slots=True)
class BlockLootEvent:
    """Canonical unenchanted mining loot, before any world/item/tool commit."""
    player: "Player"
    position: tuple
    previous_state: int
    tool: object
    stacks: tuple
    cancelled: bool = False


@dataclass(slots=True)
class InventoryScreenEvent:
    """A new scoped screen claim closes earlier screens before its first write."""
    player: "Player"
    owner: object
    window: int


@dataclass(slots=True)
class CraftEvent:
    """A prepared output transaction. Cancellation preserves all source items."""
    player: "Player"
    recipe: int
    result: object
    crafts: int
    window: int
    cancelled: bool = False


@dataclass(slots=True)
class EntityDamageEvent:
    entity: object
    amount: float
    damage_type: str
    attacker: object = None
    cancelled: bool = False


@dataclass(slots=True)
class EntityDeathEvent:
    """Committed non-player death; inventory/drop/AI policy is external."""
    entity: object
    damage_type: str
    attacker: object = None


@dataclass(slots=True)
class NaturalSpawnEvent:
    """Cancellable prepared spawn; changing proposal fields invalidates it."""
    instance: "Instance"
    position: tuple
    kind: str
    player: "Player"
    cancelled: bool = False


@dataclass(slots=True)
class ExplosionEvent:
    """Cancellable explosion proposal before block or health changes."""
    instance: "Instance"
    position: tuple
    radius: float
    source: object = None
    destroy_blocks: bool = True
    cancelled: bool = False
    direct: object = None


@dataclass(slots=True)
class PlayerSpawnEntityEvent:
    """Prepared spawn-egg use. Callbacks may cancel before inventory commits."""
    player: "Player"
    instance: "Instance"
    kind: str
    position: tuple
    item: object
    hand: int
    cancelled: bool = False
    parent: object = None


@dataclass(slots=True)
class PlayerEntityInteractEvent:
    player: "Player"
    entity: object
    hand: int
    location: tuple
    sneaking: bool
    item: object
    cancelled: bool = False
    handled: bool = False


@dataclass(frozen=True,slots=True)
class EntityBabyChangedEvent:
    entity: object
    baby: bool


@dataclass(slots=True)
class AnimalGrazeEvent:
    entity: object
    position: tuple
    old_state: int
    new_state: int
    change_block: bool
    cancelled: bool = False


@dataclass(slots=True)
class AnimalProductEvent:
    player: "Player"
    entity: object
    item: object
    hand: int
    action: str
    products: tuple
    cancelled: bool = False


@dataclass(slots=True)
class AnimalFeedEvent:
    player: "Player"
    entity: object
    item: object
    hand: int
    cancelled: bool = False


@dataclass(slots=True)
class AnimalBreedEvent:
    first: object
    second: object
    position: tuple
    kind: str
    cancelled: bool = False


@dataclass(slots=True)
class FluidFlowEvent:
    """Cancellable bounded world-only plan; changes are (position, old, new)."""
    instance: "Instance"
    position: tuple
    changes: tuple
    cancelled: bool = False


@dataclass(slots=True)
class EffectApplyEvent:
    player: "Player"
    effect: str
    amplifier: int
    duration: int
    flags: int = 6
    cancelled: bool = False


@dataclass(slots=True)
class PlayerEffectsEvent:
    """Committed effect set changed; metabolic policy may update its rate."""
    player: "Player"


@dataclass(slots=True)
class ItemUseStartEvent:
    player: "Player"
    hand: int
    item: object
    duration_ticks: int
    cancelled: bool = False


@dataclass(slots=True)
class PlayerShootEvent:
    """Prepared ordinary bow shot; velocity may change, or the shot may cancel."""
    player: "Player"
    hand: int
    weapon: object
    projectile: object
    power: float
    velocity: tuple
    cancelled: bool = False


@dataclass(slots=True)
class FishingCastEvent:
    player: object
    hand: int
    rod: object
    position: tuple
    velocity: tuple
    cancelled: bool = False


@dataclass(slots=True)
class FishingReelEvent:
    player: object
    hand: int
    rod: object
    bobber: object
    target: object | None
    catch: object | None
    experience: int
    cancelled: bool = False


@dataclass(frozen=True,slots=True)
class PlayerSprintEvent:
    """Committed application sprint state; optional guard discards stale notices."""
    player: "Player"
    sprinting: bool
    guard: object = None


@dataclass(slots=True)
class PlayerSweepEvent:
    """Prepared secondary sweep after the primary hit; cancel keeps the primary."""
    player: "Player"
    primary: object
    targets: tuple
    cancelled: bool = False
    weapon: object = None
    charge: float = 1.


@dataclass(slots=True)
class ItemConsumeEvent:
    """Final meal preparation; nutrition/saturation can be changed or cancelled."""
    player: "Player"
    hand: int
    item: object
    nutrition: int
    saturation: float
    cancelled: bool = False


@dataclass(slots=True)
class PlayerConsumedEvent:
    """Committed consumption, before animation/HUD publication."""
    player: "Player"
    hand: int
    item: object


@dataclass(slots=True)
class FurnaceBurnEvent:
    furnace: object
    fuel: object
    ticks: int
    cancelled: bool = False


@dataclass(slots=True)
class FurnaceSmeltEvent:
    furnace: object
    recipe: int
    ingredient: object
    result: object
    cancelled: bool = False


@dataclass(slots=True)
class FurnaceCookedEvent:
    """Committed recipe, before screen/block publication."""
    furnace: object
    recipe: int
    result: object


@dataclass(slots=True)
class ExperiencePickupEvent:
    player: "Player"
    orb: object
    value: int
    cancelled: bool = False


@dataclass(slots=True)
class ExperienceAwardEvent:
    instance: object
    position: tuple
    amount: int
    cancelled: bool = False


@dataclass(slots=True)
class ResourcePackStatusEvent:
    connection: object
    uuid: object
    result: int


@dataclass(slots=True)
class CookieResponseEvent:
    connection: object
    key: str
    value: bytes | None
