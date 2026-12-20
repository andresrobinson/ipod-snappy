"""Read-only stock resource catalog for grouped Settings design (no device access)."""
from pathlib import Path
import struct,json,hashlib
O=Path(__file__).resolve().parent
import os
RAW=raw=Path(os.environ["CLASSIC_OS"]).read_bytes()
u32=lambda p:struct.unpack_from('<I',raw,p)[0]
base=0x40b130
assert (u32(base),u32(base+8))==(3,27)
data=base+u32(base+4)
resources={}
for p in range(base+12,base+12+27*16,16):
 tag,n,variant,off=struct.unpack_from('<IIII',raw,p)
 name=struct.pack('>I',tag).decode('ascii');resources[name]={}
 for q in range(base+off,base+off+n*12,12):
  rid,offset,size=struct.unpack_from('<III',raw,q)
  assert data+offset+size<=len(raw)
  resources[name][rid]=dict(offset=data+offset,size=size)
CAT = {tag: {hex(rid): entry for rid, entry in rows.items()}
       for tag, rows in resources.items()}
def blob(tag, rid):
    row = resources[tag][rid]
    return RAW[row['offset']:row['offset'] + row['size']]
