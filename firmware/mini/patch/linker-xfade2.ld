/* XFADE2 test layout: use the verified final 4 KB before aupd; flag-off uses linker.ld. */
/* Linker script for iPod Mini 2G (Firmware-7.2.6.1) gapless patch.
 *
 * Verified Mini 7.2.6.1 SDRAM memory map (virtual base 0x00000000 = physical 0x10000000):
 *   0x00000000 - 0x0033ee00 : Stock osos.bin (live Mini sector-padded size)
 *   0x0033f000 - 0x0034c7ff : Injected patch .text / .rodata (55,296 B cap; .bss @ 0x34c800)
 *   0x0034c800 - 0x0038efff : Patch runtime .bss (strictly below stock .data @ 0x00390004)
 */

MEMORY
{
    PATCH_ROM (rx)  : ORIGIN = 0x0033f000, LENGTH = 0x0000d800
    PATCH_RAM (rwx) : ORIGIN = 0x0034c800, LENGTH = 0x00043100
}

SECTIONS
{
    .text 0x0033f000 : {
        *(.text.entry)
        KEEP(*(.text.hook_*))
        *(.text*)
        *(.rodata*)
        *(.data*)
        . = ALIGN(4);
    } > PATCH_ROM

    .bss 0x0034c800 (NOLOAD) : {
        __patch_bss_start = .;
        *(.bss.host_arm)
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        __patch_bss_end = .;
    } > PATCH_RAM

    /* Dedicated uncached line outside force_bss_init and the load image. */
    .noinit 0x0038efe0 (NOLOAD) : {
        __arm_stage = .;
        __play_stage = . + 4;
        . += 32;
    } > PATCH_RAM
    ASSERT(__patch_bss_end <= __arm_stage, "test BSS overlaps reset breadcrumb")
    ASSERT(__patch_bss_end <= 0x00390000, "test BSS overlaps stock data")
    ASSERT(ADDR(.text) + SIZEOF(.text) <= ADDR(.bss), "test text/BSS overlap")

    /DISCARD/ : {
        *(.comment)
        *(.ARM.attributes)
        *(.eh_frame)
        *(.ARM.exidx*)
        *(.ARM.extab*)
    }
}
