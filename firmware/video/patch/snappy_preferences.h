#ifndef SNAPPY_PREFERENCES_H
#define SNAPPY_PREFERENCES_H

#include <stdint.h>

/* Bit 6 of the Snappy extension byte is reserved for the 0.8.2 migration.
 * Reset Preferences clears it along with the stored crossfade mode. */
#define SNAPPY_XFADE_MIGRATED 0x40u
static inline uint8_t snappy_crossfade_migrate(uint8_t value) {
    return (value & SNAPPY_XFADE_MIGRATED) ? value
        : (uint8_t)((value & ~0x30u) | 0x20u | SNAPPY_XFADE_MIGRATED);
}

#endif
