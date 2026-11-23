"""Run from the project root: python -m examples.custom_server"""
import asyncio
from mcserver import Server, ServerConfig, PlatformGenerator, CommandEvent, PlayerJoinEvent
from mcserver.log import setup_logging
from mcserver.modules.chat import ChatModule

setup_logging("INFO")
server = Server(ServerConfig(view_distance=4))
lobby = server.create_instance("lobby", PlatformGenerator(radius=8))
server.default_instance = lobby
server.install(ChatModule())


async def joined(event):
    await event.player.send_message("Kendi sunucun: /spawn, /where, /help", "green")


async def command(event):
    text = event.command.strip().lower()
    if text == "spawn":
        await event.player.teleport(*event.player.instance.spawn)
    elif text == "where":
        await event.player.send_message(f"Konum: {event.player.position}")
    elif text == "help":
        await event.player.send_message("Komutlar: /spawn, /where, /help")
    else:
        return
    event.handled = True


server.events.on(PlayerJoinEvent, joined)
server.events.on(CommandEvent, command)

if __name__ == "__main__":
    asyncio.run(server.run())
