/* Task 027 host candidate. NOT wired into firmware: clock switch unproven.
 * Caller pins native B [index-15,index+16], preserving packet history/halo.
 * Extend endpoints only at physical trimmed media edges. Stereo stride = 2.
 * Output index is absolute from trimmed B zero. Valid only for the 2 s fade.
 * On success after its last frame the next native cursor is exactly 2*B_rate;
 * caller MUST prove a clean DMA-boundary rate switch before native submission.
 * Keep the existing option (b) policy until that device gate passes. */
#ifndef XF_FADE_SRC_H
#define XF_FADE_SRC_H
#include "xfade_logic.h"
#include "xfade_fade_filter.h"
static inline int xf_fade_src(int16_t *pcm, const int16_t *window,
                              unsigned stride, uint64_t output,
                              uint32_t input_rate, uint32_t output_rate) {
    if (!xf_rate_valid(input_rate) || !xf_rate_valid(output_rate) ||
        input_rate==output_rate || output>=2u*output_rate ||
        (stride!=1 && stride!=2)) return 0;
    xf_coordinate c=xf_source(output,input_rate,output_rate);
    const int16_t *h=input_rate==44100?xf_fade_filter_44100[c.fraction/300u]:
                                      xf_fade_filter_48000[c.fraction/300u];
    /* Every phase sum(abs(h)) <= 65535: all partial sums <= 2147450880
     * for arbitrary PCM16, leaving room for symmetric rounding as well. */
    int32_t v=0;
    for(unsigned k=0;k<32;k++) v+=(int32_t)window[k*stride]*h[k];
    v=v>=0?(v+16384)/32768:-((-v+16384)/32768);
    if(v>32767) v=32767;
    if(v< -32768) v= -32768;
    *pcm=(int16_t)v;
    return 1;
}
#endif
