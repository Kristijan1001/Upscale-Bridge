#include "render_clock.hpp"
#include <cassert>
#include <cstdio>
#include <stdexcept>
int main() {
    jub::RenderClock us;
    assert(us.normalize(3'150'000,3'000'000)==3'150'000 && us.divisor()==1);
    assert(us.normalize(0,3'300'000)==3'300'000 && us.divisor()==1);
    assert(us.normalize(5'150'000,5'000'000)==5'150'000 && us.divisor()==1);
    jub::RenderClock ns;
    assert(ns.normalize(3'150'000'000,3'000'000)==3'150'000 && ns.divisor()==1000);
    assert(ns.normalize(0,4'000'000)==4'000'000 && ns.divisor()==1000);
    assert(ns.normalize(5'150'000'000,5'000'000)==5'150'000 && ns.divisor()==1000);
    // Actual failed-player sample: target was mistaken for 31 minutes ahead.
    jub::RenderClock captured;
    assert(captured.normalize(1'864'186'153,2'511'548)==1'864'186 && captured.divisor()==1000);
    assert(captured.normalize(3'365'674'897,3'534'327)==3'365'674);
    // A documented-clock sample remains unambiguous during normal startup.
    jub::RenderClock early;
    assert(early.normalize(1'150'000,1'000'000)==1'150'000 && early.divisor()==1);
    bool ambiguous=false,incompatible=false,changed=false;
    try {jub::RenderClock c;c.normalize(1000,1000);}catch(const std::runtime_error&){ambiguous=true;}
    try {jub::RenderClock c;c.normalize(1'000'000'000'000'000,3'000'000);}catch(const std::runtime_error&){incompatible=true;}
    try {us.normalize(5'150'000'000,5'000'000);}catch(const std::runtime_error&){changed=true;}
    assert(ambiguous&&incompatible&&changed);
    std::puts("PASS: microseconds, nanoseconds, captured runtime, redraw, seek, ambiguity, incompatible/changed units");
}
