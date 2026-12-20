#ifndef SNAPPY_DECLICK_H
#define SNAPPY_DECLICK_H
#include <stdint.h>

#define SNAPPY_DECLICK_FRAMES 64u /* 1.45 ms at 44.1 kHz; no added latency */

/* At a non-contiguous natural join, approach zero on A and leave zero on B.
 * Only the boundary's 64 stereo frames are touched; no sample is inserted or
 * removed. Consecutive album tracks and active crossfade mixes bypass this. */
static inline void snappy_declick(int16_t *pcm, uint32_t frames,
        uint32_t *fade_in_remaining, int fade_out, uint32_t frames_after) {
    uint32_t remaining = *fade_in_remaining;
    if (remaining > SNAPPY_DECLICK_FRAMES)
        remaining = 0u;
    uint32_t n = remaining < frames ? remaining : frames;
    for (uint32_t i = 0u; i < n; ++i) {
        int32_t gain = (int32_t)(SNAPPY_DECLICK_FRAMES - remaining + i);
        pcm[i*2u] = (int16_t)((int32_t)pcm[i*2u] * gain / 64);
        pcm[i*2u+1u] = (int16_t)((int32_t)pcm[i*2u+1u] * gain / 64);
    }
    *fade_in_remaining = remaining - n;
    if (fade_out && frames_after < SNAPPY_DECLICK_FRAMES) {
        uint32_t count = SNAPPY_DECLICK_FRAMES - frames_after;
        if (count > frames) count = frames;
        uint32_t first = frames - count;
        for (uint32_t i = first; i < frames; ++i) {
            int32_t gain = (int32_t)(frames_after + frames - i);
            pcm[i*2u] = (int16_t)((int32_t)pcm[i*2u] * gain / 64);
            pcm[i*2u+1u] = (int16_t)((int32_t)pcm[i*2u+1u] * gain / 64);
        }
    }
}
#endif
