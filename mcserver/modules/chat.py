"""Optional chat formatting and routing; install explicitly from application code."""
from ..events import ChatEvent


class ChatModule:
    def __init__(self, *, formatter=None, scope: str = "instance", color: str | None = None) -> None:
        if scope not in ("instance", "server"):
            raise ValueError("scope must be 'instance' or 'server'")
        self.formatter = formatter
        self.scope = scope
        self.color = color

    def setup(self, context) -> None:
        async def on_chat(event: ChatEvent) -> None:
            if event.cancelled or event.player.instance is None:
                return
            text = (
                self.formatter(event.player, event.message)
                if self.formatter is not None
                else f"<{event.player.username}> {event.message}"
            )
            if self.scope == "server":
                await context.server.broadcast_message(text, self.color)
            else:
                await event.player.instance.broadcast_message(text, self.color)

        context.on(ChatEvent, on_chat)
