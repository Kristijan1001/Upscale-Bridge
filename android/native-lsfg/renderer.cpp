#include "framegen.hpp"
#include "frame_budget.hpp"
#include "render_clock.hpp"
#include "presentation_sync.hpp"
#include <android/native_window.h>
#include <android/log.h>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#include <GLES2/gl2ext.h>
#include <mpv/client.h>
#include <mpv/render.h>
#include <mpv/render_gl.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <dlfcn.h>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>
namespace {
using Clock=std::chrono::steady_clock;
constexpr const char* TAG="jub-local-lsfg";
void require(bool ok,const char* message){if(!ok) throw std::runtime_error(message);}
void* gl_proc(void*,const char* name) {
    auto address=reinterpret_cast<void*>(eglGetProcAddress(name));
    return address?address:dlsym(RTLD_DEFAULT,name);
}
std::string quote(const std::string& value) {
    std::string result="\"";
    for(unsigned char c:value) {
        if(c=='\"'||c=='\\'){result+='\\';result+=char(c);}
        else if(c>=32) result+=char(c);
    }
    return result+'\"';
}
GLuint compile(GLenum type,const char* source) {
    GLuint shader=glCreateShader(type);glShaderSource(shader,1,&source,nullptr);glCompileShader(shader);
    GLint ok{};glGetShaderiv(shader,GL_COMPILE_STATUS,&ok);
    if(!ok){char log[1024]{};glGetShaderInfoLog(shader,sizeof(log),nullptr,log);glDeleteShader(shader);throw std::runtime_error(std::string("Local presenter shader: ")+log);}
    return shader;
}
GLuint blit_program() {
    const char* vertex="#version 300 es\nout vec2 uv;void main(){vec2 p=vec2(float((gl_VertexID&1)*2-1),float((gl_VertexID>>1)*2-1));uv=p*.5+.5;gl_Position=vec4(p,0.,1.);}";
    const char* fragment="#version 300 es\nprecision highp float;in vec2 uv;uniform sampler2D image;layout(location=0)out vec4 pixel;void main(){pixel=texture(image,uv);}";
    GLuint vs=compile(GL_VERTEX_SHADER,vertex),fs=compile(GL_FRAGMENT_SHADER,fragment),program=glCreateProgram();
    glAttachShader(program,vs);glAttachShader(program,fs);glLinkProgram(program);glDeleteShader(vs);glDeleteShader(fs);
    GLint ok{};glGetProgramiv(program,GL_LINK_STATUS,&ok);require(ok,"Cannot link local presenter shader");
    glUseProgram(program);glUniform1i(glGetUniformLocation(program,"image"),0);return program;
}
struct Texture {
    AHardwareBuffer* buffer{};EGLImageKHR image{EGL_NO_IMAGE_KHR};
    GLuint texture{},fbo{};GLsync consumed{};bool busy{};int width{},height{};
};
struct Frame {Texture* texture{};int64_t due{};bool original{};uint64_t epoch{};GLsync ready{};};
class Renderer {
    mpv_handle* mpv;ANativeWindow* window;std::string dllPath;int multiplier;
    std::atomic<bool> stopping{false},dirty{true},resetRequested{false};
    std::atomic<int> wantedWidth{},wantedHeight{};
    std::thread worker,presenter;std::mutex mutex;std::condition_variable wake;
    std::deque<Frame> queue;bool presenting{},resizing{},presentationReady{};
    uint64_t epoch{},reportedSwaps{};
    std::atomic<uint64_t> originalSwaps{0},realFrames{0},generatedFrames{0},generatedSwaps{0},skippedFrames{0};
    std::atomic<uint64_t> resetRequests{0},resetApplications{0},queuedOriginals{0},queuedGenerated{0},cancelledQueueFrames{0};
    std::atomic<uint64_t> swapStarted{0},swapReturned{0};
    std::atomic<int64_t> lastTargetTime{0},rawTargetTime{0};
    std::atomic<int64_t> generationBeginUs{0},generationDoneUs{0},generationTargetLeadUs{0};
    std::atomic<int64_t> firstGeneratedDueUs{0},firstGeneratedSlackUs{0},lastPresentedLatenessUs{0};
    jub::RenderClock targetClock;
    std::atomic<int> outputWidth{},outputHeight{},windowBits{};
    std::atomic<double> gpuMillis{};std::atomic<bool> ready{false};std::string error;
    EGLDisplay display{EGL_NO_DISPLAY};EGLConfig config{};
    EGLContext context{EGL_NO_CONTEXT};EGLSurface pbuffer{EGL_NO_SURFACE};
    mpv_render_context* render{};
    PFNEGLCREATEIMAGEKHRPROC createImage{};PFNEGLDESTROYIMAGEKHRPROC destroyImage{};
    PFNEGLGETNATIVECLIENTBUFFERANDROIDPROC nativeBuffer{};PFNGLEGLIMAGETARGETTEXTURE2DOESPROC imageTexture{};
    std::vector<std::unique_ptr<Texture>> pool;Texture inputs[2];
    std::vector<std::unique_ptr<Texture>> outputs;std::unique_ptr<jub::FrameGenerator> generator;
    jub::FrameBudget frameBudget;
    jub::PresentationPlan wantedTiming{},activeTiming{};bool generatorNeedsReset{};
    int width{},height{},nextSlot{};int64_t previousTime{};bool previousValid{};uint64_t pairCount{};
    static void update(void* value){auto* self=static_cast<Renderer*>(value);self->dirty=true;self->wake.notify_all();}
    void fail(const std::string& message) {
        {std::lock_guard lock(mutex);if(error.empty())error=message;}
        __android_log_print(ANDROID_LOG_ERROR,TAG,"%s",message.c_str());stopping=true;wake.notify_all();
    }
    void create_texture(Texture& target,int w,int h) {
        target.width=w;target.height=h;
        AHardwareBuffer_Desc desc{};desc.width=w;desc.height=h;desc.layers=1;
        desc.format=AHARDWAREBUFFER_FORMAT_R16G16B16A16_FLOAT;
        desc.usage=AHARDWAREBUFFER_USAGE_GPU_COLOR_OUTPUT|AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE;
        require(AHardwareBuffer_allocate(&desc,&target.buffer)==0,"GPU RGBA16F buffer allocation failed");
        EGLClientBuffer client=nativeBuffer(target.buffer);require(client,"Cannot expose GPU buffer to EGL");
        const EGLint attrs[]={EGL_IMAGE_PRESERVED_KHR,EGL_TRUE,EGL_NONE};
        target.image=createImage(display,EGL_NO_CONTEXT,EGL_NATIVE_BUFFER_ANDROID,client,attrs);
        require(target.image!=EGL_NO_IMAGE_KHR,"Cannot create RGBA16F EGLImage");
        glGenTextures(1,&target.texture);glBindTexture(GL_TEXTURE_2D,target.texture);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR);glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_CLAMP_TO_EDGE);glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_CLAMP_TO_EDGE);
        imageTexture(GL_TEXTURE_2D,target.image);
        glGenFramebuffers(1,&target.fbo);glBindFramebuffer(GL_FRAMEBUFFER,target.fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER,GL_COLOR_ATTACHMENT0,GL_TEXTURE_2D,target.texture,0);
        require(glCheckFramebufferStatus(GL_FRAMEBUFFER)==GL_FRAMEBUFFER_COMPLETE,"RGBA16F framebuffer is not renderable");
    }
    void destroy_texture(Texture& target) {
        if(target.consumed)glDeleteSync(target.consumed);
        if(target.fbo)glDeleteFramebuffers(1,&target.fbo);
        if(target.texture)glDeleteTextures(1,&target.texture);
        if(target.image!=EGL_NO_IMAGE_KHR)destroyImage(display,target.image);
        if(target.buffer)AHardwareBuffer_release(target.buffer);target=Texture{};
    }
    void clear_queue_locked(){for(auto& frame:queue){if(frame.ready)glDeleteSync(frame.ready);frame.texture->busy=false;++cancelledQueueFrames;}queue.clear();}
    void release_targets() {
        {std::lock_guard lock(mutex);clear_queue_locked();}
        // The presenter releases pool ownership after submitting its draw. Wait
        // for those GPU reads before destroying their EGL/AHB storage on resize.
        for(auto& target:pool)if(target->consumed){glWaitSync(target->consumed,0,GL_TIMEOUT_IGNORED);glDeleteSync(target->consumed);target->consumed=nullptr;}
        glFinish();
        generator.reset();for(auto& target:inputs)destroy_texture(target);
        for(auto& target:outputs)destroy_texture(*target);outputs.clear();
        for(auto& target:pool)destroy_texture(*target);pool.clear();
    }
    void rebuild(int w,int h) {
        {std::unique_lock lock(mutex);resizing=true;++epoch;clear_queue_locked();wake.notify_all();wake.wait(lock,[&]{return !presenting||stopping.load();});}
        glFinish();release_targets();width=w;height=h;
        for(auto& target:inputs)create_texture(target,w,h);
        std::vector<AHardwareBuffer*> buffers;
        for(int i=1;i<multiplier;i++){auto target=std::make_unique<Texture>();create_texture(*target,w,h);buffers.push_back(target->buffer);outputs.push_back(std::move(target));}
        for(int i=0;i<2*multiplier+3;i++){auto target=std::make_unique<Texture>();create_texture(*target,w,h);pool.push_back(std::move(target));}
        if(!frameBudget.suspended())generator=std::make_unique<jub::FrameGenerator>(dllPath,w,h,multiplier,inputs[0].buffer,inputs[1].buffer,buffers);
        previousValid=false;nextSlot=0;previousTime=0;pairCount=0;generatorNeedsReset=false;outputWidth=w;outputHeight=h;
        {std::lock_guard lock(mutex);resizing=false;}wake.notify_all();
    }
    void copy(Texture& source,Texture& target) {
        glBindFramebuffer(GL_READ_FRAMEBUFFER,source.fbo);glBindFramebuffer(GL_DRAW_FRAMEBUFFER,target.fbo);glDisable(GL_SCISSOR_TEST);
        glBlitFramebuffer(0,0,width,height,0,0,width,height,GL_COLOR_BUFFER_BIT,GL_NEAREST);
        require(glGetError()==GL_NO_ERROR,"Local GPU framebuffer copy failed");
    }
    void submit_generation() {
        if(!generator||frameBudget.suspended())return;
        const int64_t submitted=mpv_get_time_us(mpv);generationBeginUs=submitted;
        generationTargetLeadUs=lastTargetTime.load()-submitted;
        const auto began=Clock::now();generator->submit();generationDoneUs=mpv_get_time_us(mpv);
        const double ms=std::chrono::duration<double,std::milli>(Clock::now()-began).count();gpuMillis=ms;
        if(frameBudget.record(ms)) {
            __android_log_print(ANDROID_LOG_WARN,TAG,"Full-quality LSFG suspended: %.3f ms/pair exceeds %.3f ms source budget",frameBudget.median_ms(),frameBudget.budget_ms());
            generator.reset();
        }
    }
    // Swap feedback is optional in libmpv. Using it even once makes the VO wait
    // for subsequent physical swaps and prevents the next source from arriving
    // during our one-frame presentation lookahead. Never enable that contract.
    void report_swaps(){reportedSwaps=originalSwaps.load();}
    Texture* acquire_target() {
        std::unique_lock lock(mutex);
        while(!stopping.load()&&!resetRequested.load()) {
            for(auto& target:pool)if(!target->busy){
                target->busy=true;Texture* available=target.get();GLsync consumed=target->consumed;target->consumed=nullptr;
                lock.unlock();
                // Order the next write after the presenter's last texture read,
                // without stalling either CPU thread or unrelated GPU work.
                if(consumed){glWaitSync(consumed,0,GL_TIMEOUT_IGNORED);glDeleteSync(consumed);}
                return available;
            }
            wake.wait_for(lock,std::chrono::milliseconds(4));lock.unlock();report_swaps();lock.lock();
        }
        return nullptr;
    }
    void enqueue(Texture& texture,int64_t due,bool original,uint64_t generation,bool replaceOriginal=false) {
        Texture* snapshot=acquire_target();if(!snapshot)return;copy(texture,*snapshot);
        GLsync readyFence=glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE,0);require(readyFence,"Cannot fence presentation snapshot");glFlush();
        std::lock_guard lock(mutex);
        if(stopping.load()||resetRequested.load()||generation!=epoch){glDeleteSync(readyFence);snapshot->busy=false;wake.notify_all();return;}
        if(replaceOriginal)for(auto previous=queue.begin();previous!=queue.end();){
            if(previous->original&&previous->epoch==generation&&previous->due==due){
                if(previous->ready)glDeleteSync(previous->ready);previous->texture->busy=false;
                previous=queue.erase(previous);++cancelledQueueFrames;
            }else ++previous;
        }
        Frame frame{snapshot,due,original,generation,readyFence};
        auto position=std::upper_bound(queue.begin(),queue.end(),due,[](int64_t time,const Frame& candidate){return time<candidate.due;});
        queue.insert(position,frame);if(original)++queuedOriginals;else ++queuedGenerated;wake.notify_all();
    }
    void reset_history() {
        ++resetApplications;
        {std::unique_lock lock(mutex);activeTiming=wantedTiming;++epoch;clear_queue_locked();wake.notify_all();wake.wait(lock,[&]{return !presenting||stopping.load();});}
        glFinish();generatorNeedsReset=bool(generator);frameBudget.set_source_fps(activeTiming.sourceFps*activeTiming.speed);previousValid=false;nextSlot=0;previousTime=0;pairCount=0;
    }
    void initialize_egl() {
        display=eglGetDisplay(EGL_DEFAULT_DISPLAY);require(display!=EGL_NO_DISPLAY,"No Android EGL display");
        require(eglInitialize(display,nullptr,nullptr),"Cannot initialize Android EGL");require(eglBindAPI(EGL_OPENGL_ES_API),"Cannot bind OpenGL ES");
        EGLint count{};
        const EGLint ten[]={EGL_SURFACE_TYPE,EGL_WINDOW_BIT|EGL_PBUFFER_BIT,EGL_RENDERABLE_TYPE,EGL_OPENGL_ES3_BIT_KHR,EGL_RED_SIZE,10,EGL_GREEN_SIZE,10,EGL_BLUE_SIZE,10,EGL_ALPHA_SIZE,2,EGL_NONE};
        require(eglChooseConfig(display,ten,&config,1,&count)&&count,"Local LSFG requires a ten-bit EGL window; picture precision was not reduced");windowBits=10;
        const EGLint attrs[]={EGL_CONTEXT_CLIENT_VERSION,3,EGL_NONE};context=eglCreateContext(display,config,EGL_NO_CONTEXT,attrs);
        require(context!=EGL_NO_CONTEXT,"Cannot create local GPU context");
        const EGLint pb[]={EGL_WIDTH,1,EGL_HEIGHT,1,EGL_NONE};pbuffer=eglCreatePbufferSurface(display,config,pb);require(pbuffer!=EGL_NO_SURFACE,"Cannot create offscreen GPU surface");
        require(eglMakeCurrent(display,pbuffer,pbuffer,context),"Cannot bind local GPU context");
        createImage=reinterpret_cast<PFNEGLCREATEIMAGEKHRPROC>(eglGetProcAddress("eglCreateImageKHR"));
        destroyImage=reinterpret_cast<PFNEGLDESTROYIMAGEKHRPROC>(eglGetProcAddress("eglDestroyImageKHR"));
        nativeBuffer=reinterpret_cast<PFNEGLGETNATIVECLIENTBUFFERANDROIDPROC>(eglGetProcAddress("eglGetNativeClientBufferANDROID"));
        imageTexture=reinterpret_cast<PFNGLEGLIMAGETARGETTEXTURE2DOESPROC>(eglGetProcAddress("glEGLImageTargetTexture2DOES"));
        require(createImage&&destroyImage&&nativeBuffer&&imageTexture,"Android EGLImage interop is unavailable");
    }
    void present_loop() {
        EGLContext presentContext=EGL_NO_CONTEXT;EGLSurface surface=EGL_NO_SURFACE;GLuint program{};
        try {
            const EGLint attrs[]={EGL_CONTEXT_CLIENT_VERSION,3,EGL_NONE};presentContext=eglCreateContext(display,config,context,attrs);require(presentContext!=EGL_NO_CONTEXT,"Cannot create presentation GPU context");
            EGLint visual{};eglGetConfigAttrib(display,config,EGL_NATIVE_VISUAL_ID,&visual);ANativeWindow_setBuffersGeometry(window,0,0,visual);
            surface=eglCreateWindowSurface(display,config,window,nullptr);require(surface!=EGL_NO_SURFACE,"Cannot create video presentation surface");
            require(eglMakeCurrent(display,surface,surface,presentContext),"Cannot bind video presentation surface");eglSwapInterval(display,1);program=blit_program();
            auto presentationTime=reinterpret_cast<PFNEGLPRESENTATIONTIMEANDROIDPROC>(eglGetProcAddress("eglPresentationTimeANDROID"));
            {std::lock_guard lock(mutex);presentationReady=true;}wake.notify_all();
            while(!stopping.load()) {
                Frame frame;
                {std::unique_lock lock(mutex);wake.wait(lock,[&]{return stopping.load()||(!resizing&&!queue.empty());});if(stopping.load())break;
                    frame=queue.front();const int64_t now=mpv_get_time_us(mpv);
                    if(frame.due>now){wake.wait_for(lock,std::chrono::microseconds(std::min<int64_t>(frame.due-now,4000)));continue;}
                    queue.pop_front();
                    if(frame.epoch!=epoch||(!frame.original&&now-frame.due>5000)){if(!frame.original)++skippedFrames;if(frame.ready)glDeleteSync(frame.ready);frame.texture->busy=false;wake.notify_all();continue;}
                    presenting=true;lastPresentedLatenessUs=frame.due>0?now-frame.due:0;}
                if(frame.ready){glWaitSync(frame.ready,0,GL_TIMEOUT_IGNORED);glDeleteSync(frame.ready);}
                EGLint w{},h{};eglQuerySurface(display,surface,EGL_WIDTH,&w);eglQuerySurface(display,surface,EGL_HEIGHT,&h);
                glBindFramebuffer(GL_FRAMEBUFFER,0);glViewport(0,0,w,h);glDisable(GL_BLEND);glDisable(GL_SCISSOR_TEST);glDisable(GL_DEPTH_TEST);glDisable(GL_CULL_FACE);
                glUseProgram(program);glActiveTexture(GL_TEXTURE0);glBindTexture(GL_TEXTURE_2D,frame.texture->texture);glDrawArrays(GL_TRIANGLE_STRIP,0,4);
                require(glGetError()==GL_NO_ERROR,"Local LSFG presentation draw failed");
                if(presentationTime&&frame.due>0){const auto ns=std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count();presentationTime(display,surface,ns+std::max<int64_t>(0,frame.due-mpv_get_time_us(mpv))*1000);}
                ++swapStarted;require(eglSwapBuffers(display,surface),"Video presentation surface was lost");++swapReturned;
                GLsync consumed=glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE,0);require(consumed,"Cannot fence presented texture");glFlush();
                if(frame.original)++originalSwaps;else ++generatedSwaps;
                {std::lock_guard lock(mutex);frame.texture->consumed=consumed;frame.texture->busy=false;presenting=false;}wake.notify_all();
            }
        }catch(const std::exception& problem){fail(problem.what());}
        if(presentContext!=EGL_NO_CONTEXT){if(program)glDeleteProgram(program);eglMakeCurrent(display,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);if(surface!=EGL_NO_SURFACE)eglDestroySurface(display,surface);eglDestroyContext(display,presentContext);}
        {std::lock_guard lock(mutex);presenting=false;}wake.notify_all();
    }
    void loop() {
        try {
            initialize_egl();int w=wantedWidth.load(),h=wantedHeight.load();if(w<=0)w=ANativeWindow_getWidth(window);if(h<=0)h=ANativeWindow_getHeight(window);
            require(w>=128&&h>=128,"Video surface is too small for LSFG");
            // Establish libmpv's VO before a source can be opened. Kotlin waits
            // asynchronously for active=true, so cold shader setup cannot ANR.
            mpv_opengl_init_params glInit{gl_proc,this};int advanced=1,depth=16;
            mpv_render_param params[]={{MPV_RENDER_PARAM_API_TYPE,const_cast<char*>(MPV_RENDER_API_TYPE_OPENGL)},{MPV_RENDER_PARAM_OPENGL_INIT_PARAMS,&glInit},{MPV_RENDER_PARAM_ADVANCED_CONTROL,&advanced},{MPV_RENDER_PARAM_DEPTH,&depth},{MPV_RENDER_PARAM_INVALID,nullptr}};
            const int created=mpv_render_context_create(&render,mpv,params);if(created<0)throw std::runtime_error(std::string("MPV local render context: ")+mpv_error_string(created));
            mpv_render_context_set_update_callback(render,update,this);
            rebuild(w,h);presenter=std::thread([this]{present_loop();});
            {std::unique_lock lock(mutex);wake.wait(lock,[&]{return presentationReady||stopping.load();});}
            if(stopping.load())throw std::runtime_error("Local presenter initialization failed");ready=true;
            while(!stopping.load()) {
                {std::unique_lock lock(mutex);wake.wait(lock,[&]{return stopping.load()||dirty.load()||resetRequested.load()||originalSwaps.load()!=reportedSwaps;});}
                if(stopping.load())break;report_swaps();const bool historyReset=resetRequested.exchange(false);if(historyReset)reset_history();
                const int newW=wantedWidth.load(),newH=wantedHeight.load();if(newW>=128&&newH>=128&&(newW!=width||newH!=height))rebuild(newW,newH);
                dirty=false;const uint64_t flags=mpv_render_context_update(render);if(!(flags&MPV_RENDER_UPDATE_FRAME)&&!(historyReset&&activeTiming.paused))continue;
                mpv_render_frame_info info{};mpv_render_param getInfo{MPV_RENDER_PARAM_NEXT_FRAME_INFO,&info};mpv_render_context_get_info(render,getInfo);
                const bool fresh=(info.flags&MPV_RENDER_FRAME_INFO_PRESENT)&&!(info.flags&(MPV_RENDER_FRAME_INFO_REDRAW|MPV_RENDER_FRAME_INFO_REPEAT));
                if(!fresh){const int slot=previousValid?1-nextSlot:0;mpv_opengl_fbo fbo{int(inputs[slot].fbo),width,height,GL_RGBA16F};int noWait=0;mpv_render_param draw[]={{MPV_RENDER_PARAM_OPENGL_FBO,&fbo},{MPV_RENDER_PARAM_BLOCK_FOR_TARGET_TIME,&noWait},{MPV_RENDER_PARAM_INVALID,nullptr}};require(mpv_render_context_render(render,draw)>=0,"MPV redraw failed");const int64_t redrawDue=activeTiming.paused?0:(lastTargetTime.load()>0?jub::original_due(lastTargetTime.load(),activeTiming):0);enqueue(inputs[slot],redrawDue,true,epoch,true);continue;}
                const uint64_t generation=epoch;mpv_opengl_fbo fbo{int(inputs[nextSlot].fbo),width,height,GL_RGBA16F};int noWait=0;
                mpv_render_param draw[]={{MPV_RENDER_PARAM_OPENGL_FBO,&fbo},{MPV_RENDER_PARAM_BLOCK_FOR_TARGET_TIME,&noWait},{MPV_RENDER_PARAM_INVALID,nullptr}};
                require(mpv_render_context_render(render,draw)>=0,"MPV video render failed");++realFrames;
                rawTargetTime=info.target_time;const int64_t target=targetClock.normalize(info.target_time,mpv_get_time_us(mpv));lastTargetTime=target;const int64_t interval=target-previousTime;
                // Delay every source by the same single wall-clock source period.
                // The MPV event thread advances its video/audio sync schedule by
                // the matching source-PTS offset, preserving the user's A/V sync.
                enqueue(inputs[nextSlot],jub::original_due(target,activeTiming),true,generation);
                if(!activeTiming.canGenerate){previousValid=false;previousTime=0;pairCount=0;nextSlot=0;continue;}
                // Complete source rendering and its original snapshot together before
                // handing shared input storage to Vulkan. Suspended playback needs
                // only the ready/reuse GL fences, with no CPU completion wait.
                if(!previousValid){if(generator){if(generatorNeedsReset){generator->reset();generatorNeedsReset=false;}copy(inputs[nextSlot],inputs[1-nextSlot]);glFinish();submit_generation();}pairCount=1;previousValid=true;}
                else {if(generator)glFinish();submit_generation();++pairCount;
                    if(!frameBudget.suspended()&&pairCount>=4&&interval>=5000&&interval<=200000&&!resetRequested.load())for(int phase=1;phase<multiplier;phase++){++generatedFrames;const int64_t due=jub::generated_due(previousTime,target,phase,multiplier,activeTiming);if(phase==1){firstGeneratedDueUs=due;firstGeneratedSlackUs=due-mpv_get_time_us(mpv);}if(due+5000>=mpv_get_time_us(mpv))enqueue(*outputs[phase-1],due,false,generation);else ++skippedFrames;}}
                previousTime=target;nextSlot=1-nextSlot;
            }
        }catch(const std::exception& problem){fail(problem.what());}
        ready=false;stopping=true;wake.notify_all();if(presenter.joinable())presenter.join();
        if(render){mpv_render_context_set_update_callback(render,nullptr,nullptr);mpv_render_context_free(render);render=nullptr;}
        if(context!=EGL_NO_CONTEXT){glFinish();release_targets();eglMakeCurrent(display,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);if(pbuffer!=EGL_NO_SURFACE)eglDestroySurface(display,pbuffer);eglDestroyContext(display,context);}
        if(display!=EGL_NO_DISPLAY)eglTerminate(display);
    }
