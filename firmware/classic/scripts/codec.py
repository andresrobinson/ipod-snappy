"""Deterministic LZSS12/4 encoder with extended lengths and optimal bit cost."""
def compress(src):
    # Fixed token costs include one flag bit. Minimize over every legal length.
    count=len(src);cost=[0]*(count+1);choice=[None]*count
    for p in range(count-1,-1,-1):
        cost[p]=9+cost[p+1];choice[p]=(1,0)
        best=2
        for d in range(1,min(p,4096)+1):
            n=0
            while n<273 and p+n<count and src[p+n]==src[p+n-d]:n+=1
            if n<=best:continue
            for length in range(max(3,best+1),n+1):
                candidate=(17 if length<18 else 25)+cost[p+length]
                if candidate<cost[p]:cost[p]=candidate;choice[p]=(length,d)
            best=n
            if best==min(273,count-p):break
    out=bytearray();p=0
    while p<count:
        flag_pos=len(out);out.append(0);flags=0
        for bit in range(8):
            if p==count:break
            length,distance=choice[p]
            if distance:
                flags|=1<<bit;v=((distance-1)<<4)|min(length-3,15)
                out+=v.to_bytes(2,'little')
                if length>=18:out.append(length-18)
            else:out.append(src[p])
            p+=length
        out[flag_pos]=flags
    return bytes(out)
def decompress(src):
    out=bytearray();p=0
    while p<len(src):
        flags=src[p];p+=1
        for bit in range(8):
            if p==len(src):break
            if flags&(1<<bit):
                assert p+2<=len(src)
                v=int.from_bytes(src[p:p+2],'little');p+=2;d=(v>>4)+1
                assert d<=len(out)
                n=(v&15)+3
                if n==18:n+=src[p];p+=1
                for _ in range(n):out.append(out[-d])
            else:out.append(src[p]);p+=1
    return bytes(out)
