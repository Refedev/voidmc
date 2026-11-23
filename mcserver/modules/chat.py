"""Optional instance-local chat; install explicitly from application code."""
from ..events import ChatEvent


class ChatModule:
    def setup(self, context) -> None:
        async def on_chat(event: ChatEvent) -> None:
            if not event.cancelled and event.player.instance is not None:
                await event.player.instance.broadcast_message(f"<{event.player.username}> {event.message}")
        context.on(ChatEvent, on_chat)