public:
    Renderer(mpv_handle* handle,ANativeWindow* surface,std::string path,int mode,int w,int h):mpv(handle),window(surface),dllPath(std::move(path)),multiplier(mode){ANativeWindow_acquire(window);wantedWidth=w;wantedHeight=h;worker=std::thread([this]{loop();});}
    ~Renderer(){stop();ANativeWindow_release(window);}
    void stop(){stopping=true;wake.notify_all();if(worker.joinable())worker.join();}
    void set_source_fps(double fps){frameBudget.set_source_fps(fps);}
    void set_timing(const jub::PresentationPlan& plan){
        std::lock_guard lock(mutex);
        if(plan.sourceFps==wantedTiming.sourceFps&&plan.speed==wantedTiming.speed&&plan.latencyUs==wantedTiming.latencyUs&&
           std::abs(plan.audioDelta-wantedTiming.audioDelta)<0.000000001&&std::abs(plan.effectiveAudioDelay-wantedTiming.effectiveAudioDelay)<0.000000001&&
           plan.active==wantedTiming.active&&plan.paused==wantedTiming.paused&&plan.revision==wantedTiming.revision)return;
        wantedTiming=plan;++resetRequests;resetRequested=true;dirty=true;wake.notify_all();
    }
    void resize(int w,int h){wantedWidth=w;wantedHeight=h;dirty=true;wake.notify_all();}
    void reset(){++resetRequests;resetRequested=true;dirty=true;wake.notify_all();}
    std::string status(){std::lock_guard lock(mutex);char data[1024]{};std::snprintf(data,sizeof(data),"{\"mode\":%d,\"active\":%s,\"width\":%d,\"height\":%d,\"precision\":\"RGBA16F\",\"windowBits\":%d,\"realFrames\":%llu,\"generatedFrames\":%llu,\"presentedFrames\":%llu,\"presentedOriginals\":%llu,\"presentedGenerated\":%llu,\"skippedFrames\":%llu,\"lastGenerationMs\":%.3f,\"error\":",multiplier,ready.load()?"true":"false",outputWidth.load(),outputHeight.load(),windowBits.load(),(unsigned long long)realFrames.load(),(unsigned long long)generatedFrames.load(),(unsigned long long)(originalSwaps.load()+generatedSwaps.load()),(unsigned long long)originalSwaps.load(),(unsigned long long)generatedSwaps.load(),(unsigned long long)skippedFrames.load(),gpuMillis.load());char detail[2048]{};
        std::snprintf(detail,sizeof(detail),",\"queueDepth\":%zu,\"nextDueUs\":%lld,\"nowUs\":%lld,\"lastTargetUs\":%lld,\"resetRequests\":%llu,\"resetApplications\":%llu,\"epoch\":%llu,\"swapStarted\":%llu,\"swapReturned\":%llu,\"queuedOriginals\":%llu,\"queuedGenerated\":%llu,\"cancelledQueueFrames\":%llu,\"presenting\":%s,\"targetTimeDivisor\":%d,\"rawTargetTime\":%lld,\"clientApiVersion\":%lu}",queue.size(),(long long)(queue.empty()?0:queue.front().due),(long long)mpv_get_time_us(mpv),(long long)lastTargetTime.load(),(unsigned long long)resetRequests.load(),(unsigned long long)resetApplications.load(),(unsigned long long)epoch,(unsigned long long)swapStarted.load(),(unsigned long long)swapReturned.load(),(unsigned long long)queuedOriginals.load(),(unsigned long long)queuedGenerated.load(),(unsigned long long)cancelledQueueFrames.load(),presenting?"true":"false",targetClock.divisor(),(long long)rawTargetTime.load(),mpv_client_api_version());
        char timing[1024]{};
        std::snprintf(timing,sizeof(timing),",\"generationBeginUs\":%lld,\"generationDoneUs\":%lld,\"targetLeadBeforeGenerationUs\":%lld,\"firstGeneratedDueUs\":%lld,\"firstGeneratedSlackUs\":%lld,\"lastPresentedLatenessUs\":%lld",(long long)generationBeginUs.load(),(long long)generationDoneUs.load(),(long long)generationTargetLeadUs.load(),(long long)firstGeneratedDueUs.load(),(long long)firstGeneratedSlackUs.load(),(long long)lastPresentedLatenessUs.load());
        char presentation[768]{};
        std::snprintf(presentation,sizeof(presentation),",\"lookahead\":true,\"presentationLatencyUs\":%lld,\"nominalSourceFps\":%.6f,\"playbackSpeed\":%.6f,\"audioCompensation\":%.9f,\"effectiveAudioDelay\":%.9f,\"timingReady\":%s,\"paused\":%s,\"timingRevision\":%llu",(long long)wantedTiming.latencyUs,wantedTiming.sourceFps,wantedTiming.speed,wantedTiming.audioDelta,wantedTiming.effectiveAudioDelay,wantedTiming.canGenerate?"true":"false",wantedTiming.paused?"true":"false",(unsigned long long)wantedTiming.revision);
        char budget[768]{};
        std::snprintf(budget,sizeof(budget),",\"fgSuspended\":%s,\"budgetExceeded\":%s,\"sourceFps\":%.6f,\"sourceBudgetMs\":%.3f,\"measuredGenerationMs\":%.3f,\"warning\":",frameBudget.suspended()?"true":"false",frameBudget.suspended()?"true":"false",frameBudget.source_fps(),frameBudget.budget_ms(),frameBudget.median_ms());
        std::string result=std::string(data)+(error.empty()?"null":quote(error))+detail;
        result.pop_back();
        return result+timing+presentation+budget+(frameBudget.suspended()?quote("Tablet LSFG suspended: full quality cannot keep up. Playing original frames; picture quality is unchanged."):"null")+"}";}
};
std::mutex stateMutex;std::unique_ptr<Renderer> renderer;mpv_handle* configuredMpv{};int configuredMode{},surfaceWidth{},surfaceHeight{};double configuredSourceFps{};jub::PresentationPlan configuredTiming{};std::string configuredDll,lastError;thread_local std::string result;
}
#define JUB_EXPORT extern "C" __attribute__((visibility("default")))
JUB_EXPORT const char* jub_local_configure(mpv_handle* handle,int mode,const char* path){std::lock_guard lock(stateMutex);try{renderer.reset();configuredMpv=handle;configuredMode=0;configuredSourceFps=0;configuredTiming={};lastError.clear();require(mode>=0&&mode<=4,"Unsupported local LSFG multiplier");if(mode>1){jub::ShaderLibrary check(path?path:"");configuredDll=path;configuredMode=mode;}return nullptr;}catch(const std::exception& problem){lastError=problem.what();result=lastError;return result.c_str();}}
JUB_EXPORT const char* jub_local_attach(ANativeWindow* window){std::lock_guard lock(stateMutex);try{renderer.reset();require(configuredMode>1&&configuredMpv,"Local LSFG is not configured");renderer=std::make_unique<Renderer>(configuredMpv,window,configuredDll,configuredMode,surfaceWidth,surfaceHeight);renderer->set_source_fps(configuredSourceFps);renderer->set_timing(configuredTiming);return nullptr;}catch(const std::exception& problem){lastError=problem.what();result=lastError;return result.c_str();}}
JUB_EXPORT void jub_local_resize(int w,int h){std::lock_guard lock(stateMutex);surfaceWidth=w;surfaceHeight=h;if(renderer)renderer->resize(w,h);}
JUB_EXPORT void jub_local_reset(){std::lock_guard lock(stateMutex);if(renderer)renderer->reset();}
JUB_EXPORT void jub_local_detach(){std::lock_guard lock(stateMutex);renderer.reset();}
JUB_EXPORT void jub_local_shutdown(){std::lock_guard lock(stateMutex);renderer.reset();configuredMode=0;configuredMpv=nullptr;configuredDll.clear();surfaceWidth=surfaceHeight=0;}
JUB_EXPORT const char* jub_local_status(){std::lock_guard lock(stateMutex);result=renderer?renderer->status():std::string("{\"mode\":")+std::to_string(configuredMode)+",\"active\":false,\"error\":"+(lastError.empty()?"null":quote(lastError))+"}";return result.c_str();}
JUB_EXPORT void jub_local_set_source_fps(double fps){std::lock_guard lock(stateMutex);if(std::isfinite(fps)&&fps>0&&fps<=240){configuredSourceFps=fps;if(renderer)renderer->set_source_fps(fps);}}
JUB_EXPORT void jub_local_set_presentation_timing(double fps,double speed,int64_t latencyUs,double audioDelta,double effectiveDelay,int active,int paused,uint64_t revision){
    std::lock_guard lock(stateMutex);jub::PresentationPlan plan{};
    plan.sourceFps=fps;plan.speed=speed;plan.latencyUs=latencyUs;plan.periodUs=latencyUs>0?latencyUs-jub::PresentationSync::fenceMarginUs:0;
    plan.audioDelta=audioDelta;plan.effectiveAudioDelay=effectiveDelay;plan.active=active!=0;plan.paused=paused!=0;plan.revision=revision;
    plan.canGenerate=plan.active&&!plan.paused&&plan.latencyUs>0;configuredTiming=plan;if(renderer)renderer->set_timing(plan);
}