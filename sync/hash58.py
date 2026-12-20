"""Classic database interoperability. All offsets refer to the mhbd header."""
from hashlib import sha1
import hmac
from math import lcm
from pathlib import Path
import xml.etree.ElementTree as ET


def firewire_id(mount):
    info = Path(mount, "iPod_Control", "Device", "SysInfoExtended")
    # Some Classics put dictionary keys inside an array elsewhere in the XML.
    fields = list(ET.parse(info).find("dict"))
    for key, value in zip(fields, fields[1:]):
        if key.tag == "key" and key.text == "FireWireGUID" and value.tag == "string":
            raw = bytes.fromhex(value.text.removeprefix("0x"))
            if len(raw) == 8:
                return raw
    raise ValueError("Missing or invalid Classic GUID")


# Standard AES substitution permutation, indexed by byte.
SBOX = bytes.fromhex("""
637C777BF26B6FC53001672BFED7AB76CA82C97DFA5947F0ADD4A2AF9CA472C0
B7FD9326363FF7CC34A5E5F171D8311504C723C31896059A071280E2EB27B275
09832C1A1B6E5AA0523BD6B329E32F8453D100ED20FCB15B6ACBBE394A4C58CF
D0EFAAFB434D338545F9027F503C9FA851A3408F929D38F5BCB6DA2110FFF3D2
CD0C13EC5F974417C4A77E3D645D197360814FDC222A908846EEB814DE5E0BDB
E0323A0A4906245CC2D3AC629195E479E7C8376D8DD54EA96C56F4EA657AAE08
BA78252E1CA6B4C6E8DD741F4BBD8B8A703EB5664803F60E613557B986C11D9E
E1F8981169D98E949B1E87E9CE5528DF8CA1890DBFE6426841992D0FB054BB16
""")
INVERSE = bytes(SBOX.index(i) for i in range(256))


def sign(data, fwid):
    """Return a database with the Classic checksum and scheme ID populated."""
    if len(fwid) != 8 or len(data) < 108 or not data.startswith(b"mhbd"):
        raise ValueError("Expected an eight-byte GUID and an mhbd database")
    seed = sha1(bytes.fromhex("6723 fe30 4533 f890 9921 07c1 d012 b2a1 0781"))
    for i in range(0, 8, 2):
        pair = fwid[i:i + 2]
        for index in (lcm(*pair) or 1).to_bytes(2, "big"):
            seed.update(bytes([SBOX[index], INVERSE[index]]))
    # The database ID and both checksum fields are zero during signing.
    prefix = bytearray(data[:108])
    prefix[24:32] = bytes(8)
    prefix[48:70] = (1).to_bytes(22, "little")
    prefix[88:] = bytes(20)
    mac = hmac.new(seed.digest(), prefix, sha1)
    mac.update(memoryview(data)[108:])
    return bytes(data[:48]) + prefix[48:50] + data[50:88] + mac.digest() + data[108:]
