from pathlib import Path
import subprocess
import tempfile
import builder as b
from resources import assembly

def assemble_grouped(asm,base,save_elf_path=None):
    # The legacy helper returns an unlinked .o binary. This overlay has absolute
    # local label pointers, so extract the linked ELF and its actual symbols.
    with tempfile.TemporaryDirectory() as td:
        elf=Path(save_elf_path) if save_elf_path else Path(td)/'grouped.elf'
        b.assemble_arm_with_symbols(asm,base,save_elf_path=elf)
        binary=Path(td)/'grouped.bin'
        subprocess.run(['arm-none-eabi-objcopy','-O','binary',str(elf),str(binary)],check=True)
        symbols={}
        for line in subprocess.check_output(['arm-none-eabi-nm','-n',str(elf)],text=True).splitlines():
            fields=line.split()
            if len(fields)==3 and not fields[2].startswith('$'):symbols[fields[2]]=int(fields[0],16)
        return binary.read_bytes(),symbols

def prepare(out):
    source = assembly()
    b.GROUPED_SOURCE_PATH = out / "generated.S"
    b.GROUPED_SOURCE_PATH.write_text(source)
    (out / "resources.lzss").write_bytes(assembly.compressed)
    b.assemble_grouped = assemble_grouped
    blob, symbols = assemble_grouped(source, 0x0BF84D48)
    # Keep the fixed ARM veneers synchronized with the linked overlay.
    for name, address in zip(("resource_lookup", "name_lookup", "menu_getter",
                              "menu_compare", "menu_action", "menu_reset"),
                             (0x4D48, 0x4DFC, 0x5240, 0x52A0, 0x52C8, 0x52F0)):
        assert symbols["grouped_" + name] == 0x0BF80000 + address
    b.GROUPED_EARLY_BLOB = blob[:symbols["grouped_early_end"] - 0x0BF84D48]
    timer = Path(__file__).with_name("timer_route.S").read_text()
    b.TIMER_ROUTE_BLOB, b.TIMER_ROUTE_SYMBOLS = assemble_grouped(timer, 0x0BF84D00)
    assert b.TIMER_ROUTE_SYMBOLS["grouped_timer_irq_fallback"] == 0x0BF84D00
    assert len(b.TIMER_ROUTE_BLOB) <= 0x48
