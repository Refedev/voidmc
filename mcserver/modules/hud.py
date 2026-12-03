"""Opt-in HUD & display module: BossBar, Titles, ActionBar, Tab List, and Scoreboard."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import uuid as uuid_lib

from ..events import PlayerJoinEvent, PlayerLeaveEvent
from ..protocol.nbt import Node
from ..protocol.packets.hud import (
    BossBar,
    ClearTitles,
    PlayerListHeader,
    ResetScore,
    ScoreboardDisplayObjective,
    ScoreboardObjective,
    ScoreboardScore,
    SetTitleSubtitle,
    SetTitleText,
    SetTitleTime,
    coerce_text_node,
)
from ..protocol.packets.protocol_extra import TeamsPacket
from ..protocol.packets.vitals import ActionBarText
from .commands import CommandArg

_TEAM_COLORS = {
    "black": 0, "dark_blue": 1, "dark_green": 2, "dark_aqua": 3,
    "dark_red": 4, "dark_purple": 5, "gold": 6, "gray": 7,
    "dark_gray": 8, "blue": 9, "green": 10, "aqua": 11,
    "red": 12, "light_purple": 13, "yellow": 14, "white": 15,
    "reset": 21,
}

_BOSSBAR_COLORS = {
    "pink": BossBar.COLOR_PINK,
    "blue": BossBar.COLOR_BLUE,
    "red": BossBar.COLOR_RED,
    "green": BossBar.COLOR_GREEN,
    "yellow": BossBar.COLOR_YELLOW,
    "purple": BossBar.COLOR_PURPLE,
    "white": BossBar.COLOR_WHITE,
}

_DISPLAY_SLOTS = {
    "list": ScoreboardDisplayObjective.SLOT_LIST,
    "sidebar": ScoreboardDisplayObjective.SLOT_SIDEBAR,
    "below_name": ScoreboardDisplayObjective.SLOT_BELOW_NAME,
}

_UNSET = object()


class BossBarHandle:
    """Managed server boss bar with per-player viewer tracking."""

    __slots__ = (
        "_module",
        "bar_id",
        "uuid",
        "title",
        "progress",
        "color",
        "dividers",
        "flags",
        "global_visible",
        "viewers",
    )

    def __init__(
        self,
        module: "HudModule",
        bar_id: str,
        title: Node | str,
        *,
        progress: float = 1.0,
        color: int = BossBar.COLOR_PURPLE,
        dividers: int = BossBar.DIV_NONE,
        flags: int = 0,
        global_visible: bool = False,
        bar_uuid: uuid_lib.UUID | None = None,
    ) -> None:
        self._module = module
        self.bar_id = bar_id
        self.uuid = uuid_lib.uuid4() if bar_uuid is None else bar_uuid
        self.title = coerce_text_node(title)
        self.progress = self._clamp_progress(progress)
        self.color = int(color)
        self.dividers = int(dividers)
        self.flags = int(flags)
        self.global_visible = bool(global_visible)
        self.viewers: set = set()

    @staticmethod
    def _clamp_progress(value: float) -> float:
        val = float(value)
        if not math.isfinite(val):
            raise ValueError("bossbar progress must be finite")
        return max(0.0, min(1.0, val))

    async def add_player(self, player) -> bool:
        if not self._module._is_live(player):
            return False
        if player in self.viewers:
            return True
        ok = await self._module._safe_send(
            player,
            BossBar(
                self.uuid,
                BossBar.ACTION_ADD,
                title=self.title,
                health=self.progress,
                color=self.color,
                dividers=self.dividers,
                flags=self.flags,
            ),
        )
        if ok and self._module._is_live(player):
            self.viewers.add(player)
            return True
        return False

    async def remove_player(self, player) -> bool:
        was_viewer = player in self.viewers
        self.viewers.discard(player)
        if self._module._is_live(player) and was_viewer:
            await self._module._safe_send(player, BossBar(self.uuid, BossBar.ACTION_REMOVE))
        return was_viewer

    async def update(
        self,
        *,
        title=_UNSET,
        progress=_UNSET,
        color=_UNSET,
        dividers=_UNSET,
        flags=_UNSET,
        global_visible=_UNSET,
    ) -> None:
        packets: list[BossBar] = []
        if title is not _UNSET:
            self.title = coerce_text_node(title)
            packets.append(BossBar(self.uuid, BossBar.ACTION_UPDATE_TITLE, title=self.title))
        if progress is not _UNSET:
            self.progress = self._clamp_progress(progress)
            packets.append(BossBar(self.uuid, BossBar.ACTION_UPDATE_HEALTH, health=self.progress))
        if color is not _UNSET or dividers is not _UNSET:
            if color is not _UNSET:
                self.color = int(color)
            if dividers is not _UNSET:
                self.dividers = int(dividers)
            packets.append(
                BossBar(
                    self.uuid,
                    BossBar.ACTION_UPDATE_STYLE,
                    color=self.color,
                    dividers=self.dividers,
                )
            )
        if flags is not _UNSET:
            self.flags = int(flags)
            packets.append(BossBar(self.uuid, BossBar.ACTION_UPDATE_FLAGS, flags=self.flags))

        if packets and self.viewers:
            for player in tuple(self.viewers):
                if not self._module._is_live(player):
                    self.viewers.discard(player)
                    continue
                for pkt in packets:
                    await self._module._safe_send(player, pkt)

        if global_visible is not _UNSET:
            self.global_visible = bool(global_visible)
            if self.global_visible:
                for player in self._module._online_players():
                    if player not in self.viewers:
                        await self.add_player(player)

    async def clear_viewers(self) -> None:
        for player in tuple(self.viewers):
            await self.remove_player(player)


@dataclass(slots=True)
class ScoreboardObjectiveHandle:
    name: str
    display_name: Node
    render_type: int = ScoreboardObjective.TYPE_INTEGER
    scores: dict[str, tuple[int, Node | None]] = field(default_factory=dict)


@dataclass(slots=True)
class _TeamState:
    name: str
    display_name: Node
    flags: int = 3
    name_tag_visibility: int = 0
    collision_rule: int = 0
    formatting: int = 21
    prefix: Node = field(default_factory=lambda: coerce_text_node(""))
    suffix: Node = field(default_factory=lambda: coerce_text_node(""))
    members: set[str] = field(default_factory=set)


class HudModule:
    """High-level Titles, ActionBar, BossBars, Tab List Header/Footer, Teams, and Scoreboard."""

    def __init__(self, *, write_timeout: float = 0.25) -> None:
        if not math.isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError("write_timeout must be positive")
        self.write_timeout = float(write_timeout)
        self._context = None
        self._bossbars: dict[str, BossBarHandle] = {}
        self._objectives: dict[str, ScoreboardObjectiveHandle] = {}
        self._teams: dict[str, _TeamState] = {}
        self._displays: dict[int, str] = {}
        self._tab_header_footer: tuple[Node, Node] | None = None
        self._player_tab: dict[object, tuple[Node, Node]] = {}
        self._commands_registered = False

    # Convenience aliases matching ServiceRegistry sub-facades
    @property
    def titles(self) -> "HudModule":
        return self

    @property
    def bossbars(self) -> "HudModule":
        return self

    @property
    def scoreboard(self) -> "HudModule":
        return self

    @property
    def tablist(self) -> "HudModule":
        return self

    def setup(self, context) -> None:
        self._context = context
        context.provide("hud", self)
        context.add_cleanup(self._clear)
        context.add_async_cleanup(self.close)
        context.on(PlayerJoinEvent, self.on_join, priority=20)
        context.on(PlayerLeaveEvent, self.on_leave, priority=-20)

        commands = context.server.service("commands")
        if commands is not None:
            self.register_commands(commands)

    def _clear(self) -> None:
        for bar in self._bossbars.values():
            bar.viewers.clear()
        self._bossbars.clear()
        self._objectives.clear()
        self._teams.clear()
        self._displays.clear()
        self._player_tab.clear()
        self._tab_header_footer = None
        self._commands_registered = False
        self._context = None

    async def close(self) -> None:
        for team in tuple(self._teams.values()):
            await self._broadcast(TeamsPacket(team.name, TeamsPacket.MODE_REMOVE))
        self._clear()

    @staticmethod
    def _is_live(player) -> bool:
        return player.connection.play_joined and not player.connection.closing

    def _online_players(self) -> tuple:
        if self._context is None:
            return ()
        players = []
        for inst in self._context.server.instances.values():
            for player in tuple(inst.players):
                if self._is_live(player):
                    players.append(player)
        return tuple(players)

    async def _safe_send(self, player, packet) -> bool:
        if not self._is_live(player):
            return False
        try:
            await asyncio.wait_for(player.connection.send(packet), self.write_timeout)
            return not player.connection.closing
        except (ConnectionError, OSError, asyncio.TimeoutError):
            await player.connection.close()
            return False

    async def _broadcast(self, packet) -> None:
        players = self._online_players()
        if not players:
            return
        await asyncio.gather(*(self._safe_send(p, packet) for p in players), return_exceptions=True)

    # ------------------------------------------------------------------ Join / Leave Sync
    async def on_join(self, event: PlayerJoinEvent) -> None:
        player = event.player
        if not self._is_live(player):
            return

        tab = self._player_tab.get(player) or self._tab_header_footer
        if tab is not None:
            await self._safe_send(player, PlayerListHeader(tab[0], tab[1]))

        for bar in tuple(self._bossbars.values()):
            if bar.global_visible:
                await bar.add_player(player)

        for obj in tuple(self._objectives.values()):
            await self._safe_send(
                player,
                ScoreboardObjective(
                    obj.name,
                    ScoreboardObjective.ACTION_CREATE,
                    display_text=obj.display_name,
                    render_type=obj.render_type,
                ),
            )
            for entry, (value, display) in tuple(obj.scores.items()):
                await self._safe_send(
                    player,
                    ScoreboardScore(entry, obj.name, value, display_name=display),
                )

        for slot, obj_name in tuple(self._displays.items()):
            await self._safe_send(player, ScoreboardDisplayObjective(slot, obj_name))

        for team in tuple(self._teams.values()):
            await self._safe_send(
                player,
                TeamsPacket(
                    team=team.name,
                    mode=TeamsPacket.MODE_ADD,
                    display_name=team.display_name,
                    flags=team.flags,
                    name_tag_visibility=team.name_tag_visibility,
                    collision_rule=team.collision_rule,
                    formatting=team.formatting,
                    prefix=team.prefix,
                    suffix=team.suffix,
                    players=tuple(sorted(team.members)),
                ),
            )

    def on_leave(self, event: PlayerLeaveEvent) -> None:
        player = event.player
        self._player_tab.pop(player, None)
        for bar in self._bossbars.values():
            bar.viewers.discard(player)

    # ------------------------------------------------------------------ Titles & ActionBar
    async def show_title(
        self,
        player,
        title: Node | str | None = None,
        subtitle: Node | str | None = None,
        *,
        fade_in: int = 10,
        stay: int = 70,
        fade_out: int = 20,
        color: str | None = None,
        subtitle_color: str | None = None,
    ) -> None:
        await self._safe_send(player, SetTitleTime(int(fade_in), int(stay), int(fade_out)))
        if subtitle is not None:
            await self._safe_send(
                player, SetTitleSubtitle(coerce_text_node(subtitle, color=subtitle_color))
            )
        if title is not None:
            await self._safe_send(player, SetTitleText(coerce_text_node(title, color=color)))

    async def clear_titles(self, player, *, reset: bool = True) -> None:
        await self._safe_send(player, ClearTitles(bool(reset)))

    async def show_action_bar(self, player, text: Node | str, *, color: str | None = None) -> None:
        await self._safe_send(player, ActionBarText(coerce_text_node(text, color=color)))

    # ------------------------------------------------------------------ Tab List Header/Footer
    async def set_tab_header_footer(
        self,
        header: Node | str,
        footer: Node | str = "",
        *,
        player=None,
        header_color: str | None = None,
        footer_color: str | None = None,
    ) -> None:
        header_node = coerce_text_node(header, color=header_color)
        footer_node = coerce_text_node(footer, color=footer_color)
        pkt = PlayerListHeader(header_node, footer_node)
        if player is not None:
            self._player_tab[player] = (header_node, footer_node)
            await self._safe_send(player, pkt)
        else:
            self._tab_header_footer = (header_node, footer_node)
            await self._broadcast(pkt)

    # ------------------------------------------------------------------ BossBar
    def create_bossbar(
        self,
        bar_id: str,
        title: Node | str,
        *,
        progress: float = 1.0,
        color: int = BossBar.COLOR_PURPLE,
        dividers: int = BossBar.DIV_NONE,
        flags: int = 0,
        global_visible: bool = False,
    ) -> BossBarHandle:
        if bar_id in self._bossbars:
            raise ValueError(f"bossbar '{bar_id}' already exists")
        handle = BossBarHandle(
            self,
            bar_id,
            title,
            progress=progress,
            color=color,
            dividers=dividers,
            flags=flags,
            global_visible=global_visible,
        )
        self._bossbars[bar_id] = handle
        return handle

    def get_bossbar(self, bar_id: str) -> BossBarHandle | None:
        return self._bossbars.get(bar_id)

    async def remove_bossbar(self, bar_id: str) -> bool:
        bar = self._bossbars.pop(bar_id, None)
        if bar is None:
            return False
        await bar.clear_viewers()
        return True

    # ------------------------------------------------------------------ Scoreboard
    async def create_objective(
        self,
        name: str,
        display_name: Node | str | None = None,
        *,
        render_type: int = ScoreboardObjective.TYPE_INTEGER,
        color: str | None = None,
    ) -> ScoreboardObjectiveHandle:
        if not name or len(name) > 16:
            raise ValueError("objective name must be 1..16 characters")
        display_node = coerce_text_node(name if display_name is None else display_name, color=color)
        if name in self._objectives:
            obj = self._objectives[name]
            obj.display_name = display_node
            obj.render_type = int(render_type)
            action = ScoreboardObjective.ACTION_UPDATE
        else:
            obj = ScoreboardObjectiveHandle(name, display_node, int(render_type))
            self._objectives[name] = obj
            action = ScoreboardObjective.ACTION_CREATE
        await self._broadcast(
            ScoreboardObjective(
                obj.name,
                action,
                display_text=obj.display_name,
                render_type=obj.render_type,
            )
        )
        return obj

    async def remove_objective(self, name: str) -> bool:
        obj = self._objectives.pop(name, None)
        if obj is None:
            return False
        for slot, bound in tuple(self._displays.items()):
            if bound == name:
                del self._displays[slot]
                await self._broadcast(ScoreboardDisplayObjective(slot, ""))
        await self._broadcast(ScoreboardObjective(name, ScoreboardObjective.ACTION_REMOVE))
        return True

    @staticmethod
    def _resolve_display_slot(slot: int | str) -> int:
        if isinstance(slot, str):
            resolved = _DISPLAY_SLOTS.get(slot.lower())
            if resolved is None:
                raise ValueError(f"unknown display slot: {slot}")
            return resolved
        if type(slot) is not int or slot not in (0, 1, 2):
            raise ValueError("display slot must be 0, 1, or 2")
        return slot

    async def set_display(self, slot: int | str, objective_name: str = "") -> None:
        slot_id = self._resolve_display_slot(slot)
        if objective_name:
            if objective_name not in self._objectives:
                raise KeyError(f"unknown objective '{objective_name}'")
            self._displays[slot_id] = objective_name
        else:
            self._displays.pop(slot_id, None)
        await self._broadcast(ScoreboardDisplayObjective(slot_id, objective_name))

    async def set_score(
        self,
        objective_name: str,
        entry: str,
        value: int,
        *,
        display_name: Node | str | None = None,
    ) -> None:
        obj = self._objectives.get(objective_name)
        if obj is None:
            raise KeyError(f"unknown objective '{objective_name}'")
        if type(value) is not int:
            raise ValueError("score value must be an integer")
        display_node = None if display_name is None else coerce_text_node(display_name)
        obj.scores[entry] = (value, display_node)
        await self._broadcast(
            ScoreboardScore(entry, objective_name, value, display_name=display_node)
        )

    async def reset_score(self, entry: str, objective_name: str | None = None) -> None:
        if objective_name is not None:
            obj = self._objectives.get(objective_name)
            if obj is not None:
                obj.scores.pop(entry, None)
        else:
            for obj in self._objectives.values():
                obj.scores.pop(entry, None)
        await self._broadcast(ResetScore(entry, objective_name))

    # ------------------------------------------------------------------ Teams
    async def create_team(
        self,
        name: str,
        *,
        display_name: Node | str | None = None,
        color: str = "reset",
        prefix: Node | str = "",
        suffix: Node | str = "",
        friendly_fire: bool = True,
        see_friendly_invisible: bool = True,
        name_tag_visibility: int = 0,
        collision_rule: int = 0,
    ) -> _TeamState:
        if not name or len(name) > 16:
            raise ValueError("team name must be 1..16 characters")
        fmt = _TEAM_COLORS.get(color.lower(), 21)
        flags = (1 if friendly_fire else 0) | (2 if see_friendly_invisible else 0)
        disp = coerce_text_node(name if display_name is None else display_name)
        pref = coerce_text_node(prefix)
        suff = coerce_text_node(suffix)
        existing = self._teams.get(name)
        if existing is not None:
            return await self.update_team(
                name,
                display_name=disp,
                color=color,
                prefix=pref,
                suffix=suff,
                friendly_fire=friendly_fire,
                see_friendly_invisible=see_friendly_invisible,
                name_tag_visibility=name_tag_visibility,
                collision_rule=collision_rule,
            )
        team = _TeamState(
            name=name,
            display_name=disp,
            flags=flags,
            name_tag_visibility=int(name_tag_visibility),
            collision_rule=int(collision_rule),
            formatting=fmt,
            prefix=pref,
            suffix=suff,
        )
        self._teams[name] = team
        await self._broadcast(
            TeamsPacket(
                team=team.name,
                mode=TeamsPacket.MODE_ADD,
                display_name=team.display_name,
                flags=team.flags,
                name_tag_visibility=team.name_tag_visibility,
                collision_rule=team.collision_rule,
                formatting=team.formatting,
                prefix=team.prefix,
                suffix=team.suffix,
                players=(),
            )
        )
        return team

    async def remove_team(self, name: str) -> bool:
        team = self._teams.pop(name, None)
        if team is None:
            return False
        await self._broadcast(TeamsPacket(team.name, TeamsPacket.MODE_REMOVE))
        return True

    async def add_team_members(self, name: str, members) -> int:
        team = self._teams.get(name)
        if team is None:
            raise KeyError(f"unknown team '{name}'")
        added = []
        for entry in members:
            val = entry.username if hasattr(entry, "username") else str(entry)
            if not val:
                continue
            for other in self._teams.values():
                if other is not team and val in other.members:
                    other.members.discard(val)
                    await self._broadcast(TeamsPacket(other.name, TeamsPacket.MODE_LEAVE, players=(val,)))
            if val not in team.members:
                team.members.add(val)
                added.append(val)
        if added:
            await self._broadcast(TeamsPacket(team.name, TeamsPacket.MODE_JOIN, players=tuple(added)))
        return len(added)

    async def remove_team_members(self, name: str, members) -> int:
        team = self._teams.get(name)
        if team is None:
            raise KeyError(f"unknown team '{name}'")
        removed = []
        for entry in members:
            val = entry.username if hasattr(entry, "username") else str(entry)
            if val in team.members:
                team.members.discard(val)
                removed.append(val)
        if removed:
            await self._broadcast(TeamsPacket(team.name, TeamsPacket.MODE_LEAVE, players=tuple(removed)))
        return len(removed)

    async def update_team(self, name: str, **kwargs) -> _TeamState:
        team = self._teams.get(name)
        if team is None:
            raise KeyError(f"unknown team '{name}'")
        if "display_name" in kwargs:
            team.display_name = coerce_text_node(kwargs["display_name"])
        if "color" in kwargs:
            color = kwargs["color"]
            if isinstance(color, int):
                team.formatting = color
            else:
                if color.lower() not in _TEAM_COLORS:
                    raise ValueError(f"unknown team color: {color}")
                team.formatting = _TEAM_COLORS[color.lower()]
        if "prefix" in kwargs:
            team.prefix = coerce_text_node(kwargs["prefix"])
        if "suffix" in kwargs:
            team.suffix = coerce_text_node(kwargs["suffix"])
        if "friendly_fire" in kwargs or "see_friendly_invisible" in kwargs:
            ff = kwargs.get("friendly_fire", bool(team.flags & 1))
            inv = kwargs.get("see_friendly_invisible", bool(team.flags & 2))
            team.flags = (1 if ff else 0) | (2 if inv else 0)
        if "name_tag_visibility" in kwargs:
            team.name_tag_visibility = int(kwargs["name_tag_visibility"])
        if "collision_rule" in kwargs:
            team.collision_rule = int(kwargs["collision_rule"])
        await self._broadcast(
            TeamsPacket(
                team=team.name,
                mode=TeamsPacket.MODE_CHANGE,
                display_name=team.display_name,
                flags=team.flags,
                name_tag_visibility=team.name_tag_visibility,
                collision_rule=team.collision_rule,
                formatting=team.formatting,
                prefix=team.prefix,
                suffix=team.suffix,
            )
        )
        return team

    # ------------------------------------------------------------------ Commands
    def register_commands(self, commands) -> None:
        if self._commands_registered:
            return
        self._commands_registered = True

        async def _cmd_title(ctx) -> None:
            if len(ctx.args) < 2:
                await ctx.error("Kullanım: /title <player> <title|subtitle|actionbar|clear> [text...]")
                return
            target = self._find_player(ctx.args[0])
            if target is None:
                await ctx.error(f"Oyuncu bulunamadı: {ctx.args[0]}")
                return
            action = ctx.args[1].lower()
            text = " ".join(ctx.args[2:])
            if action == "clear":
                await self.clear_titles(target, reset=True)
                await ctx.reply(f"{target.username} başlıkları temizlendi", color="green")
                return
            if not text:
                await ctx.error("Metin gerekli")
                return
            if action == "title":
                await self.show_title(target, title=text)
            elif action == "subtitle":
                await self.show_title(target, subtitle=text)
            elif action == "actionbar":
                await self.show_action_bar(target, text)
            else:
                await ctx.error("Bilinmeyen eylem: title, subtitle, actionbar veya clear kullanın")
                return
            await ctx.reply(f"{target.username} için {action} gösterildi", color="green")

        async def _cmd_bossbar(ctx) -> None:
            if not ctx.args:
                await ctx.error("Kullanım: /bossbar <add|remove|set|list> ...")
                return
            sub = ctx.args[0].lower()
            if sub == "list":
                if not self._bossbars:
                    await ctx.reply("Aktif bossbar yok", color="gray")
                else:
                    await ctx.reply("Bossbarlar: " + ", ".join(sorted(self._bossbars)), color="gold")
                return
            if len(ctx.args) < 2:
                await ctx.error("Bossbar kimliği gerekli")
                return
            bar_id = ctx.args[1]
            if sub == "add":
                if bar_id in self._bossbars:
                    await ctx.error(f"Bossbar zaten var: {bar_id}")
                    return
                title = " ".join(ctx.args[2:]) or bar_id
                bar = self.create_bossbar(bar_id, title, global_visible=True)
                for p in self._online_players():
                    await bar.add_player(p)
                await ctx.reply(f"Bossbar '{bar_id}' oluşturuldu", color="green")
                return
            if sub == "remove":
                if await self.remove_bossbar(bar_id):
                    await ctx.reply(f"Bossbar '{bar_id}' silindi", color="green")
                else:
                    await ctx.error(f"Bossbar bulunamadı: {bar_id}")
                return
            if sub == "set":
                bar = self.get_bossbar(bar_id)
                if bar is None:
                    await ctx.error(f"Bossbar bulunamadı: {bar_id}")
                    return
                if len(ctx.args) < 4:
                    await ctx.error("Kullanım: /bossbar set <id> <value|name|color|visible> <değer>")
                    return
                prop = ctx.args[2].lower()
                val = " ".join(ctx.args[3:])
                if prop == "value":
                    try:
                        num = float(val)
                    except ValueError:
                        await ctx.error("Geçersiz sayı")
                        return
                    progress = num / 100.0 if num > 1.0 else num
                    await bar.update(progress=progress)
                elif prop == "name":
                    await bar.update(title=val)
                elif prop == "color":
                    color_id = _BOSSBAR_COLORS.get(val.lower())
                    if color_id is None:
                        await ctx.error("Geçersiz renk: " + ", ".join(sorted(_BOSSBAR_COLORS)))
                        return
                    await bar.update(color=color_id)
                elif prop == "visible":
                    vis = val.lower() in ("true", "1", "yes", "on")
                    if vis:
                        await bar.update(global_visible=True)
                    else:
                        await bar.update(global_visible=False)
                        await bar.clear_viewers()
                else:
                    await ctx.error("Bilinmeyen özellik: value, name, color veya visible")
                    return
                await ctx.reply(f"Bossbar '{bar_id}' güncellendi", color="green")
                return
            await ctx.error("Kullanım: /bossbar <add|remove|set|list> ...")

        unreg_title = commands.register(
            "title",
            _cmd_title,
            args=(
                CommandArg("player", "player"),
                CommandArg("action", "word", choices=("title", "subtitle", "actionbar", "clear")),
                CommandArg("text", "greedy", required=False),
            ),
            permission="voidmc.command.title",
            permission_level=2,
            description="Oyuncuya başlık, alt başlık veya action bar gösterir",
            usage="/title <player> <title|subtitle|actionbar|clear> [text...]",
        )
        unreg_bossbar = commands.register(
            "bossbar",
            _cmd_bossbar,
            args=(
                CommandArg("action", "word", choices=("add", "remove", "set", "list")),
                CommandArg("id", "word", required=False),
                CommandArg("value", "greedy", required=False),
            ),
            permission="voidmc.command.bossbar",
            permission_level=2,
            description="Bossbar oluşturur veya günceller",
            usage="/bossbar <add|remove|set|list> ...",
        )

        async def _cmd_team(ctx) -> None:
            if not ctx.args:
                await ctx.error("Kullanım: /team <add|remove|join|leave|list|color|prefix|suffix> ...")
                return
            sub = ctx.args[0].lower()
            if sub == "list":
                if len(ctx.args) == 1:
                    names = ", ".join(sorted(self._teams))
                    await ctx.reply("Takımlar: " + (names or "yok"), color="aqua")
                else:
                    t = self._teams.get(ctx.args[1])
                    if t is None:
                        await ctx.error(f"Takım bulunamadı: {ctx.args[1]}")
                    else:
                        await ctx.reply(f"{t.name}: " + (", ".join(sorted(t.members)) or "boş"), color="aqua")
                return
            if len(ctx.args) < 2:
                await ctx.error("Takım adı gerekli")
                return
            tname = ctx.args[1]
            if sub == "add":
                disp = " ".join(ctx.args[2:]) or tname
                await self.create_team(tname, display_name=disp)
                await ctx.reply(f"Takım '{tname}' oluşturuldu.", color="green")
            elif sub == "remove":
                if await self.remove_team(tname):
                    await ctx.reply(f"Takım '{tname}' silindi.", color="green")
                else:
                    await ctx.error(f"Takım bulunamadı: {tname}")
            elif sub == "join":
                if len(ctx.args) < 3:
                    await ctx.error("Kullanım: /team join <team> <member...>")
                    return
                if tname not in self._teams:
                    await ctx.error(f"Takım bulunamadı: {tname}")
                    return
                count = await self.add_team_members(tname, ctx.args[2:])
                await ctx.reply(f"{count} üye '{tname}' takımına eklendi.", color="green")
            elif sub == "leave":
                if len(ctx.args) < 3:
                    await ctx.error("Kullanım: /team leave <team> <member...>")
                    return
                if tname not in self._teams:
                    await ctx.error(f"Takım bulunamadı: {tname}")
                    return
                count = await self.remove_team_members(tname, ctx.args[2:])
                await ctx.reply(f"{count} üye '{tname}' takımından çıkarıldı.", color="green")
            elif sub == "color" and len(ctx.args) == 3:
                if tname not in self._teams:
                    await ctx.error(f"Takım bulunamadı: {tname}")
                    return
                await self.update_team(tname, color=ctx.args[2])
                await ctx.reply(f"Takım '{tname}' rengi güncellendi.", color="green")
            elif sub in ("prefix", "suffix"):
                if tname not in self._teams:
                    await ctx.error(f"Takım bulunamadı: {tname}")
                    return
                text = " ".join(ctx.args[2:])
                await self.update_team(tname, **{sub: text})
                await ctx.reply(f"Takım '{tname}' {sub} güncellendi.", color="green")
            else:
                await ctx.error("Kullanım: /team <add|remove|join|leave|list|color|prefix|suffix> ...")

        unreg_team = commands.register(
            "team",
            _cmd_team,
            args=(
                CommandArg("action", "word", choices=("add", "remove", "join", "leave", "list", "color", "prefix", "suffix")),
                CommandArg("team", "word", required=False),
                CommandArg("value", "greedy", required=False),
            ),
            permission="voidmc.command.team",
            permission_level=2,
            description="Skor tablosu takımlarını yönetir",
            usage="/team <add|remove|join|leave|list|color|prefix|suffix> ...",
        )
        if self._context is not None and not self._context._closed:
            self._context.add_cleanup(unreg_title)
            self._context.add_cleanup(unreg_bossbar)
            self._context.add_cleanup(unreg_team)

    def _find_player(self, username: str):
        if self._context is None:
            return None
        target = username.lower()
        for inst in self._context.server.instances.values():
            for player in inst.players:
                if player.username.lower() == target:
                    return player
        return None
