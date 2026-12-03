"""Opt-in OP levels and wildcard permission checks for commands and native UIs."""
from __future__ import annotations

from ipaddress import ip_address

from ..events import PacketReceiveEvent, PlayerJoinEvent
from ..protocol.packets.play import ChangeGameMode
from ..protocol.packets.vitals import EntityStatus
from ..protocol.state import State


class PermissionsModule:
    """Track OP levels (0..4), named permission grants, and F3+F4 mode switches."""

    def __init__(
        self,
        *,
        ops=(),
        default_level: int = 0,
        op_level: int = 4,
        auto_op_local: bool = False,
    ) -> None:
        if type(default_level) is not int or not 0 <= default_level <= 4:
            raise ValueError("default_level must be in 0..4")
        if type(op_level) is not int or not 1 <= op_level <= 4:
            raise ValueError("op_level must be in 1..4")
        self.default_level = default_level
        self.op_level = op_level
        self.auto_op_local = bool(auto_op_local)
        self._levels: dict[str, int] = {}
        self._grants: dict[str, set[str]] = {}
        self.server = None
        self._active = False
        for entry in ops:
            if isinstance(entry, str) and entry.strip():
                self._levels[entry.strip().lower()] = op_level

    def setup(self, context) -> None:
        if self._active or context.server.has_service("permissions"):
            raise ValueError("only one permissions module may be installed")
        self.server = context.server
        self._active = True
        context.provide("permissions", self)
        context.add_cleanup(self._clear)
        context.on(PlayerJoinEvent, self._on_join, priority=-20)
        context.on(PacketReceiveEvent, self._on_packet, priority=-10)

    def _clear(self) -> None:
        self._active = False
        self.server = None

    @staticmethod
    def _target_keys(player) -> tuple[str, str]:
        return str(player.uuid).lower(), player.username.lower()

    @staticmethod
    def _normalize_target(target) -> str:
        if hasattr(target, "username"):
            return target.username.lower()
        if isinstance(target, str) and target.strip():
            return target.strip().lower()
        raise ValueError("target must be a Player or non-empty username/UUID")

    def level(self, player) -> int:
        if player is None:
            return 0
        if getattr(player, "is_console", False):
            return 4
        uid_key, name_key = self._target_keys(player)
        if uid_key in self._levels:
            return self._levels[uid_key]
        return self._levels.get(name_key, self.default_level)

    def is_op(self, player, min_level: int = 2) -> bool:
        return self.level(player) >= min_level

    def _matches_grant(self, key: str, permission: str) -> bool:
        grants = self._grants.get(key)
        if not grants:
            return False
        if "*" in grants or permission in grants:
            return True
        parts = permission.split(".")
        for i in range(1, len(parts)):
            if ".".join(parts[:i]) + ".*" in grants:
                return True
        return False

    def has_permission(self, player, permission: str | None = None, *, min_level: int = 0) -> bool:
        if player is None:
            return False
        if self.level(player) >= min_level:
            return True
        if permission is not None:
            uid_key, name_key = self._target_keys(player)
            return self._matches_grant(uid_key, permission) or self._matches_grant(name_key, permission)
        return False

    def grant(self, target, permission: str) -> None:
        if not isinstance(permission, str) or not permission:
            raise ValueError("permission must be a non-empty string")
        key = self._normalize_target(target)
        self._grants.setdefault(key, set()).add(permission)

    def revoke(self, target, permission: str) -> bool:
        key = self._normalize_target(target)
        grants = self._grants.get(key)
        if not grants or permission not in grants:
            return False
        grants.remove(permission)
        if not grants:
            self._grants.pop(key, None)
        return True

    def _matching_online(self, target):
        if self.server is None:
            return ()
        if hasattr(target, "connection"):
            return (target,) if target.connection.play_joined and not target.connection.closing else ()
        norm = self._normalize_target(target)
        matches = []
        for inst in tuple(self.server.instances.values()):
            for player in tuple(inst.players):
                if player.connection.play_joined and not player.connection.closing:
                    if norm in self._target_keys(player):
                        matches.append(player)
        return tuple(matches)

    async def _sync_online_player(self, player) -> None:
        if player.connection.closing or not player.connection.play_joined:
            return
        await player.connection.send(EntityStatus(player.entity_id, 24 + self.level(player)))
        commands = self.server.service("commands") if self.server is not None else None
        if commands is not None:
            await commands.sync_player(player)
        gamerules = self.server.service("gamerules") if self.server is not None else None
        if gamerules is None and self.server is not None:
            gamerules = getattr(self.server, "_game_rules", None)
        if gamerules is not None and getattr(gamerules, "authorize", None) is not None:
            await gamerules.refresh_editor_access(player)

    async def set_op(self, target, level: int | None = None) -> None:
        lvl = self.op_level if level is None else level
        if type(lvl) is not int or not 0 <= lvl <= 4:
            raise ValueError("op level must be in 0..4")
        key = self._normalize_target(target)
        self._levels[key] = lvl
        for player in self._matching_online(target):
            await self._sync_online_player(player)

    @staticmethod
    def _is_loopback(player) -> bool:
        writer = getattr(player.connection, "writer", None)
        if writer is None:
            return False
        peer = writer.get_extra_info("peername")
        if not peer:
            return False
        try:
            addr = ip_address(peer[0])
        except (ValueError, TypeError):
            return False
        mapped = getattr(addr, "ipv4_mapped", None)
        return addr.is_loopback or (mapped is not None and mapped.is_loopback)

    async def remove_op(self, target) -> bool:
        removed = False
        if hasattr(target, "uuid"):
            for key in self._target_keys(target):
                if key in self._levels and self._levels[key] > 0:
                    removed = True
                if self.auto_op_local:
                    self._levels[key] = 0
                else:
                    self._levels.pop(key, None)
        else:
            key = self._normalize_target(target)
            if key in self._levels and self._levels[key] > 0:
                removed = True
            if self.auto_op_local:
                self._levels[key] = 0
            else:
                self._levels.pop(key, None)
        if removed:
            for player in self._matching_online(target):
                await self._sync_online_player(player)
        return removed

    async def _on_join(self, event: PlayerJoinEvent) -> None:
        if not self._active:
            return
        player = event.player
        if self.auto_op_local and self._is_loopback(player):
            uid_key, name_key = self._target_keys(player)
            if uid_key not in self._levels and name_key not in self._levels:
                self._levels[name_key] = self.op_level
        if player.connection.play_joined and not player.connection.closing:
            await player.connection.send(EntityStatus(player.entity_id, 24 + self.level(player)))

    async def _on_packet(self, event: PacketReceiveEvent) -> None:
        if event.cancelled or not self._active or event.connection.state is not State.PLAY:
            return
        if not event.connection.play_joined:
            return
        packet = event.packet
        if not isinstance(packet, ChangeGameMode):
            return
        event.cancelled = True
        player = event.connection.play.player
        if not player.can_interact:
            return
        if not self.has_permission(player, "voidmc.command.gamemode", min_level=2):
            await player.send_message("You do not have permission to change game mode.", color="red")
            return
        if packet.game_mode in (0, 1, 2, 3):
            await player.set_game_mode(packet.game_mode)
