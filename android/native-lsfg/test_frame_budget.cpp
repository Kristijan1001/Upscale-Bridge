#include "frame_budget.hpp"
#include <cassert>
#include <cstdio>
#include <limits>
int main(){
 jub::FrameBudget slow; slow.set_source_fps(24);
 for(int i=0;i<4;i++)assert(!slow.record(175));
 assert(slow.record(175)&&slow.suspended());
 assert(!slow.record(1)&&slow.suspended());
 jub::FrameBudget fast;fast.set_source_fps(60);
 for(int i=0;i<12;i++)assert(!fast.record(10));
 assert(!fast.suspended());
 jub::FrameBudget unknown;
 for(int i=0;i<6;i++)assert(!unknown.record(175));
 assert(!unknown.suspended());unknown.set_source_fps(24);
 assert(unknown.record(175));
 jub::FrameBudget spike;spike.set_source_fps(24);
 assert(!spike.record(500));assert(!spike.record(500));
 assert(!spike.record(10));assert(!spike.record(180));assert(!spike.record(10));
 assert(!spike.suspended());
 jub::FrameBudget invalid;invalid.set_source_fps(-1);invalid.set_source_fps(0);invalid.set_source_fps(100000);
 assert(invalid.budget_ms()==0);invalid.set_source_fps(24);
 assert(!invalid.record(std::numeric_limits<double>::infinity()));
 assert(!invalid.record(-1));assert(!invalid.record(0));
 assert(!invalid.suspended());
 std::puts("PASS: cold setup ignored; median over-budget suspends; fast workload continues; unknown FPS waits; isolated spike ignored; invalid values rejected; suspension persists");
}