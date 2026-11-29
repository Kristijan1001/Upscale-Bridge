#pragma once
#include <atomic>
#include <cstdint>
#include <stdexcept>

namespace jub {
/**
 * Public libmpv docs specify microseconds, but the pinned Android runtime
 * (v0.41.0-1049-g0b7ed670f) exposes its internal nanosecond vo_frame::pts here.
 * The API version did not change for this discrepancy. Infer only once from
 * bounded clock agreement; never recalibrate after seeks or redraws.
 */
class RenderClock {
    std::atomic<int> divisor_{0};
    static constexpr uint64_t window=2'000'000;
    static uint64_t distance(int64_t a,int64_t b) {
        return a>=b?uint64_t(a)-uint64_t(b):uint64_t(b)-uint64_t(a);
    }
public:
    int divisor() const noexcept {return divisor_.load();}
    int64_t normalize(int64_t raw,int64_t nowUs) {
        if(raw<=0) return nowUs;
        int divisor=divisor_.load();
        if(!divisor) {
            const auto usDistance=distance(raw,nowUs);
            const auto nsDistance=distance(raw/1000,nowUs);
            const bool usPlausible=usDistance<=window;
            const bool nsPlausible=nsDistance<=window;
            if(usPlausible&&!nsPlausible) divisor=1;
            else if(nsPlausible&&!usPlausible) divisor=1000;
            else if(usPlausible&&nsPlausible && usDistance+50'000<nsDistance/2)
                divisor=1; // Clear agreement with the documented clock.
            else throw std::runtime_error("MPV render timestamp has an ambiguous or incompatible clock");
            divisor_.store(divisor);
        }
        const int64_t result=raw/divisor;
        if(result>nowUs && uint64_t(result)-uint64_t(nowUs)>window)
            throw std::runtime_error("MPV render deadline is outside its verified clock window");
        return result;
    }
};
}
