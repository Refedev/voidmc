"""Run python -m examples.combat_arena; two adventure clients can spar.

Own-player /hurt [amount] and /heal commands are intentionally local to this
example. Health/death/respawn are modules; no survival/block loot is installed.
"""
import asyncio
from mcserver import Server,PlatformGenerator,CommandEvent
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.combat import PlayerCombatModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.chat import ChatModule


async def main():
    server=Server()
    server.default_instance=server.create_instance('arena',PlatformGenerator(radius=32),game_mode=2)
    vitals=VitalsModule();server.install(vitals)
    server.install(PlayerVisibilityModule(health=vitals.status))
    server.install(PlayerCombatModule(vitals))
    server.install(ChatModule())

    async def command(event):
        parts=event.command.split();name=parts[0] if parts else ''
        if name not in ('hurt','heal'):return
        event.handled=True
        try:
            if name=='heal':await vitals.heal(event.player,20)
            else:await vitals.damage(event.player,float(parts[1]) if len(parts)>1 else 4.)
        except ValueError:await event.player.send_message('Geçerli bir hasar miktarı girin: /hurt 4')
    server.events.on(CommandEvent,command)
    await server.run()


if __name__=='__main__':asyncio.run(main())
