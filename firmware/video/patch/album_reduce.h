#ifndef SNAPPY_ALBUM_REDUCE_H
#define SNAPPY_ALBUM_REDUCE_H
#include <stdint.h>

enum { COVER_SIDE = 54, COVER_PIXELS = COVER_SIDE * COVER_SIDE };

/* Exact box filter over the stored F1028 canvas, padding included.
 * On a 2700-unit axis each input spans 27, each output 50. A footprint
 * touches two or three samples. Keep full precision until the final round. */
typedef struct { unsigned first, last; } cover_span;
static inline cover_span cover_weights(unsigned i) {
    unsigned first = 27 - i * 50 % 27;
    return (cover_span){first, first < 23 ? 23 - first : 0};
}

static void __attribute__((noinline, optimize("O2"))) album_reduce(const uint16_t *src, uint16_t *dst) {
    for (unsigned y = 0; y < COVER_SIDE; ++y) {
        cover_span v = cover_weights(y);
        const uint16_t *line = src + (y * 50 / 27) * 100;
        for (unsigned x = 0; x < COVER_SIDE; ++x) {
            cover_span h = cover_weights(x);
            const uint16_t *p = line + x * 50 / 27;
            unsigned r = 0, g = 0, b = 0;
            for (unsigned j = 0; j < 2 + !!v.last; ++j) {
                unsigned wy = j == 0 ? v.first : j == 1 ? 50-v.first-v.last : v.last;
                /* Pack R and B 16 bits apart for the horizontal sum only.
                 * 31*50 fits in 16 bits. Never fetch a zero-weight edge. */
                unsigned rb = 0, green = 0;
                for (unsigned i = 0; i < 2 + !!h.last; ++i) {
                    unsigned wx = i == 0 ? h.first : i == 1 ? 50-h.first-h.last : h.last;
                    unsigned c = p[j*100+i];
                    rb += (((c & 0xf800) << 5) | (c & 31)) * wx;
                    green += ((c >> 5) & 63) * wx;
                }
                r += (rb >> 16) * wy;
                g += green * wy;
                b += (rb & 65535) * wy;
            }
            *dst++ = ((r+1250)/2500 << 11) | ((g+1250)/2500 << 5) | ((b+1250)/2500);
        }
    }
}
#endif
