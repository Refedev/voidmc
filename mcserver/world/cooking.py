"""Native furnace arithmetic with no scheduler, IO, events or per-tick objects."""
from dataclasses import dataclass

from ..protocol.packets.gameplay import ItemStack


@dataclass(slots=True)
class CookingState:
    items:list
    burn:int=0
    burn_total:int=0
    progress:int=0
    total:int=0
    tick:int=0
    def copy(self):return CookingState(self.items.copy(),self.burn,self.burn_total,self.progress,self.total,self.tick)


def can_cook(state,recipe,data):
    if recipe is None or state.items[0] is None:return False
    output=state.items[2];result=recipe.result
    return output is None or (result.same_item(output) and output.count+result.count<=min(64,data.items.item_stacks[result.item_id]))


def quiet_span(state,recipe,fuel,ticks,data):
    """Advance only ticks before the next fuel/recipe transaction.

    Returns the number skipped. The next single step is left for callbacks and
    atomic item/world commit by the owning policy. Integer grid phase persists.
    """
    if ticks<=0:return 0
    possible=can_cook(state,recipe,data)
    if state.burn>0:
        count=min(ticks,state.burn-1)
        if possible:count=min(count,max(0,state.total-state.progress-1))
        if not count:return 0
        state.burn-=count
        if possible:state.progress+=count
        elif state.items[0] is None or recipe is not None:state.progress=0
    elif state.items[0] is not None and state.items[1] is not None:
        if possible and fuel>0:return 0
        count=ticks
        if recipe is not None:state.progress=0
    else:
        count=ticks;state.progress=max(0,min(state.total,state.progress-2*count))
    state.tick+=count;return count


def step(state,recipe,fuel,data,*,smelt=True,result=None):
    """One native tick, in place. Return (fuel consumed, recipe completed).

    result is an optional validated custom output; the ordinary recipe output
    is used when absent. smelt=False preserves input/output but still commits
    native burn progression and resets the completed cooking timer.
    """
    if state.burn>0:state.burn-=1
    lit=state.burn>0;source=state.items[0];power=state.items[1]
    consumed=completed=False
    if lit or (source is not None and power is not None):
        if source is None:state.progress=0
        elif recipe is not None:
            if can_cook(state,recipe,data):
                if not lit:
                    state.burn=state.burn_total=fuel
                    if fuel>0:
                        remainder=ItemStack(data.metadata['bucket']) if power.item_id==data.metadata['lava_bucket'] else None
                        state.items[1]=power.with_count(power.count-1) if power.count>1 else remainder
                        lit=consumed=True
                if lit:
                    state.progress+=1
                    if state.progress==state.total:
                        state.progress=0;state.total=recipe.ticks
                        if smelt:
                            output=recipe.result if result is None else result;old=state.items[2]
                            state.items[2]=output if old is None else old.with_count(old.count+output.count)
                            if source.item_id==data.metadata['wet_sponge'] and state.items[1] is not None and state.items[1].item_id==data.metadata['bucket']:
                                state.items[1]=ItemStack(data.metadata['water_bucket'])
                            state.items[0]=source.with_count(source.count-1) if source.count>1 else None
                            completed=True
                else:state.progress=0
            else:state.progress=0
    elif state.progress>0:state.progress=max(0,min(state.total,state.progress-2))
    state.tick+=1;return consumed,completed
