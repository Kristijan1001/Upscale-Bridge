#include <android/hardware_buffer.h>
#include "framegen.hpp"
#include <memory>
#include <volk.h>
#include <core/instance.hpp>
#include <core/device.hpp>
#include <core/image.hpp>
#include <lsfg_3_1.hpp>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

struct Buffer {
    AHardwareBuffer* value{};
    Buffer(int width,int height) {
        AHardwareBuffer_Desc desc{};
        desc.width=width; desc.height=height; desc.layers=1;
        desc.format=AHARDWAREBUFFER_FORMAT_R16G16B16A16_FLOAT;
        desc.usage=AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_GPU_COLOR_OUTPUT |
                   AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN | AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN;
        if (AHardwareBuffer_allocate(&desc,&value)!=0) throw std::runtime_error("RGBA16F AHardwareBuffer allocation failed");
    }
    ~Buffer(){if(value) AHardwareBuffer_release(value);}
    Buffer(const Buffer&)=delete;
    void fill(float level) {
        void* ptr{};
        if(AHardwareBuffer_lock(value,AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN,-1,nullptr,&ptr)) throw std::runtime_error("AHB input lock failed");
        AHardwareBuffer_Desc desc{}; AHardwareBuffer_describe(value,&desc);
        for(unsigned y=0;y<desc.height;y++) {
            auto* row=reinterpret_cast<__fp16*>(ptr)+size_t(y)*desc.stride*4;
            for(unsigned x=0;x<desc.width;x++) {
                row[x*4]=__fp16(level); row[x*4+1]=__fp16(level); row[x*4+2]=__fp16(level); row[x*4+3]=__fp16(1.0f);
            }
        }
        AHardwareBuffer_unlock(value,nullptr);
    }
    void pattern(int shift) {
        void* ptr{};
        if(AHardwareBuffer_lock(value,AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN,-1,nullptr,&ptr))throw std::runtime_error("AHB pattern lock failed");
        AHardwareBuffer_Desc d{};AHardwareBuffer_describe(value,&d);
        for(unsigned y=0;y<d.height;y++)for(unsigned x=0;x<d.width;x++){
            auto* pixel=reinterpret_cast<__fp16*>(ptr)+(size_t(y)*d.stride+x)*4;
            const float grid=(((x+shift)/29+y/23)&1)?.68f:.24f;
            pixel[0]=__fp16(grid);pixel[1]=__fp16(.2f+float((x+shift)%113)/200.f);
            pixel[2]=__fp16(.2f+float(y%97)/160.f);pixel[3]=__fp16(1.f);
        }AHardwareBuffer_unlock(value,nullptr);
    }
    uint64_t hash() {
        void* ptr{};if(AHardwareBuffer_lock(value,AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN,-1,nullptr,&ptr))throw std::runtime_error("AHB hash lock failed");
        AHardwareBuffer_Desc d{};AHardwareBuffer_describe(value,&d);uint64_t result=14695981039346656037ULL;
        for(unsigned y=0;y<d.height;y++){
            const auto* row=reinterpret_cast<const uint8_t*>(ptr)+size_t(y)*d.stride*8;
            for(size_t x=0;x<size_t(d.width)*8;x++){result^=row[x];result*=1099511628211ULL;}
        }AHardwareBuffer_unlock(value,nullptr);return result;
    }
    float center() {
        void* ptr{};
        if(AHardwareBuffer_lock(value,AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN,-1,nullptr,&ptr)) throw std::runtime_error("AHB output lock failed");
        AHardwareBuffer_Desc desc{}; AHardwareBuffer_describe(value,&desc);
        float result=static_cast<float>(reinterpret_cast<__fp16*>(ptr)[(size_t(desc.height/2)*desc.stride+desc.width/2)*4]);
        AHardwareBuffer_unlock(value,nullptr); return result;
    }
};


