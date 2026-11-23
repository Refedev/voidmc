"""26.1 lpVec3: 48 packed bits with an optional scale continuation."""
import math

_LIMIT=1.7179869183e10
_MINIMUM=3.051944088384301e-5
_QUANTIZED=32766


def write_lp_vec3(writer,vector):
    def clean(value):
        return 0. if math.isnan(value) else max(-_LIMIT,min(_LIMIT,value))
    x,y,z=map(clean,vector)
    largest=max(abs(x),abs(y),abs(z))
    if largest<_MINIMUM:
        writer.write_ubyte(0);return
    scale=math.ceil(largest)
    flags=(scale&3)|4 if scale>3 else scale
    def quantize(value):return math.floor((value/scale+1)*(_QUANTIZED/2)+.5)
    word=flags|(quantize(x)<<3)|(quantize(y)<<18)|(quantize(z)<<33)
    writer.write_ubyte(word&255).write_ubyte((word>>8)&255).write_uint(word>>16)
    if scale>3:writer.write_varint(scale>>2)


def read_lp_vec3(reader):
    first=reader.read_ubyte()
    if first==0:return (0.,0.,0.)
    word=first|(reader.read_ubyte()<<8)|((reader.read_int()&0xffffffff)<<16)
    scale=first&3
    if first&4:scale|=(reader.read_varint()&0xffffffff)<<2
    return tuple((min((word>>shift)&32767,_QUANTIZED)*2/_QUANTIZED-1)*scale
                 for shift in (3,18,33))
