#ifndef SNAPPY_NP_TIME_H
#define SNAPPY_NP_TIME_H
#include <stdint.h>
#include "snappy_xfade_guards.h"

typedef struct {
    uint32_t track, position, tick, fraction;
    uint8_t overlap_clock, playing;
    uint8_t play_generation, generation_valid; /* former padding: size stays 20 */
} snappy_np_time_t;

/* A repeated track has the same record pointer. Reset only when the queue's
 * playing generation advances between two copies of that record. A normal
 * A->B generation change must not reset B's already-running overlap clock. */
static inline void snappy_np_time_note_generation(snappy_np_time_t *s,
        uint32_t generation, int same_record) {
    uint8_t next = (uint8_t)generation;
    if (s->generation_valid && s->play_generation != next && same_record)
        s->track = 0u;
    s->play_generation = next;
    s->generation_valid = 1u;
}

/* The stock position is derived from queue retirement. During tail capture,
 * software-only slots retire without being played and that value can jump
 * in either direction. Keep a UI-only clock from the last good observation
 * until the displayed track changes. Never modify the audio position. */
static inline uint32_t snappy_np_time_step(snappy_np_time_t *s,
        uint32_t track, uint32_t duration, uint32_t stock, uint32_t tick,
        int playing, int overlap, int seeking) {
    uint32_t bounded = stock < duration ? stock : duration;
    if (!track || seeking || s->track != track) {
        s->track = seeking ? 0u : track;
        s->position = bounded;
        s->tick = tick;
        s->fraction = 0u;
        s->overlap_clock = 0u;
        s->playing = (uint8_t)playing;
        return bounded;
    }
    if (overlap)
        s->overlap_clock = 1u;
    if (s->overlap_clock) {
        uint32_t delta = tick - s->tick;
        if (s->playing) {
            uint32_t millis = xfade_guard_udiv32(delta, 1000u);
            uint32_t fraction = delta - millis * 1000u + s->fraction;
            if (fraction >= 1000u) { ++millis; fraction -= 1000u; }
            s->fraction = fraction;
            uint32_t room = duration > s->position ? duration - s->position : 0u;
            s->position = millis < room ? s->position + millis : duration;
        }
    } else {
        s->position = bounded;
    }
    if (s->position > duration)
        s->position = duration;
    s->tick = tick;
    s->playing = (uint8_t)playing;
    return s->position;
}
#endif