static void copy_control(Buffer& input, Buffer& output,int width,int height) {
    LSFG::Core::Instance instance;
    LSFG::Core::Device device(instance,0x1463ABAC);
    const auto usage=VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
                     VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    LSFG::Core::Image in(device,{uint32_t(width),uint32_t(height)},VK_FORMAT_R16G16B16A16_SFLOAT,usage,VK_IMAGE_ASPECT_COLOR_BIT,input.value);
    LSFG::Core::Image out(device,{uint32_t(width),uint32_t(height)},VK_FORMAT_R16G16B16A16_SFLOAT,usage,VK_IMAGE_ASPECT_COLOR_BIT,output.value);
    VkCommandPool pool{};
    const VkCommandPoolCreateInfo poolInfo{.sType=VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,.queueFamilyIndex=device.getComputeFamilyIdx()};
    if(vkCreateCommandPool(device.handle(),&poolInfo,nullptr,&pool)!=VK_SUCCESS) throw std::runtime_error("copy pool");
    VkCommandBuffer cmd{};
    const VkCommandBufferAllocateInfo alloc{.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,.commandPool=pool,.level=VK_COMMAND_BUFFER_LEVEL_PRIMARY,.commandBufferCount=1};
    vkAllocateCommandBuffers(device.handle(),&alloc,&cmd);
    const VkCommandBufferBeginInfo begin{.sType=VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO}; vkBeginCommandBuffer(cmd,&begin);
    VkImageMemoryBarrier barriers[2]{};
    for(int i=0;i<2;i++) {
        barriers[i].sType=VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
        barriers[i].dstAccessMask=i?VK_ACCESS_TRANSFER_WRITE_BIT:VK_ACCESS_TRANSFER_READ_BIT;
        barriers[i].oldLayout=VK_IMAGE_LAYOUT_GENERAL;
        barriers[i].newLayout=VK_IMAGE_LAYOUT_GENERAL;
        barriers[i].srcQueueFamilyIndex=VK_QUEUE_FAMILY_FOREIGN_EXT;
        barriers[i].dstQueueFamilyIndex=device.getComputeFamilyIdx();
        barriers[i].image=i?out.handle():in.handle();
        barriers[i].subresourceRange={VK_IMAGE_ASPECT_COLOR_BIT,0,1,0,1};
    }
    vkCmdPipelineBarrier(cmd,VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,VK_PIPELINE_STAGE_TRANSFER_BIT,0,0,nullptr,0,nullptr,2,barriers);
    const VkImageCopy region{.srcSubresource={VK_IMAGE_ASPECT_COLOR_BIT,0,0,1},.dstSubresource={VK_IMAGE_ASPECT_COLOR_BIT,0,0,1},.extent={uint32_t(width),uint32_t(height),1}};
    vkCmdCopyImage(cmd,in.handle(),VK_IMAGE_LAYOUT_GENERAL,out.handle(),VK_IMAGE_LAYOUT_GENERAL,1,&region);
    for(auto& b:barriers) {b.srcAccessMask=b.dstAccessMask; b.dstAccessMask=0; b.srcQueueFamilyIndex=device.getComputeFamilyIdx();b.dstQueueFamilyIndex=VK_QUEUE_FAMILY_FOREIGN_EXT;}
    vkCmdPipelineBarrier(cmd,VK_PIPELINE_STAGE_TRANSFER_BIT,VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,0,0,nullptr,0,nullptr,2,barriers);
    vkEndCommandBuffer(cmd);
    const VkSubmitInfo submit{.sType=VK_STRUCTURE_TYPE_SUBMIT_INFO,.commandBufferCount=1,.pCommandBuffers=&cmd};
    if(vkQueueSubmit(device.getComputeQueue(),1,&submit,VK_NULL_HANDLE)!=VK_SUCCESS) throw std::runtime_error("copy submit");
    vkQueueWaitIdle(device.getComputeQueue()); vkDestroyCommandPool(device.handle(),pool,nullptr);
}

