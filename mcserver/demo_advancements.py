"""A small original advancement tree shared by the two demonstration servers."""
from .events import EntityDeathEvent, PlayerConsumedEvent, PlayerJoinEvent
from .game_data import game_data
from .modules.advancements import AdvancementsModule
from .player import Player
from .protocol.packets.advancements import Advancement, AdvancementDisplay
from .protocol.packets.gameplay import ItemStack


ROOT = 'voidmc:field_notes'
MEAL = ROOT + '/first_meal'
ZOMBIE = ROOT + '/first_zombie'


def install_demo_advancements(server, *, meals, zombies):
    item_id = game_data().item_id
    root = Advancement(ROOT, (('entered',),), display=AdvancementDisplay(
        'Keşif Defteri', 'Dünyadaki ilk deneyimlerini kaydet.', ItemStack(item_id('book')),
        background='minecraft:gui/advancements/backgrounds/husbandry', show_toast=False,
    ))
    entries = [root]
    if meals:
        entries.append(Advancement(MEAL, (('consumed',),), parent=ROOT, display=AdvancementDisplay(
            'İlk Lokma', 'Bir yiyecek ye veya içecek iç.', ItemStack(item_id('bread')), x=1.,
        )))
    if zombies:
        entries.append(Advancement(ZOMBIE, (('defeated',),), parent=ROOT, display=AdvancementDisplay(
            'Gece Nöbeti', 'Bir zombiyi yen.', ItemStack(item_id('wooden_sword')), x=1., y=1.,
        )))
    module = AdvancementsModule(entries)
    context = server.install(module)
    context.on(PlayerJoinEvent, lambda event: module.grant(event.player, ROOT, 'entered'))
    if meals:
        context.on(PlayerConsumedEvent, lambda event: module.grant(event.player, MEAL, 'consumed'))
    if zombies:
        async def defeated(event):
            if isinstance(event.attacker, Player) and event.entity.kind.name == 'zombie':
                await module.grant(event.attacker, ZOMBIE, 'defeated')
        context.on(EntityDeathEvent, defeated)
    return module
