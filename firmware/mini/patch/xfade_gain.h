/* WM8731 headphone registers 2/3: codes 48..127 = -73..+6 dB,
 * one dB per code; 0..47 mute. Q15 here is unsigned to represent unity.
 * Stock d56b8 bounds the adjustment to [-12,+12] (host emulation).
 * This consumes already converted stock adjustments, NOT raw SC words. */
#ifndef XFADE_GAIN_H
#define XFADE_GAIN_H
#include <stdint.h>
#include <assert.h>
#define XF_SC_MAX_BOOST 12
static const uint16_t xf_sc_attenuation_q15[25]={
    32768u,29205u,26029u,23198u,20675u,18427u,16423u,14637u,
    13045u,11627u,10362u,9235u,8231u,7336u,6538u,5827u,5193u,
    4629u,4125u,3677u,3277u,2920u,2603u,2320u,2068u
};
static inline uint16_t xf_sc_gain(int track, int headroom) {
    assert(track>=-12 && track<=headroom && headroom<=12 && headroom>=0);
    return xf_sc_attenuation_q15[headroom-track];
}
/* Signed round-to-nearest, ties away from zero. At <=unity rounded magnitude
 * cannot exceed input magnitude, so a saturation branch would hide a bug. */
static inline int16_t xf_sc_sample(int16_t sample, uint16_t gain) {
    assert(gain<=32768u);
    int32_t v=(int32_t)sample*(int32_t)gain;
    int32_t out=v<0?-((-v+16384)/32768):(v+16384)/32768;
    assert(out>=-32768 && out<=32767);
    return (int16_t)out;
}
static inline unsigned xf_stock_q2(unsigned volume, int adjustment) {
    assert(volume<=127u && adjustment>=-12 && adjustment<=12);
    if (!volume) return 0u; /* stock mode-2 zero special case */
    unsigned q=(unsigned)((int)(59u*volume/121u)+62+adjustment)&255u;
    return q<47u?47u:(q>127u?127u:q);
}
static inline unsigned xf_stock_q3(unsigned volume, int adjustment) {
    assert(volume<=127u && adjustment>=-12 && adjustment<=12);
    unsigned q=(unsigned)((int)((80u*volume)>>7)+47+adjustment)&255u;
    return q<47u?47u:(q>127u?127u:q);
}
/* Packed signed LE source fallback. PCM16 uses the exact same Q15 operation;
 * 8/24/32-bit sources retain their native width and round nearest once. */
static inline int xf_sc_packed(uint8_t *dst,const uint8_t *src,uint32_t bytes,
                               uint32_t bits,uint16_t gain) {
    if((bits!=8u && bits!=16u && bits!=24u && bits!=32u) || gain>32768u)return 0;
    uint32_t width=bits/8u;
    /* 3 has inverse 0xaaaaaaab modulo 2^32. Exactly its multiples
     * map into [0, UINT32_MAX/3]. Other widths are powers of two. */
    if(width==3u ? bytes*0xaaaaaaabu>UINT32_MAX/3u : (bytes&(width-1u)))return 0;
    for(uint32_t i=0;i<bytes;i+=width) {
        uint32_t raw=0;
        for(uint32_t k=0;k<width;k++)raw|=(uint32_t)src[i+k]<<(8u*k);
        int64_t sample=raw;
        if(raw&(1u<<(bits-1u)))sample-=(int64_t)1<<bits;
        int64_t v=sample*gain;
        v=v<0?-((-v+16384)/32768):(v+16384)/32768;
        assert(v>=sample || sample>=0);assert(v<=sample || sample<=0);
        uint32_t result=(uint32_t)v;
        for(uint32_t k=0;k<width;k++)dst[i+k]=(uint8_t)(result>>(8u*k));
    }
    return 1;
}
#endif
