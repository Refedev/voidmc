"""Run: python -m examples.two_instances. Names starting with A join arena."""
import asyncio
from mcserver import Server, PlatformGenerator, PlayerLoginEvent
from mcserver.log import setup_logging
from mcserver.modules.chat import ChatModule

setup_logging("INFO")
server = Server()
lobby = server.create_instance("lobby", PlatformGenerator(radius=8))
arena = server.create_instance("arena", PlatformGenerator(radius=16), spawn=(0.5, 70.0, 0.5))
server.default_instance = lobby
server.install(ChatModule())


def select_instance(event):
    if event.player.username.startswith("A"):
        event.instance = arena


server.events.on(PlayerLoginEvent, select_instance)

if __name__ == "__main__":
    asyncio.run(server.run())