int main(int argc,char** argv) {
    const std::string directory=argc>1?argv[1]:".";
    const int width=argc>2?std::stoi(argv[2]):256;
    const int height=argc>3?std::stoi(argv[3]):192;
    const int pairs=argc>4?std::stoi(argv[4]):7;
    if(width<128||height<128||width>3840||height>2160||pairs<3||pairs>10){std::fputs("Invalid bounded probe dimensions or pair count\n",stderr);return 2;}
    const bool motion=argc>5&&std::strcmp(argv[5],"--motion")==0;
    int context=-1;
    try {
        std::printf("{\"stage\":\"allocate\",\"format\":\"RGBA16F\",\"width\":%d,\"height\":%d}\n",width,height); std::fflush(stdout);
        Buffer a(width,height),b(width,height),out(width,height);
        a.fill(.5f); b.fill(.5f); out.fill(0.0f);
        std::printf("{\"stage\":\"cpu-input\",\"center\":%.8f}\n",a.center()); std::fflush(stdout);
        copy_control(a,out,width,height);
        float copied=out.center();
        std::printf("{\"stage\":\"gpu-copy-control\",\"center\":%.8f}\n",copied); std::fflush(stdout);
        if(std::fabs(copied-.5f)>.001f) throw std::runtime_error("RGBA16F AHB GPU copy/readback control failed");
        out.fill(0.0f);
        if(motion){a.pattern(0);b.pattern(31);}
        std::unique_ptr<jub::ShaderLibrary> owner;
        if(directory.size()>4 && directory.substr(directory.size()-4)==".dll") owner=std::make_unique<jub::ShaderLibrary>(directory);
        auto loader=[&](const std::string& name) {
            if(owner) return owner->get(name);
            std::ifstream file(directory+"/"+name+".spv",std::ios::binary|std::ios::ate);
            if(!file) throw std::runtime_error("Missing private LSFG shader: "+name);
            std::vector<uint8_t> data(size_t(file.tellg())); file.seekg(0); file.read(reinterpret_cast<char*>(data.data()),data.size()); return data;
        };
        LSFG_3_1::setReadOnlyImageLayouts(std::getenv("JUB_LSFG_READ_ONLY_LAYOUTS")!=nullptr);
        LSFG_3_1::setGpuTimingEnabled(true);
        auto start=std::chrono::steady_clock::now();
        LSFG_3_1::initialize(0x1463ABAC,false,1.0f,1,loader);
        std::puts("{\"stage\":\"device-ready\"}"); std::fflush(stdout);
        context=LSFG_3_1::createContextFromAHB(a.value,b.value,{out.value},{uint32_t(width),uint32_t(height)},VK_FORMAT_R16G16B16A16_SFLOAT);
        std::puts("{\"stage\":\"context-ready\"}"); std::fflush(stdout);
        for(int i=0;i<pairs;i++) {
            auto t=std::chrono::steady_clock::now();
            LSFG_3_1::presentContext(context,-1,{}); LSFG_3_1::waitContext(context);
            const auto gpu=LSFG_3_1::getContextTimings(context);
            std::printf("{\"stage\":\"gpu-timing\",\"pair\":%d,\"valid\":%s,\"totalMs\":%.3f,\"mipmapsMs\":%.3f,\"alphaMs\":%.3f,\"betaMs\":%.3f,\"gammaMs\":%.3f,\"deltaMs\":%.3f,\"generateMs\":%.3f}\n",i,gpu.valid?"true":"false",gpu.totalMs,gpu.mipmapsMs,gpu.alphaMs,gpu.betaMs,gpu.gammaMs,gpu.deltaMs,gpu.generateMs);
            if(motion)std::printf("{\"stage\":\"quality-hash\",\"pair\":%d,\"hash\":\"%016llx\"}\n",i,static_cast<unsigned long long>(out.hash()));
            float level=out.center();
            double ms=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-t).count();
            std::printf("{\"stage\":\"generated\",\"pair\":%d,\"center\":%.8f,\"milliseconds\":%.3f}\n",i,level,ms); std::fflush(stdout);
            if(!motion && i>=5 && (!std::isfinite(level) || std::fabs(level-.5f)>.02f)) throw std::runtime_error("Generated stationary center does not preserve gray input");
        }
        LSFG_3_1::deleteContext(context); context=-1; LSFG_3_1::finalize();
        std::printf("{\"passed\":true,\"initializationAndProofMs\":%.3f}\n",std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start).count());
        return 0;
    } catch(const std::exception& error) {
        std::fprintf(stderr,"LSFG native proof failed: %s\n",error.what());
        if(context>=0) {try{LSFG_3_1::deleteContext(context);}catch(...){}}
        try{LSFG_3_1::finalize();}catch(...){}
        return 1;
    }
}
