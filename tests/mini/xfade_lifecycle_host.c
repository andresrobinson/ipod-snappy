#include <assert.h>
#include <stdio.h>
#include "../../firmware/mini/patch/xfade_lifecycle.h"
#include "../../firmware/mini/patch/xfade_gain.h"

int main(void) {
    for (int s=-12;s<=12;s++) {
        uint16_t g=xf_sc_gain(s,12);
        for (int sample=-32768;sample<=32767;sample++) {
            int out=xf_sc_sample((int16_t)sample,g);
            assert(sample<0 ? (out>=sample && out<=0) : (out<=sample && out>=0));
            if(s==12) assert(out==sample);
        }
    }
    for(unsigned u=0;u<=127;u++) for(int s=-12;s<=12;s++) {
        unsigned q=xf_stock_q2(u,s); assert((u==0 && q==0) || (q>=47 && q<=127));
        q=xf_stock_q3(u,s); assert(q>=47 && q<=127);
    }
    assert(xf_stock_q2(110,12)==127); /* upper clamp is material too */
    assert(xf_stock_q2(1,12)==74);
    for(unsigned order=0;order<2;order++) {
        xf_lifecycle x; xf_life_prepare(&x,1,22,3);
        unsigned char p[]={1,2,3};
        assert(xf_life_hold(&x,1,XF_PSLP,p,sizeof(p),1)); p[0]=99;
        assert(!xf_life_replay(&x));
        assert(!xf_life_account(&x,1,23,3));
        assert(!xf_life_boundary(&x,2));
        if(order) assert(xf_life_boundary(&x,1));
        assert(xf_life_account(&x,1,22,3));
        assert(!xf_life_commit(&x,4));
        if(!order) {assert(!xf_life_commit(&x,3));assert(xf_life_boundary(&x,1));}
        assert(!xf_life_cancel(&x,1));
        assert(xf_life_commit(&x,3)); assert(!xf_life_commit(&x,3));
        assert(xf_life_account(&x,1,22,3)); assert(!xf_life_commit(&x,3));
        const xf_owned_event *e=xf_life_replay(&x); assert(e && e->bytes[0]==1);
        assert(!xf_life_replay(&x));
    }
    for(unsigned command=0;command<4;command++) { /* stop, skip, seek, pause */
        xf_lifecycle x; xf_life_prepare(&x,command+1,22,3);
        assert(xf_life_account(&x,command+1,22,3));
        assert(xf_life_cancel(&x,command+1));
        assert(!xf_life_boundary(&x,command+1));
        assert(!xf_life_commit(&x,3)); assert(!xf_life_replay(&x));
    }
    xf_lifecycle x; xf_life_prepare(&x,1,22,3);
    unsigned char p=4;
    for(unsigned i=0;i<XF_PRESENT_MESSAGES;i++)
        assert(xf_life_hold(&x,1,XF_WALP,&p,1,1));
    assert(!xf_life_hold(&x,1,XF_WALP,&p,1,1));
    assert(x.presentation_fallbacks==1);
    for(unsigned i=0;i<XF_PRESENT_MESSAGES;i++) assert(xf_life_replay(&x));
    assert(!xf_life_replay(&x));
    xf_life_prepare(&x,2,22,3);
    assert(!xf_life_hold(&x,2,XF_PSLP,&p,1,0));
    assert(x.immediate && x.presentation_fallbacks==1);
    puts("host gain/accounting/owned-message/cancellation contracts OK");
}
