"""Stock-resource grouping compiler. No device access or preference writes.

Menus uses the native Main controller with a separately emulated index adapter.
Stock Main/Music handlers retain setting storage and both reset services.
"""
import sys, struct, json, hashlib
from pathlib import Path
from formats import blob, CAT, RAW
from events import decode, encode
ROOT = 0x0DAD0C2E
BASE = 0x0DADF000
GROUPS = {'Playback': [1, 2, 14, 11, 10, 5, 8],
          'Display': [6, 7], 'Menus': [3, 4], 'General': [13, 15, 12, 16]}
U = lambda x: struct.pack('<I', x)
def replace_word(b, off, value):
    b = bytearray(b); struct.pack_into('<I', b, off, value); return bytes(b)
def records(b):
    count, = struct.unpack_from('<I', b)
    out = []; p = 4
    for _ in range(count):
        length, = struct.unpack_from('<I', b, p)
        out.append(b[p:p+length+8]); p += length+8
    assert p == len(b)
    return out
def packed(rs): return U(len(rs)) + b''.join(rs)
def compile_resources():
    # Native immutable name table, also used by stock reverse-name lookup.
    table = 0x083F8728 - 0x08000000 + 0xAED8
    native_names = {}
    for i in range(0xF50):
        ptr, rid = struct.unpack_from('<II', RAW, table + i*8)
        off = ptr - 0x08000000 + 0xAED8
        native_names[RAW[off:RAW.index(b'\0',off)].decode('ascii')] = rid
    rs = {}; names = {}; rows = records(blob('ITEM', 0x41))
    assert len(rows) == 18 and all(len(r) == 160 for r in rows)
    events = decode(blob('CEVT', ROOT))
    root_rows = [rows[0]]; root_events = events[:1]
    for ordinal, (name, indices) in enumerate(GROUPS.items()):
        scene = BASE + ordinal * 16
        item, pid, label = scene+1, scene+2, scene+4
        screen_name = 'estr'[ordinal]
        assert screen_name not in native_names
        names[screen_name] = scene
        # Preserve complete stock controller, layout inventory and per-row events.
        for tag in ('SCST', 'SLst', 'VSlt'):
            data = blob(tag, ROOT)
            if tag == 'VSlt':
                assert struct.unpack_from('<I', data, 16)[0] == 0x41
                data = replace_word(data, 16, item)
            rs[tag, scene] = data
        moved = [rows[i] for i in indices]
        if name == 'Display' and 9 in indices:
            # Native RadioRegions starts with constant-false visibility. Its
            # global accessory callback cannot find this cloned list. Use the
            # same constant-true source as Backlight/Brightness; retain its PID,
            # label source and stock chosen event (Snappy's 60fps handler).
            assert struct.unpack_from('<I', moved[2], 108)[0] == 0x029C0000
            moved[2] = replace_word(moved[2], 108, 0x029C0001)
        rs['ITEM', item] = packed(moved)
        if name == 'Menus':
            for tag in ('SCST', 'SLst', 'CEVT', 'VSlt'):
                rs[tag, scene] = blob(tag, 0x0DAD0C54)
            rs.pop(('ITEM', item))
        # Every stock item has its own header SORC. Rebind that header to
        # the group's existing label; retain every stock layout and event.
        initial_layout = {'Playback':'SettingsMenus_Shuffle_Layout',
                          'Display':'SettingsMenus_Backlight_Layout',
                          'Menus':'SettingsMenus_MainMenu_Dafault_Layout',
                          'General':'SettingsMenus_DateTime_Layout'}[name]
        layouts = [initial_layout]
        for e in ([] if name=='Menus' else events):
            if e['event'].split('.')[2] in {str(ROOT+1+i) for i in indices}:
                layouts += [a['args'][0] for a in e['actions'] if a['command']=='navigator.SwitchLayout']
        header_ids = {}
        for layout_name in sorted(set(layouts)):
            layout = blob('SLyt',native_names[layout_name])
            instances = blob('SSin',struct.unpack_from('<I',layout,12)[0])
            canvas = blob('VCvs',struct.unpack_from('<I',instances,12)[0])
            assert len(canvas)==28 and canvas[20:24]==b'CROS'
            header = struct.unpack_from('<I',canvas,24)[0]
            header_ids[layout_name] = header
            binding = blob('SORC',header)
            assert len(binding)==24 and struct.unpack_from('<I',binding,12)[0]==0x80
            # Prove each binding is private to this one header canvas.
            refs=[h for h in CAT['VCvs'] if struct.pack('<I',header) in blob('VCvs',int(h,16))]
            assert len(refs)==1,(layout_name,header,refs)
            assert ('SORC',header) not in rs
            rs['SORC',header] = replace_word(binding,16,label)
        rs['CEVT',scene] = blob('CEVT',0x0DAD0C54 if name=='Menus' else ROOT)
        # Use an existing stock navigable row shape, with only its identity/source changed.
        row = replace_word(rows[3], 56, pid)
        row = replace_word(row, 100, 0x029C0001)  # stock constant submenu glyph
        # +0x6c is the binding category; +0x70 is the SORC resource ID.
        # Changing the category leaves the old Main Menu label on hardware.
        row = replace_word(row, 112, header_ids[initial_layout])
        root_rows.append(row)
        rs['Str ', label] = name.encode('ascii') + b'\0'
        assert chr(ord('l')+ordinal) not in native_names
        names[chr(ord('l')+ordinal)]=native_names[initial_layout]
        root_events.append(dict(event=f'list.pid.{pid}.chosen',flag=49,handler='',actions=[dict(command='navigator.PushScreen',args=[screen_name,chr(ord('l')+ordinal)])]))
    root_rows.append(rows[17]); root_events += events[-2:-1]
    rs['ITEM', 0x41] = packed(root_rows)
    rs['CEVT', ROOT] = encode(root_events)
    rs['Str ', 0x0DAD0B68] = b'Reset Menus\0'
    # Mark the boundary between native Main and Music switches without changing
    # the underlying keys or values. Remaining row labels remain native.
    title=blob('Str ',229441711).split(b'\0')[0].decode('utf-8')
    rs['Str ',BASE+0x811]=('Music: '+title).encode('utf-8')+b'\0'
    # Volume Limit's native Done event pops to root Settings by name.
    # Its native PopTopScreen command returns to the caller after grouping.
    # Keep its controller, locking events and settings services unchanged.
    done = decode(blob('SEVT',0x0DAD0C5B))
    assert done[0]['event']=='controller.Done'
    assert done[0]['actions']==[dict(command='navigator.PopToScreen',args=['SettingsMenus_Main_Screen'])]
    done[0]['actions']=[dict(command='navigator.PopTopScreen',args=[])]
    rs['SEVT',0x0DAD0C5B] = encode(done)
    # Every ID has a full 32-bit representation; no signed-16 category casts.
    assert all(0 <= rid <= 0xffffffff for _,rid in rs)
    existing = {('ITEM',0x41),('CEVT',ROOT),('Str ',0x0DAD0B68),('SEVT',0x0DAD0C5B)}
    group_labels = {BASE+i*16+4 for i in range(4)}
    for key in rs:
        header = key[0]=='SORC' and struct.unpack_from('<I',rs[key],16)[0] in group_labels
        assert key in existing or header or hex(key[1]) not in CAT.get(key[0],{}), key
    return rs, names

