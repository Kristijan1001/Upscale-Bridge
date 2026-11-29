#include <jni.h>
#include <mpv/client.h>
#include <android/native_window_jni.h>
#include <atomic>
#include <cmath>
#include "../../../../native-lsfg/presentation_sync.hpp"
#include <dlfcn.h>
#include <mutex>
#include <string>
#include "jni_utils.h"
#include "log.h"
#include "globals.h"
extern "C" {
    jni_func(void,attachSurface,jobject surface_);
    jni_func(void,detachSurface);
    jni_func(jstring,configureLocalLsfg,jint mode,jstring path);
    jni_func(void,setLocalLsfgSurfaceSize,jint width,jint height);
    jni_func(jstring,localLsfgStatus);
}
namespace {
jobject surface;std::atomic<int> localMode(0);void* sidecar;
const char* (*configureBackend)(mpv_handle*,int,const char*);
const char* (*attachBackend)(ANativeWindow*);void (*resizeBackend)(int,int);void (*resetBackend)();
void (*sourceFpsBackend)(double);void (*timingBackend)(double,double,int64_t,double,double,int,int,uint64_t);
void (*detachBackend)();void (*shutdownBackend)();const char* (*statusBackend)();
std::string bridgeError;std::mutex errorMutex;
std::atomic<bool> syncDirty{true};jub::PresentationSync presentationSync;double lastKnownAudioDelay{};
constexpr uint64_t syncFps=0x4a55425346505301ULL,syncContainerFps=0x4a55425346505302ULL;
constexpr uint64_t syncSpeed=0x4a55425353504401ULL,syncPause=0x4a55425350415501ULL,syncAudio=0x4a55425341554401ULL;
void setError(const char* value){std::lock_guard lock(errorMutex);bridgeError=value?value:"";}
std::string getError(){std::lock_guard lock(errorMutex);return bridgeError;}
std::string jsonQuote(const std::string& text){std::string out="\"";for(unsigned char c:text){if(c=='\"'||c=='\\')out+='\\';if(c>=32)out+=char(c);}return out+'\"';}
bool loadBackend(){
    if(sidecar&&configureBackend&&attachBackend&&resizeBackend&&resetBackend&&detachBackend&&shutdownBackend&&statusBackend&&sourceFpsBackend&&timingBackend)return true;
    if(!sidecar)sidecar=dlopen("libjub_local_lsfg.so",RTLD_NOW|RTLD_LOCAL);
    if(!sidecar){const char* problem=dlerror();setError(problem?problem:"Local LSFG runtime is missing");return false;}
    sourceFpsBackend=reinterpret_cast<decltype(sourceFpsBackend)>(dlsym(sidecar,"jub_local_set_source_fps"));
    timingBackend=reinterpret_cast<decltype(timingBackend)>(dlsym(sidecar,"jub_local_set_presentation_timing"));
    configureBackend=reinterpret_cast<decltype(configureBackend)>(dlsym(sidecar,"jub_local_configure"));
    attachBackend=reinterpret_cast<decltype(attachBackend)>(dlsym(sidecar,"jub_local_attach"));
    resizeBackend=reinterpret_cast<decltype(resizeBackend)>(dlsym(sidecar,"jub_local_resize"));
    resetBackend=reinterpret_cast<decltype(resetBackend)>(dlsym(sidecar,"jub_local_reset"));
    detachBackend=reinterpret_cast<decltype(detachBackend)>(dlsym(sidecar,"jub_local_detach"));
    shutdownBackend=reinterpret_cast<decltype(shutdownBackend)>(dlsym(sidecar,"jub_local_shutdown"));
    statusBackend=reinterpret_cast<decltype(statusBackend)>(dlsym(sidecar,"jub_local_status"));
    if(!configureBackend||!attachBackend||!resizeBackend||!resetBackend||!detachBackend||!shutdownBackend||!statusBackend||!sourceFpsBackend||!timingBackend){setError("Local LSFG native interface is incomplete");return false;}return true;
}
void requestSync(){syncDirty=true;if(g_mpv)mpv_wakeup(g_mpv);}
void updatePresentationTiming(bool refreshMetadata){
    // This function is called only on MPV's event thread. Never hold the
    // renderer/sidecar mutex while making synchronous calls into MPV's core.
    if(!g_mpv)return;
    if(localMode.load()<=1&&presentationSync.applied_delta()==0){
        auto inactive=presentationSync.plan(false,lastKnownAudioDelay);
        if(timingBackend)timingBackend(inactive.sourceFps,inactive.speed,0,0,
            inactive.effectiveAudioDelay,0,inactive.paused?1:0,inactive.revision);
        return;
    }
    if(refreshMetadata){
        double fps{},speed{};int paused{};
        if(mpv_get_property(g_mpv,"estimated-vf-fps",MPV_FORMAT_DOUBLE,&fps)<0||!jub::PresentationSync::valid_fps(fps))
            if(mpv_get_property(g_mpv,"container-fps",MPV_FORMAT_DOUBLE,&fps)<0)fps=0;
        presentationSync.set_fps(fps);
        if(mpv_get_property(g_mpv,"speed",MPV_FORMAT_DOUBLE,&speed)>=0)presentationSync.set_speed(speed);
        if(mpv_get_property(g_mpv,"pause",MPV_FORMAT_FLAG,&paused)>=0)presentationSync.set_paused(paused!=0);
    }
    double currentDelay{};
    if(mpv_get_property(g_mpv,"audio-delay",MPV_FORMAT_DOUBLE,&currentDelay)<0||!std::isfinite(currentDelay)){
        if(localMode.load()>1&&presentationSync.plan(true,lastKnownAudioDelay).active)setError("Cannot read MPV audio synchronization for tablet lookahead");return;
    }
    auto plan=presentationSync.plan(localMode.load()>1,currentDelay);
    if(std::abs(plan.effectiveAudioDelay-currentDelay)>0.000000001){
        double desiredDelay=plan.effectiveAudioDelay;
        const int changed=mpv_set_property(g_mpv,"audio-delay",MPV_FORMAT_DOUBLE,&desiredDelay);
        if(changed<0){if(localMode.load()>1&&plan.active)setError("Cannot apply MPV audio synchronization for tablet lookahead");return;}
    }
    presentationSync.applied(plan);lastKnownAudioDelay=plan.effectiveAudioDelay;
    if(timingBackend)timingBackend(plan.sourceFps,plan.speed,plan.latencyUs,plan.audioDelta,
        plan.effectiveAudioDelay,plan.active?1:0,plan.paused?1:0,plan.revision);
}
}
void jubLocalLsfgShutdown(){localMode.store(0);if(shutdownBackend)shutdownBackend();setError(nullptr);requestSync();}
void jubLocalLsfgReset(){if(localMode.load()>1&&resetBackend)resetBackend();}
jni_func(jstring,configureLocalLsfg,jint mode,jstring path){
    jubLocalLsfgShutdown();
    if(mode<0||mode>4||!g_mpv){setError("Invalid local LSFG configuration");return env->NewStringUTF(getError().c_str());}
    if(mode<=1)return nullptr;
    if(!loadBackend())return env->NewStringUTF(getError().c_str());
    const char* chars=path?env->GetStringUTFChars(path,nullptr):nullptr;
    const char* problem=configureBackend(g_mpv,mode,chars?chars:"");if(problem)setError(problem);
    if(chars)env->ReleaseStringUTFChars(path,chars);
    const auto error=getError();if(!error.empty())return env->NewStringUTF(error.c_str());localMode.store(mode);requestSync();return nullptr;
}
jni_func(void,setLocalLsfgSurfaceSize,jint width,jint height){if(localMode.load()>1&&resizeBackend)resizeBackend(width,height);}
jni_func(jstring,localLsfgStatus){
    const auto error=getError();if(!error.empty()){auto json=std::string("{\"mode\":0,\"active\":false,\"error\":")+jsonQuote(error)+"}";return env->NewStringUTF(json.c_str());}
    return env->NewStringUTF(statusBackend?statusBackend():"{\"mode\":0,\"active\":false,\"error\":null}");
}
jni_func(void,attachSurface,jobject surface_){
    CHECK_MPV_INIT();surface=env->NewGlobalRef(surface_);if(!surface)die("invalid surface provided");
    if(localMode.load()>1){ANativeWindow* window=ANativeWindow_fromSurface(env,surface_);if(!window){setError("Cannot attach local LSFG video surface");return;}const char* problem=attachBackend(window);if(problem)setError(problem);ANativeWindow_release(window);return;}
    int64_t wid=reinterpret_cast<intptr_t>(surface);int result=mpv_set_option(g_mpv,"wid",MPV_FORMAT_INT64,&wid);if(result<0)ALOGE("mpv_set_option(wid) returned error %s",mpv_error_string(result));
}
jni_func(void,detachSurface){
    CHECK_MPV_INIT();if(localMode.load()>1&&detachBackend)detachBackend();else{int64_t wid=0;int result=mpv_set_option(g_mpv,"wid",MPV_FORMAT_INT64,&wid);if(result<0)ALOGE("mpv_set_option(wid) returned error %s",mpv_error_string(result));}
    if(surface)env->DeleteGlobalRef(surface);surface=nullptr;
}
void jubLocalLsfgSetSourceFps(double fps){if(localMode.load()>1&&sourceFpsBackend)sourceFpsBackend(fps);}

