#pragma once
#include <android/hardware_buffer.h>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>
#include <unordered_map>
#include <vector>

namespace jub {
class ShaderLibrary {
    std::unordered_map<uint32_t,std::vector<uint8_t>> resources;
public:
    explicit ShaderLibrary(const std::string& dllPath);
    std::vector<uint8_t> get(const std::string& name) const;
};
class FrameGenerator {
    bool initialized{};
    int32_t context{-1};
    uint64_t pairs{};
    ShaderLibrary shaders;
    int width{},height{};
    AHardwareBuffer* input0{};
    AHardwareBuffer* input1{};
    std::vector<AHardwareBuffer*> outputBuffers;
public:
    FrameGenerator(const std::string& dllPath,int width,int height,int multiplier,
        AHardwareBuffer* input0,AHardwareBuffer* input1,const std::vector<AHardwareBuffer*>& outputs);
    ~FrameGenerator();
    FrameGenerator(const FrameGenerator&)=delete;
    FrameGenerator& operator=(const FrameGenerator&)=delete;
    void submit();
    void reset();
    uint64_t count() const {return pairs;}
};
}
