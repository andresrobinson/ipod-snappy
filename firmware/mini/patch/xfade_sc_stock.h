/* Exact stock d56b8 quantization, exhaustively emulated for all uint16 words.
 * This converts logical SC without selecting a hardware output object. */
#ifndef XFADE_SC_STOCK_H
#define XFADE_SC_STOCK_H
#include <stdint.h>
static const uint16_t xf_sc_thresholds[24]={
    71u, 90u, 113u, 142u, 178u, 224u, 282u, 355u, 447u, 563u, 708u, 892u, 1123u, 1413u, 1779u, 2239u, 2819u, 3549u, 4467u, 5624u, 7080u, 8913u, 11221u, 14126u};
static inline int xf_sc_stock_adjust(uint16_t sc) {
    if(!sc || sc==65535u)return 0;
    int code=12;
    for(unsigned i=0;i<24u && sc>=xf_sc_thresholds[i];i++)code--;
    return code;
}
#endif
