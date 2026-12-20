/* Linker script for iPod Video 5G/5.5G v1.3 (Firmware-13.6.3, vers=0xb012).
 *
 * Verified 5G v1.3 SDRAM memory map (virtual base 0x00000000 = physical 0x10000000):
 *   0x00000000 - 0x00735a00 : Stock osos.bin (untouched, including 0x7358c4 header tail)
 *   0x00735a00 - 0x00755a00 : Expanded +128 KB osos patch .text / .rodata (rsrc/aupd shifted +128 KB)
 *   0x14760000 - 0x14760fff : Uncached shared init/state (physical 0x10760000)
 *   0x10761000 - 0x1079ffff : CPU-only cached .bss (physically disjoint)
 *   0x107c0000 - 0x107cffff : Harness timing ring buffer (64 KB, read over USB via SCSI F7 52)
 */

MEMORY
{
    INCIDENT_RAM (rw) : ORIGIN = 0x147b0000, LENGTH = 0x00001000
    TRACE_RAM (rw) : ORIGIN = 0x147c0000, LENGTH = 0x00010000
    PATCH_ROM (rx)  : ORIGIN = 0x00735a00, LENGTH = 0x00020000
    PATCH_RAM (rwx) : ORIGIN = 0x10761000, LENGTH = 0x0003f000
    PATCH_UNCACHED_RAM (rw) : ORIGIN = 0x14760000, LENGTH = 0x00001000
}

SECTIONS
{
    .text 0x00735a00 : {
        __patch_text_start = .;
        *(.text.entry)
        *(.text*)
        *(.rodata*)
        *(.data*)
        . = ALIGN(4);
        __patch_text_end = .;
    } > PATCH_ROM

    .shared 0x14760000 (NOLOAD) : {
        __patch_init_zero_start = .;
        *(.bss.init_zero)
        . = ALIGN(4);
        __patch_init_zero_end = .;
        __patch_xfade_zero_start = .;
        *(.bss.xfade_init_zero)
        . = ALIGN(4);
        __patch_xfade_zero_end = .;
        *(.bss.cop_shared)
    } > PATCH_UNCACHED_RAM

    ASSERT(SIZEOF(.shared) <= 0x800, "shared state overlaps Settings trace")
    .settings_trace 0x14760800 (NOLOAD) : {
        *(.settings_trace)
    } > PATCH_UNCACHED_RAM
    ASSERT(SIZEOF(.settings_trace) <= 0x800, "Settings trace exceeds reservation")

    .incident_shared 0x147b0000 (NOLOAD) : {
        *(.incident_shared)
    } > INCIDENT_RAM
    ASSERT(SIZEOF(.incident_shared) <= 0x1000, "incident shared overflow")

    .transition_trace 0x147c0000 (NOLOAD) : {
        *(.transition_trace)
    } > TRACE_RAM
    ASSERT(SIZEOF(.transition_trace) <= 0x10000, "transition trace exceeds reservation")

    .bss 0x10761000 (NOLOAD) : {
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
