// SPDX-License-Identifier: LGPL-2.1-or-later
// Standalone offscreen D3D11 video processor export. No display capture/window.
// NVIDIA extension layout/GUIDs follow mpv's LGPL-2.1+ vf_d3d11vpp.c.
// https://github.com/mpv-player/mpv/blob/master/video/filter/vf_d3d11vpp.c
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>
#include <d3d11_1.h>
#include <dxgi1_2.h>
#include <dxgi1_6.h>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>
#include <stdexcept>
#include <chrono>
#include <io.h>
#include <fcntl.h>

template<class T> struct Com {
    T* p=nullptr;
    ~Com(){ if(p) p->Release(); }
    T** out(){ return &p; }
    T* operator->() const { return p; }
};
static void check(HRESULT hr,const char* step) {
    if(FAILED(hr)) { char msg[250]; snprintf(msg,sizeof(msg),"%s failed: HRESULT 0x%08lx",step,(unsigned long)hr); throw std::runtime_error(msg); }
}
static std::string jsonstr(const std::string& value) {
    std::string out="\"";
    for(unsigned char c:value) { if(c=='\\'||c=='\"') { out+='\\';out+=c; } else if(c>=32) out+=c; }
    return out+"\"";
}
static const GUID NV_VSR={0xd43ce1b3,0x1f4b,0x48ac,{0xba,0xee,0xc3,0xc2,0x53,0x75,0xe6,0xf7}};
static const GUID NV_HDR={0xfdd62bb4,0x620b,0x4fd7,{0x9a,0xb3,0x1e,0x59,0xd0,0xd5,0x44,0xb3}};
struct NvExt { unsigned version,method,enable; };
struct Options {
    unsigned width=1920,height=1080,outWidth=3840,outHeight=2160,fps=24,fpsDen=1,frames=0;
    std::string mode="vsr",input="nv12",output="x2bgr10le";
    bool probe=false;
};
static Options parse(int argc,char** argv) {
    Options o;
    for(int i=1;i<argc;i++) {
        std::string a=argv[i];
        if(a=="--probe") { o.probe=true;continue; }
        if(i+1>=argc) throw std::runtime_error("Missing argument value");
        std::string v=argv[++i];
        if(a=="--width") o.width=std::stoul(v);
        else if(a=="--height") o.height=std::stoul(v);
        else if(a=="--out-width") o.outWidth=std::stoul(v);
        else if(a=="--out-height") o.outHeight=std::stoul(v);
        else if(a=="--fps") {
            auto separator=v.find('/');
            o.fps=std::stoul(v.substr(0,separator));
            if(separator!=std::string::npos) o.fpsDen=std::stoul(v.substr(separator+1));
        }
        else if(a=="--frames") o.frames=std::stoul(v);
        else if(a=="--mode") o.mode=v;
        else if(a=="--input") o.input=v;
        else if(a=="--output") o.output=v;
        else throw std::runtime_error("Unknown option "+a);
    }
    if(!o.width||!o.height||!o.outWidth||!o.outHeight||o.width>8192||o.height>8192||o.outWidth>8192||o.outHeight>8192||!o.fps||!o.fpsDen||double(o.fps)/o.fpsDen>240) throw std::runtime_error("Invalid dimensions or frame rate");
    if((o.width|o.height)&1) throw std::runtime_error("Input 4:2:0 dimensions must be even");
    if(o.input!="nv12"&&o.input!="p010"&&o.input!="yuv420p10le") throw std::runtime_error("Input must be nv12, p010, or yuv420p10le");
    if(o.output!="nv12"&&o.output!="p010"&&o.output!="x2bgr10le"&&o.output!="rgba") throw std::runtime_error("Unsupported output format");
    if(o.mode!="standard"&&o.mode!="vsr"&&o.mode!="hdr"&&o.mode!="both") throw std::runtime_error("Mode must be standard, vsr, hdr, or both");
    if((o.mode=="hdr"||o.mode=="both")&&o.output!="x2bgr10le") throw std::runtime_error("TrueHDR requires x2bgr10le BT.2020 PQ output");
    return o;
}
static bool read_frame(std::vector<unsigned char>& data) {
    size_t n=0;
    while(n<data.size()) { size_t got=fread(data.data()+n,1,data.size()-n,stdin); if(!got) { if(n) throw std::runtime_error("Truncated input raw frame");return false; } n+=got; }
    return true;
}
int main(int argc,char** argv) {
    try {
        auto o=parse(argc,argv); bool vsr=o.mode=="vsr"||o.mode=="both",hdr=o.mode=="hdr"||o.mode=="both";
        _setmode(_fileno(stdin),_O_BINARY); _setmode(_fileno(stdout),_O_BINARY);
        setvbuf(stdin,nullptr,_IOFBF,1024*1024); setvbuf(stdout,nullptr,_IOFBF,1024*1024);
        Com<IDXGIFactory1> factory; check(CreateDXGIFactory1(__uuidof(IDXGIFactory1),(void**)factory.out()),"CreateDXGIFactory1");
        Com<IDXGIAdapter1> adapter;
        DXGI_ADAPTER_DESC1 description={};
        for(UINT i=0;;i++) {
            IDXGIAdapter1* candidate=nullptr;
            if(factory->EnumAdapters1(i,&candidate)==DXGI_ERROR_NOT_FOUND) break;
            DXGI_ADAPTER_DESC1 desc={}; candidate->GetDesc1(&desc);
            if(desc.VendorId==0x10de && !(desc.Flags&DXGI_ADAPTER_FLAG_SOFTWARE)) { adapter.p=candidate;description=desc;break; }
            candidate->Release();
        }
        if(!adapter.p) throw std::runtime_error("No NVIDIA hardware adapter found");
        char adapterName[512]={}; WideCharToMultiByte(CP_UTF8,0,description.Description,-1,adapterName,sizeof(adapterName),nullptr,nullptr);
        for(UINT i=0;;i++) {
            Com<IDXGIOutput> monitor;
            if(adapter->EnumOutputs(i,monitor.out())==DXGI_ERROR_NOT_FOUND) break;
            Com<IDXGIOutput6> monitor6;
            if(SUCCEEDED(monitor->QueryInterface(__uuidof(IDXGIOutput6),(void**)monitor6.out()))) {
                DXGI_OUTPUT_DESC1 details={};
                if(SUCCEEDED(monitor6->GetDesc1(&details))) {
                    char name[100]={};WideCharToMultiByte(CP_UTF8,0,details.DeviceName,-1,name,sizeof(name),nullptr,nullptr);
                    fprintf(stderr,"{\"event\":\"display\",\"name\":%s,\"desktopAttached\":%s,\"colorSpace\":%d,\"bitsPerColor\":%u,\"maxLuminance\":%.3f}\n",jsonstr(name).c_str(),details.AttachedToDesktop?"true":"false",(int)details.ColorSpace,details.BitsPerColor,details.MaxLuminance);
                }
            }
        }
        Com<ID3D11Device> device; Com<ID3D11DeviceContext> context;
        D3D_FEATURE_LEVEL feature;
        check(D3D11CreateDevice(adapter.p,D3D_DRIVER_TYPE_UNKNOWN,nullptr,D3D11_CREATE_DEVICE_VIDEO_SUPPORT|D3D11_CREATE_DEVICE_BGRA_SUPPORT,nullptr,0,D3D11_SDK_VERSION,device.out(),&feature,context.out()),"D3D11CreateDevice");
        Com<ID3D11VideoDevice> video; Com<ID3D11VideoContext> videoContext; Com<ID3D11VideoContext1> videoContext1;
        check(device->QueryInterface(__uuidof(ID3D11VideoDevice),(void**)video.out()),"Query video device");
        check(context->QueryInterface(__uuidof(ID3D11VideoContext),(void**)videoContext.out()),"Query video context");
        check(context->QueryInterface(__uuidof(ID3D11VideoContext1),(void**)videoContext1.out()),"Query video context1");
        D3D11_VIDEO_PROCESSOR_CONTENT_DESC desc={};
        desc.InputFrameFormat=D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE;
        desc.InputFrameRate={o.fps,o.fpsDen};desc.OutputFrameRate={o.fps,o.fpsDen};
        desc.InputWidth=o.width;desc.InputHeight=o.height;desc.OutputWidth=o.outWidth;desc.OutputHeight=o.outHeight;
        desc.Usage=D3D11_VIDEO_USAGE_PLAYBACK_NORMAL;
        Com<ID3D11VideoProcessorEnumerator> enumeration;
        check(video->CreateVideoProcessorEnumerator(&desc,enumeration.out()),"Create video processor enumerator");
        DXGI_FORMAT inFormat=o.input=="nv12"?DXGI_FORMAT_NV12:DXGI_FORMAT_P010;
        DXGI_FORMAT outFormat=o.output=="nv12"?DXGI_FORMAT_NV12:o.output=="p010"?DXGI_FORMAT_P010:o.output=="rgba"?DXGI_FORMAT_R8G8B8A8_UNORM:DXGI_FORMAT_R10G10B10A2_UNORM;
        UINT formatFlags=0;
        check(enumeration->CheckVideoProcessorFormat(inFormat,&formatFlags),"Check input format");
        if(!(formatFlags&D3D11_VIDEO_PROCESSOR_FORMAT_SUPPORT_INPUT)) throw std::runtime_error("Input texture format is unsupported by VPP");
        check(enumeration->CheckVideoProcessorFormat(outFormat,&formatFlags),"Check output format");
        if(!(formatFlags&D3D11_VIDEO_PROCESSOR_FORMAT_SUPPORT_OUTPUT)) throw std::runtime_error("Output texture format is unsupported by VPP");
        Com<ID3D11VideoProcessor> processor;
        check(video->CreateVideoProcessor(enumeration.p,0,processor.out()),"Create video processor");
        RECT src={0,0,(LONG)o.width,(LONG)o.height},dst={0,0,(LONG)o.outWidth,(LONG)o.outHeight};
        videoContext->VideoProcessorSetStreamSourceRect(processor.p,0,TRUE,&src);
        videoContext->VideoProcessorSetStreamDestRect(processor.p,0,TRUE,&dst);
        videoContext->VideoProcessorSetOutputTargetRect(processor.p,TRUE,&dst);
        videoContext->VideoProcessorSetStreamFrameFormat(processor.p,0,D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE);
        videoContext->VideoProcessorSetStreamAutoProcessingMode(processor.p,0,FALSE);
        videoContext->VideoProcessorSetStreamOutputRate(processor.p,0,D3D11_VIDEO_PROCESSOR_OUTPUT_RATE_NORMAL,FALSE,nullptr);
        if(hdr) {
            UINT supported=0;
            check(videoContext->VideoProcessorGetStreamExtension(processor.p,0,&NV_HDR,sizeof(supported),&supported),"Query NVIDIA TrueHDR support");
            if(!supported) throw std::runtime_error("NVIDIA reports TrueHDR unavailable in the current driver/display state");
            NvExt extension={4,3,1};
            check(videoContext->VideoProcessorSetStreamExtension(processor.p,0,&NV_HDR,sizeof(extension),&extension),"Enable NVIDIA TrueHDR");
        }
        // Match mpv ordering: enable HDR, then select its required output
        // color space, then enable VSR if requested.
        videoContext1->VideoProcessorSetStreamColorSpace1(processor.p,0,DXGI_COLOR_SPACE_YCBCR_STUDIO_G22_LEFT_P709);
        DXGI_COLOR_SPACE_TYPE outColor=hdr?DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020:
            ((o.output=="nv12"||o.output=="p010")?DXGI_COLOR_SPACE_YCBCR_STUDIO_G22_LEFT_P709:DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709);
        videoContext1->VideoProcessorSetOutputColorSpace1(processor.p,outColor);
        Com<ID3D11VideoProcessorEnumerator1> enumeration1;
        if(SUCCEEDED(enumeration->QueryInterface(__uuidof(ID3D11VideoProcessorEnumerator1),(void**)enumeration1.out()))) {
            BOOL supported=FALSE;
            HRESULT result=enumeration1->CheckVideoProcessorFormatConversion(inFormat,DXGI_COLOR_SPACE_YCBCR_STUDIO_G22_LEFT_P709,outFormat,outColor,&supported);
            fprintf(stderr,"{\"event\":\"colorConversion\",\"supported\":%s,\"hresult\":%ld,\"outputColorSpace\":%d}\n",supported?"true":"false",(long)result,(int)outColor);
        }
        if(vsr) {
            NvExt extension={1,2,1};
            check(videoContext->VideoProcessorSetStreamExtension(processor.p,0,&NV_VSR,sizeof(extension),&extension),"Enable NVIDIA VSR");
        }
        D3D11_TEXTURE2D_DESC textureDesc={};
        textureDesc.Width=o.width;textureDesc.Height=o.height;textureDesc.MipLevels=1;textureDesc.ArraySize=1;
        textureDesc.Format=inFormat;textureDesc.SampleDesc.Count=1;textureDesc.Usage=D3D11_USAGE_DEFAULT;
        textureDesc.BindFlags=D3D11_BIND_DECODER;
        Com<ID3D11Texture2D> input,output,staging;
        check(device->CreateTexture2D(&textureDesc,nullptr,input.out()),"Create input texture");
        textureDesc.Width=o.outWidth;textureDesc.Height=o.outHeight;textureDesc.Format=outFormat;
        textureDesc.BindFlags=D3D11_BIND_RENDER_TARGET;
        check(device->CreateTexture2D(&textureDesc,nullptr,output.out()),"Create output texture");
        textureDesc.BindFlags=0;textureDesc.Usage=D3D11_USAGE_STAGING;textureDesc.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
        check(device->CreateTexture2D(&textureDesc,nullptr,staging.out()),"Create staging texture");
        D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC inputDesc={};inputDesc.ViewDimension=D3D11_VPIV_DIMENSION_TEXTURE2D;
        D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC outputDesc={};outputDesc.ViewDimension=D3D11_VPOV_DIMENSION_TEXTURE2D;
        Com<ID3D11VideoProcessorInputView> inputView;Com<ID3D11VideoProcessorOutputView> outputView;
        check(video->CreateVideoProcessorInputView(input.p,enumeration.p,&inputDesc,inputView.out()),"Create input view");
        check(video->CreateVideoProcessorOutputView(output.p,enumeration.p,&outputDesc,outputView.out()),"Create output view");
        unsigned inRow=o.width*(o.input=="nv12"?1:2);
        unsigned outRow=o.outWidth*((o.output=="nv12")?1:(o.output=="p010")?2:4);
        unsigned outRows=o.outHeight+((o.output=="nv12"||o.output=="p010")?o.outHeight/2:0);
        fprintf(stderr,"{\"event\":\"ready\",\"adapter\":%s,\"mode\":%s,\"vsrExtensionEnabled\":%s,\"trueHdrExtensionEnabled\":%s,\"inputFormat\":%s,\"outputFormat\":%s,\"width\":%u,\"height\":%u,\"frameBytes\":%llu,\"colorPrimaries\":\"%s\",\"colorTransfer\":\"%s\"}\n",jsonstr(adapterName).c_str(),jsonstr(o.mode).c_str(),vsr?"true":"false",hdr?"true":"false",jsonstr(o.input).c_str(),jsonstr(o.output).c_str(),o.outWidth,o.outHeight,(unsigned long long)outRow*outRows,hdr?"bt2020":"bt709",hdr?"smpte2084":"bt709");fflush(stderr);
        if(o.probe) return 0;
        std::vector<unsigned char> frame((size_t)inRow*o.height*3/2);
        std::vector<uint16_t> packed(o.input=="yuv420p10le"?frame.size()/2:0);
        auto start=std::chrono::steady_clock::now();unsigned count=0;
        while((!o.frames||count<o.frames)&&read_frame(frame)) {
            const void* pixels=frame.data();
            if(o.input=="yuv420p10le") {
                // MPV emits little-endian planar ten-bit words. D3D11 P010
                // needs the same codes left-aligned and interleaved UV. No
                // quantization, range conversion, or chroma resampling here.
                const auto* source=reinterpret_cast<const uint16_t*>(frame.data());
                size_t luma=(size_t)o.width*o.height,chroma=luma/4;
                for(size_t i=0;i<luma;i++) {
                    if(source[i]>1023) throw std::runtime_error("Input luma exceeds ten bits");
                    packed[i]=source[i]<<6;
                }
                for(size_t i=0;i<chroma;i++) {
                    if(source[luma+i]>1023||source[luma+chroma+i]>1023) throw std::runtime_error("Input chroma exceeds ten bits");
                    packed[luma+2*i]=source[luma+i]<<6;
                    packed[luma+2*i+1]=source[luma+chroma+i]<<6;
                }
                pixels=packed.data();
            }
            context->UpdateSubresource(input.p,0,nullptr,pixels,inRow,0);
            D3D11_VIDEO_PROCESSOR_STREAM stream={};stream.Enable=TRUE;stream.pInputSurface=inputView.p;stream.InputFrameOrField=count;
            check(videoContext->VideoProcessorBlt(processor.p,outputView.p,count,1,&stream),"VideoProcessorBlt");
            context->CopyResource(staging.p,output.p);
            D3D11_MAPPED_SUBRESOURCE mapped={};check(context->Map(staging.p,0,D3D11_MAP_READ,0,&mapped),"Map staging frame");
            bool written=true;
            for(unsigned y=0;y<outRows;y++) if(fwrite((unsigned char*)mapped.pData+(size_t)y*mapped.RowPitch,1,outRow,stdout)!=outRow) {written=false;break;}
            context->Unmap(staging.p,0);
            if(!written) throw std::runtime_error("Output pipe closed or full");
            count++;
        }
        fflush(stdout);
        double elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        fprintf(stderr,"{\"event\":\"complete\",\"frames\":%u,\"elapsedSeconds\":%.6f,\"fps\":%.3f}\n",count,elapsed,count/(elapsed>0?elapsed:1));
        return 0;
    } catch(const std::exception& e) { fprintf(stderr,"{\"event\":\"error\",\"message\":%s}\n",jsonstr(e.what()).c_str());return 2; }
}
