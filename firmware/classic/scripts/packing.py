"""Host-only entropy-aware LZSS parse; unchanged on-device byte format."""
import math,collections

def compress(src):
 n=len(src)
 if not n:return b''
 matches=[]
 for p in range(n):
  found=[]
  # Legal overlapping runs at distances1/2 are not found by bounded rfind.
  for dist in (1,2):
   if p>=dist:
    length=0
    while length<18 and p+length<n and src[p+length-dist]==src[p+length]:length+=1
    if length>=3:found.append((dist,length))
  start=max(0,p-4096);pos=src.rfind(src[p:p+3],start,p) if p+3<=n else -1
  while pos>=0:
   length=3
   while length<18 and p+length<n and src[pos+length]==src[p+length]:length+=1
   found.append((p-pos,length))
   pos=src.rfind(src[p:p+3],start,pos)
  matches.append(found)
 def parse(weights,flag_cost=1,beam_width=0):
  dp=[0]*(n+1);choice=[None]*n
  for p in range(n-1,-1,-1):
   dp[p]=weights[src[p]]+flag_cost+dp[p+1];choice[p]=(1,0)
   for dist,length in matches[p]:
    high=(dist-1)>>4;base=((dist-1)&15)<<4
    for size in range(3,length+1):
     cost=flag_cost+weights[base|size-3]+weights[high]+dp[p+size]
     if cost<dp[p]:dp[p]=cost;choice[p]=(size,dist)
  if beam_width:
   # Model the actual flag-byte code rather than charging every token an
   # independent bit. Bounded beam lookahead keeps the byte format unchanged.
   options=[]
   for p in range(n):
    best_by_length={}
    for dist,length in matches[p]:
     for size in range(3,length+1):
      pair=(((dist-1)<<4)|(size-3)).to_bytes(2,'little')
      cost=weights[pair[0]]+weights[pair[1]]
      if size not in best_by_length or cost<best_by_length[size][0]:best_by_length[size]=(cost,pair)
    options.append([(1,weights[src[p]],bytes([src[p]]),0)]+[(size,cost,pair,1) for size,(cost,pair) in best_by_length.items()])
   out=bytearray();p=0
   while p<n:
    states=[(p,0,0,b'')]
    for bit in range(8):
     candidates=[]
     for q,cost,flags,tokens in states:
      if q==n:candidates.append((q,cost,flags,tokens));continue
      for size,price,token,is_match in options[q]:candidates.append((q+size,cost+price,flags|(is_match<<bit),tokens+token))
     candidates.sort(key=lambda row:row[1]+dp[row[0]]+(weights[row[2]] if bit==7 or row[0]==n else 0))
     states=candidates[:beam_width]
    q,cost,flags,tokens=min(states,key=lambda row:row[1]+dp[row[0]]+weights[row[2]])
    out.append(flags);out+=tokens;p=q
   return bytes(out)
  out=bytearray();p=0
  while p<n:
   flag_pos=len(out);out.append(0);flags=0
   for bit in range(8):
    if p==n:break
    size,dist=choice[p]
    if dist:
     flags|=1<<bit;out+=(((dist-1)<<4)|(size-3)).to_bytes(2,'little')
    else:out.append(src[p])
    p+=size
   out[flag_pos]=flags
  return bytes(out)
 from diag4 import huffman_pack
 best=parse([8]*256);best_size=len(huffman_pack(best))
 candidate=best
 for step in range(7):
  freq=collections.Counter(candidate);total=len(candidate)+256
  weights=[-math.log2((freq[i]+1)/total) for i in range(256)]
  candidate=parse(weights, [1,0.5,1.5,0.25,2,0.75,1.25][step]);size=len(huffman_pack(candidate))
  if size<best_size:best,best_size=candidate,size
 # Reparse from the best entropy model instead of following a worse local step.
 freq=collections.Counter(best);total=len(best)+256
 weights=[-math.log2((freq[i]+1)/total) for i in range(256)]
 for flag_cost in (0,0.5,1,1.5,2,3,4):
  candidate=parse(weights,flag_cost);size=len(huffman_pack(candidate))
  if size<best_size:best,best_size=candidate,size
 for smoothing in (0.01,0.1,2,4):
  freq=collections.Counter(best);total=len(best)+256*smoothing
  weights=[-math.log2((freq[i]+smoothing)/total) for i in range(256)]
  for flag_cost in (0,1,2):
   candidate=parse(weights,flag_cost);size=len(huffman_pack(candidate))
   if size<best_size:best,best_size=candidate,size
 # Integer costs from the actual canonical code, including unused symbols.
 import struct
 for iteration in range(4):
  envelope=huffman_pack(best);counts=struct.unpack_from('<16H',envelope,4)
  weights=[0]*256;pos=36
  for length,count in enumerate(counts,1):
   for symbol in envelope[pos:pos+count]:weights[symbol]=length
   pos+=count
  for flag_cost in (0,.25,.5,.75,1,1.5,2,3):
   candidate=parse(weights,flag_cost);size=len(huffman_pack(candidate))
   if size<best_size:best,best_size=candidate,size
 for width in (8,24,64,128):
  candidate=parse(weights,1,beam_width=width);size=len(huffman_pack(candidate))
  if size<best_size:best,best_size=candidate,size
 # Exact flag-byte dynamic program under the current canonical Huffman model.
 # State is (input offset, bit position, already-selected low flag bits).
 # All transitions consume >=1 source byte, so reverse input order is enough.
 # 255 states/byte; packed arrays bound memory well below the host-check cap.
 from array import array
 def exact_flags(weights):
  options=[]
  for p in range(n):
   best_by_length={}
   for dist,length in matches[p]:
    for size in range(3,length+1):
     pair=(((dist-1)<<4)|(size-3)).to_bytes(2,'little')
     price=weights[pair[0]]+weights[pair[1]]
     if size not in best_by_length or price<best_by_length[size][0]:best_by_length[size]=(price,pair)
   options.append([(1,weights[src[p]],bytes([src[p]]),0)]+[(size,price,pair,1) for size,(price,pair) in best_by_length.items()])
  dp=array('I',[0])*((n+1)*255);choice=array('B',[0])*(n*255)
  for p in range(n-1,-1,-1):
   opts=options[p];base=p*255
   for bit in range(8):
    flag_bit=1<<bit;offset=flag_bit-1
    for flags in range(flag_bit):
     best_cost=0xffffffff;best_index=0
     for index,(size,price,pair,is_match) in enumerate(opts):
      q=p+size;new_flags=flags|(flag_bit if is_match else 0)
      if q==n:cost=price+weights[new_flags]
      elif bit==7:cost=price+weights[new_flags]+dp[q*255]
      else:cost=price+dp[q*255+(flag_bit*2-1)+new_flags]
      if cost<best_cost:best_cost=cost;best_index=index
     dp[base+offset+flags]=best_cost;choice[base+offset+flags]=best_index
  out=bytearray();p=0;bit=0;flags=0;tokens=bytearray()
  while p<n:
   size,price,pair,is_match=options[p][choice[p*255+(1<<bit)-1+flags]]
   flags|=is_match<<bit;tokens+=pair;p+=size;bit+=1
   if bit==8 or p==n:out.append(flags);out+=tokens;tokens.clear();bit=0;flags=0
  return bytes(out)
 for iteration in range(8):
  envelope=huffman_pack(best);counts=struct.unpack_from('<16H',envelope,4)
  weights=[16]*256;pos=36
  for length,count in enumerate(counts,1):
   for symbol in envelope[pos:pos+count]:weights[symbol]=length
   pos+=count
  candidate=exact_flags(weights);size=len(huffman_pack(candidate))
  if size>=best_size:break
  best,best_size=candidate,size
 return best
