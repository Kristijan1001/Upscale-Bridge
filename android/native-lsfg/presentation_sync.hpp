#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>

namespace jub {
struct PresentationPlan {
    double sourceFps{},speed{1},audioDelta{},effectiveAudioDelay{};
    int64_t periodUs{},latencyUs{};
    uint64_t revision{};
    bool active{},paused{},canGenerate{};
};

// Pure timeline/offset bookkeeping. Only the MPV event thread applies plans;
// the renderer receives copies and never reads or changes MPV properties.
class PresentationSync {
    double fps_{},speed_{1},appliedDelta_{};
    bool loaded_{},paused_{};
    uint64_t revision_{};
public:
    static constexpr int64_t fenceMarginUs=2'000;
    static bool valid_fps(double value){return std::isfinite(value)&&value>0&&value<=240;}
    static bool valid_speed(double value){return std::isfinite(value)&&value>0&&value<=100;}
    void begin_file(){loaded_=false;fps_=0;paused_=false;++revision_;}
    void end_file(){loaded_=false;fps_=0;paused_=false;++revision_;}
    void file_loaded(){loaded_=true;++revision_;}
    void seek(){++revision_;}
    void set_fps(double fps){
        if(!valid_fps(fps))fps=0;
        // Estimated filter FPS can wobble with coarse container timestamps.
        // Retain the last measured value inside a one-percent deadband.
        if(std::abs(fps-fps_)<=std::max(0.001,std::abs(fps_)*0.01))return;
        fps_=fps;++revision_;
    }
    void set_speed(double speed){
        if(!valid_speed(speed))return;
        if(std::abs(speed-speed_)<0.000001)return;
        speed_=speed;++revision_;
    }
    void set_paused(bool paused){if(paused_!=paused){paused_=paused;++revision_;}}
    double applied_delta() const{return appliedDelta_;}
    PresentationPlan plan(bool enabled,double currentAudioDelay) const {
        PresentationPlan result{};result.sourceFps=fps_;result.speed=speed_;
        result.active=enabled&&loaded_;result.paused=paused_;result.revision=revision_;
        if(result.active&&valid_fps(fps_)){
            result.periodUs=int64_t(std::ceil(1'000'000.0/(fps_*speed_)));
            result.latencyUs=result.periodUs+fenceMarginUs;
            // MPV's audio-delay is measured in source-PTS seconds. Convert
            // the fixed wall-clock video delay back through playback speed.
            result.audioDelta=double(result.latencyUs)*speed_/1'000'000.0;
        }
        result.effectiveAudioDelay=currentAudioDelay-appliedDelta_+result.audioDelta;
        result.canGenerate=result.active&&!paused_&&result.latencyUs>0;
        return result;
    }
    void applied(const PresentationPlan& plan){appliedDelta_=plan.audioDelta;}
};
inline int64_t original_due(int64_t target,const PresentationPlan& plan){
    return plan.paused?0:target+plan.latencyUs;
}
inline int64_t generated_due(int64_t previous,int64_t current,int phase,int multiplier,const PresentationPlan& plan){
    return previous+plan.latencyUs+(current-previous)*phase/multiplier;
}
}