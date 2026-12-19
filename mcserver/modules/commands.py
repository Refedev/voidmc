"""Opt-in Brigadier command tree, tab completion, console execution, and built-in commands."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import random
import struct
from typing import Callable
from uuid import UUID

from ..events import BlocksChangedEvent, CommandEvent, PacketReceiveEvent, PlayerJoinEvent
from ..game_data import game_data
from ..interaction_data import interaction_data
from ..protocol.packets.commands import (
    NODE_ARGUMENT,
    NODE_LITERAL,
    NODE_ROOT,
    PARSER_BLOCK_POS,
    PARSER_BLOCK_STATE,
    PARSER_BOOL,
    PARSER_ENTITY,
    PARSER_FLOAT,
    PARSER_GAMEMODE,
    PARSER_INTEGER,
    PARSER_ITEM_STACK,
    PARSER_RESOURCE,
    PARSER_STRING,
    PARSER_VEC3,
    STRING_GREEDY_PHRASE,
    STRING_SINGLE_WORD,
    CommandNode,
    DeclareCommands,
    TabCompleteRequest,
    TabCompleteResponse,
    entity_properties,
    number_properties,
    resource_properties,
    string_properties,
)
from ..protocol.packets.gameplay import ItemStack
from ..protocol.packets.protocol_extra import PlayTransfer, SetTickingState, StepTick, StopSound
from ..protocol.packets.vitals import ServerDifficulty, SetSpawnPosition
from ..protocol.state import State
from ..world.experience import gain as xp_gain
from .block_interaction import broadcast_changes
from .entities import living_entity_types
from .entity_commands import _FLOATING_MOBS, _nearby_position

_CLIENT_NATIVE_KINDS = frozenset((
    "gamemode",
    "player",
    "single_player",
    "item",
    "entity",
    "effect",
    "enchantment",
    "block",
    "vec3",
    "block_pos",
))
_DYNAMIC_KINDS = frozenset(("player", "single_player", "item", "entity", "gamemode", "weather", "world", "gamerule"))
_GAMEMODES = {
    "survival": 0, "s": 0, "0": 0,
    "creative": 1, "c": 1, "1": 1,
    "adventure": 2, "a": 2, "2": 2,
    "spectator": 3, "sp": 3, "3": 3,
}
_DIFFICULTIES = {
    "peaceful": 0, "0": 0,
    "easy": 1, "1": 1,
    "normal": 2, "2": 2,
    "hard": 3, "3": 3,
}
_TIMES = {
    "day": 1000,
    "noon": 6000,
    "sunset": 12000,
    "night": 13000,
    "midnight": 18000,
}


@dataclass(frozen=True, slots=True)
class CommandArg:
    name: str
    kind: str = "word"
    required: bool = True
    choices: tuple[str, ...] = ()
    suggest: Callable | None = None


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    handler: Callable
    args: tuple[CommandArg, ...] = ()
    aliases: tuple[str, ...] = ()
    permission: str | None = None
    permission_level: int = 0
    description: str = ""
    usage: str = ""
    tree_builder: Callable | None = None


@dataclass(slots=True)
class CommandContext:
    server: object
    player: object
    label: str
    raw: str
    args: tuple[str, ...]

    async def reply(self, text: str, color: str | None = None) -> None:
        await self.player.send_message(text, color=color)

    async def error(self, text: str) -> None:
        await self.player.send_message(text, color="red")


class _ConsoleSender:
    """Lightweight console sender for executing server commands from stdin."""

    __slots__ = ("_server", "messages")
    username = "CONSOLE"
    uuid = UUID(int=0)
    entity_id = -1
    game_mode = 1
    can_interact = True
    is_console = True
    position = (0.0, 64.0, 0.0)
    rotation = (0.0, 0.0)

    def __init__(self, server) -> None:
        self._server = server
        self.messages: list[str] = []

    @property
    def instance(self):
        if self._server.default_instance is not None:
            return self._server.default_instance
        return next(iter(self._server.instances.values()), None)

    async def send_message(self, text: str, *, color: str | None = None) -> None:
        self.messages.append(str(text))


def _parser_for_arg(arg: CommandArg) -> tuple[int, bytes]:
    if arg.kind == "int":
        return PARSER_INTEGER, number_properties(PARSER_INTEGER)
    if arg.kind == "float":
        return PARSER_FLOAT, number_properties(PARSER_FLOAT)
    if arg.kind == "bool":
        return PARSER_BOOL, b""
    if arg.kind == "greedy":
        return PARSER_STRING, string_properties(STRING_GREEDY_PHRASE)
    if arg.kind == "gamemode":
        return PARSER_GAMEMODE, b""
    if arg.kind == "player":
        return PARSER_ENTITY, entity_properties(single=False, players_only=True)
    if arg.kind == "single_player":
        return PARSER_ENTITY, entity_properties(single=True, players_only=True)
    if arg.kind == "item":
        return PARSER_ITEM_STACK, b""
    if arg.kind == "entity":
        return PARSER_RESOURCE, resource_properties("minecraft:entity_type")
    if arg.kind == "effect":
        return PARSER_RESOURCE, resource_properties("minecraft:mob_effect")
    if arg.kind == "enchantment":
        return PARSER_RESOURCE, resource_properties("minecraft:enchantment")
    if arg.kind == "block":
        return PARSER_BLOCK_STATE, b""
    if arg.kind == "vec3":
        return PARSER_VEC3, b""
    if arg.kind == "block_pos":
        return PARSER_BLOCK_POS, b""
    return PARSER_STRING, string_properties(STRING_SINGLE_WORD)


def _needs_suggestions(arg: CommandArg) -> bool:
    if arg.kind in _CLIENT_NATIVE_KINDS:
        return False
    return bool(arg.suggest is not None or arg.kind in ("world", "gamerule") or arg.choices)


def _clean_id(token: str) -> str:
    return token.split("[", 1)[0].split("{", 1)[0].removeprefix("minecraft:").lower()


def _parse_coord(token: str, base: float) -> float:
    if token.startswith("~"):
        offset = token[1:]
        val = base if not offset else base + float(offset)
    else:
        val = float(token)
    if not math.isfinite(val) or abs(val) >= 30_000_000:
        raise ValueError("coordinate out of bounds")
    return val


def _online_players(server) -> list:
    return [
        p
        for inst in server.instances.values()
        for p in inst.players
        if p.connection.play_joined and not p.connection.closing
    ]


def _find_player(server, username: str):
    target = username.lower()
    for player in _online_players(server):
        if player.username.lower() == target:
            return player
    return None


def _resolve_players(ctx: CommandContext, token: str) -> list:
    low = token.lower()
    if low == "@s":
        return [] if getattr(ctx.player, "is_console", False) else [ctx.player]
    online = _online_players(ctx.server)
    if low == "@a":
        return online
    if low == "@r":
        return [random.choice(online)] if online else []
    if low == "@p":
        if not online:
            return []
        if getattr(ctx.player, "is_console", False):
            return [online[0]]
        same = [p for p in online if p.instance is ctx.player.instance]
        pool = same or online
        bx, by, bz = ctx.player.position
        return [min(pool, key=lambda p: (p.position[0] - bx) ** 2 + (p.position[1] - by) ** 2 + (p.position[2] - bz) ** 2)]
    found = _find_player(ctx.server, token)
    return [found] if found is not None else []


def _all_item_names() -> tuple[str, ...]:
    names_raw = game_data()._item_names()
    count = struct.unpack_from("<H", names_raw)[0]
    base = 2 + count * 8
    result = []
    for i in range(count):
        at = base + struct.unpack_from("<I", names_raw, 2 + i * 4)[0]
        end = names_raw.index(0, at + 2)
        result.append(names_raw[at + 2:end].decode("utf-8"))
    return tuple(result)


def _add_node(nodes: list[CommandNode | None], node: CommandNode) -> int:
    idx = len(nodes)
    nodes.append(node)
    return idx


class CommandModule:
    """Central Brigadier command registry, tab completion, and built-in commands."""

    def __init__(self, *, register_builtins: bool = True) -> None:
        self.register_builtins = bool(register_builtins)
        self.server = None
        self._active = False
        self._commands: dict[str, CommandSpec] = {}
        self._aliases: dict[str, str] = {}
        self._item_names: tuple[str, ...] | None = None
        self._tick_rate: float = 20.0
        self._tick_frozen: bool = False

    def setup(self, context) -> None:
        if self._active or context.server.has_service("commands"):
            raise ValueError("only one command module may be installed")
        self.server = context.server
        self._active = True
        context.provide("commands", self)
        context.add_cleanup(self._clear)
        context.on(PlayerJoinEvent, self._on_join, priority=10)
        context.on(CommandEvent, self._on_command, priority=0)
        context.on(PacketReceiveEvent, self._on_packet, priority=-5)
        if self.register_builtins:
            self._install_builtins()

    def _clear(self) -> None:
        self._active = False
        self.server = None
        self._commands.clear()
        self._aliases.clear()

    def register(
        self,
        name: str,
        handler: Callable,
        *,
        args: tuple[CommandArg, ...] = (),
        aliases: tuple[str, ...] = (),
        permission: str | None = None,
        permission_level: int = 0,
        description: str = "",
        usage: str = "",
        tree_builder: Callable | None = None,
    ) -> Callable[[], None]:
        key = name.strip().lower()
        if not key or " " in key:
            raise ValueError("command name must be a non-empty single word")
        if key in self._commands or key in self._aliases:
            raise ValueError(f"command {key!r} is already registered")
        norm_aliases = tuple(a.strip().lower() for a in aliases if a.strip())
        for alias in norm_aliases:
            if alias in self._commands or alias in self._aliases:
                raise ValueError(f"command alias {alias!r} is already registered")
        spec = CommandSpec(
            name=key,
            handler=handler,
            args=tuple(args),
            aliases=norm_aliases,
            permission=permission,
            permission_level=permission_level,
            description=description,
            usage=usage or f"/{key}",
            tree_builder=tree_builder,
        )
        self._commands[key] = spec
        for alias in norm_aliases:
            self._aliases[alias] = key

        def unregister() -> None:
            if self._commands.get(key) is spec:
                self._commands.pop(key, None)
                for alias in norm_aliases:
                    if self._aliases.get(alias) == key:
                        self._aliases.pop(alias, None)

        return unregister

    def _permitted(self, player, spec: CommandSpec) -> bool:
        if getattr(player, "is_console", False):
            return True
        perms = self.server.service("permissions") if self.server is not None else None
        if perms is not None:
            return perms.has_permission(player, spec.permission, min_level=spec.permission_level)
        return spec.permission_level == 0

    def _resolve(self, label: str) -> CommandSpec | None:
        key = label.lower()
        target = self._aliases.get(key, key)
        return self._commands.get(target)

    def _literal_choices(self, arg: CommandArg) -> tuple[str, ...]:
        if arg.choices and arg.kind in ("word", "weather"):
            return arg.choices
        if arg.kind == "world" and self.server is not None:
            return tuple(sorted(self.server.instances))
        if arg.kind == "gamerule" and self.server is not None:
            gr = self.server.service("gamerules") or getattr(self.server, "_game_rules", None)
            if gr is not None:
                return tuple(sorted(gr._rules))
        return ()

    def _compile_arg_chain(
        self, nodes: list[CommandNode | None], args: tuple[CommandArg, ...], idx: int
    ) -> tuple[tuple[int, ...], bool]:
        if idx >= len(args):
            return (), True
        tail_children, tail_optional = self._compile_arg_chain(nodes, args, idx + 1)
        arg = args[idx]
        literals = self._literal_choices(arg)
        if literals:
            branch_ids = tuple(
                _add_node(
                    nodes,
                    CommandNode(
                        kind=NODE_LITERAL,
                        children=tail_children,
                        executable=tail_optional,
                        name=choice,
                    ),
                )
                for choice in literals
            )
            return branch_ids, all(not a.required for a in args[idx:])
        parser_id, props = _parser_for_arg(arg)
        arg_idx = _add_node(
            nodes,
            CommandNode(
                kind=NODE_ARGUMENT,
                children=tail_children,
                executable=tail_optional,
                name=arg.name,
                parser_id=parser_id,
                properties=props,
                suggestions_type="minecraft:ask_server" if _needs_suggestions(arg) else None,
            ),
        )
        return (arg_idx,), all(not a.required for a in args[idx:])

    def build_packet(self, player) -> DeclareCommands:
        nodes: list[CommandNode | None] = [None]
        root_children: list[int] = []

        for spec in self._commands.values():
            if not self._permitted(player, spec):
                continue
            labels = (spec.name, *spec.aliases)
            for label in labels:
                if spec.tree_builder is not None:
                    lit_idx = spec.tree_builder(nodes, label)
                    root_children.append(lit_idx)
                    continue
                if not spec.args:
                    root_children.append(
                        _add_node(
                            nodes,
                            CommandNode(
                                kind=NODE_LITERAL,
                                children=(),
                                executable=True,
                                name=label,
                            ),
                        )
                    )
                    continue
                children, root_exec = self._compile_arg_chain(nodes, spec.args, 0)
                root_children.append(
                    _add_node(
                        nodes,
                        CommandNode(
                            kind=NODE_LITERAL,
                            children=children,
                            executable=root_exec,
                            name=label,
                        ),
                    )
                )

        nodes[0] = CommandNode(kind=NODE_ROOT, children=tuple(root_children))
        return DeclareCommands(tuple(nodes), root_index=0)

    # ------------------------------------------------------------------ multi-branch Brigadier builders
    @staticmethod
    def _build_tp_tree(nodes: list[CommandNode | None], label: str) -> int:
        dest_player = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                executable=True,
                name="destination",
                parser_id=PARSER_ENTITY,
                properties=entity_properties(single=True, players_only=True),
            ),
        )
        dest_pos = _add_node(
            nodes,
            CommandNode(NODE_ARGUMENT, executable=True, name="location", parser_id=PARSER_VEC3),
        )
        target = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                children=(dest_player, dest_pos),
                executable=True,
                name="targets",
                parser_id=PARSER_ENTITY,
                properties=entity_properties(single=False, players_only=True),
            ),
        )
        self_pos = _add_node(
            nodes,
            CommandNode(NODE_ARGUMENT, executable=True, name="location", parser_id=PARSER_VEC3),
        )
        return _add_node(nodes, CommandNode(NODE_LITERAL, children=(target, self_pos), executable=False, name=label))

    @staticmethod
    def _build_time_tree(nodes: list[CommandNode | None], label: str) -> int:
        q_node = _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name="query"))
        add_val = _add_node(
            nodes,
            CommandNode(NODE_ARGUMENT, executable=True, name="time", parser_id=PARSER_INTEGER, properties=number_properties(PARSER_INTEGER, min_val=0)),
        )
        add_node = _add_node(nodes, CommandNode(NODE_LITERAL, children=(add_val,), name="add"))
        set_children = [
            _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name=preset))
            for preset in ("day", "noon", "sunset", "night", "midnight")
        ]
        set_children.append(
            _add_node(
                nodes,
                CommandNode(NODE_ARGUMENT, executable=True, name="time", parser_id=PARSER_INTEGER, properties=number_properties(PARSER_INTEGER, min_val=0)),
            )
        )
        set_node = _add_node(nodes, CommandNode(NODE_LITERAL, children=tuple(set_children), name="set"))
        return _add_node(nodes, CommandNode(NODE_LITERAL, children=(set_node, add_node, q_node), name=label))

    @staticmethod
    def _build_xp_tree(nodes: list[CommandNode | None], label: str) -> int:
        amt_children = tuple(
            _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name=unit))
            for unit in ("levels", "points")
        )
        action_nodes = []
        for action in ("add", "set"):
            amt = _add_node(
                nodes,
                CommandNode(
                    NODE_ARGUMENT,
                    children=amt_children,
                    executable=True,
                    name="amount",
                    parser_id=PARSER_INTEGER,
                    properties=number_properties(PARSER_INTEGER),
                ),
            )
            tgt = _add_node(
                nodes,
                CommandNode(
                    NODE_ARGUMENT,
                    children=(amt,),
                    name="target",
                    parser_id=PARSER_ENTITY,
                    properties=entity_properties(single=False, players_only=True),
                ),
            )
            action_nodes.append(_add_node(nodes, CommandNode(NODE_LITERAL, children=(tgt,), name=action)))
        return _add_node(nodes, CommandNode(NODE_LITERAL, children=tuple(action_nodes), name=label))

    @staticmethod
    def _build_effect_tree(nodes: list[CommandNode | None], label: str) -> int:
        # clear <target> [effect]
        clear_eff = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                executable=True,
                name="effect",
                parser_id=PARSER_RESOURCE,
                properties=resource_properties("minecraft:mob_effect"),
            ),
        )
        clear_tgt = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                children=(clear_eff,),
                executable=True,
                name="targets",
                parser_id=PARSER_ENTITY,
                properties=entity_properties(single=False, players_only=True),
            ),
        )
        clear_lit = _add_node(nodes, CommandNode(NODE_LITERAL, children=(clear_tgt,), name="clear"))

        # give <target> <effect> [seconds|infinite] [amplifier] [hideParticles]
        hide_false = _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name="false"))
        hide_true = _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name="true"))
        amp = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                children=(hide_true, hide_false),
                executable=True,
                name="amplifier",
                parser_id=PARSER_INTEGER,
                properties=number_properties(PARSER_INTEGER, min_val=0, max_val=255),
            ),
        )
        secs = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                children=(amp,),
                executable=True,
                name="seconds",
                parser_id=PARSER_INTEGER,
                properties=number_properties(PARSER_INTEGER, min_val=1, max_val=1000000),
            ),
        )
        inf_secs = _add_node(nodes, CommandNode(NODE_LITERAL, children=(amp,), executable=True, name="infinite"))
        give_eff = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                children=(secs, inf_secs),
                executable=True,
                name="effect",
                parser_id=PARSER_RESOURCE,
                properties=resource_properties("minecraft:mob_effect"),
            ),
        )
        give_tgt = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                children=(give_eff,),
                name="targets",
                parser_id=PARSER_ENTITY,
                properties=entity_properties(single=False, players_only=True),
            ),
        )
        give_lit = _add_node(nodes, CommandNode(NODE_LITERAL, children=(give_tgt,), name="give"))
        return _add_node(nodes, CommandNode(NODE_LITERAL, children=(give_lit, clear_lit), name=label))

    @staticmethod
    def _build_tick_tree(nodes: list[CommandNode | None], label: str) -> int:
        q_node = _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name="query"))
        freeze_node = _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name="freeze"))
        unfreeze_node = _add_node(nodes, CommandNode(NODE_LITERAL, executable=True, name="unfreeze"))
        rate_val = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                executable=True,
                name="rate",
                parser_id=PARSER_FLOAT,
                properties=number_properties(PARSER_FLOAT, min_val=5.0, max_val=100.0),
            ),
        )
        rate_node = _add_node(nodes, CommandNode(NODE_LITERAL, children=(rate_val,), name="rate"))
        step_val = _add_node(
            nodes,
            CommandNode(
                NODE_ARGUMENT,
                executable=True,
                name="ticks",
                parser_id=PARSER_INTEGER,
                properties=number_properties(PARSER_INTEGER, min_val=1, max_val=100000),
            ),
        )
        step_node = _add_node(nodes, CommandNode(NODE_LITERAL, children=(step_val,), executable=True, name="step"))
        return _add_node(
            nodes,
            CommandNode(NODE_LITERAL, children=(q_node, rate_node, freeze_node, unfreeze_node, step_node), name=label),
        )

    async def sync_player(self, player) -> None:
        if not self._active or player.connection.closing or not player.connection.play_joined:
            return
        await player.connection.send(self.build_packet(player))

    async def sync_all(self) -> None:
        if not self._active or self.server is None:
            return
        for inst in tuple(self.server.instances.values()):
            for player in tuple(inst.players):
                await self.sync_player(player)

    async def _on_join(self, event: PlayerJoinEvent) -> None:
        await self.sync_player(event.player)
        if (self._tick_rate != 20.0 or self._tick_frozen) and not event.player.connection.closing and event.player.connection.play_joined:
            await event.player.connection.send(SetTickingState(self._tick_rate, self._tick_frozen))

    async def execute_console(self, raw_line: str) -> list[str]:
        """Run a command from the server console with OP level 4."""
        if not self._active or self.server is None:
            return ["Command module is not active."]
        raw = raw_line.strip()
        if not raw:
            return []
        parts = raw.split()
        label = parts[0].removeprefix("/")
        spec = self._resolve(label)
        sender = _ConsoleSender(self.server)
        if spec is None:
            return [f"Unknown command: /{label}. Type 'help' for commands."]
        ctx = CommandContext(
            server=self.server,
            player=sender,
            label=label,
            raw=raw,
            args=tuple(parts[1:]),
        )
        try:
            await spec.handler(ctx)
        except ValueError as exc:
            sender.messages.append(f"Error: {exc}")
        return sender.messages

    async def _on_command(self, event: CommandEvent) -> None:
        if not self._active or event.handled:
            return
        raw = event.command.strip()
        if not raw:
            return
        parts = raw.split()
        label = parts[0].removeprefix("/")
        spec = self._resolve(label)
        if spec is None:
            return
        event.handled = True
        player = event.player
        if not self._permitted(player, spec):
            await player.send_message("You do not have permission to use this command.", color="red")
            return
        ctx = CommandContext(
            server=self.server,
            player=player,
            label=label,
            raw=raw,
            args=tuple(parts[1:]),
        )
        try:
            await spec.handler(ctx)
        except ValueError as exc:
            await ctx.error(str(exc))

    def _suggest_values(self, player, arg: CommandArg, prefix: str) -> list[str]:
        low = prefix.lower()
        candidates: list[str] = []
        if arg.choices:
            candidates.extend(c for c in arg.choices if c.lower().startswith(low))
        if arg.suggest is not None:
            candidates.extend(c for c in arg.suggest(player, prefix) if c.lower().startswith(low))
        if arg.kind in ("player", "single_player"):
            for peer in _online_players(self.server):
                if peer.username.lower().startswith(low):
                    candidates.append(peer.username)
        elif arg.kind == "gamemode":
            candidates.extend(m for m in ("survival", "creative", "adventure", "spectator") if m.startswith(low))
        elif arg.kind == "weather":
            candidates.extend(m for m in ("clear", "rain", "thunder") if m.startswith(low))
        elif arg.kind == "world":
            candidates.extend(name for name in sorted(self.server.instances) if name.lower().startswith(low))
        elif arg.kind == "gamerule":
            gr = self.server.service("gamerules") or getattr(self.server, "_game_rules", None)
            if gr is not None:
                candidates.extend(r for r in sorted(gr._rules) if r.startswith(low))
        elif arg.kind == "entity":
            candidates.extend(e for e in sorted(living_entity_types()) if e.startswith(low.removeprefix("minecraft:")))
        elif arg.kind == "item":
            if self._item_names is None:
                self._item_names = _all_item_names()
            for name in self._item_names:
                if name.startswith(low.removeprefix("minecraft:")):
                    candidates.append(name)
                    if len(candidates) >= 64:
                        break
        seen = set()
        unique = []
        for item in candidates:
            if item not in seen:
                seen.add(item)
                unique.append(item)
                if len(unique) >= 64:
                    break
        return unique

    async def _on_packet(self, event: PacketReceiveEvent) -> None:
        if event.cancelled or not self._active or event.connection.state is not State.PLAY:
            return
        if not event.connection.play_joined:
            return
        packet = event.packet
        if not isinstance(packet, TabCompleteRequest):
            return
        event.cancelled = True
        player = event.connection.play.player
        raw = packet.text
        offset = 1 if raw.startswith("/") else 0
        body = raw[offset:]

        if not body or " " not in body:
            prefix = body.lower()
            matches = sorted(
                name
                for name in (*self._commands, *self._aliases)
                if (spec := self._resolve(name)) is not None
                and self._permitted(player, spec)
                and name.startswith(prefix)
            )[:64]
            await player.connection.send(
                TabCompleteResponse(
                    packet.transaction_id,
                    offset,
                    len(body),
                    tuple((m, None) for m in matches),
                )
            )
            return

        ends_with_space = body.endswith(" ")
        tokens = body.split()
        cmd_label = tokens[0]
        spec = self._resolve(cmd_label)
        if spec is None or not self._permitted(player, spec) or not spec.args:
            await player.connection.send(TabCompleteResponse(packet.transaction_id, len(raw), 0, ()))
            return

        if ends_with_space:
            arg_idx = len(tokens) - 1
            prefix = ""
            start = len(raw)
        else:
            arg_idx = len(tokens) - 2
            prefix = tokens[-1]
            start = len(raw) - len(prefix)

        if arg_idx < 0:
            arg_idx = 0
        if arg_idx >= len(spec.args):
            if spec.args[-1].kind == "greedy":
                arg_idx = len(spec.args) - 1
            else:
                await player.connection.send(TabCompleteResponse(packet.transaction_id, start, len(prefix), ()))
                return

        arg = spec.args[arg_idx]
        matches = self._suggest_values(player, arg, prefix)
        await player.connection.send(
            TabCompleteResponse(
                packet.transaction_id,
                start,
                len(prefix),
                tuple((m, None) for m in matches),
            )
        )

    # ------------------------------------------------------------------ built-ins
    def _install_builtins(self) -> None:
        self.register(
            "help", self._cmd_help,
            args=(CommandArg("command", "word", required=False),),
            description="List available commands or show usage for one command.",
            usage="/help [command]",
        )
        self.register(
            "list", self._cmd_list,
            description="List online players.",
            usage="/list",
        )
        self.register(
            "seed", self._cmd_seed,
            description="Show the current world generator seed.",
            usage="/seed",
        )
        self.register(
            "say", self._cmd_say,
            args=(CommandArg("message", "greedy"),),
            permission="voidmc.command.say",
            permission_level=2,
            description="Broadcast a message to all online players.",
            usage="/say <message>",
        )
        self.register(
            "gamemode", self._cmd_gamemode,
            aliases=("gm",),
            args=(
                CommandArg("mode", "gamemode"),
                CommandArg("player", "player", required=False),
            ),
            permission="voidmc.command.gamemode",
            permission_level=2,
            description="Change a player's game mode.",
            usage="/gamemode <survival|creative|adventure|spectator> [player]",
        )
        self.register(
            "tp", self._cmd_tp,
            aliases=("teleport",),
            args=(
                CommandArg("target", "player"),
                CommandArg("dest", "word", required=False),
            ),
            permission="voidmc.command.tp",
            permission_level=2,
            description="Teleport players or yourself to players/coordinates.",
            usage="/tp <x y z | player | target dest | target x y z>",
            tree_builder=self._build_tp_tree,
        )
        self.register(
            "world", self._cmd_world,
            args=(CommandArg("instance", "world"),),
            permission="voidmc.command.world",
            permission_level=2,
            description="Transfer to another server instance.",
            usage="/world <instance>",
        )
        self.register(
            "recipe", self._cmd_recipe,
            args=(
                CommandArg("action", "word", choices=("give", "take")),
                CommandArg("player", "player"),
                CommandArg("recipe", "greedy", suggest=self._suggest_recipes),
            ),
            permission="voidmc.command.recipe",
            permission_level=2,
            description="Give or take crafting and cooking recipes.",
            usage="/recipe <give|take> <player> <recipe|*>",
        )
        self.register(
            "give", self._cmd_give,
            args=(
                CommandArg("player", "player"),
                CommandArg("item", "item"),
                CommandArg("count", "int", required=False),
            ),
            permission="voidmc.command.give",
            permission_level=2,
            description="Give items to a player.",
            usage="/give <player> <item> [count]",
        )
        self.register(
            "clear", self._cmd_clear,
            args=(
                CommandArg("player", "player", required=False),
                CommandArg("item", "item", required=False),
            ),
            permission="voidmc.command.clear",
            permission_level=2,
            description="Clear a player's inventory.",
            usage="/clear [player] [item]",
        )
        self.register(
            "time", self._cmd_time,
            args=(
                CommandArg("action", "word", choices=("set", "add", "query")),
                CommandArg("value", "word", required=False, choices=("day", "noon", "sunset", "night", "midnight")),
            ),
            permission="voidmc.command.time",
            permission_level=2,
            description="Query or change the current world's time of day.",
            usage="/time <set|add|query> [value]",
            tree_builder=self._build_time_tree,
        )
        self.register(
            "weather", self._cmd_weather,
            args=(
                CommandArg("mode", "weather", choices=("clear", "rain", "thunder")),
                CommandArg("seconds", "int", required=False),
            ),
            permission="voidmc.command.weather",
            permission_level=2,
            description="Change the weather in the current world.",
            usage="/weather <clear|rain|thunder> [seconds]",
        )
        self.register(
            "difficulty", self._cmd_difficulty,
            args=(CommandArg("level", "word", required=False, choices=("peaceful", "easy", "normal", "hard")),),
            permission="voidmc.command.difficulty",
            permission_level=2,
            description="Query or set server difficulty.",
            usage="/difficulty [peaceful|easy|normal|hard]",
        )
        self.register(
            "summon", self._cmd_summon,
            args=(
                CommandArg("entity", "entity"),
                CommandArg("pos", "vec3", required=False),
            ),
            permission="voidmc.command.summon",
            permission_level=2,
            description="Summon a living entity.",
            usage="/summon <entity> [x y z]",
        )
        self.register(
            "spawn", self._cmd_spawn,
            args=(CommandArg("entity", "entity", required=False),),
            permission="voidmc.command.spawn",
            permission_level=2,
            description="Spawn a living entity beside you (or clear all).",
            usage="/spawn [entity|clear]",
        )
        self.register(
            "kill", self._cmd_kill,
            args=(CommandArg("target", "player", required=False),),
            permission="voidmc.command.kill",
            permission_level=2,
            description="Kill a player or @e entities in the current world.",
            usage="/kill [player|@e]",
        )
        self.register(
            "gamerule", self._cmd_gamerule,
            args=(
                CommandArg("rule", "gamerule", required=False),
                CommandArg("value", "word", required=False),
            ),
            permission="voidmc.command.gamerule",
            permission_level=2,
            description="Query or set an instance game rule.",
            usage="/gamerule [rule] [value]",
        )
        self.register(
            "worldborder", self._cmd_worldborder,
            args=(
                CommandArg("action", "word", choices=("get", "set", "center")),
                CommandArg("a", "float", required=False),
                CommandArg("b", "float", required=False),
            ),
            permission="voidmc.command.worldborder",
            permission_level=2,
            description="Inspect or modify the instance world border.",
            usage="/worldborder <get|set <diameter> [seconds]|center <x> <z>>",
        )
        self.register(
            "xp", self._cmd_xp,
            aliases=("experience",),
            args=(
                CommandArg("action", "word", choices=("add", "set")),
                CommandArg("player", "player"),
                CommandArg("amount", "int"),
                CommandArg("unit", "word", required=False, choices=("levels", "points")),
            ),
            permission="voidmc.command.xp",
            permission_level=2,
            description="Add or set experience points/levels.",
            usage="/xp <add|set> <player> <amount> [levels|points]",
            tree_builder=self._build_xp_tree,
        )
        self.register(
            "effect", self._cmd_effect,
            args=(
                CommandArg("action", "word", choices=("give", "clear")),
                CommandArg("player", "player"),
                CommandArg("effect", "effect", required=False),
                CommandArg("seconds", "int", required=False),
                CommandArg("amplifier", "int", required=False),
            ),
            permission="voidmc.command.effect",
            permission_level=2,
            description="Give or remove status effects.",
            usage="/effect <give|clear> <player> [effect] [seconds] [amplifier]",
            tree_builder=self._build_effect_tree,
        )
        self.register(
            "enchant", self._cmd_enchant,
            args=(
                CommandArg("player", "player"),
                CommandArg("enchantment", "enchantment"),
                CommandArg("level", "int", required=False),
            ),
            permission="voidmc.command.enchant",
            permission_level=2,
            description="Enchant a player's held item.",
            usage="/enchant <player> <enchantment> [level]",
        )
        self.register(
            "setblock", self._cmd_setblock,
            args=(
                CommandArg("pos", "block_pos"),
                CommandArg("block", "block"),
            ),
            permission="voidmc.command.setblock",
            permission_level=2,
            description="Set a block at the given coordinates.",
            usage="/setblock <x y z> <block>",
        )
        self.register(
            "setworldspawn", self._cmd_setworldspawn,
            args=(CommandArg("pos", "block_pos", required=False),),
            permission="voidmc.command.setworldspawn",
            permission_level=2,
            description="Set the world spawn coordinates.",
            usage="/setworldspawn [x y z]",
        )
        self.register(
            "heal", self._cmd_heal,
            args=(CommandArg("player", "player", required=False),),
            permission="voidmc.command.heal",
            permission_level=2,
            description="Restore full health to a player.",
            usage="/heal [player]",
        )
        self.register(
            "feed", self._cmd_feed,
            args=(CommandArg("player", "player", required=False),),
            permission="voidmc.command.feed",
            permission_level=2,
            description="Restore full hunger to a player.",
            usage="/feed [player]",
        )
        self.register(
            "op", self._cmd_op,
            args=(
                CommandArg("player", "player"),
                CommandArg("level", "int", required=False),
            ),
            permission="voidmc.command.op",
            permission_level=3,
            description="Grant operator status to a player.",
            usage="/op <player> [level]",
        )
        self.register(
            "deop", self._cmd_deop,
            args=(CommandArg("player", "player"),),
            permission="voidmc.command.deop",
            permission_level=3,
            description="Revoke operator status from a player.",
            usage="/deop <player>",
        )
        self.register(
            "kick", self._cmd_kick,
            args=(
                CommandArg("player", "player"),
                CommandArg("reason", "greedy", required=False),
            ),
            permission="voidmc.command.kick",
            permission_level=3,
            description="Disconnect a player from the server.",
            usage="/kick <player> [reason]",
        )
        self.register(
            "save", self._cmd_save,
            permission="voidmc.command.save",
            permission_level=3,
            description="Flush world and player data to disk.",
            usage="/save",
        )
        self.register(
            "tick", self._cmd_tick,
            args=(
                CommandArg("action", "word", choices=("query", "rate", "freeze", "unfreeze", "step")),
                CommandArg("value", "float", required=False),
            ),
            permission="voidmc.command.tick",
            permission_level=2,
            description="Inspect or control client tick rate and freeze state.",
            usage="/tick <query|rate <5..100>|freeze|unfreeze|step [ticks]>",
            tree_builder=self._build_tick_tree,
        )
        self.register(
            "transfer", self._cmd_transfer,
            args=(
                CommandArg("host", "word"),
                CommandArg("port", "int", required=False),
                CommandArg("player", "player", required=False),
            ),
            permission="voidmc.command.transfer",
            permission_level=3,
            description="Transfer players to another server address.",
            usage="/transfer <host> [port] [player]",
        )
        self.register(
            "stopsound", self._cmd_stopsound,
            args=(
                CommandArg("player", "player"),
                CommandArg("sound", "word", required=False),
            ),
            permission="voidmc.command.stopsound",
            permission_level=2,
            description="Stop sounds playing for a target player.",
            usage="/stopsound <player> [sound]",
        )
        self.register(
            "viewdistance", self._cmd_viewdistance,
            args=(CommandArg("chunks", "int", required=False),),
            permission="voidmc.command.viewdistance",
            permission_level=3,
            description="Query or change server chunk view distance (2..32).",
            usage="/viewdistance [2..32]",
        )
        self.register(
            "simdistance", self._cmd_simdistance,
            args=(CommandArg("chunks", "int", required=False),),
            permission="voidmc.command.simdistance",
            permission_level=3,
            description="Query or change server simulation distance (1..32).",
            usage="/simdistance [1..32]",
        )
        self.register(
            "threads", self._cmd_threads,
            aliases=("perf",),
            permission="voidmc.command.threads",
            permission_level=2,
            description="Show CPU core allocation, worker pool states, and streaming metrics.",
            usage="/threads",
        )
        self.register(
            "locate", self._cmd_locate,
            args=(CommandArg("target", "word"),),
            permission="voidmc.command.locate",
            permission_level=2,
            description="Locate the nearest village, cave entrance, or structure.",
            usage="/locate <village|ruined_portal|watchtower|desert_well|witch_hut|stronghold|fortress|exit_portal|end_gateway|cave>",
        )
        self.register(
            "stop", self._cmd_stop,
            permission="voidmc.command.stop",
            permission_level=4,
            description="Shut down the server cleanly.",
            usage="/stop",
        )

    async def _cmd_help(self, ctx: CommandContext) -> None:
        if ctx.args:
            spec = self._resolve(ctx.args[0])
            if spec is None or not self._permitted(ctx.player, spec):
                await ctx.error(f"Unknown command: {ctx.args[0]}")
                return
            await ctx.reply(f"{spec.usage} - {spec.description}", color="aqua")
            return
        available = sorted(
            spec.name for spec in self._commands.values() if self._permitted(ctx.player, spec)
        )
        await ctx.reply("Commands: " + ", ".join(f"/{n}" for n in available), color="aqua")

    async def _cmd_list(self, ctx: CommandContext) -> None:
        names = sorted(p.username for p in _online_players(ctx.server))
        await ctx.reply(
            f"Online ({len(names)}/{ctx.server.cfg.max_players}): {', '.join(names)}",
            color="green",
        )

    async def _cmd_seed(self, ctx: CommandContext) -> None:
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        seed = getattr(inst.generator, "seed", None)
        if seed is None:
            await ctx.reply("Current world generator has no seed.", color="gray")
        else:
            await ctx.reply(f"Seed: [{seed}]", color="green")

    async def _cmd_say(self, ctx: CommandContext) -> None:
        if not ctx.args:
            await ctx.error("Usage: /say <message>")
            return
        await ctx.server.broadcast_message(f"[{ctx.player.username}] {' '.join(ctx.args)}")

    async def _cmd_gamemode(self, ctx: CommandContext) -> None:
        if not 1 <= len(ctx.args) <= 2:
            await ctx.error("Usage: /gamemode <mode> [player]")
            return
        mode = _GAMEMODES.get(ctx.args[0].lower())
        if mode is None:
            await ctx.error(f"Unknown game mode: {ctx.args[0]}")
            return
        if len(ctx.args) == 1:
            if getattr(ctx.player, "is_console", False):
                await ctx.error("Console must specify a player: /gamemode <mode> <player>")
                return
            targets = [ctx.player]
        else:
            targets = _resolve_players(ctx, ctx.args[1])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[1]}")
            return
        mode_name = ("Survival", "Creative", "Adventure", "Spectator")[mode]
        for target in targets:
            if await target.set_game_mode(mode):
                await ctx.reply(f"Set {target.username}'s game mode to {mode_name}.", color="green")

    async def _cmd_tp(self, ctx: CommandContext) -> None:
        n = len(ctx.args)
        console = getattr(ctx.player, "is_console", False)
        if n == 1:
            if console:
                await ctx.error("Console cannot teleport itself: use /tp <target> <dest|x y z>")
                return
            dest = _find_player(ctx.server, ctx.args[0])
            if dest is None:
                await ctx.error(f"Player not found: {ctx.args[0]}")
                return
            if dest.instance is not ctx.player.instance:
                ctx.player.transfer(dest.instance, position=dest.position, rotation=dest.rotation)
            else:
                await ctx.player.teleport(*dest.position, *dest.rotation)
            await ctx.reply(f"Teleported to {dest.username}.", color="green")
            return
        if n == 2:
            targets = _resolve_players(ctx, ctx.args[0])
            dest = _find_player(ctx.server, ctx.args[1])
            if not targets or dest is None:
                await ctx.error("Target or destination player not found.")
                return
            for target in targets:
                if dest.instance is not target.instance:
                    target.transfer(dest.instance, position=dest.position, rotation=dest.rotation)
                else:
                    await target.teleport(*dest.position, *dest.rotation)
                await ctx.reply(f"Teleported {target.username} to {dest.username}.", color="green")
            return
        if n == 3:
            if console:
                await ctx.error("Console must specify a player: /tp <target> <x> <y> <z>")
                return
            targets = [ctx.player]
            coords = ctx.args
        elif n == 4:
            targets = _resolve_players(ctx, ctx.args[0])
            if not targets:
                await ctx.error(f"Player not found: {ctx.args[0]}")
                return
            coords = ctx.args[1:]
        else:
            await ctx.error("Usage: /tp <x y z | player | target dest | target x y z>")
            return
        for target in targets:
            bx, by, bz = target.position
            x = _parse_coord(coords[0], bx)
            y = _parse_coord(coords[1], by)
            z = _parse_coord(coords[2], bz)
            await target.teleport(x, y, z, *target.rotation)
            await ctx.reply(f"Teleported {target.username} to {x:.2f}, {y:.2f}, {z:.2f}.", color="green")

    async def _cmd_world(self, ctx: CommandContext) -> None:
        if getattr(ctx.player, "is_console", False):
            await ctx.error("Console cannot switch worlds.")
            return
        if len(ctx.args) != 1:
            await ctx.error("Usage: /world <instance>")
            return
        dest = ctx.server.instances.get(ctx.args[0])
        if dest is None:
            await ctx.error(f"Unknown world instance: {ctx.args[0]}")
            return
        if dest is ctx.player.instance:
            await ctx.reply(f"Already in {dest.name}.", color="gray")
            return
        ctx.player.transfer(dest)
        await ctx.reply(f"Transferring to {dest.name}.", color="green")

    def _suggest_recipes(self, player, prefix):
        book = getattr(self.server.service("inventory"), "_recipe_book", None)
        return book.suggestions(prefix.lower()) if book and book.providers else ()

    async def _cmd_recipe(self, ctx: CommandContext) -> None:
        if len(ctx.args) != 3 or ctx.args[0] not in ("give", "take"):
            await ctx.error("Usage: /recipe <give|take> <player> <recipe|*>")
            return
        book = getattr(ctx.server.service("inventory"), "_recipe_book", None)
        if not book or not book.providers:
            await ctx.error("No recipe book is installed.")
            return
        action, selector, recipe = ctx.args
        targets = _resolve_players(ctx, selector)
        if not targets:
            await ctx.error(f"Player not found: {selector}")
            return
        change = book.give if action == "give" else book.take
        total = 0
        for target in targets:
            total += await change(target, recipe)
        if not total:
            await ctx.error("No recipes changed.")
            return
        verb = "Unlocked" if action == "give" else "Removed"
        noun = "recipe" if total == 1 else "recipes"
        await ctx.reply(f"{verb} {total} {noun}.", color="green")

    async def _cmd_give(self, ctx: CommandContext) -> None:
        inv = ctx.server.service("inventory")
        if inv is None:
            await ctx.error("Inventory service is not installed.")
            return
        if not 2 <= len(ctx.args) <= 3:
            await ctx.error("Usage: /give <player> <item> [count]")
            return
        targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        item_name = _clean_id(ctx.args[1])
        count = int(ctx.args[2]) if len(ctx.args) == 3 else 1
        if not 1 <= count <= 6400:
            await ctx.error("Count must be between 1 and 6400.")
            return
        proto = inv.item(item_name, 1)
        max_stack = inv.data.item_stacks[proto.item_id]
        for target in targets:
            remaining = count
            while remaining > 0:
                chunk = min(remaining, max_stack)
                leftover = await inv.give(target, inv.item(item_name, chunk))
                if leftover is not None:
                    remaining -= chunk - leftover.count
                    break
                remaining -= chunk
            given = count - remaining
            await ctx.reply(f"Gave {given}x {item_name} to {target.username}.", color="green")

    async def _cmd_clear(self, ctx: CommandContext) -> None:
        inv_svc = ctx.server.service("inventory")
        if inv_svc is None:
            await ctx.error("Inventory service is not installed.")
            return
        if len(ctx.args) > 2:
            await ctx.error("Usage: /clear [player] [item]")
            return
        if not ctx.args:
            if getattr(ctx.player, "is_console", False):
                await ctx.error("Console must specify a player: /clear <player> [item]")
                return
            targets = [ctx.player]
        else:
            targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        match_id = inv_svc.data.item_id(_clean_id(ctx.args[1])) if len(ctx.args) == 2 else None
        for target in targets:
            inv = inv_svc.inventories.get(target)
            if inv is None:
                await ctx.error(f"{target.username} has no inventory.")
                continue
            cleared = 0
            for slot in range(5, 46):
                stack = inv.slots[slot]
                if stack is not None and (match_id is None or stack.item_id == match_id):
                    cleared += stack.count
                    inv.slots[slot] = None
            if inv.cursor is not None and (match_id is None or inv.cursor.item_id == match_id):
                cleared += inv.cursor.count
                inv.cursor = None
            if cleared:
                inv.bump()
                await inv_svc.refresh_inventory(target)
            await ctx.reply(f"Cleared {cleared} item(s) from {target.username}.", color="green")

    async def _cmd_time(self, ctx: CommandContext) -> None:
        if not ctx.args or ctx.args[0].lower() not in ("set", "add", "query"):
            await ctx.error("Usage: /time <set|add|query> [value]")
            return
        action = ctx.args[0].lower()
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        if action == "query":
            await ctx.reply(f"Time is {inst.time_of_day}", color="green")
            return
        if len(ctx.args) != 2:
            await ctx.error(f"Usage: /time {action} <value>")
            return
        raw_val = ctx.args[1].lower()
        ticks = _TIMES[raw_val] if (action == "set" and raw_val in _TIMES) else int(raw_val)
        new_time = ticks if action == "set" else inst.time_of_day + ticks
        await inst.set_time(new_time)
        await ctx.reply(f"Set time to {inst.time_of_day}.", color="green")

    async def _cmd_weather(self, ctx: CommandContext) -> None:
        weather = ctx.server.service("weather")
        if weather is None:
            await ctx.error("Weather service is not installed.")
            return
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        if not 1 <= len(ctx.args) <= 2:
            await ctx.error("Usage: /weather <clear|rain|thunder> [seconds]")
            return
        mode = ctx.args[0].lower()
        if mode not in ("clear", "rain", "thunder"):
            await ctx.error("Weather must be clear, rain, or thunder.")
            return
        duration = int(ctx.args[1]) * 20 if len(ctx.args) == 2 else None
        await weather.set_weather(inst, mode, duration_ticks=duration)
        await ctx.reply(f"Set weather to {mode}.", color="green")

    async def _cmd_difficulty(self, ctx: CommandContext) -> None:
        vitals = ctx.server.service("vitals")
        if vitals is None:
            await ctx.error("Vitals service is not installed.")
            return
        names = ("Peaceful", "Easy", "Normal", "Hard")
        if not ctx.args:
            await ctx.reply(f"Difficulty is {names[vitals.difficulty]}.", color="green")
            return
        level = _DIFFICULTIES.get(ctx.args[0].lower())
        if level is None:
            await ctx.error("Difficulty must be peaceful, easy, normal, or hard.")
            return
        vitals.difficulty = level
        for player in _online_players(ctx.server):
            await player.connection.send(ServerDifficulty(level))
        await ctx.reply(f"Difficulty set to {names[level]}.", color="green")

    def _activate_summoned(self, entity, name: str) -> None:
        variants = self.server.service("farm_variants")
        if variants is not None:
            variants.initialize(entity)
        activators = self.server.service("mob_activators")
        if activators is not None:
            activators.activate(entity)
        else:
            from ..world.living_physics import track_mob_physics
            track_mob_physics(entity._owner._motion, entity)

    async def _cmd_summon(self, ctx: CommandContext) -> None:
        entities = ctx.server.service("entities")
        if entities is None:
            await ctx.error("Entities service is not installed.")
            return
        if len(ctx.args) not in (1, 4):
            await ctx.error("Usage: /summon <entity> [x y z]")
            return
        name = _clean_id(ctx.args[0])
        if name not in living_entity_types():
            await ctx.error(f"Unknown living entity: {ctx.args[0]}")
            return
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        if len(ctx.args) == 4:
            bx, by, bz = ctx.player.position
            pos = (_parse_coord(ctx.args[1], bx), _parse_coord(ctx.args[2], by), _parse_coord(ctx.args[3], bz))
        else:
            if getattr(ctx.player, "is_console", False):
                pos = inst.spawn
            else:
                pos = ctx.player.position
        entity = entities.create(inst, name, pos, max_health=20.0)
        self._activate_summoned(entity, name)
        await entities.refresh(instance=inst)
        await ctx.reply(f"Summoned {name}.", color="green")

    async def _cmd_spawn(self, ctx: CommandContext) -> None:
        entities = ctx.server.service("entities")
        if entities is None:
            await ctx.error("Entities service is not installed.")
            return
        if len(ctx.args) > 1:
            await ctx.error("Usage: /spawn [entity|clear]")
            return
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        name = _clean_id(ctx.args[0]) if ctx.args else "zombie"
        if name == "clear":
            await entities.clear(inst)
            await ctx.reply("Cleared entities in this world.", color="green")
            return
        kind = living_entity_types().get(name)
        if kind is None or not (0 < kind.width <= 4.0 and 0 < kind.height <= 8.0):
            await ctx.error(f"Unknown or unsupported living entity: {name}")
            return
        if getattr(ctx.player, "is_console", False):
            pos = inst.spawn
        else:
            pos = _nearby_position(inst, ctx.player.position, ctx.player.rotation[0], kind.width, kind.height)
        entity = entities.create(inst, name, pos, max_health=20.0)
        self._activate_summoned(entity, name)
        await entities.refresh(instance=inst)
        await ctx.reply(f"Spawned {name}.", color="green")

    async def _cmd_kill(self, ctx: CommandContext) -> None:
        if len(ctx.args) > 1:
            await ctx.error("Usage: /kill [player|@e]")
            return
        if ctx.args and ctx.args[0] == "@e":
            entities = ctx.server.service("entities")
            if entities is None:
                await ctx.error("Entities service is not installed.")
                return
            inst = ctx.player.instance
            count = len([e for e in entities.entities if e.instance is inst])
            await entities.clear(inst)
            await ctx.reply(f"Killed {count} entity/entities.", color="green")
            return
        if not ctx.args:
            if getattr(ctx.player, "is_console", False):
                await ctx.error("Console must specify a target: /kill <player|@e>")
                return
            targets = [ctx.player]
        else:
            targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        vitals = ctx.server.service("vitals")
        if vitals is None:
            await ctx.error("Vitals service is not installed.")
            return
        for target in targets:
            await vitals.damage(target, 1_000_000.0, damage_type="minecraft:generic", bypass_immunity=True)
            await ctx.reply(f"Killed {target.username}.", color="green")

    async def _cmd_gamerule(self, ctx: CommandContext) -> None:
        gr = ctx.server.service("gamerules") or getattr(ctx.server, "_game_rules", None)
        if gr is None:
            await ctx.error("GameRules service is not installed.")
            return
        inst = ctx.player.instance
        if not ctx.args:
            await ctx.reply("Rules: " + ", ".join(sorted(gr._rules)), color="aqua")
            return
        rule = gr._rule(gr._rules, ctx.args[0])
        if len(ctx.args) == 1:
            await ctx.reply(f"{rule.name} = {gr.get(inst, rule.name)}", color="green")
            return
        if len(ctx.args) == 2:
            parsed = rule.parse(ctx.args[1])
            await gr.set(inst, rule.name, parsed)
            await ctx.reply(f"Game rule {rule.name} set to {parsed}.", color="green")
            return
        await ctx.error("Usage: /gamerule [rule] [value]")

    async def _cmd_worldborder(self, ctx: CommandContext) -> None:
        border = ctx.server.service("world_border")
        if border is None:
            await ctx.error("WorldBorder service is not installed.")
            return
        if not ctx.args:
            await ctx.error("Usage: /worldborder <get|set <diameter> [seconds]|center <x> <z>>")
            return
        action = ctx.args[0].lower()
        inst = ctx.player.instance
        if action == "get":
            size, _ = border.size(inst)
            await ctx.reply(f"World border is currently {size:.2f} blocks wide.", color="green")
            return
        if action == "set" and len(ctx.args) in (2, 3):
            diameter = float(ctx.args[1])
            ticks = int(float(ctx.args[2]) * 20) if len(ctx.args) == 3 else 0
            await border.configure(inst, diameter=diameter, duration_ticks=ticks)
            await ctx.reply(f"World border set to {diameter} blocks.", color="green")
            return
        if action == "center" and len(ctx.args) == 3:
            cx, cz = float(ctx.args[1]), float(ctx.args[2])
            await border.configure(inst, center=(cx, cz))
            await ctx.reply(f"World border center set to {cx}, {cz}.", color="green")
            return
        await ctx.error("Usage: /worldborder <get|set <diameter> [seconds]|center <x> <z>>")

    async def _cmd_xp(self, ctx: CommandContext) -> None:
        vitals = ctx.server.service("vitals")
        if vitals is None:
            await ctx.error("Vitals service is not installed.")
            return
        if not 3 <= len(ctx.args) <= 4:
            await ctx.error("Usage: /xp <add|set> <player> <amount> [levels|points]")
            return
        action = ctx.args[0].lower()
        if action not in ("add", "set"):
            await ctx.error("Action must be add or set.")
            return
        targets = _resolve_players(ctx, ctx.args[1])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[1]}")
            return
        amount = int(ctx.args[2])
        unit = ctx.args[3].lower() if len(ctx.args) == 4 else "points"
        if unit not in ("levels", "points"):
            await ctx.error("Unit must be levels or points.")
            return
        for target in targets:
            vstate = vitals.get(target)
            if vstate is None:
                continue
            if unit == "levels":
                new_lvl = max(0, (vstate.level + amount) if action == "add" else amount)
                await vitals.set_experience(target, vstate.progress, level=new_lvl, total=vstate.experience)
            else:
                if action == "set":
                    rem = max(0, amount)
                    prog, lvl, total = 0.0, 0, 0
                else:
                    rem = max(0, amount)
                    prog, lvl, total = vstate.progress, vstate.level, vstate.experience
                while rem > 0:
                    step = min(rem, 2477)
                    bal = xp_gain(prog, lvl, total, step)
                    prog, lvl, total = bal.progress, bal.level, bal.total
                    rem -= step
                await vitals.set_experience(target, prog, level=lvl, total=total)
            await ctx.reply(f"Updated experience for {target.username}.", color="green")

    async def _cmd_effect(self, ctx: CommandContext) -> None:
        effects = ctx.server.service("effects")
        if effects is None:
            await ctx.error("Effects service is not installed.")
            return
        if len(ctx.args) < 2:
            await ctx.error("Usage: /effect <give|clear> <player> [effect] [seconds|infinite] [amplifier] [hideParticles]")
            return
        action = ctx.args[0].lower()
        targets = _resolve_players(ctx, ctx.args[1])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[1]}")
            return
        if action == "clear":
            eff_name = _clean_id(ctx.args[2]) if len(ctx.args) >= 3 else None
            for target in targets:
                await effects.remove(target, eff_name)
                await ctx.reply(f"Cleared effects from {target.username}.", color="green")
            return
        if action == "give":
            if len(ctx.args) < 3:
                await ctx.error("Usage: /effect give <player> <effect> [seconds|infinite] [amplifier] [hideParticles]")
                return
            eff_name = _clean_id(ctx.args[2])
            if len(ctx.args) >= 4 and ctx.args[3].lower() == "infinite":
                duration = -1
            else:
                seconds = int(ctx.args[3]) if len(ctx.args) >= 4 else 30
                if not 1 <= seconds <= 1000000:
                    await ctx.error("Seconds must be in 1..1000000 or 'infinite'.")
                    return
                duration = seconds * 20
            amplifier = int(ctx.args[4]) if len(ctx.args) >= 5 else 0
            if not 0 <= amplifier <= 255:
                await ctx.error("Amplifier must be in 0..255.")
                return
            hide = False
            if len(ctx.args) >= 6:
                raw_hide = ctx.args[5].lower()
                if raw_hide not in ("true", "false"):
                    await ctx.error("hideParticles must be true or false.")
                    return
                hide = raw_hide == "true"
            flags = 4 if hide else 6
            for target in targets:
                await effects.apply(target, eff_name, amplifier=amplifier, duration=duration, flags=flags)
                await ctx.reply(f"Applied {eff_name} to {target.username}.", color="green")
            return
        await ctx.error("Usage: /effect <give|clear> <player> [effect] [seconds|infinite] [amplifier] [hideParticles]")

    async def _cmd_enchant(self, ctx: CommandContext) -> None:
        inv_svc = ctx.server.service("inventory")
        if inv_svc is None:
            await ctx.error("Inventory service is not installed.")
            return
        if not 2 <= len(ctx.args) <= 3:
            await ctx.error("Usage: /enchant <player> <enchantment> [level]")
            return
        targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        ench_name = _clean_id(ctx.args[1])
        level = int(ctx.args[2]) if len(ctx.args) == 3 else 1
        if not 1 <= level <= 255:
            await ctx.error("Level must be 1..255.")
            return
        for target in targets:
            inv = inv_svc.inventories.get(target)
            if inv is None or inv.held is None:
                await ctx.error(f"{target.username} is not holding an item.")
                continue
            current = dict(inv.held.enchantments)
            ench_idx = ctx.server.registries.index_of("minecraft:enchantment", "minecraft:" + ench_name)
            current[ench_idx] = level
            inv.slots[36 + inv.selected] = inv.held.with_enchantments(current.items())
            inv.bump()
            await inv_svc.refresh_inventory(target)
            await ctx.reply(f"Enchanted held item for {target.username} with {ench_name} {level}.", color="green")

    async def _cmd_setblock(self, ctx: CommandContext) -> None:
        if len(ctx.args) != 4:
            await ctx.error("Usage: /setblock <x y z> <block>")
            return
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        bx, by, bz = ctx.player.position
        x = math.floor(_parse_coord(ctx.args[0], bx))
        y = math.floor(_parse_coord(ctx.args[1], by))
        z = math.floor(_parse_coord(ctx.args[2], bz))
        block_name = _clean_id(ctx.args[3])
        idata = interaction_data()
        block = idata.by_name.get(block_name)
        if block is None:
            await ctx.error(f"Unknown block: {ctx.args[3]}")
            return
        pos = (x, y, z)
        prev = inst.get_block(*pos)
        inst.set_block(*pos, block.default)
        await broadcast_changes(inst, {pos: block.default}, previous={pos: prev})
        if ctx.server.events.has(BlocksChangedEvent):
            await ctx.server.events.emit(BlocksChangedEvent(inst, ((pos, prev, block.default),)))
        await ctx.reply(f"Set block at {x} {y} {z} to {block_name}.", color="green")

    async def _cmd_setworldspawn(self, ctx: CommandContext) -> None:
        inst = ctx.player.instance
        if inst is None:
            await ctx.error("No world instance available.")
            return
        if not ctx.args:
            pos = tuple(ctx.player.position)
        elif len(ctx.args) == 3:
            bx, by, bz = ctx.player.position
            pos = (
                _parse_coord(ctx.args[0], bx),
                _parse_coord(ctx.args[1], by),
                _parse_coord(ctx.args[2], bz),
            )
        else:
            await ctx.error("Usage: /setworldspawn [x y z]")
            return
        inst.spawn = pos
        bpos = (math.floor(pos[0]), math.floor(pos[1]), math.floor(pos[2]))
        pkt = SetSpawnPosition(inst.dimension, bpos, 0.0, 0.0)
        for p in tuple(inst.players):
            if p.connection.play_joined and not p.connection.closing:
                await p.connection.send(pkt)
        await ctx.reply(f"Set world spawn to {bpos[0]} {bpos[1]} {bpos[2]}.", color="green")

    async def _cmd_heal(self, ctx: CommandContext) -> None:
        vitals = ctx.server.service("vitals")
        if vitals is None:
            await ctx.error("Vitals service is not installed.")
            return
        if not ctx.args:
            if getattr(ctx.player, "is_console", False):
                await ctx.error("Console must specify a player: /heal <player>")
                return
            targets = [ctx.player]
        else:
            targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        for target in targets:
            state = vitals.get(target)
            if state is None:
                continue
            missing = max(0.0, state.max_health - state.health)
            if missing:
                await vitals.heal(target, missing)
            await ctx.reply(f"Healed {target.username}.", color="green")

    async def _cmd_feed(self, ctx: CommandContext) -> None:
        vitals = ctx.server.service("vitals")
        if vitals is None:
            await ctx.error("Vitals service is not installed.")
            return
        if not ctx.args:
            if getattr(ctx.player, "is_console", False):
                await ctx.error("Console must specify a player: /feed <player>")
                return
            targets = [ctx.player]
        else:
            targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        for target in targets:
            await vitals.set_food(target, 20, 5.0)
            await ctx.reply(f"Fed {target.username}.", color="green")

    async def _cmd_op(self, ctx: CommandContext) -> None:
        perms = ctx.server.service("permissions")
        if perms is None:
            await ctx.error("Permissions service is not installed.")
            return
        if not 1 <= len(ctx.args) <= 2:
            await ctx.error("Usage: /op <player> [level]")
            return
        lvl = int(ctx.args[1]) if len(ctx.args) == 2 else None
        await perms.set_op(ctx.args[0], level=lvl)
        await ctx.reply(f"Made {ctx.args[0]} a server operator.", color="green")

    async def _cmd_deop(self, ctx: CommandContext) -> None:
        perms = ctx.server.service("permissions")
        if perms is None:
            await ctx.error("Permissions service is not installed.")
            return
        if len(ctx.args) != 1:
            await ctx.error("Usage: /deop <player>")
            return
        removed = await perms.remove_op(ctx.args[0])
        if removed:
            await ctx.reply(f"Removed operator status from {ctx.args[0]}.", color="green")
        else:
            await ctx.reply(f"{ctx.args[0]} was not an operator.", color="gray")

    async def _cmd_kick(self, ctx: CommandContext) -> None:
        if not ctx.args:
            await ctx.error("Usage: /kick <player> [reason]")
            return
        target = _find_player(ctx.server, ctx.args[0])
        if target is None:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        reason = " ".join(ctx.args[1:]) if len(ctx.args) > 1 else "Kicked by an operator."
        await target.disconnect(reason)
        await ctx.reply(f"Kicked {target.username}: {reason}", color="green")

    async def _cmd_save(self, ctx: CommandContext) -> None:
        persistence = ctx.server.service("persistence")
        if persistence is None:
            await ctx.error("Persistence service is not enabled.")
            return
        await persistence.save_all()
        await ctx.reply("Saved world and player data.", color="green")

    async def _cmd_tick(self, ctx: CommandContext) -> None:
        if not ctx.args:
            await ctx.error("Usage: /tick <query|rate <5..100>|freeze|unfreeze|step [ticks]>")
            return
        sub = ctx.args[0].lower()
        if sub == "query":
            status = "frozen" if self._tick_frozen else f"{self._tick_rate:g} TPS"
            await ctx.reply(f"Tick state: {status} (rate={self._tick_rate:g}, frozen={self._tick_frozen}).", color="aqua")
            return
        if sub == "rate" and len(ctx.args) == 2:
            rate = float(ctx.args[1])
            if not math.isfinite(rate) or not 5.0 <= rate <= 100.0:
                await ctx.error("Tick rate must be in 5..100.")
                return
            self._tick_rate = rate
        elif sub == "freeze":
            self._tick_frozen = True
        elif sub == "unfreeze":
            self._tick_frozen = False
        elif sub == "step":
            steps = int(ctx.args[1]) if len(ctx.args) == 2 else 1
            if not 1 <= steps <= 100000:
                await ctx.error("Step ticks must be in 1..100000.")
                return
            pkt = StepTick(steps)
            for peer in _online_players(ctx.server):
                await peer.connection.send(pkt)
            await ctx.reply(f"Stepped {steps} tick(s).", color="green")
            return
        else:
            await ctx.error("Usage: /tick <query|rate <5..100>|freeze|unfreeze|step [ticks]>")
            return
        pkt = SetTickingState(self._tick_rate, self._tick_frozen)
        for peer in _online_players(ctx.server):
            await peer.connection.send(pkt)
        await ctx.reply(f"Updated tick state: rate={self._tick_rate:g}, frozen={self._tick_frozen}.", color="green")

    async def _cmd_transfer(self, ctx: CommandContext) -> None:
        if not 1 <= len(ctx.args) <= 3:
            await ctx.error("Usage: /transfer <host> [port] [player]")
            return
        host = ctx.args[0]
        port = int(ctx.args[1]) if len(ctx.args) >= 2 else 25565
        if not 1 <= port <= 65535:
            await ctx.error("Port must be in 1..65535.")
            return
        if len(ctx.args) == 3:
            targets = _resolve_players(ctx, ctx.args[2])
        elif not getattr(ctx.player, "is_console", False):
            targets = [ctx.player]
        else:
            await ctx.error("Console must specify a player: /transfer <host> <port> <player>")
            return
        if not targets:
            await ctx.error("No matching player found.")
            return
        pkt = PlayTransfer(host, port)
        for target in targets:
            await target.connection.send(pkt)
            await ctx.reply(f"Transferred {target.username} to {host}:{port}.", color="green")

    async def _cmd_stopsound(self, ctx: CommandContext) -> None:
        if not 1 <= len(ctx.args) <= 2:
            await ctx.error("Usage: /stopsound <player> [sound]")
            return
        targets = _resolve_players(ctx, ctx.args[0])
        if not targets:
            await ctx.error(f"Player not found: {ctx.args[0]}")
            return
        sound = ctx.args[1] if len(ctx.args) == 2 else None
        pkt = StopSound(sound=sound)
        for target in targets:
            await target.connection.send(pkt)
            await ctx.reply(f"Stopped sounds for {target.username}.", color="green")

    async def _cmd_viewdistance(self, ctx: CommandContext) -> None:
        if not ctx.args:
            await ctx.reply(
                f"View distance: {ctx.server.cfg.view_distance} chunks "
                f"(batch={ctx.server.cfg.chunk_batch_size}, prefetch={ctx.server.cfg.chunk_prefetch_batches}).",
                color="aqua",
            )
            return
        if len(ctx.args) != 1:
            await ctx.error("Usage: /viewdistance [2..32]")
            return
        try:
            distance = int(ctx.args[0])
        except ValueError:
            await ctx.error("View distance must be an integer in 2..32.")
            return
        if not 2 <= distance <= 32:
            await ctx.error("View distance must be between 2 and 32 chunks.")
            return
        await ctx.server.set_view_distance(distance)
        await ctx.reply(f"View distance set to {distance} chunks.", color="green")

    async def _cmd_simdistance(self, ctx: CommandContext) -> None:
        if not ctx.args:
            await ctx.reply(
                f"Simulation distance: {ctx.server.cfg.simulation_distance} chunks.",
                color="aqua",
            )
            return
        if len(ctx.args) != 1:
            await ctx.error("Usage: /simdistance [1..32]")
            return
        try:
            distance = int(ctx.args[0])
        except ValueError:
            await ctx.error("Simulation distance must be an integer in 1..32.")
            return
        if not 1 <= distance <= 32:
            await ctx.error("Simulation distance must be between 1 and 32 chunks.")
            return
        await ctx.server.set_simulation_distance(distance)
        await ctx.reply(f"Simulation distance set to {distance} chunks.", color="green")

    async def _cmd_threads(self, ctx: CommandContext) -> None:
        w = ctx.server.workers
        layout = w.layout
        active = w.active_pools
        cfg = ctx.server.cfg
        state = lambda name: "active" if active[name] else "lazy"
        await ctx.reply(
            f"Cores: {layout.cores}/{layout.cpu_count} | "
            f"chunks={layout.chunk_workers} [{layout.chunk_backend}, {state('chunks')}], "
            f"net={layout.network_workers} [{state('network')}], "
            f"phys={layout.physics_workers} [{state('physics')}]",
            color="aqua",
        )
        await ctx.reply(
            f"Offloaded: chunks={w.chunks_offloaded}, frames={w.frames_offloaded}, physics={w.physics_offloaded} | "
            f"view={cfg.view_distance}, sim={cfg.simulation_distance}, "
            f"batch={cfg.chunk_batch_size}, prefetch={cfg.chunk_prefetch_batches}",
            color="gray",
        )

    async def _cmd_locate(self, ctx: CommandContext) -> None:
        if len(ctx.args) != 1:
            await ctx.error(
                "Usage: /locate <village|desert_pyramid|jungle_temple|woodland_mansion|pillager_outpost|"
                "igloo|trail_ruins|ocean_monument|shipwreck|ocean_ruin|buried_treasure|dungeon|"
                "ruined_portal|watchtower|desert_well|witch_hut|stronghold|fortress|exit_portal|end_gateway|cave>"
            )
            return
        target = ctx.args[0].lower().removeprefix("minecraft:")
        from ..world import caves, nether_fortress, structures
        from ..world.end import EndGenerator
        from ..world.landscape import LandscapeGenerator
        from ..world.nether import NetherGenerator

        inst = ctx.player.instance
        gen = inst.generator
        px = math.floor(ctx.player.position[0])
        pz = math.floor(ctx.player.position[2])
        if isinstance(gen, NetherGenerator):
            if target != "fortress":
                await ctx.error("In the Nether you can locate: fortress.")
                return
            hit = nether_fortress.nearest_fortress(gen, px, pz, max_radius_regions=8)
            if hit is None:
                await ctx.error("Could not find a Nether Fortress nearby.")
                return
            tx, ty, tz = hit
            dist = round(math.hypot(tx - px, tz - pz))
            await ctx.reply(f"The nearest fortress is at [{tx}, {ty}, {tz}] ({dist} blocks away).", color="green")
            return
        if target == "end_gateway" and inst.encoder.dimension == "minecraft:the_end":
            gateways = ctx.server.service("end_gateways")
            gw = gateways.nearest(inst, px, pz) if gateways is not None else None
            if gw is None:
                await ctx.error("No active End gateway in this world.")
                return
            tx, ty, tz = gw
            dist = round(math.hypot(tx - px, tz - pz))
            await ctx.reply(f"The nearest end_gateway is at [{tx}, {ty}, {tz}] ({dist} blocks away).", color="green")
            return
        if isinstance(gen, EndGenerator):
            bosses = ctx.server.service("bosses")
            if target == "exit_portal":
                tx, ty, tz = bosses._exit_portals.get(inst, (0, 60, 0)) if bosses is not None else (0, 60, 0)
                dist = round(math.hypot(tx - px, tz - pz))
                await ctx.reply(f"The nearest exit_portal is at [{tx}, {ty}, {tz}] ({dist} blocks away).", color="green")
                return
            await ctx.error("In The End you can locate: exit_portal, end_gateway.")
            return
        if not isinstance(gen, LandscapeGenerator):
            await ctx.error("Structures and caves cannot be located in this world type.")
            return
        if target == "cave":
            hit = caves.nearest_cave_entrance(gen, px, pz, max_radius_regions=6)
            if hit is None:
                await ctx.error("Could not find a surface cave entrance nearby.")
                return
            tx, ty, tz = hit
            dist = round(math.hypot(tx - px, tz - pz))
            await ctx.reply(f"The nearest cave entrance is at [{tx}, {ty}, {tz}] ({dist} blocks away).", color="green")
            return
        valid_kinds = (
            "village", "desert_pyramid", "jungle_temple", "woodland_mansion", "pillager_outpost",
            "igloo", "trail_ruins", "ocean_monument", "shipwreck", "ocean_ruin", "buried_treasure",
            "dungeon", "ruined_portal", "watchtower", "desert_well", "witch_hut", "stronghold",
        )
        if target not in valid_kinds:
            await ctx.error("Unknown structure. Choose one of: " + ", ".join((*valid_kinds, "cave")))
            return
        found = structures.nearest_structure(gen, px, pz, kind=target, max_radius_regions=8)
        if found is None:
            await ctx.error(f"Could not find any {target} within search radius.")
            return
        kind, tx, ty, tz = found
        dist = round(math.hypot(tx - px, tz - pz))
        await ctx.reply(f"The nearest {kind} is at [{tx}, {ty}, {tz}] ({dist} blocks away).", color="green")

    async def _cmd_stop(self, ctx: CommandContext) -> None:
        await ctx.server.broadcast_message("Stopping the server...", color="yellow")
        asyncio.create_task(ctx.server.shutdown(), name="voidmc-stop")