def assembly():
    resources, names = compile_resources()
    resources = {k:v for k,v in resources.items() if not (k[1] in (BASE,BASE+16,BASE+32,BASE+48) and k[0] in ('SCST','SLst','CEVT'))}
    resources = dict(sorted(resources.items(),key=lambda row:(row[0][0],-row[0][1]),reverse=True))
    source = Path(__file__).with_name('overlay.S').read_text() + '\n.global grouped_early_end\ngrouped_early_end:\n.org 0x4F8\n' + Path(__file__).with_name('menus.S').read_text()
    source += '\n.balign 4\ngrouped_arm_end:\n'
    # The immutable directory and names share the already-owned decoded arena.
    # No extension bytes cross the NP guard; publication remains atomic.
    origin=0x0BF60100
    items=list(resources.items()); named=list(names.items())
    data=bytearray((len(items)+1)*16+16*4)
    source += f'.equ grouped_resource_table, 0x{origin:08x}\n'
    name_offset=(len(items)+1)*16
    source += f'.equ grouped_name_table, 0x{origin+name_offset:08x}\n'
    name_limit=max(map(len,names))+1
    assert name_limit == 2, "private alias lookup requires one-byte names"
    source += f'.equ grouped_name_limit, {name_limit}\n'
    assert all(len(name)==1 and 'e'<=name<='t' for name in names)
    for name,rid in named:
        struct.pack_into('<I',data,name_offset+4*(ord(name)-ord('e')),rid)
    shared_parts = {}
    for i,((tag,rid),part) in enumerate(items):
        # Exact unchanged native resources are borrowed from the immutable
        # serialized file, including child-screen event tables. No duplicate
        # copy or additional arena is needed.
        native_match=next((entry for key,entry in CAT.get(tag,{}).items() if entry['size']==len(part) and blob(tag,int(key,16))==part),None)
        if native_match:
            pointer=0x08000000+native_match['offset']-0xAED8
        elif tag == 'Str ' and (native_offset := RAW.find(part,0xAED8)) >= 0:
            # Exact immutable native C-string literals need no duplicate copy.
            pointer=0x08000000+native_offset-0xAED8
        elif part in shared_parts:
            pointer=shared_parts[part]
        else:
            data += bytes((-len(data)) % 4)
            pointer=origin+len(data)
            data += part
            shared_parts[part]=pointer
        source += f'.equ grouped_blob_{i}, 0x{pointer:08x}\n'
        if (tag,rid) == ('Str ',BASE+0x811):
            source += f'.equ grouped_music_label, 0x{pointer:08x}\n'
        struct.pack_into('<IIII',data,16*i,int.from_bytes(tag.encode(),'big'),rid,pointer,len(part))
    from codec import compress,decompress
    assert len(data) <= 0x7000
    compressed = compress(data)
    assert decompress(compressed) == data
    # Split at a complete eight-token group boundary. First stream fragment
    # occupies only zero padding before the existing NP code at BF84B00.
    p=0;boundaries=[0]
    while p<len(compressed):
        flags=compressed[p];p+=1
        for bit in range(8):
            if p==len(compressed):break
            if flags & (1<<bit):
                value=int.from_bytes(compressed[p:p+2],'little');p+=2
                if (value&15)==15:p+=1
            else:p+=1
        boundaries.append(p)
    split=max(x for x in boundaries if x<=0x600)
    # A one-fragment stream never crosses into the tail. Specialize away the
    # unreachable transition; retain all source/destination bounds checks.
    if split == len(compressed):
        transition = '    ldr r4,=grouped_split_end\n    cmp r0,r4\n    ldreq r0,=grouped_compressed_tail\n'
        assert source.count(transition)==1
        source=source.replace(transition,'')
    magic=int.from_bytes(hashlib.sha256(data).digest()[:4],'little')
    assert magic not in (0,0x47525031)
    source += f'.equ grouped_magic, 0x{magic:08x}\n'
    source += '.equ grouped_compressed, 0x0BF84500\n'
    source += f'.equ grouped_split_end, 0x{0x0BF84500+split:08x}\n'
    source += '.balign 4\ngrouped_compressed_tail:\n'
    for p in range(split,len(compressed),24):source += ' .byte '+','.join(str(v) for v in compressed[p:p+24])+'\n'
    source += ('grouped_compressed_end:\n' if split<len(compressed) else f'.equ grouped_compressed_end, 0x{0x0BF84500+split:08x}\n')
    source += ' .byte 0,0,0,0\n'
    source += f'.equ grouped_decoded_end, 0x{origin+len(data):08x}\n.balign 4\n'
    assembly.compressed=compressed[:split]
    return source
