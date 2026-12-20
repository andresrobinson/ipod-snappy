/* Linker script for iPod Mini 2G (Firmware-7.2.6.1) gapless patch.
 *
 * Verified Mini 7.2.6.1 SDRAM memory map (virtual base 0x00000000 = physical 0x10000000):
 *   0x00000000 - 0x0033ee00 : Stock osos.bin (live Mini sector-padded size)
 *   0x0033f000 - 0x0034b000 : Injected patch .text / .rodata (48 KB, fits before aupd @ 0x34f800)
 *   0x00350000 - 0x0038ffff : Patch runtime .bss (256 KB, strictly below stock .data @ 0x00390004)
 */

MEMORY
{
    PATCH_ROM (rx)  : ORIGIN = 0x0033f000, LENGTH = 0x0000b000
    PATCH_RAM (rwx) : ORIGIN = 0x0034a000, LENGTH = 0x00045000
}

SECTIONS
{
    .text 0x0033f000 : {
        *(.text.entry)
        *(.text*)
        *(.rodata*)
        *(.data*)
        . = ALIGN(4);
    } > PATCH_ROM

    .bss 0x0034a000 (NOLOAD) : {
        __patch_bss_start = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        __patch_bss_end = .;
    } > PATCH_RAM

    /DISCARD/ : {
        *(.comment)
        *(.ARM.attributes)
        *(.eh_frame)
    }
}
