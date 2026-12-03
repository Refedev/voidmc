"""python -m examples.survival_server — optional timed mining/loot demo.

Survival starts empty. /kit supplies developer-test items; crafting is optional.
"""
import asyncio

from mcserver import CommandEvent, Server, ServerConfig, VanillaPreset


def main():
    server = Server(ServerConfig())
    preset = VanillaPreset.survival(seed=42)
    runtime = preset.install(server)
    inventory = server.require_service('inventory')

    async def commands(event):
        if event.command.strip() != 'kit':
            return
        event.handled = True
        for name, count in (
            ('iron_pickaxe', 1), ('oak_log', 16), ('oak_door', 3), ('water_bucket', 1),
            ('lava_bucket', 1), ('bucket', 4), ('bread', 16), ('golden_apple', 2),
            ('honey_bottle', 1), ('milk_bucket', 1), ('furnace', 1), ('blast_furnace', 1),
            ('smoker', 1), ('raw_iron', 8), ('coal', 4), ('bow', 1), ('arrow', 32),
            ('fishing_rod', 1), ('red_bed', 1), ('potion', 1),
        ):
            remaining = await inventory.give(
                event.player,
                inventory.item(name, count, potion='water_breathing' if name == 'potion' else None),
            )
            if remaining is not None:
                await event.player.send_message('Inventory full; remaining test items were not granted.')
                break
        else:
            await event.player.send_message('Test kit granted. Timed mining and finite placement are active.')

    server.events.on(CommandEvent, commands)

    async def run_survival():
        await runtime.prepare()
        await server.run()

    asyncio.run(run_survival())


if __name__ == '__main__':
    main()
