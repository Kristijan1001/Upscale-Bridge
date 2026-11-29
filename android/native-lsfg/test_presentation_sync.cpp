#include "presentation_sync.hpp"
#include <cassert>
#include <cmath>
#include <iostream>
namespace {
bool near(double a,double b){return std::abs(a-b)<1e-9;}
}
int main(){
    jub::PresentationSync sync;
    auto unknown=sync.plan(true,0.125);
    assert(!unknown.canGenerate&&unknown.latencyUs==0&&near(unknown.effectiveAudioDelay,0.125));
    sync.begin_file();sync.file_loaded();sync.set_fps(24);sync.set_speed(1);
    auto first=sync.plan(true,0.125);
    assert(first.periodUs==41667&&first.latencyUs==43667&&first.canGenerate);
    assert(near(first.effectiveAudioDelay,0.168667));sync.applied(first);
    auto stable=sync.plan(true,first.effectiveAudioDelay);
    assert(near(stable.effectiveAudioDelay,first.effectiveAudioDelay));
    assert(jub::original_due(1'000'000,first)==1'043'667);
    assert(jub::generated_due(1'000'000,1'041'667,1,2,first)==1'064'500);
    sync.set_fps(24.1);auto jitter=sync.plan(true,stable.effectiveAudioDelay);
    assert(jitter.revision==stable.revision&&jitter.sourceFps==24);
    sync.seek();auto sought=sync.plan(true,stable.effectiveAudioDelay);
    assert(sought.revision>stable.revision&&sought.latencyUs==stable.latencyUs);
    sync.set_paused(true);auto paused=sync.plan(true,stable.effectiveAudioDelay);
    assert(!paused.canGenerate&&paused.latencyUs==first.latencyUs);
    assert(jub::original_due(1'000'000,paused)==0);
    sync.set_paused(false);sync.set_speed(2);auto fast=sync.plan(true,stable.effectiveAudioDelay);
    assert(fast.periodUs==20834&&fast.latencyUs==22834);
    assert(near(fast.audioDelta,0.045668));assert(near(fast.effectiveAudioDelay,0.170668));sync.applied(fast);
    // A manual change of the total offset is preserved as total minus our delta.
    auto manual=sync.plan(true,0.245668);assert(near(manual.effectiveAudioDelay,0.245668));
    sync.set_speed(1);auto slower=sync.plan(true,manual.effectiveAudioDelay);
    assert(near(slower.effectiveAudioDelay,0.243667));sync.applied(slower);
    auto off=sync.plan(false,slower.effectiveAudioDelay);
    assert(off.latencyUs==0&&!off.canGenerate&&near(off.effectiveAudioDelay,0.2));sync.applied(off);
    auto on=sync.plan(true,off.effectiveAudioDelay);sync.applied(on);
    sync.end_file();auto ended=sync.plan(true,on.effectiveAudioDelay);
    assert(!ended.active&&ended.latencyUs==0&&near(ended.effectiveAudioDelay,0.2));sync.applied(ended);
    sync.begin_file();sync.file_loaded();auto nextUnknown=sync.plan(true,ended.effectiveAudioDelay);
    assert(!nextUnknown.canGenerate&&nextUnknown.latencyUs==0);
    sync.set_fps(60);auto next=sync.plan(true,nextUnknown.effectiveAudioDelay);
    assert(next.periodUs==16667&&next.latencyUs==18667&&next.canGenerate);
    sync.set_fps(NAN);auto missing=sync.plan(true,nextUnknown.effectiveAudioDelay);
    assert(missing.latencyUs==0&&!missing.canGenerate);
    jub::PresentationSync newHandle;auto clean=newHandle.plan(false,0.37);
    assert(near(clean.effectiveAudioDelay,0.37)&&newHandle.applied_delta()==0);
    std::cout<<"Presentation lookahead/sync tests passed\n";
}