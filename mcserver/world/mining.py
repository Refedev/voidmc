"""Shared compact target-version hardness and default tool rules."""
from functools import lru_cache
import json
import math
from pathlib import Path
import struct
from ..game_data import game_data
from ..interaction_data import interaction_data


class MiningData:
    __slots__=('data','items','blocks','tools','count','groups','mask','base')
    def __init__(self):
        root=Path(__file__).parents[1]/'data'
        meta=json.loads((root/'survival.json').read_text(encoding='utf-8'))
        self.data=interaction_data();self.items=game_data()
        self.blocks=(root/'mining_blocks.bin').read_bytes();self.tools=(root/'mining_tools.bin').read_bytes()
        self.count=meta['block_count'];self.groups=meta['tool_groups'];self.mask=meta['rule_mask_bytes']
        self.base=(self.groups+1)*4

    def hardness(self,state):return struct.unpack_from('<f',self.blocks,self.data.state_blocks[state]*4)[0]
    def mineable(self,state):return bool(self.blocks[self.count*4+self.data.state_blocks[state]])

    def tool(self,state,item):
        """Speed and drop correctness use independent first matching attributes."""
        block=self.data.state_blocks[state];correct=not self.blocks[self.count*5+block]
        group=65535 if item is None else self.items.item_info(item.item_id)[3]
        if group==65535:return 1.,correct
        pos=self.base+struct.unpack_from('<I',self.tools,group*4)[0]
        speed,count=struct.unpack_from('<fB',self.tools,pos);pos+=5;found_speed=found_correct=False
        for _ in range(count):
            rule_speed,rule_correct=struct.unpack_from('<fB',self.tools,pos)
            if self.tools[pos+5+(block>>3)]&(1<<(block&7)):
                if not found_speed and rule_speed>=0:speed=rule_speed;found_speed=True
                if not found_correct and rule_correct:
                    correct=correct or rule_correct==2;found_correct=True
            pos+=5+self.mask
            if found_speed and found_correct:break
        return speed,correct

    def seconds(self,state,item,*,on_ground=True,submerged=False):
        if not self.mineable(state):return math.inf
        hardness=self.hardness(state)
        if hardness==0:return 0.
        speed,correct=self.tool(state,item)
        if not on_ground:speed/=5
        if submerged:speed/=5
        progress=speed/hardness/(30 if correct else 100)
        if progress>=1:return 0.
        return math.ceil(1/progress)/20 if progress>0 else math.inf


@lru_cache(maxsize=1)
def mining_data():return MiningData()
