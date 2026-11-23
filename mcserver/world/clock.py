"""Lazy projected26.1 world clock; no timer or server tick is installed."""
import math
import struct
import time


def clock_ticks(value):
    if type(value) is not int or not -(1<<63)<=value<1<<63:raise ValueError('time requires signed64-bit ticks')
    return value


def clock_rate(value):
    if not isinstance(value,(int,float)) or isinstance(value,bool) or not math.isfinite(value) or not -1024<=value<=1024:
        raise ValueError('clock rate must be finite, -1024..1024')
    return struct.unpack('>f',struct.pack('>f',value))[0]


class WorldClock:
    __slots__=('_ticks','_partial','rate','_anchor','source')
    def __init__(self,ticks,rate=1.,*,source=time.monotonic):
        self._ticks=clock_ticks(ticks);self.rate=clock_rate(rate);self._partial=0.
        self.source=source;self._anchor=source() if self.rate else None

    def snapshot(self):
        delta=self._partial if not self.rate else self._partial+(self.source()-self._anchor)*20*self.rate
        whole=math.floor(delta);partial=struct.unpack('>f',struct.pack('>f',delta-whole))[0]
        if partial>=1.:whole+=1;partial=0.
        return clock_ticks(self._ticks+whole),partial,self.rate

    def set_rate(self,rate):
        rate=clock_rate(rate);ticks,partial,_=self.snapshot()
        self._ticks,self._partial,self.rate=ticks,partial,rate
        self._anchor=self.source() if rate else None

    def set_ticks(self,ticks):
        self._ticks=clock_ticks(ticks);self._partial=0.;self._anchor=self.source() if self.rate else None
