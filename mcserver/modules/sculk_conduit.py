"""Opt-in Sculk Sensors, Calibrated Sculk Sensors, Sculk Shriekers & Conduits with zero idle tasks."""
from __future__ import annotations

import asyncio
import math
import time

from ..deadlines import DeadlineQueue
from ..events import (
    BlockInteractEvent,
    BlocksChangedEvent,
    EntityDamageEvent,
    PlayerJoinEvent,
    PlayerLeaveEvent,
    PlayerPositionEvent,
)
from ..interaction_data import interaction_data
from ..world.redstone import NO_SIGNAL
from .block_interaction import broadcast_block_sound, broadcast_changes
from .block_rules import FACES


_FRAME_BLOCKS = frozenset(("prismarine", "prismarine_bricks", "dark_prismarine", "sea_lantern"))
_WATER_NAMES = frozenset(("water", "bubble_column", "kelp", "kelp_plant", "seagrass", "tall_seagrass"))
_AMBIENT_ICON = 1 | 4  # 26.1 ClientboundUpdateMobEffectPacket, no visible particles

_HOSTILE_CONDUIT_TARGETS: frozenset[str] | None = None


def _hostile_conduit_targets() -> frozenset[str]:
    global _HOSTILE_CONDUIT_TARGETS
    if _HOSTILE_CONDUIT_TARGETS is None:
        from .mob_registry import DEFAULT_MOB_DEFINITIONS
        # These three hostiles have dedicated AI outside the generic mob registry.
        _HOSTILE_CONDUIT_TARGETS = frozenset(d.name for d in DEFAULT_MOB_DEFINITIONS if d.hostile) | {
            "zombie", "skeleton", "creeper",
        }
    return _HOSTILE_CONDUIT_TARGETS

# Exact 42-block union of three 5x5 orthogonal prismarine rings centered at origin.
_CONDUIT_FRAME_OFFSETS = tuple(sorted({
    p
    for a in range(-2, 3)
    for b in range(-2, 3)
    if abs(a) == 2 or abs(b) == 2
    for p in ((0, a, b), (a, 0, b), (a, b, 0))
}))

_OPPOSITE_FACING = {
    "north": (0, 0, 1),
    "south": (0, 0, -1),
    "west": (1, 0, 0),
    "east": (-1, 0, 0),
}


