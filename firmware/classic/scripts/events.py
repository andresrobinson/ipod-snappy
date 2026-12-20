"""Decode/re-encode stock CEVT without guessing aligned record boundaries."""
import struct,json
from pathlib import Path
from formats import blob

def decode(b):
 p=0
 def integer():
  nonlocal p
  assert p+4<=len(b);v=struct.unpack_from('<I',b,p)[0];p+=4;return v
 def string():
  nonlocal p
  n=integer();assert p+n<=len(b);v=b[p:p+n].decode('ascii');p+=n;return v
 out=[]
 for _ in range(integer()):
  event=string();flag=b[p];p+=1;handler=string();actions=[]
  for _ in range(integer()):
   cmd=string();args=[string() for _ in range(integer())];actions.append(dict(command=cmd,args=args))
  out.append(dict(event=event,flag=flag,handler=handler,actions=actions))
 assert p==len(b),(p,len(b))
 return out

def encode(events):
 def integer(n):return struct.pack('<I',n)
 def string(s):b=s.encode('ascii');return integer(len(b))+b
 b=integer(len(events))
 for e in events:
  b+=string(e['event'])+bytes([e['flag']])+string(e['handler'])+integer(len(e['actions']))
  for a in e['actions']:
   b+=string(a['command'])+integer(len(a['args']))+b''.join(string(s) for s in a['args'])
 return b
