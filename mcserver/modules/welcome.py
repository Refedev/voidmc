"""Optional welcome and join/leave announcements."""
from ..events import PlayerJoinEvent, PlayerLeaveEvent


class WelcomeModule:
    def __init__(self, message: str = "Framework sunucusuna hoş geldin!") -> None:
        self.message = message

    def setup(self, context) -> None:
        async def joined(event: PlayerJoinEvent) -> None:
            await event.player.send_message(self.message, "green")
            await event.player.instance.broadcast_message(f"{event.player.username} katıldı", "yellow", exclude=event.player)

        async def left(event: PlayerLeaveEvent) -> None:
            await event.player.instance.broadcast_message(f"{event.player.username} ayrıldı", "yellow", exclude=event.player)

        context.on(PlayerJoinEvent, joined)
        context.on(PlayerLeaveEvent, left)