void jubLocalLsfgObserveTiming(){
    // A new MPV handle has its own audio-delay baseline, even if an old core
    // was already closing when its final restoration could no longer run.
    presentationSync=jub::PresentationSync{};lastKnownAudioDelay=0;syncDirty=true;
    mpv_observe_property(g_mpv,syncFps,"estimated-vf-fps",MPV_FORMAT_DOUBLE);
    mpv_observe_property(g_mpv,syncContainerFps,"container-fps",MPV_FORMAT_DOUBLE);
    mpv_observe_property(g_mpv,syncSpeed,"speed",MPV_FORMAT_DOUBLE);
    mpv_observe_property(g_mpv,syncPause,"pause",MPV_FORMAT_FLAG);
    mpv_observe_property(g_mpv,syncAudio,"audio-delay",MPV_FORMAT_DOUBLE);
}
bool jubLocalLsfgProcessEvent(const mpv_event* event){
    bool refresh=false,consumed=false;
    switch(event->event_id){
    case MPV_EVENT_START_FILE:presentationSync.begin_file();syncDirty=true;break;
    case MPV_EVENT_END_FILE:presentationSync.end_file();syncDirty=true;break;
    case MPV_EVENT_FILE_LOADED:presentationSync.file_loaded();refresh=true;syncDirty=true;break;
    case MPV_EVENT_SEEK:
    case MPV_EVENT_VIDEO_RECONFIG:
    case MPV_EVENT_PLAYBACK_RESTART:presentationSync.seek();refresh=true;syncDirty=true;break;
    case MPV_EVENT_PROPERTY_CHANGE:
        if(event->reply_userdata==syncFps||event->reply_userdata==syncContainerFps||event->reply_userdata==syncSpeed||
           event->reply_userdata==syncPause||event->reply_userdata==syncAudio){
            // Read current values instead of trusting a property event queued
            // before one of our own offset changes or a rapid user adjustment.
            refresh=true;syncDirty=true;consumed=true;
        }
        break;
    default:break;
    }
    if(syncDirty.exchange(false))updatePresentationTiming(refresh||localMode.load()>1);
    return consumed;
}
void jubLocalLsfgRestoreTimingOnEventThread(){
    presentationSync.end_file();updatePresentationTiming(false);
}