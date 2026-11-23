"""Run python -m examples.containers, then /menu in a 26.1 client."""
import asyncio
from mcserver import Server,PlatformGenerator,CommandEvent
from mcserver.modules.creative import CreativeModule
from mcserver.modules.containers import ContainerModule
from mcserver.protocol.packets.gameplay import ItemStack


async def main():
    server=Server()
    server.default_instance=server.create_instance('lobby',PlatformGenerator(radius=16))
    creative=CreativeModule();server.install(creative)
    containers=ContainerModule(creative,block_access=False)
    server.install(containers)
    menu=containers.create(3,'Shared storage')
    await containers.set_item(menu,0,ItemStack(1,16))

    async def command(event):
        if event.command=='menu':
            event.handled=True
            await containers.open(event.player,menu)
    server.events.on(CommandEvent,command)
    await server.run()


if __name__=='__main__':
    asyncio.run(main())
