"""Prepared native furnace recipe-credit payout, separate from cooking timers."""
from ..world.experience import cooking_experience


class FurnaceExperience:
    __slots__=('service','machine','credits','revision','batch','done','amount')
    def __init__(self,service,machine,credits,revision,batch,amount):
        self.service,self.machine,self.credits,self.revision=service,machine,credits,revision
        self.batch=batch;self.done=False;self.amount=amount
    def valid(self):
        return (not self.done and self.service._active and self.machine in self.service._containers and
            self.machine.revision==self.revision and tuple(self.machine.used_recipes.items())==self.credits and self.batch.valid())
    def commit(self):
        # The containing transaction checked every effect before any commit.
        # A prepared contents-drop may legitimately increment machine.revision
        # before this effect commits in the same non-yielding world operation.
        if self.done:raise RuntimeError('furnace XP claim already completed')
        self.batch.commit();self.machine.used_recipes.clear();self.done=True
    def abort(self):self.batch.abort()
    async def publish(self):await self.batch.publish()


async def prepare_claim(service,machine,player=None):
    xp=service.experience
    if xp is None or not xp._active or xp._context._closed:return None
    if xp.server is not service.server:raise ValueError('foreign XP service')
    service._owned(machine);credits=tuple(machine.used_recipes.items());revision=machine.revision
    if not credits:return None
    if player is not None:instance=player.instance;position=player.position
    elif machine.anchor is not None:
        instance,x,y,z=machine.anchor;position=(x+.5,y+.5,z+.5)
    else:raise ValueError('virtual furnace XP needs a recipient position')
    amounts=tuple(cooking_experience(count,service.processing.recipe(index).experience,
        lambda:xp.rng.getrandbits(24)/(1<<24)) for index,count in credits)
    batch=await xp.prepare_awards(instance,amounts,position)
    if batch is None:return None
    receipt=FurnaceExperience(service,machine,credits,revision,batch,sum(amounts))
    if not receipt.valid():receipt.abort();return None
    return receipt
