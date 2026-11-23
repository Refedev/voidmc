"""Public player facade; coordinates remain owned by the play handler."""
from .protocol import nbt
from .protocol.packets.play import SystemChat


class Player:
    __slots__ = ("_handler", "game_mode", "spawn")

    def __init__(self, handler) -> None:
        self._handler = handler
        self.game_mode = 1
        self.spawn = (0.5, 64.0, 0.5)

    @property
    def connection(self):
        return self._handler.conn

    @property
    def username(self) -> str:
        return self.connection.username

    @property
    def uuid(self):
        return self.connection.uuid

    @property
    def entity_id(self) -> int:
        return self.connection.entity_id

    @property
    def instance(self):
        return self._handler.instance

    @property
    def position(self) -> tuple[float, float, float]:
        h = self._handler
        return h.x, h.y, h.z

    @property
    def rotation(self) -> tuple[float, float]:
        return self._handler.yaw, self._handler.pitch

    @property
    def on_ground(self) -> bool:
        return self._handler.on_ground

    @property
    def movement_epoch(self) -> int:
        """Changes at application teleport commit, before network publication.

        Optional movement policies can discard derived falling/velocity state
        even if publication is cancelled. Client correction keeps this token.
        """
        return self._handler._movement_epoch

    @property
    def can_interact(self):
        """Opt-in modules may suspend gameplay via synchronous action guards."""
        if not self.connection.play_joined or self.connection.closing:return False
        for guard in getattr(self.connection.server,'_action_guards',()):
            if not guard(self):return False
        return True

    def has_chunk(self, cx: int, cz: int) -> bool:
        """Whether this chunk belongs to the current ACKed client view."""
        return self._handler.has_chunk(cx, cz)

    @property
    def chunk_view_token(self):
        """Immutable ACK-view descriptor for short-lived derived caches.

        This is a comparison token, not a set of loaded coordinates. It changes
        whenever the transport's current/confirmed view or ACK prefix changes.
        """
        h=self._handler
        return (h.instance,h.tracker.center,h.tracker.radius,h._confirmed_center,
                h._confirmed_radius,h._chunk_watermark)

    async def send_message(self, text: str, color: str | None = None) -> None:
        await self.connection.send(SystemChat(nbt.text_component(text, color=color)))

    async def teleport(self, x: float, y: float, z: float, yaw: float = 0.0, pitch: float = 0.0) -> None:
        await self._handler.teleport(x, y, z, yaw, pitch)

    async def disconnect(self, reason: str) -> None:
        await self.connection.disconnect(reason)
