#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "../../../../research/mpv-lsfg-vk/video/out/lsfg/lsfg_elapsed_clock.h"
#define T 1000000.0
static struct mp_lsfg_elapsed_step step(struct mp_lsfg_elapsed_clock *c,
    long long stamp, unsigned id, int n, int base)
{ return mp_lsfg_elapsed_update(c,true,stamp,T,7*T,id,n,base); }
int main(void)
{
 struct mp_lsfg_elapsed_clock c={0};
 struct mp_lsfg_elapsed_step r=step(&c,100000000,1,7,7);
 assert(r.rebased && r.remaining==6);
 r=step(&c,100250000,1,7,7);
 assert(r.valid && r.used_quanta==0 && r.remaining==7 && r.phase_delta==-1);
 r=step(&c,101000000,1,7,7);
 assert(r.used_quanta==1 && r.remaining==6 && r.phase_delta==0);
 r=step(&c,103000000,1,2,2);
 assert(r.used_quanta==2 && r.remaining==0 && r.phase_delta==0);
 r=step(&c,103100000,1,1,1);
 assert(r.used_quanta==0 && r.remaining==1 && r.phase_delta==0);
 r=step(&c,105000000,1,1,1);
 assert(r.used_quanta==1 && r.remaining==0 && fabs(c.credit_ns-1.5*T)<0.1*T);
 r=step(&c,106000000,2,7,7);
 assert(r.used_quanta==2 && r.elapsed_quanta==1 && r.remaining==5);
 // Existing A/V catch-up consumes carried debt rather than double-counting it.
 c.credit_ns=2.25*T;c.previous_ns=106000000;c.source_id=2;
 r=step(&c,107000000,3,5,7);
 assert(r.used_quanta==1 && c.credit_ns<0.5*T); // debt used once, not doubled
 r=step(&c,108000000,9,7,7);assert(r.rebased && fabs(c.credit_ns-0.5*T)<0.1);
 r=step(&c,107000000,9,7,7);assert(r.rebased && fabs(c.credit_ns-0.5*T)<0.1);
 r=step(&c,0,9,7,7);assert(r.rebased && c.previous_ns==0);
 step(&c,100000000,1,7,7);
 r=step(&c,200000000,1,7,7);assert(r.rebased && fabs(c.credit_ns-0.5*T)<0.1);
 r=mp_lsfg_elapsed_update(&c,false,201000000,T,7*T,1,7,7);
 assert(r.rebased && c.previous_ns==0);
 step(&c,100000000,1,7,7);
 r=mp_lsfg_elapsed_update(&c,true,101000000,2*T,7*T,1,7,7);
 assert(r.rebased);
 // Queue bursts must not consume a minimum of one physical slot per flip.
 mp_lsfg_elapsed_reset(&c);step(&c,100000000,1,7,7);
 int used=0;used+=step(&c,100200000,1,7,7).used_quanta;
 used+=step(&c,100400000,1,7,7).used_quanta;
 used+=step(&c,101000000,1,7,7).used_quanta;assert(used==1);
 // One second at165Hz with114completed flips must consume165time quanta.
 mp_lsfg_elapsed_reset(&c);
 long long origin=1000000000;double interval=1e9/165.0;
 mp_lsfg_elapsed_update(&c,true,origin,interval,1e9/24.0,1,1000,1000);
 int sum=0;for(int i=1;i<=114;i++) {
  r=mp_lsfg_elapsed_update(&c,true,origin+llround(i*1e9/114.0),interval,1e9/24.0,1,1000,1000);
  sum+=r.used_quanta;
 }
 assert(sum>=164 && sum<=165);
 // Preserve ordinary debt at real source boundaries:24fps content must not
 // become16.6fps merely because114presents share a165Hz display timeline.
 mp_lsfg_elapsed_reset(&c);
 int source=1,remaining=7;double error=0,period=1e9/24.0;
 mp_lsfg_elapsed_update(&c,true,origin,interval,period,source,remaining,remaining);
 int completed=0;
 for(int i=1;i<=114;i++) {
  r=mp_lsfg_elapsed_update(&c,true,origin+llround(i*1e9/114.0),interval,period,
      source,remaining,remaining);
  remaining=r.remaining;
  if(remaining==0) {
   completed++;source++;
   remaining=(int)llround((period+error)/interval);
   error+=period-remaining*interval;
  }
 }
 assert(completed>=23 && completed<=24);

 // Presents one refresh apart with +-3% timing noise must consume exactly one
 // quantum each. Credit starting on the boundary turned this into 0/2 pairs.
 mp_lsfg_elapsed_reset(&c);
 long long stamp=1000000000;
 mp_lsfg_elapsed_update(&c,true,stamp,T,1e9/24.0,1,1000,1000);
 for(int i=1;i<=200;i++) {
  stamp+=(long long)(T*(i%2 ? 0.97 : 1.03));
  r=mp_lsfg_elapsed_update(&c,true,stamp,T,1e9/24.0,1,1000,1000);
  assert(r.valid && r.used_quanta==1);
 }

 // Measured trace (General 4K + LSFG, 120 Hz): reported present spacing
 // alternates 0.86/1.14 refreshes while the interval estimate is 0.3% off.
 // Every present is one real refresh; drift must not park the leftover on a
 // boundary and turn the wobble into repeat/skip pairs.
 mp_lsfg_elapsed_reset(&c);
 stamp=1000000000;
 mp_lsfg_elapsed_update(&c,true,stamp,T,1e9/24.0,1,100000,100000);
 for(int i=1;i<=3000;i++) {
  stamp+=(long long)(T*1.003*(i%2 ? 0.86 : 1.14));
  r=mp_lsfg_elapsed_update(&c,true,stamp,T,1e9/24.0,1,100000,100000);
  assert(r.valid && r.used_quanta==1);
 }
 // A real missed refresh inside that wobble still consumes two quanta.
 stamp+=(long long)(2*T);
 r=mp_lsfg_elapsed_update(&c,true,stamp,T,1e9/24.0,1,100000,100000);
 assert(r.valid && r.used_quanta==2);
 puts("LSFG elapsed-clock units passed: zero-quanta bursts, final slots, fractional/boundary debt, A/V catch-up, reset/stall,165Hz/114flips, +-3% present jitter, +-14% wobble with 0.3% interval drift.");
}
