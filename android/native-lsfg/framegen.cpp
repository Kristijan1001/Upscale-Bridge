#include "framegen.hpp"
#include <lsfg_3_1.hpp>
#include "lsfg_dxbc.h"
#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <stdexcept>
#include <utility>

namespace jub {
namespace {
uint16_t u16(const std::vector<uint8_t>& data,size_t offset) {
    if(offset>data.size() || data.size()-offset<2) throw std::runtime_error("Truncated owner DLL");
    return uint16_t(data[offset]) | (uint16_t(data[offset+1])<<8);
}
uint32_t u32(const std::vector<uint8_t>& data,size_t offset) {
    if(offset>data.size() || data.size()-offset<4) throw std::runtime_error("Truncated owner DLL");
    return uint32_t(data[offset]) | (uint32_t(data[offset+1])<<8) |
           (uint32_t(data[offset+2])<<16) | (uint32_t(data[offset+3])<<24);
}
void checked(const std::vector<uint8_t>& data,size_t offset,size_t size) {
    if(offset>data.size() || size>data.size()-offset) throw std::runtime_error("Owner DLL resource exceeds file");
}
const std::map<std::string,uint32_t> ids={
    {"mipmaps",255},{"generate",256},
    {"alpha[0]",267},{"alpha[1]",268},{"alpha[2]",269},{"alpha[3]",270},
    {"beta[0]",275},{"beta[1]",276},{"beta[2]",277},{"beta[3]",278},{"beta[4]",279},
    {"gamma[0]",257},{"gamma[1]",259},{"gamma[2]",260},{"gamma[3]",261},{"gamma[4]",262},
    {"delta[0]",257},{"delta[1]",263},{"delta[2]",264},{"delta[3]",265},{"delta[4]",266},
    {"delta[5]",258},{"delta[6]",271},{"delta[7]",272},{"delta[8]",273},{"delta[9]",274},
};
// Lossless Scaling 3.3 ships LSFG 3.1 as Direct3D bytecode only. Translate it and
// give every output image the format its texture has, as the old SPIR-V did.
std::vector<uint8_t> translate(const std::vector<uint8_t>& bytecode,uint32_t id) {
    char message[160]={};size_t count=0;
    const std::unique_ptr<uint32_t,decltype(&std::free)> code{
        lsfg_dxbc_to_spirv(bytecode.data(),bytecode.size(),0,&count,nullptr,message,sizeof(message)),&std::free};
    if(!code) throw std::runtime_error("Cannot translate LSFG shader "+std::to_string(id)+": "+message);
    if(id!=256) { // "generate" gets its format in ShaderLibrary::get()
        const bool r8=id==255 || id==279,rgba16f=id==262 || id==266 || id==274;
        for(size_t i=5;i<count;) {
            uint32_t* word=code.get()+i;
            if((word[0]&65535)==17 && word[1]==56) word[1]=r8?49:1; // extended formats, or plain Shader
            if((word[0]&65535)==25 && word[7]==2) word[8]=r8?15:rgba16f?2:4;
            i+=word[0]>>16;
        }
    }
    const auto* bytes=reinterpret_cast<const uint8_t*>(code.get());
    return {bytes,bytes+count*4};
}
}
ShaderLibrary::ShaderLibrary(const std::string& path) {
    std::ifstream file(path,std::ios::binary|std::ios::ate);
    if(!file) throw std::runtime_error("Select or download your owned Lossless.dll first");
    const auto length=file.tellg();
    if(length<256 || length>256*1024*1024) throw std::runtime_error("Invalid owner DLL size");
    std::vector<uint8_t> data(static_cast<size_t>(length)); file.seekg(0);
    if(!file.read(reinterpret_cast<char*>(data.data()),length)) throw std::runtime_error("Cannot read owner DLL");
    if(u16(data,0)!=0x5a4d) throw std::runtime_error("Owner DLL is not a PE file");
    const size_t pe=u32(data,0x3c);
    if(u32(data,pe)!=0x00004550) throw std::runtime_error("Invalid owner DLL PE signature");
    const auto sections=u16(data,pe+6),optionalSize=u16(data,pe+20);
    const size_t optional=pe+24;
    if(u16(data,optional)!=0x20b || optionalSize<136) throw std::runtime_error("Owner DLL must be PE32+");
    const uint32_t resourceRva=u32(data,optional+128);
    const size_t sectionStart=optional+optionalSize;
    auto fromRva=[&](uint32_t rva)->size_t {
        for(size_t i=0;i<sections;i++) {
            const size_t s=sectionStart+i*40;
            const uint32_t virtualSize=u32(data,s+8),virtualAddress=u32(data,s+12);
            const uint32_t rawSize=u32(data,s+16),rawOffset=u32(data,s+20);
            if(rva>=virtualAddress && uint64_t(rva)-virtualAddress<std::max(virtualSize,rawSize)) {
                const auto offset=uint64_t(rawOffset)+rva-virtualAddress;
                checked(data,static_cast<size_t>(offset),1);return static_cast<size_t>(offset);
            }
        }
        throw std::runtime_error("Owner DLL resource RVA is invalid");
    };
    const size_t base=fromRva(resourceRva);
    auto entries=[&](size_t relative) {
        const size_t directory=base+relative;
        return std::pair<size_t,size_t>{directory+16,size_t(u16(data,directory+12))+u16(data,directory+14)};
    };
    auto find=[&](size_t relative,uint32_t id)->uint32_t {
        auto [start,count]=entries(relative);
        for(size_t i=0;i<count;i++) if(u32(data,start+i*8)==id) return u32(data,start+i*8+4);
        return 0;
    };
    const uint32_t type=find(0,10);
    if(!(type&0x80000000)) throw std::runtime_error("Owner DLL resource type is malformed");
    for(const auto& [name,id]:ids) {
        const uint32_t resourceId=id+98; // Native FP32 quality SPIR-V bank.
        if(resources.count(resourceId)) continue;
        uint32_t item=find(type&0x7fffffff,resourceId);
        const bool direct3d=!item;
        if(direct3d) item=find(type&0x7fffffff,id); // same shader, Direct3D bank
        if(!item) throw std::runtime_error("Owner DLL is missing required LSFG3.1 resources");
        if(!(item&0x80000000)) throw std::runtime_error("Owner DLL resource has no language directory");
        auto [languages,count]=entries(item&0x7fffffff);
        if(!count) throw std::runtime_error("Owner DLL resource has no language");
        const uint32_t leaf=u32(data,languages+4);
        if(leaf&0x80000000) throw std::runtime_error("Owner DLL resource leaf is malformed");
        const size_t entry=base+leaf;
        const auto payload=fromRva(u32(data,entry));
        const auto size=u32(data,entry+4); checked(data,payload,size);
        std::vector<uint8_t> code(data.begin()+payload,data.begin()+payload+size);
        resources.emplace(resourceId,direct3d?translate(code,id):std::move(code));
    }
}
std::vector<uint8_t> ShaderLibrary::get(const std::string& name) const {
    const auto id=ids.find(name);
    if(id==ids.end()) throw std::runtime_error("Unknown LSFG shader name");
    const auto& bytes=resources.at(id->second+98);
    if(bytes.size()%4 || bytes.size()<20) throw std::runtime_error("Invalid LSFG SPIR-V size");
    std::vector<uint32_t> words(bytes.size()/4); std::memcpy(words.data(),bytes.data(),bytes.size());
    if(words[0]!=0x07230203) throw std::runtime_error("Owner DLL lacks native LSFG3.1 SPIR-V");
    std::map<uint32_t,uint32_t> bindings;
    for(size_t i=5;i<words.size();) {
        const uint32_t count=words[i]>>16,op=words[i]&65535;
        if(!count || count>words.size()-i) throw std::runtime_error("Malformed LSFG SPIR-V");
        if(op==71 && count>=4 && words[i+2]==33) bindings.emplace(words[i+3],0);
        i+=count;
    }
    uint32_t index=0; for(auto& [original,dense]:bindings) dense=index++;
    for(size_t i=5;i<words.size();) {
        const uint32_t count=words[i]>>16,op=words[i]&65535;
        if(op==71 && count>=4 && words[i+2]==33) words[i+3]=bindings.at(words[i+3]);
        if(name=="generate") {
            if(op==17 && count>=2 && words[i+1]==56) words[i+1]=1;
            if(op==25 && count>=9 && words[i+7]==2) words[i+8]=2; // rgba16f, SDR constants unchanged.
        }
        i+=count;
    }
    std::vector<uint8_t> result(bytes.size());std::memcpy(result.data(),words.data(),result.size());return result;
}
FrameGenerator::FrameGenerator(const std::string& dllPath,int width,int height,int multiplier,
        AHardwareBuffer* in0,AHardwareBuffer* in1,const std::vector<AHardwareBuffer*>& outputs):shaders(dllPath),width(width),height(height),input0(in0),input1(in1),outputBuffers(outputs) {
    if(width<128 || height<128 || multiplier<2 || multiplier>4 || outputs.size()!=size_t(multiplier-1))
        throw std::runtime_error("Invalid local LSFG dimensions or multiplier");
    try {
        LSFG_3_1::initialize(0x1463ABAC,false,1.0f,multiplier-1,[this](const std::string& name){return shaders.get(name);});
        initialized=true;
        context=LSFG_3_1::createContextFromAHB(in0,in1,outputs,{uint32_t(width),uint32_t(height)},VK_FORMAT_R16G16B16A16_SFLOAT);
    } catch(...) {LSFG_3_1::finalize();throw;}
}
FrameGenerator::~FrameGenerator() {
    if(context>=0) {try{LSFG_3_1::deleteContext(context);}catch(...){}}
    if(initialized) {try{LSFG_3_1::finalize();}catch(...){}}
}
void FrameGenerator::submit() {
    LSFG_3_1::presentContext(context,-1,{}); LSFG_3_1::waitContext(context); ++pairs;
}
}

void jub::FrameGenerator::reset() {
    if(context>=0) LSFG_3_1::deleteContext(context);
    context=-1;
    context=LSFG_3_1::createContextFromAHB(input0,input1,outputBuffers,
        {uint32_t(width),uint32_t(height)},VK_FORMAT_R16G16B16A16_SFLOAT);
    pairs=0;
}
