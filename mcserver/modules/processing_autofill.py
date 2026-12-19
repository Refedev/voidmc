"""Atomic recipe-book placement for the optional cooking menus.

26.1 AbstractFurnaceMenu clears input and output, but never fuel. The shared
ServerPlaceRecipe returns that content before filling the single input slot;
missing ingredients clear those slots and request a ghost display. Here an
overflowing return is refused atomically (no implicit drop dependency), and
component-bearing ingredients are left to explicit inventory interactions.
"""
from ..protocol.packets.crafting import CraftRecipeGhost
from ..protocol.packets.gameplay import ItemStack


def _live(service,player,session):
    return (service._sessions.get(player) is session and not session.closed and
        service.inventory.inventories.get(player) is session.inventory and
        service.inventory.menu_token(player)==(service,session.window) and
        service._valid(player,session.container))


async def _ghost(service,player,session,recipe,source):
    await service._sync(session,force=True)
    # The writer context makes module removal from an awaited send close the
    # connection instead of waiting for its own screen lock.
    from .processing import _WRITING
    async with session.lock:
        if not _live(service,player,session):return
        if not service.book._allows(player,service.processing.metadata['display_offset']+recipe.index):return
        if source!=(session.container.revision,session.inventory.state):return
        token=_WRITING.set((service,player))
        try:await player.connection.send(CraftRecipeGhost(session.window,service.processing.displays.get(recipe.index)))
        finally:_WRITING.reset(token)


async def autofill(service,player,session,packet):
    """Handle one request for an already claimed furnace screen.

    The only yielding calculation is advancing the machine first. The entire
    material plan then commits synchronously after validating current ownership;
    socket writes happen afterward. No item is obtained from client prediction.
    """
    if not _live(service,player,session):return
    if packet.window!=session.window:
        await service._sync(session,force=True);return
    index=packet.recipe-service.processing.metadata['display_offset']
    if not 0<=index<service.processing.metadata['recipes'] or not service.book._allows(player,packet.recipe):
        await service._sync(session,force=True);return
    recipe=service.processing.recipe(index);machine=session.container
    if recipe.kind!=machine.kind:
        await service._sync(session,force=True);return
    await service.advance(machine)
    if not _live(service,player,session):return
    if not service.book._allows(player,packet.recipe) or not service._click_ready(session):
        await service._sync(session,force=True);return
    plan=service._make_plan(session);before=tuple(plan.slots)
    old_input=before[0];data=service.inventory.data
    # A stricter subset than Minecraft's component-aware ingredient matching:
    # never strip or silently combine the patches this framework preserves.
    if old_input is not None and old_input.components:
        await service._sync(session,force=True);return
    targets=range(3,39)
    for slot in (0,2):
        item=plan.slots[slot]
        if item is not None and plan._merge(item,targets,data) is not None:
            await service._sync(session,force=True);return
        plan.slots[slot]=None
    counts={}
    for slot in targets:
        item=plan.slots[slot]
        if item is not None and not item.components:
            counts[item.item_id]=counts.get(item.item_id,0)+item.count
    options=service.processing.options(recipe)
    largest=max((min(counts.get(identity,0),data.item_stacks[identity]) for identity in options),default=0)
    matching=old_input is not None and old_input.item_id in options
    if largest and matching and largest<old_input.count+1:
        # Native placement is a no-op when an already matching grid cannot grow,
        # including make-all requests on a full input stack.
        await service._sync(session,force=True);return
    quantity=largest if packet.make_all else (old_input.count+1 if matching else 1)
    choice=next((identity for identity in options
        if counts.get(identity,0)>=quantity and data.item_stacks[identity]>=quantity),None) if largest else None
    missing=not largest
    if not missing and choice is None:
        await service._sync(session,force=True);return
    if choice is not None:
        need=quantity
        # Native Inventory numbering places hotbar before the main inventory.
        for slot in (*range(30,39),*range(3,30)):
            item=plan.slots[slot]
            if item is not None and not item.components and item.item_id==choice:
                take=min(need,item.count);need-=take
                plan.slots[slot]=item.with_count(item.count-take) if item.count>take else None
                if not need:break
        if need:raise RuntimeError('invalid cooking ingredient assignment')
        plan.slots[0]=ItemStack(choice,quantity)
    changes=tuple((slot,old,new) for slot,(old,new) in enumerate(zip(before,plan.slots)) if old!=new)
    container_changed=player_changed=False
    for slot,old,new in changes:
        if slot<3:machine._slots[slot]=new;container_changed=True
        else:session.inventory.slots[slot+6]=new;player_changed=True
    session.drag=-1;session.drag_slots=0
    if container_changed:machine.revision+=1
    if player_changed:session.inventory.bump()
    if changes:service._click_committed(session,changes)
    source=(machine.revision,session.inventory.state)
    await service._publish(machine,actor=player)
    if player_changed:await service.inventory._notify_changes(player)
    if missing and _live(service,player,session):await _ghost(service,player,session,recipe,source)
