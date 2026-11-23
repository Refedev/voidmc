"""Requested entries of the native float32 sine table, without retaining it."""
import math
from .experience import f32

def trig_lookup(angle,cosine=False):
    value=angle*10430.378350470453+(16384. if cosine else 0.)
    index=int(max(-9223372036854775808,min(9223372036854775807,value)))&65535
    return f32(math.sin(index/10430.378350470453))
