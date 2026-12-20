#ifndef XFADE_MIX_H
#define XFADE_MIX_H
#include <stdint.h>
static inline uint32_t xf_mix_norm_mag(uint32_t m) {
    return (uint32_t)(((uint64_t)m * 4295098373ULL + (1ULL << 46)) >> 47);
}
static inline int16_t xf_mix_coeff(int16_t a,int16_t b,uint32_t ga,uint32_t gb,
                                  uint64_t *saturations) {
    int32_t v=(int32_t)a*(int32_t)ga+(int32_t)b*(int32_t)gb;
    {uint32_t mag=(uint32_t)(v<0?-v:v);
     int32_t r=(int32_t)xf_mix_norm_mag(mag);
     v=v<0?-r:r;}
    if(v>32767 || v< -32768) {
        if(*saturations!=UINT64_MAX) ++*saturations;
        v=v>32767?32767:-32768;
    }
    return (int16_t)v;
}
#endif