def _dist2(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    dx, dy, dz = a[0] - b[0], a[1] - b[1], a[2] - b[2]
    return dx * dx + dy * dy + dz * dz


def _block_or_air(world, x, y, z):
    """Players and the edges of multiblock structures can cross the build limits."""
    enc = world.encoder
    if enc.min_y <= y < enc.min_y + enc.height:
        return world.get_block(x, y, z)
    return 0


class SculkConduitModule:
    """Vibration bus, Sculk Sensor / Calibrated Sensor, Sculk Shrieker & Conduit aura/attack."""

    def __init__(self, living_entities=None, effects=None, *, max_nodes: int = 2048, auto_tick: bool = True):
        self._living_explicit = living_entities
        self._effects_explicit = effects
        self.max_nodes = max_nodes
        self.auto_tick = bool(auto_tick)
        self.server = None
        self._idata = None
        self._active = False
        self._sensors: dict[object, set[tuple[int, int, int]]] = {}
        self._shriekers: dict[object, set[tuple[int, int, int]]] = {}
        self._conduits: dict[object, set[tuple[int, int, int]]] = {}
        self._sensor_freq: dict[tuple[object, tuple[int, int, int]], int] = {}
        self._sensor_phase: dict[tuple[object, tuple[int, int, int]], str] = {}
        self._warnings: dict[object, tuple[int, float]] = {}  # player -> (level 0..4, last_time)
        self._last_pos: dict[object, tuple[float, float, float]] = {}
        self._conduit_active: dict[tuple[object, tuple[int, int, int]], int] = {}  # (world, pos) -> frame_count
        self._conduit_scheduled: set[tuple[object, tuple[int, int, int]]] = set()
        self._wool_states: frozenset[int] = frozenset()
        self._tracked_states: dict[int, str] = {}
        self._queue: DeadlineQueue | None = None
        self._commit_unwatch = None

    def setup(self, context):
        self.server = context.server
        self._idata = interaction_data()
        self._active = True
        self._queue = DeadlineQueue(self._handle_due, capacity=max(64, self.max_nodes * 2), fanout=8, auto=self.auto_tick, clock=time.monotonic)

        wool = set()
        tracked = {}
        for bname, bt in self._idata.by_name.items():
            if bname.endswith("_wool") or bname.endswith("_carpet"):
                wool.update(range(bt.minimum, bt.maximum + 1))
            if bname in ("sculk_sensor", "calibrated_sculk_sensor", "sculk_shrieker", "conduit"):
                for st in range(bt.minimum, bt.maximum + 1):
                    tracked[st] = bname
        self._wool_states = frozenset(wool)
        self._tracked_states = tracked

        context.provide("sculk_conduit", self)
        self.server._sculk_conduit = self
        self._commit_unwatch = self.server.observe_block_commits(self._on_block_commits)
        context.add_cleanup(self._cleanup)
        context.add_async_cleanup(self.close)

        context.on(BlocksChangedEvent, self._on_blocks_changed)
        context.on(BlockInteractEvent, self._on_block_interact)
        context.on(PlayerPositionEvent, self._on_player_move)
        context.on(PlayerJoinEvent, self._on_player_join)
        context.on(PlayerLeaveEvent, self._on_player_leave)
        context.on(EntityDamageEvent, self._on_entity_damage)

    def _cleanup(self):
        self._active = False
        if self._commit_unwatch is not None:
            self._commit_unwatch()
            self._commit_unwatch = None
        if getattr(self.server, "_sculk_conduit", None) is self:
            delattr(self.server, "_sculk_conduit")
        self._sensors.clear()
        self._shriekers.clear()
        self._conduits.clear()
        self._sensor_freq.clear()
        self._sensor_phase.clear()
        self._warnings.clear()
        self._last_pos.clear()
        self._conduit_active.clear()
        self._conduit_scheduled.clear()
        self.server = None

    async def close(self):
        self._active = False
        if self._queue is not None:
            await self._queue.close()

    def register_block(self, world, pos: tuple[int, int, int]):
        """Manually register an already-placed sculk/conduit block if set outside events."""
        state = world.get_block(*pos)
        kind = self._tracked_states.get(state)
        if kind is not None:
            self._track_node(world, pos, kind)
        return kind

    def _track_node(self, world, pos: tuple[int, int, int], kind: str):
        if kind in ("sculk_sensor", "calibrated_sculk_sensor"):
            s = self._sensors.setdefault(world, set())
            if len(s) < self.max_nodes:
                s.add(pos)
        elif kind == "sculk_shrieker":
            s = self._shriekers.setdefault(world, set())
            if len(s) < self.max_nodes:
                s.add(pos)
        elif kind == "conduit":
            s = self._conduits.setdefault(world, set())
            if pos in s or len(s) < self.max_nodes:
                s.add(pos)
                self._evaluate_conduit(world, pos)

    def _untrack_node(self, world, pos: tuple[int, int, int]):
        if world in self._sensors:
            self._sensors[world].discard(pos)
        if world in self._shriekers:
            self._shriekers[world].discard(pos)
        if world in self._conduits:
            self._conduits[world].discard(pos)
        self._sensor_freq.pop((world, pos), None)
        self._conduit_active.pop((world, pos), None)

    def _on_block_commits(self, world, changes, reset):
        if not self._active:
            return
        if changes is None:
            # Server.remove_instance also takes this path before detaching the world.
            def cleared(pos):
                return reset is None or (pos[0] // 16, pos[2] // 16) == reset

            for nodes in (self._sensors, self._shriekers, self._conduits):
                if world in nodes:
                    if reset is None:
                        del nodes[world]
                    else:
                        nodes[world] = {p for p in nodes[world] if not cleared(p)}
            for records in (self._sensor_freq, self._sensor_phase, self._conduit_active):
                for key in tuple(records):
                    if key[0] is world and cleared(key[1]):
                        del records[key]
            for key in tuple(self._conduit_scheduled):
                if key[0] is world and cleared(key[1]):
                    self._conduit_scheduled.discard(key)
            for key in tuple(self._queue.pending):
                if key[1] is world and cleared(key[2]):
                    self._queue.discard(key)
            return
        for x, y, z, state in changes:
            pos = (x, y, z)
            kind = self._tracked_states.get(state)
            if kind is not None:
                self._track_node(world, pos, kind)
            else:
                self._untrack_node(world, pos)

    async def _handle_due(self, item):
        if not self._active:
            return
        kind, world, pos = item
        if kind == "sensor":
            phase = self._sensor_phase.get((world, pos))
            state = world.get_block(*pos)
            bt = self._idata.block(state)
            if bt.name not in ("sculk_sensor", "calibrated_sculk_sensor"):
                self._sensor_phase.pop((world, pos), None)
                self._sensor_freq.pop((world, pos), None)
                return
            if phase == "active":
                new_state = bt.state(state, sculk_sensor_phase="cooldown", power=0)
                if new_state != state:
                    world.set_block(*pos, new_state)
                    await broadcast_changes(world, {pos: new_state}, previous={pos: state})
                    self._notify_redstone(world, pos)
                self._sensor_phase[(world, pos)] = "cooldown"
                if self._queue is not None:
                    self._queue.set(("sensor", world, pos), time.monotonic() + 0.5)
            elif phase == "cooldown":
                self._sensor_phase.pop((world, pos), None)
                self._sensor_freq.pop((world, pos), None)
                new_state = bt.state(state, sculk_sensor_phase="inactive", power=0)
                if new_state != state:
                    world.set_block(*pos, new_state)
                    await broadcast_changes(world, {pos: new_state}, previous={pos: state})
                    self._notify_redstone(world, pos)
        elif kind == "shrieker":
            state = world.get_block(*pos)
            bt = self._idata.block(state)
            if bt.name == "sculk_shrieker" and bt.properties(state).get("shrieking"):
                new_state = bt.state(state, shrieking=False)
                if new_state != state:
                    world.set_block(*pos, new_state)
                    await broadcast_changes(world, {pos: new_state}, previous={pos: state})
        elif kind == "conduit":
            self._conduit_scheduled.discard((world, pos))
            await self._tick_conduit(world, pos)

    def _notify_redstone(self, world, pos: tuple[int, int, int]):
        redstone = getattr(self.server, "_redstone", None)
        if redstone is not None:
            redstone._neighbors(world, pos)
            redstone._kick_wires()
            if redstone.diodes.has_comparators:
                redstone.diodes.source_changed(world, pos)

    # ------------------------------------------------------------------ Comparator Hook
    def analog_at(self, world, position: tuple[int, int, int], state: int, name: str) -> int:
        if name in ("sculk_sensor", "calibrated_sculk_sensor"):
            bt = self._idata.block(state)
            if bt.properties(state).get("sculk_sensor_phase") == "active":
                return self._sensor_freq.get((world, position), bt.properties(state).get("power", 0))
            return 0
        return 0

    # ------------------------------------------------------------------ Wool / Carpet Occlusion
    def _wool_occluded(self, world, p0: tuple[float, float, float], p1: tuple[float, float, float]) -> bool:
        dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        if dist < 0.25:
            return False
        steps = max(2, int(math.ceil(dist * 3.0)))
        for i in range(1, steps):
            t = i / steps
            bx = math.floor(p0[0] + dx * t)
            by = math.floor(p0[1] + dy * t)
            bz = math.floor(p0[2] + dz * t)
            if _block_or_air(world, bx, by, bz) in self._wool_states:
                return True
        return False

    def _calibrated_filter_power(self, world, pos: tuple[int, int, int], facing: str) -> int:
        redstone = getattr(self.server, "_redstone", None)
        if redstone is None:
            return 0
        off = _OPPOSITE_FACING.get(facing)
        if off is None:
            return 0
        back = (pos[0] + off[0], pos[1] + off[1], pos[2] + off[2])
        bstate = world.get_block(*back)
        bname = self._idata.block(bstate).name
        if bname == "redstone_wire":
            return self._idata.block(bstate).properties(bstate).get("power", 0)
        return redstone.diodes._analog_at(lambda p: _block_or_air(world, *p), world, back, bstate) or 0

    # ------------------------------------------------------------------ Public Vibration Bus
    def emit_vibration(self, world, pos, frequency: int, *, source=None, player=None):
        """Broadcast a vibration event from pos to Warden, Sculk Sensors, and Shriekers."""
        if not self._active or not 1 <= frequency <= 15:
            return
        sensors = self._sensors.get(world)
        shriekers = self._shriekers.get(world) if player is not None else None
        x, y, z = pos
        src = (x + .5, y + .5, z + .5) if type(x) is type(y) is type(z) is int else pos
        mob_ab = self.server.service("mob_abilities")
        relay = mob_ab is not None and mob_ab.has_vibration_listener(world, src, source)
        if not sensors and not shriekers and not relay:
            return
        # If stepped/acted on wool directly, damp vibration
        bx, by, bz = math.floor(x), math.floor(y), math.floor(z)
        if _block_or_air(world, bx, by - 1, bz) in self._wool_states:
            return
        if _block_or_air(world, bx, by, bz) in self._wool_states:
            return

        # 1. Relay to Warden (MobAbilitiesModule)
        if relay:
            asyncio.create_task(mob_ab.on_vibration(world, src, frequency, source=source))

        # 2. Relay to Sculk Sensors
        if sensors:
            now = time.monotonic()
            for spos in tuple(sensors):
                center = (spos[0] + 0.5, spos[1] + 0.5, spos[2] + 0.5)
                state = world.get_block(*spos)
                bt = self._idata.block(state)
                if bt.name not in ("sculk_sensor", "calibrated_sculk_sensor"):
                    sensors.discard(spos)
                    continue
                is_cal = bt.name == "calibrated_sculk_sensor"
                radius = 16.0 if is_cal else 8.0
                if _dist2(src, center) > radius * radius:
                    continue
                props = bt.properties(state)
                if props.get("sculk_sensor_phase") != "inactive":
                    continue
                if is_cal:
                    req = self._calibrated_filter_power(world, spos, props.get("facing", "north"))
                    if req > 0 and req != frequency:
                        continue
                if self._wool_occluded(world, src, center):
                    continue
                new_state = bt.state(state, sculk_sensor_phase="active", power=frequency)
                world.set_block(*spos, new_state)
                self._sensor_freq[(world, spos)] = frequency
                self._sensor_phase[(world, spos)] = "active"
                cooldown_s = 0.5 if is_cal else 1.5
                if self._queue is not None:
                    self._queue.set(("sensor", world, spos), now + cooldown_s)
                asyncio.create_task(self._activate_sensor_fx(world, spos, state, new_state))

        # 3. Relay to Sculk Shriekers (player-caused vibrations)
        if shriekers:
            for kpos in tuple(shriekers):
                kcenter = (kpos[0] + 0.5, kpos[1] + 0.5, kpos[2] + 0.5)
                if _dist2(src, kcenter) > 64.0:
                    continue
                if self._wool_occluded(world, src, kcenter):
                    continue
                asyncio.create_task(self.trigger_shrieker(world, kpos, player=player))
                break

    async def _activate_sensor_fx(self, world, spos, old_state, new_state):
        if not self._active or self.server.instances.get(world.name) is not world or world.get_block(*spos) != new_state:
            return
        await broadcast_changes(world, {spos: new_state}, previous={spos: old_state})
        await broadcast_block_sound(world, (spos[0] + 0.5, spos[1] + 0.5, spos[2] + 0.5), ("minecraft:block.sculk_sensor.clicking", 5, 1.0, 1.0, 16.0))
        self._notify_redstone(world, spos)

    async def trigger_shrieker(self, world, pos: tuple[int, int, int], *, player=None):
        """Activate a sculk_shrieker at pos, escalating player warning and summoning Warden at level 4."""
        if not self._active:
            return False
        state = world.get_block(*pos)
        bt = self._idata.block(state)
        if bt.name != "sculk_shrieker":
            return False
        props = bt.properties(state)
        if props.get("shrieking"):
            return False
        new_state = bt.state(state, shrieking=True)
        world.set_block(*pos, new_state)
        if self._queue is not None:
            self._queue.set(("shrieker", world, pos), time.monotonic() + 4.5)

        await broadcast_changes(world, {pos: new_state}, previous={pos: state})
        await broadcast_block_sound(world, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5), ("minecraft:block.sculk_shrieker.shriek", 5, 2.0, 1.0, 32.0))

        # Apply Darkness to nearby players within 40 blocks
        eff = self._effects_explicit or self.server.service("effects")
        if eff is not None:
            c = (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)
            for p in tuple(world.players):
                if p.game_mode != 3 and _dist2(p.position, c) <= 1600.0:
                    await eff.apply(p, "darkness", duration=260, flags=_AMBIENT_ICON)

        if player is None or not props.get("can_summon"):
            return True

        # Escalate player warning level (decays 1 per 600s cleanly)
        now = time.monotonic()
        lvl, prev_t = self._warnings.get(player, (0, now))
        decay = int((now - prev_t) // 600.0)
        lvl = max(0, lvl - decay)
        new_lvl = min(4, lvl + 1)
        self._warnings[player] = (new_lvl, now)

        if new_lvl >= 4:
            await self._try_summon_warden(world, pos)
        return True

    async def _try_summon_warden(self, world, pos: tuple[int, int, int]):
        living = self._living_explicit or self.server.service("entities")
        if living is None or not getattr(living, "_active", True):
            return
        center = (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)
        for ent in living._entities.values():
            if getattr(ent, "instance", None) is world and ent.kind.name == "warden":
                if _dist2(ent.position, center) <= 48.0 * 48.0:
                    return
        spawn_pos = (pos[0] + 0.5, float(pos[1] + 1), pos[2] + 0.5)
        # Run the same activation hooks as spawn eggs before the first viewer update.
        warden = None
        try:
            warden = living.create(world, "warden", spawn_pos, max_health=500.0)
            activators = self.server.service("mob_activators")
            if activators is not None:
                activators.activate(warden)
        except (MemoryError, ValueError):
            if warden is not None:
                living._retire(warden)
            return
        except Exception:
            if warden is not None:
                living._retire(warden)
            raise
        await living.refresh(instance=world)
        await broadcast_block_sound(world, pos, ("minecraft:entity.warden.emerge", 6, 2.0, 1.0, 32.0), position=spawn_pos)

    # ------------------------------------------------------------------ Event Hooks
    async def _on_blocks_changed(self, event):
        if not self._active:
            return
        world = event.instance
        for pos, old, new in event.changes:
            kind = self._tracked_states.get(new)
            if kind is not None:
                self._track_node(world, pos, kind)
            else:
                self._untrack_node(world, pos)
            # Re-evaluate nearby conduits if water/prismarine changed within 2 blocks
            for cpos in tuple(self._conduits.get(world, ())):
                if abs(pos[0] - cpos[0]) <= 2 and abs(pos[1] - cpos[1]) <= 2 and abs(pos[2] - cpos[2]) <= 2:
                    self._evaluate_conduit(world, cpos)

    async def _on_block_interact(self, event):
        if not self._active or event.cancelled:
            return
        freq = 12 if event.action == "break" else 13 if event.action == "place" else 11
        self.emit_vibration(event.player.instance, event.position, freq, source=event.player, player=event.player)

    async def _on_player_move(self, event):
        if not self._active:
            return
        player = event.player
        if player.game_mode == 3 or getattr(player, "sneaking", False):
            return
        # Check inventory sneaking if available
        inv_mod = self.server.service("inventory")
        inv = inv_mod.inventories.get(player) if inv_mod is not None else None
        if inv is not None and inv.sneaking:
            return
        pos = player.position
        prev = self._last_pos.get(player)
        self._last_pos[player] = pos
        if prev is not None and (pos[0] - prev[0]) ** 2 + (pos[2] - prev[2]) ** 2 >= 0.04:
            self.emit_vibration(player.instance, pos, 1, source=player, player=player)

    async def _on_player_join(self, event):
        if not self._active:
            return
        world = event.player.instance
        for cpos in tuple(self._conduits.get(world, ())):
            if (world, cpos) in self._conduit_active:
                self._schedule_conduit(world, cpos)

    def _on_player_leave(self, event):
        self._last_pos.pop(event.player, None)
        self._warnings.pop(event.player, None)

    async def _on_entity_damage(self, event):
        if not self._active or event.cancelled:
            return
        target = event.entity
        world = getattr(target, "instance", None)
        if world is not None:
            self.emit_vibration(world, target.position, 4, source=event.attacker)

    # ------------------------------------------------------------------ Conduit Frame & Effects
    def _is_water_state(self, state: int) -> bool:
        bt = self._idata.block(state)
        if bt.name in _WATER_NAMES:
            return True
        if bt.properties(state).get("waterlogged") is True:
            return True
        return False

    def evaluate_conduit(self, world, pos: tuple[int, int, int]) -> int:
        """Public wrapper to inspect prismarine frame count (0 if invalid, >=16 active)."""
        return self._evaluate_conduit(world, pos)

    def _evaluate_conduit(self, world, pos: tuple[int, int, int]) -> int:
        cx, cy, cz = pos
        state = world.get_block(cx, cy, cz)
        if self._idata.block(state).name != "conduit" or not self._is_water_state(state):
            self._conduit_active.pop((world, pos), None)
            return 0
        # 3x3x3 water volume around conduit
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    if dx == 0 and dy == 0 and dz == 0:
                        continue
                    if not self._is_water_state(_block_or_air(world, cx + dx, cy + dy, cz + dz)):
                        self._conduit_active.pop((world, pos), None)
                        return 0
        frame_count = 0
        for dx, dy, dz in _CONDUIT_FRAME_OFFSETS:
            if self._idata.block(_block_or_air(world, cx + dx, cy + dy, cz + dz)).name in _FRAME_BLOCKS:
                frame_count += 1
        if frame_count >= 16:
            self._conduit_active[(world, pos)] = frame_count
            if world.players:
                self._schedule_conduit(world, pos)
        else:
            self._conduit_active.pop((world, pos), None)
        return frame_count

    def _schedule_conduit(self, world, pos: tuple[int, int, int]):
        key = (world, pos)
        if key in self._conduit_scheduled or not world.players or self._queue is None:
            return
        self._queue.set(("conduit", world, pos), time.monotonic() + 2.0)
        self._conduit_scheduled.add(key)

    async def _tick_conduit(self, world, pos: tuple[int, int, int]):
        if not self._active or (world, pos) not in self._conduit_active or not world.players:
            return
        frame_count = self._evaluate_conduit(world, pos)
        if frame_count < 16:
            return
        radius = (frame_count // 7) * 16.0
        r2 = radius * radius
        center = (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)

        # Grant Conduit Power (28) to players in water/rain within radius
        eff = self._effects_explicit or self.server.service("effects")
        if eff is not None:
            for p in tuple(world.players):
                if p.game_mode == 3 or _dist2(p.position, center) > r2:
                    continue
                bx, by, bz = math.floor(p.position[0]), math.floor(p.position[1]), math.floor(p.position[2])
                if self._is_water_state(_block_or_air(world, bx, by, bz)) or self._is_water_state(_block_or_air(world, bx, by + 1, bz)):
                    await eff.apply(p, "conduit_power", duration=260, flags=_AMBIENT_ICON)

        # Attack 1 hostile mob within 8 blocks at full power (42 frame blocks)
        if frame_count >= 42:
            living = self._living_explicit or self.server.service("entities")
            if living is not None and getattr(living, "_active", True):
                hostiles = _hostile_conduit_targets()
                for ent in tuple(living._entities.values()):
                    if getattr(ent, "instance", None) is not world or getattr(ent, "dead", False):
                        continue
                    if ent.kind.name not in hostiles:
                        continue
                    if _dist2(ent.position, center) <= 64.0:
                        ex, ey, ez = math.floor(ent.position[0]), math.floor(ent.position[1]), math.floor(ent.position[2])
                        if self._is_water_state(_block_or_air(world, ex, ey, ez)) or self._is_water_state(_block_or_air(world, ex, ey + 1, ez)):
                            await living.damage(ent, 4.0, damage_type="minecraft:magic")
                            await broadcast_block_sound(world, ent.position, ("minecraft:block.conduit.attack.target", 5, 1.0, 1.0, 16.0))
                            break

        if world.players:
            self._schedule_conduit(world, pos)
