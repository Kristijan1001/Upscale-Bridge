#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
namespace jub {
class FrameBudget {
    std::atomic<double> fps_{0},medianMs_{0};
    std::atomic<bool> suspended_{false};
    std::array<double,3> samples_{};
    uint64_t submitted_{0},measured_{0};
public:
    void set_source_fps(double fps) noexcept {if(std::isfinite(fps)&&fps>0&&fps<=24000)fps_.store(fps);}
    double source_fps() const noexcept{return fps_.load();}
    double budget_ms() const noexcept{const auto fps=fps_.load();return fps>0?1000.0/fps:0;}
    double median_ms() const noexcept{return medianMs_.load();}
    bool suspended() const noexcept{return suspended_.load();}
    bool record(double ms){
        if(suspended_.load())return false;
        ++submitted_;if(submitted_<=2||!std::isfinite(ms)||ms<=0)return false;
        samples_[measured_%samples_.size()]=ms;++measured_;
        if(measured_<samples_.size())return false;
        auto ordered=samples_;std::sort(ordered.begin(),ordered.end());medianMs_.store(ordered[1]);
        const auto budget=budget_ms();return budget>0&&ordered[1]>budget&&!suspended_.exchange(true);
    }
};
}
