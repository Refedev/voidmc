"""Run python -m examples.item_drops, then /drop in a 26.1 client."""
import asyncio
from mcserver import Server,PlatformGenerator,CommandEvent
from mcserver.modules.creative import CreativeModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.protocol.packets.gameplay import ItemStack


async def main():
    server=Server()
    server.default_instance=server.create_instance('lobby',PlatformGenerator(radius=16))
    creative=CreativeModule();server.install(creative)
    items=ItemEntitiesModule(creative);server.install(items)

    async def command(event):
        if event.command=='drop':
            event.handled=True
            x,y,z=event.player.position
            try:
                await items.spawn(event.player.instance,ItemStack(1,8),(x+2,y+1,z),(.05,.1,0.))
            except MemoryError:
                await event.player.send_message('Eşya sınırına ulaşıldı.')
    server.events.on(CommandEvent,command)
    await server.run()


if __name__=='__main__':
    asyncio.run(main())
