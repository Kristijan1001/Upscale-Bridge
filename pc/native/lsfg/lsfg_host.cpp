/* SPDX-License-Identifier: GPL-3.0-or-later
 * In-pipeline video-frame adapter for the lsfg-vk Windows backend by PancakeTAS
 * and 56TR. Shaders are read from the user's installed Lossless.dll at runtime.
 */
#include "lsfg_host.h"

#include <lsfg-vk-backend/lsfgvk.hpp>
#include <lsfg-vk-common/vulkan/image.hpp>
#include <lsfg-vk-common/vulkan/timeline_semaphore.hpp>
#include <lsfg-vk-common/vulkan/vulkan.hpp>

#include <algorithm>
#include <array>
#include <bitset>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <filesystem>
#include <limits>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace {
constexpr uint64_t GPU_TIMEOUT_NS = 30ULL * 1000 * 1000 * 1000;

/* Row-parallel CPU staging. A 4K RGBA16F frame is 66 MB; one thread spends
 * ~9 ms interleaving it, which serializes the whole video pipeline. */
template <class Body>
void parallel_rows(int rows, Body&& body) {
    const unsigned hardware = std::max(1u, std::thread::hardware_concurrency());
    const int workers = std::clamp(int(std::min(hardware, 8u)), 1, std::max(1, rows / 64));
    if (workers <= 1) { body(0, rows); return; }
    const int chunk = (rows + workers - 1) / workers;
    std::exception_ptr failure;
    std::mutex failure_mutex;
    auto guarded = [&](int begin, int end) {
        try { body(begin, end); }
        catch (...) {
            std::lock_guard<std::mutex> lock(failure_mutex);
            if (!failure) failure = std::current_exception();
        }
    };
    std::vector<std::thread> threads;
    threads.reserve(size_t(workers - 1));
    for (int worker = 1; worker < workers; ++worker) {
        const int begin = worker * chunk, end = std::min(rows, begin + chunk);
        if (begin < end) threads.emplace_back(guarded, begin, end);
    }
    guarded(0, std::min(rows, chunk));
    for (auto& thread : threads) thread.join();
    if (failure) std::rethrow_exception(failure);
}

void check(VkResult result, const char* operation) {
    if (result != VK_SUCCESS)
        throw std::runtime_error(std::string(operation) + " failed (Vulkan " +
                                 std::to_string(result) + ")");
}

void error_text(char* destination, size_t capacity, const char* message) noexcept {
    if (!destination || !capacity) return;
    const size_t length = std::min(capacity - 1, std::strlen(message));
    std::memcpy(destination, message, length);
    destination[length] = '\0';
}

struct SharedHandle {
    HANDLE value{};
    SharedHandle() = default;
    SharedHandle(const SharedHandle&) = delete;
    SharedHandle& operator=(const SharedHandle&) = delete;
    ~SharedHandle() { clear(); }
    void clear() noexcept {
        if (value) CloseHandle(value);
        value = nullptr;
    }
};

/* Coherent staging memory avoids per-frame map/unmap and implicit cache flushes. */
class MappedBuffer {
public:
    MappedBuffer(const vk::Vulkan& vulkan, size_t size, VkBufferUsageFlags usage,
                 bool cpu_reads = false)
        : vk(vulkan), size(size) {
        try {
            const VkBufferCreateInfo description{
                .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                .size = size,
                .usage = usage,
                .sharingMode = VK_SHARING_MODE_EXCLUSIVE
            };
            check(vk.df().CreateBuffer(vk.dev(), &description, nullptr, &buffer), "Create staging buffer");
            VkMemoryRequirements requirements{};
            vk.df().GetBufferMemoryRequirements(vk.dev(), buffer, &requirements);
            /* The first HOST_VISIBLE type on discrete GPUs may be uncached BAR
             * memory. Sequential writes are fine there; reading RGB components
             * individually can take hundreds of milliseconds. Prefer cached
             * system memory for a GPU -> CPU transfer. Coherence is required so
             * the fence plus host barrier is sufficient before CPU reads. */
            VkPhysicalDeviceMemoryProperties properties{};
            vk.fi().GetPhysicalDeviceMemoryProperties(vk.physdev(), &properties);
            std::optional<uint32_t> index;
            int best_rank = -1;
            constexpr auto required = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                      VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
            for (uint32_t i = 0; i < properties.memoryTypeCount; ++i) {
                const auto flags = properties.memoryTypes[i].propertyFlags;
                if (!(requirements.memoryTypeBits & (1u << i)) ||
                    (flags & required) != required) continue;
                const int rank = cpu_reads && (flags & VK_MEMORY_PROPERTY_HOST_CACHED_BIT) ? 2 : 1;
                if (rank > best_rank) { best_rank = rank; index = i; memory_flags = flags; }
            }
            if (!index) throw std::runtime_error("No host-visible coherent GPU memory is available");
            const VkMemoryAllocateInfo allocation{
                .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                .allocationSize = requirements.size,
                .memoryTypeIndex = *index
            };
            check(vk.df().AllocateMemory(vk.dev(), &allocation, nullptr, &memory), "Allocate staging memory");
            check(vk.df().BindBufferMemory(vk.dev(), buffer, memory, 0), "Bind staging memory");
            void* mapping{};
            check(vk.df().MapMemory(vk.dev(), memory, 0, size, 0, &mapping), "Map staging memory");
            data = static_cast<uint8_t*>(mapping);
        } catch (...) {
            close();
            throw;
        }
    }
    ~MappedBuffer() { close(); }
    MappedBuffer(const MappedBuffer&) = delete;
    MappedBuffer& operator=(const MappedBuffer&) = delete;
    VkBuffer handle() const { return buffer; }
    uint8_t* bytes() const { return data; }
    VkMemoryPropertyFlags flags() const { return memory_flags; }
private:
    void close() noexcept {
        if (data) vk.df().UnmapMemory(vk.dev(), memory);
        if (buffer) vk.df().DestroyBuffer(vk.dev(), buffer, nullptr);
        if (memory) vk.df().FreeMemory(vk.dev(), memory, nullptr);
        data = nullptr; buffer = VK_NULL_HANDLE; memory = VK_NULL_HANDLE;
    }
    const vk::Vulkan& vk;
    size_t size;
    VkBuffer buffer{};
    VkDeviceMemory memory{};
    uint8_t* data{};
    VkMemoryPropertyFlags memory_flags{};
};

class TransferCommands {
public:
    explicit TransferCommands(const vk::Vulkan& vulkan) : vk(vulkan) {
        const VkCommandBufferAllocateInfo allocation{
            .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
            .commandPool = vk.cmdpool(),
            .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
            .commandBufferCount = 1
        };
        check(vk.df().AllocateCommandBuffers(vk.dev(), &allocation, &command), "Allocate transfer commands");
        const VkFenceCreateInfo description{.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        const auto result = vk.df().CreateFence(vk.dev(), &description, nullptr, &fence);
        if (result != VK_SUCCESS) {
            vk.df().FreeCommandBuffers(vk.dev(), vk.cmdpool(), 1, &command);
            command = VK_NULL_HANDLE;
            check(result, "Create transfer fence");
        }
    }
    ~TransferCommands() {
        if (fence) vk.df().DestroyFence(vk.dev(), fence, nullptr);
        if (command) vk.df().FreeCommandBuffers(vk.dev(), vk.cmdpool(), 1, &command);
    }
    VkCommandBuffer begin() {
        check(vk.df().ResetFences(vk.dev(), 1, &fence), "Reset transfer fence");
        const VkCommandBufferBeginInfo description{
            .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
            .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT
        };
        check(vk.df().BeginCommandBuffer(command, &description), "Begin transfer commands");
        return command;
    }
    void finish(VkSemaphore wait = VK_NULL_HANDLE, uint64_t wait_value = 0,
                VkSemaphore signal = VK_NULL_HANDLE, uint64_t signal_value = 0) {
        check(vk.df().EndCommandBuffer(command), "End transfer commands");
        const VkTimelineSemaphoreSubmitInfo timeline{
            .sType = VK_STRUCTURE_TYPE_TIMELINE_SEMAPHORE_SUBMIT_INFO,
            .waitSemaphoreValueCount = wait ? 1u : 0u,
            .pWaitSemaphoreValues = wait ? &wait_value : nullptr,
            .signalSemaphoreValueCount = signal ? 1u : 0u,
            .pSignalSemaphoreValues = signal ? &signal_value : nullptr
        };
        const VkPipelineStageFlags stage = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
        const VkSubmitInfo submission{
            .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
            .pNext = (wait || signal) ? &timeline : nullptr,
            .waitSemaphoreCount = wait ? 1u : 0u,
            .pWaitSemaphores = wait ? &wait : nullptr,
            .pWaitDstStageMask = wait ? &stage : nullptr,
            .commandBufferCount = 1,
            .pCommandBuffers = &command,
            .signalSemaphoreCount = signal ? 1u : 0u,
            .pSignalSemaphores = signal ? &signal : nullptr
        };
        check(vk.df().QueueSubmit(vk.queue(), 1, &submission, fence), "Submit transfer commands");
        check(vk.df().WaitForFences(vk.dev(), 1, &fence, VK_TRUE, GPU_TIMEOUT_NS), "Wait for GPU transfer");
    }
private:
    const vk::Vulkan& vk;
    VkCommandBuffer command{};
    VkFence fence{};
};

VkImageMemoryBarrier image_barrier(VkImage image, VkAccessFlags from, VkAccessFlags to,
                                  VkImageLayout old_layout = VK_IMAGE_LAYOUT_GENERAL) {
    return VkImageMemoryBarrier{
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = from,
        .dstAccessMask = to,
        .oldLayout = old_layout,
        .newLayout = VK_IMAGE_LAYOUT_GENERAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = image,
        .subresourceRange = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT, .levelCount = 1, .layerCount = 1}
    };
}

} // namespace

struct LSFGHost {
    int width, height, multiplier, bytes_per_component;
    float flow_scale;
    bool performance;
    lsfgvk::backend::Algorithm algorithm;
    size_t row_bytes, frame_bytes;
    std::mutex mutex;
    bool primed = false;
    bool failed = false;
    const bool diagnostics = [] {
        const char* setting = std::getenv("JUB_LSFG_DIAGNOSTICS");
        return setting && *setting && std::strcmp(setting, "0") != 0;
    }();
    LSFGHostTimings timings{};
    uint64_t next_timeline = 1;
    uint64_t real_frame_index = 0;
    std::unique_ptr<vk::Vulkan> vk;
    SharedHandle source_handles[2];
    std::array<SharedHandle, 3> output_handles;
    SharedHandle sync_handle;
    std::array<std::unique_ptr<vk::Image>, 2> sources;
    std::vector<std::unique_ptr<vk::Image>> outputs;
    std::unique_ptr<vk::TimelineSemaphore> sync;
    std::unique_ptr<lsfgvk::backend::Instance> backend;
    lsfgvk::backend::Context* context{};
    std::unique_ptr<MappedBuffer> upload;
    std::unique_ptr<MappedBuffer> readback;
    std::unique_ptr<TransferCommands> commands;
    PFN_vkCmdCopyImageToBuffer copy_image_to_buffer{};
    /* True while sources[previous_slot()] holds the last pair's `next` frame,
     * i.e. a sequential caller's next `prev` is already on the GPU. */
    bool resident_next = false;
    std::vector<uint8_t> cached_readback;

    using Clock = std::chrono::steady_clock;
    Clock::time_point stamp() const { return diagnostics ? Clock::now() : Clock::time_point{}; }
    void elapsed(Clock::time_point start, uint64_t& total) const {
        if (diagnostics)
            total += uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count());
    }

    LSFGHost(const char* dll_path, int w, int h, int m, float flow, bool perf, int pixel_type, int which)
        : width(w), height(h), multiplier(m), bytes_per_component(pixel_type ? 2 : 1),
          flow_scale(flow), performance(perf),
          algorithm(which == LSFG_HOST_LSFG_4 ? lsfgvk::backend::Algorithm::LSFG_4
                                              : lsfgvk::backend::Algorithm::LSFG_3_1), row_bytes(size_t(w) * 4 * bytes_per_component),
          frame_bytes(row_bytes * size_t(h)) {
        if (!dll_path || !*dll_path) throw std::runtime_error("Lossless.dll path is missing");
        if (w < 64 || h < 64 || w > 16384 || h > 16384)
            throw std::runtime_error("LSFG dimensions must be between 64 and 16384 pixels");
        if (m < 2 || m > 4) throw std::runtime_error("LSFG multiplier must be 2, 3 or 4");
        if (!std::isfinite(flow) || flow < 0.25f || flow > 1.0f)
            throw std::runtime_error("LSFG flow scale must be between 0.25 and 1.0");
        if (pixel_type != LSFG_HOST_RGBA8 && pixel_type != LSFG_HOST_RGBA16F)
            throw std::runtime_error("Unsupported LSFG pixel type");
        if (which != LSFG_HOST_LSFG_3_1 && which != LSFG_HOST_LSFG_4)
            throw std::runtime_error("Unknown LSFG version");
        if (float(w) * flow < 64 || float(h) * flow < 64)
            throw std::runtime_error("LSFG motion-flow dimensions must be at least 64 pixels");
        const auto path = std::filesystem::u8path(dll_path);
        if (!std::filesystem::is_regular_file(path)) throw std::runtime_error("Lossless.dll does not exist");

        std::string gpu_name;
        vk = std::make_unique<vk::Vulkan>(
            "Upscale Bridge LSFG", vk::version{1, 0, 0}, "LSFG video host", vk::version{1, 0, 0},
            [&gpu_name](const vk::VulkanInstanceFuncs& funcs, const std::vector<VkPhysicalDevice>& devices) {
                if (devices.empty()) throw std::runtime_error("No Vulkan GPU is available");
                VkPhysicalDevice chosen = devices.front();
                int best = -1;
                for (auto device : devices) {
                    VkPhysicalDeviceProperties2 properties{.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2};
                    funcs.GetPhysicalDeviceProperties2(device, &properties);
                    const int rank = properties.properties.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU ? 2 : 1;
                    if (rank > best) { chosen = device; best = rank; gpu_name = properties.properties.deviceName; }
                }
                return chosen;
            });
        copy_image_to_buffer = reinterpret_cast<PFN_vkCmdCopyImageToBuffer>(
            vk->fi().GetDeviceProcAddr(vk->dev(), "vkCmdCopyImageToBuffer"));
        if (!copy_image_to_buffer) throw std::runtime_error("Vulkan image readback is unavailable");
        const VkExtent2D extent{uint32_t(width), uint32_t(height)};
        const VkFormat format = bytes_per_component == 2 ? VK_FORMAT_R16G16B16A16_SFLOAT : VK_FORMAT_R8G8B8A8_UNORM;
        for (size_t i = 0; i < 2; ++i)
            sources[i] = std::make_unique<vk::Image>(*vk, extent, format,
                VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_STORAGE_BIT,
                std::nullopt, &source_handles[i].value);
        for (int i = 0; i < multiplier - 1; ++i)
            outputs.emplace_back(std::make_unique<vk::Image>(*vk, extent, format,
                VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_STORAGE_BIT,
                std::nullopt, &output_handles[i].value));
        upload = std::make_unique<MappedBuffer>(*vk, frame_bytes * 2, VK_BUFFER_USAGE_TRANSFER_SRC_BIT);
        readback = std::make_unique<MappedBuffer>(*vk, frame_bytes * (multiplier - 1), VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        timings.upload_memory_flags = upload->flags();
        timings.readback_memory_flags = readback->flags();
        if (!(readback->flags() & VK_MEMORY_PROPERTY_HOST_CACHED_BIT))
            cached_readback.resize(frame_bytes * (multiplier - 1));
        commands = std::make_unique<TransferCommands>(*vk);
        initialize_image_layouts();
        backend = std::make_unique<lsfgvk::backend::Instance>(
            [gpu_name](const std::string& name, std::pair<const std::string&, const std::string&>,
                       const std::optional<std::string>&) { return name == gpu_name; }, path, false, algorithm);
        create_context();
    }

    ~LSFGHost() {
        try { if (context && backend) backend->closeContext(*context); } catch (...) {}
        context = nullptr;
        try { if (vk) vk->df().DeviceWaitIdle(vk->dev()); } catch (...) {}
        backend.reset();
    }

    void initialize_image_layouts() {
        const auto command = commands->begin();
        std::vector<VkImageMemoryBarrier> barriers;
        for (const auto& source : sources)
            barriers.push_back(image_barrier(source->handle(), 0, VK_ACCESS_TRANSFER_WRITE_BIT, VK_IMAGE_LAYOUT_UNDEFINED));
        for (const auto& output : outputs)
            barriers.push_back(image_barrier(output->handle(), 0, VK_ACCESS_MEMORY_READ_BIT, VK_IMAGE_LAYOUT_UNDEFINED));
        vk->df().CmdPipelineBarrier(command, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT,
                                   0, 0, nullptr, 0, nullptr, uint32_t(barriers.size()), barriers.data());
        commands->finish();
    }

    void create_context() {
        sync_handle.clear();
        sync = std::make_unique<vk::TimelineSemaphore>(*vk, 0, std::nullopt, &sync_handle.value);
        std::vector<lsfgvk::backend::ShareHandle> destinations;
        for (int i = 0; i < multiplier - 1; ++i) destinations.push_back(output_handles[i].value);
        context = &backend->openContext({source_handles[0].value, source_handles[1].value}, destinations,
            sync_handle.value, uint32_t(width), uint32_t(height), bytes_per_component == 2,
            1.0f / flow_scale, performance);
        primed = false;
        failed = false;
        resident_next = false;
        next_timeline = 1;
        real_frame_index = 0;
    }

    void reset() {
        if (context) backend->closeContext(*context);
        context = nullptr;
        sync.reset();
        create_context();
        ++timings.resets;
    }

    VkBufferImageCopy region(size_t offset) const {
        return VkBufferImageCopy{
            .bufferOffset = offset,
            .imageSubresource = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT, .layerCount = 1},
            .imageExtent = {uint32_t(width), uint32_t(height), 1}
        };
    }

    /* The backend alternates its two source images: the newest real frame goes
     * to next_slot(), and previous_slot() holds the frame before it. Staging
     * memory uses the same slot numbering. */
    size_t next_slot() const { return size_t(real_frame_index % 2); }
    size_t previous_slot() const { return 1 - next_slot(); }
    uint8_t* staging(size_t slot) const { return upload->bytes() + slot * frame_bytes; }

    /* Copy staged frames, given as (staging slot, image slot), into the source
     * images and signal the timeline value the backend waits on. */
    void submit_staged(const std::vector<std::pair<size_t, size_t>>& copies) {
        const auto command = commands->begin();
        std::vector<VkImageMemoryBarrier> before, after;
        for (const auto& item : copies) {
            const auto image = sources[item.second]->handle();
            before.push_back(image_barrier(image, VK_ACCESS_MEMORY_READ_BIT, VK_ACCESS_TRANSFER_WRITE_BIT));
            after.push_back(image_barrier(image, VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT));
        }
        vk->df().CmdPipelineBarrier(command, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                                   0, 0, nullptr, 0, nullptr, uint32_t(before.size()), before.data());
        for (const auto& item : copies) {
            const auto copy = region(item.first * frame_bytes);
            vk->df().CmdCopyBufferToImage(command, upload->handle(), sources[item.second]->handle(),
                                         VK_IMAGE_LAYOUT_GENERAL, 1, &copy);
        }
        vk->df().CmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                                   0, 0, nullptr, 0, nullptr, uint32_t(after.size()), after.data());
        commands->finish(VK_NULL_HANDLE, 0, sync->handle(), next_timeline);
    }

    void generate(bool was_uploaded) {
        if (!was_uploaded) sync->signal(*vk, next_timeline);
        backend->scheduleFrames(*context);
        const uint64_t completed_value = next_timeline + uint64_t(multiplier - 1);
        if (!sync->wait(*vk, completed_value, GPU_TIMEOUT_NS))
            throw std::runtime_error("Timed out waiting for LSFG generated frames");
        next_timeline += uint64_t(multiplier);
        ++real_frame_index;
    }

    /* stage_previous/stage_next write one packed RGBA frame into a staging slot.
     * When `continuing`, the caller asserts that `previous` is the `next` frame
     * of the immediately preceding successful pair; that frame is still in its
     * source image, so it is neither re-staged nor re-uploaded. */
    template <class StagePrevious, class StageNext>
    void process(bool continuing, StagePrevious&& stage_previous, StageNext&& stage_next) {
        if (failed || !context) throw std::runtime_error("LSFG context needs a reset after an earlier failure");
        try {
            bool previous_resident = continuing && resident_next;
            resident_next = false;
            if (!primed) {
                const auto started = stamp();
                /* LSFG 3.1: three repeated predecessor frames initialize the complete
                 * 3-deep optical-flow history. LSFG 4 only looks one frame back, and
                 * its overlay detector remembers what stands still: repeating a frame
                 * would teach it that the whole picture is an overlay. None of these
                 * warm-up outputs are exposed. */
                const int warmup = algorithm == lsfgvk::backend::Algorithm::LSFG_4 ? 1 : 3;
                stage_previous(staging(0));
                submit_staged({{0, 0}, {0, 1}});
                for (int i = 0; i < warmup; ++i) generate(i == 0);
                primed = true;
                timings.warmup_frames += warmup;
                elapsed(started, timings.warmup_ns);
                previous_resident = true;  // both source images now hold `previous`
            }
            const size_t previous_index = previous_slot(), next_index = next_slot();
            auto started = stamp();
            if (!previous_resident) stage_previous(staging(previous_index));
            stage_next(staging(next_index));
            elapsed(started, timings.pack_ns);
            started = stamp();
            if (previous_resident) submit_staged({{next_index, next_index}});
            else submit_staged({{previous_index, previous_index}, {next_index, next_index}});
            elapsed(started, timings.upload_ns);
            started = stamp();
            generate(true);
            elapsed(started, timings.generate_ns);
            started = stamp();
            copy_generated_to_host();
            elapsed(started, timings.readback_ns);
            ++timings.pairs;
            resident_next = true;
        } catch (...) { failed = true; resident_next = false; throw; }
    }

    void copy_generated_to_host() {
        const auto command = commands->begin();
        std::vector<VkImageMemoryBarrier> before;
        for (const auto& output : outputs)
            before.push_back(image_barrier(output->handle(), VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT));
        vk->df().CmdPipelineBarrier(command, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                                   0, 0, nullptr, 0, nullptr, uint32_t(before.size()), before.data());
        for (size_t i = 0; i < outputs.size(); ++i) {
            const auto copy = region(i * frame_bytes);
            copy_image_to_buffer(command, outputs[i]->handle(), VK_IMAGE_LAYOUT_GENERAL, readback->handle(), 1, &copy);
        }
        const VkBufferMemoryBarrier host_barrier{
            .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER,
            .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
            .dstAccessMask = VK_ACCESS_HOST_READ_BIT,
            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .buffer = readback->handle(),
            .offset = 0, .size = VK_WHOLE_SIZE
        };
        vk->df().CmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                                   0, 0, nullptr, 1, &host_barrier, 0, nullptr);
        commands->finish(sync->handle(), next_timeline - 1);
        /* A rare device with no cached coherent type still gets one contiguous
         * read into ordinary CPU memory, instead of millions of uncached loads. */
        if (!cached_readback.empty())
            std::memcpy(cached_readback.data(), readback->bytes(), cached_readback.size());
    }

    const uint8_t* readable_bytes() const {
        return cached_readback.empty() ? readback->bytes() : cached_readback.data();
    }

    void validate_planes(const void* const planes[3], const ptrdiff_t strides[3]) const {
        const ptrdiff_t plane_row_bytes = ptrdiff_t(width * bytes_per_component);
        if (!planes || !strides) throw std::runtime_error("Missing LSFG input planes");
        for (int plane = 0; plane < 3; ++plane)
            if (!planes[plane] || strides[plane] < plane_row_bytes)
                throw std::runtime_error("Invalid planar LSFG input buffer or stride");
    }

    /* Interleave planar R,G,B into packed RGBA staging rows (alpha = 1.0). */
    void pack(const void* const planes[3], const ptrdiff_t strides[3], uint8_t* packed) const {
        parallel_rows(height, [&](int first, int last) {
            for (int y = first; y < last; ++y) {
                std::array<const uint8_t*, 3> source;
                for (int p = 0; p < 3; ++p)
                    source[p] = static_cast<const uint8_t*>(planes[p]) + size_t(y) * strides[p];
                auto* destination = packed + size_t(y) * row_bytes;
                if (bytes_per_component == 1) {
                    for (int x = 0; x < width; ++x) {
                        destination[x * 4] = source[0][x];
                        destination[x * 4 + 1] = source[1][x];
                        destination[x * 4 + 2] = source[2][x];
                        destination[x * 4 + 3] = 255;
                    }
                } else {
                    std::array<const uint16_t*, 3> half;
                    for (int p = 0; p < 3; ++p) half[p] = reinterpret_cast<const uint16_t*>(source[p]);
                    auto* out = reinterpret_cast<uint16_t*>(destination);
                    for (int x = 0; x < width; ++x) {
                        out[x * 4] = half[0][x];
                        out[x * 4 + 1] = half[1][x];
                        out[x * 4 + 2] = half[2][x];
                        out[x * 4 + 3] = 0x3c00;
                    }
                }
            }
        });
    }

    void copy_packed(const uint8_t* source, ptrdiff_t stride, uint8_t* packed) const {
        parallel_rows(height, [&](int first, int last) {
            for (int y = first; y < last; ++y)
                std::memcpy(packed + size_t(y) * row_bytes, source + size_t(y) * stride, row_bytes);
        });
    }

    void validate_outputs(void* const planes[], const ptrdiff_t strides[]) const {
        const ptrdiff_t plane_row_bytes = ptrdiff_t(width * bytes_per_component);
        if (!planes || !strides) throw std::runtime_error("Missing LSFG output planes");
        for (int i = 0; i < (multiplier - 1) * 3; ++i)
            if (!planes[i] || strides[i] < plane_row_bytes)
                throw std::runtime_error("Invalid planar LSFG output buffer or stride");
    }

    void unpack(void* const planes[], const ptrdiff_t strides[]) const {
        for (int phase = 0; phase < multiplier - 1; ++phase)
            parallel_rows(height, [&](int first, int last) {
                for (int y = first; y < last; ++y) {
                    const auto* source = readable_bytes() + size_t(phase) * frame_bytes + size_t(y) * row_bytes;
                    std::array<uint8_t*, 3> destination;
                    for (int p = 0; p < 3; ++p)
                        destination[p] = static_cast<uint8_t*>(planes[phase * 3 + p]) + size_t(y) * strides[phase * 3 + p];
                    if (bytes_per_component == 1) {
                        for (int x = 0; x < width; ++x) {
                            destination[0][x] = source[x * 4];
                            destination[1][x] = source[x * 4 + 1];
                            destination[2][x] = source[x * 4 + 2];
                        }
                    } else {
                        const auto* in = reinterpret_cast<const uint16_t*>(source);
                        std::array<uint16_t*, 3> half;
                        for (int p = 0; p < 3; ++p) half[p] = reinterpret_cast<uint16_t*>(destination[p]);
                        for (int x = 0; x < width; ++x) {
                            half[0][x] = in[x * 4];
                            half[1][x] = in[x * 4 + 1];
                            half[2][x] = in[x * 4 + 2];
                        }
                    }
                }
            });
    }
};

namespace {
int process_planar(LSFGHost* host, const void* const prev_planes[3], const ptrdiff_t prev_strides[3],
                   const void* const next_planes[3], const ptrdiff_t next_strides[3], bool continuing,
                   void* const out_planes[], const ptrdiff_t out_strides[], char* error, size_t error_capacity) {
    error_text(error, error_capacity, "");
    try {
        if (!host) throw std::runtime_error("LSFG context is missing");
        std::lock_guard<std::mutex> lock(host->mutex);
        /* Validate every buffer before scheduling so a caller error cannot
         * consume a real-frame history slot and silently break the next pair. */
        host->validate_outputs(out_planes, out_strides);
        host->validate_planes(prev_planes, prev_strides);
        host->validate_planes(next_planes, next_strides);
        host->process(continuing,
            [&](uint8_t* staged) { host->pack(prev_planes, prev_strides, staged); },
            [&](uint8_t* staged) { host->pack(next_planes, next_strides, staged); });
        const auto started = host->stamp();
        host->unpack(out_planes, out_strides);
        host->elapsed(started, host->timings.unpack_ns);
        return 1;
    } catch (const std::exception& failure) { error_text(error, error_capacity, failure.what()); }
    catch (...) { error_text(error, error_capacity, "Unexpected native planar LSFG processing failure"); }
    return 0;
}
} // namespace

extern "C" {

LSFGHost* lsfg_host_create(const char* dll_path_utf8, int width, int height, int multiplier,
                          float flow_scale, int performance_mode, int pixel_type,
                          char* error, size_t error_capacity) {
    return lsfg_host_create_algorithm(dll_path_utf8, width, height, multiplier, flow_scale,
        performance_mode, pixel_type, LSFG_HOST_LSFG_3_1, error, error_capacity);
}

LSFGHost* lsfg_host_create_algorithm(const char* dll_path_utf8, int width, int height, int multiplier,
                          float flow_scale, int performance_mode, int pixel_type, int algorithm,
                          char* error, size_t error_capacity) {
    error_text(error, error_capacity, "");
    try { return new LSFGHost(dll_path_utf8, width, height, multiplier, flow_scale,
                              performance_mode != 0, pixel_type, algorithm); }
    catch (const std::exception& failure) { error_text(error, error_capacity, failure.what()); }
    catch (...) { error_text(error, error_capacity, "Unexpected native LSFG initialization failure"); }
    return nullptr;
}

int lsfg_host_process_pair(LSFGHost* host, const void* prev, ptrdiff_t prev_stride,
                          const void* next, ptrdiff_t next_stride, void* out,
                          ptrdiff_t out_stride, size_t out_phase_stride, char* error, size_t error_capacity) {
    error_text(error, error_capacity, "");
    try {
        if (!host) throw std::runtime_error("LSFG context is missing");
        std::lock_guard<std::mutex> lock(host->mutex);
        if (!out || out_stride < ptrdiff_t(host->row_bytes) ||
            out_phase_stride < size_t(out_stride) * size_t(host->height))
            throw std::runtime_error("Invalid packed LSFG output buffer or stride");
        if (!prev || !next || prev_stride < ptrdiff_t(host->row_bytes) || next_stride < ptrdiff_t(host->row_bytes))
            throw std::runtime_error("Invalid packed LSFG input buffer or stride");
        host->process(false,
            [&](uint8_t* staged) { host->copy_packed(static_cast<const uint8_t*>(prev), prev_stride, staged); },
            [&](uint8_t* staged) { host->copy_packed(static_cast<const uint8_t*>(next), next_stride, staged); });
        const auto started = host->stamp();
        for (int phase = 0; phase < host->multiplier - 1; ++phase)
            for (int y = 0; y < host->height; ++y)
                std::memcpy(static_cast<uint8_t*>(out) + size_t(phase) * out_phase_stride + size_t(y) * out_stride,
                            host->readable_bytes() + size_t(phase) * host->frame_bytes + size_t(y) * host->row_bytes,
                            host->row_bytes);
        host->elapsed(started, host->timings.unpack_ns);
        return 1;
    } catch (const std::exception& failure) { error_text(error, error_capacity, failure.what()); }
    catch (...) { error_text(error, error_capacity, "Unexpected native LSFG frame-processing failure"); }
    return 0;
}

int lsfg_host_process_planar(LSFGHost* host,
        const void* const prev_planes[3], const ptrdiff_t prev_strides[3],
        const void* const next_planes[3], const ptrdiff_t next_strides[3],
        void* const out_planes[], const ptrdiff_t out_strides[], char* error, size_t error_capacity) {
    return process_planar(host, prev_planes, prev_strides, next_planes, next_strides, false,
                          out_planes, out_strides, error, error_capacity);
}

int lsfg_host_process_planar_sequential(LSFGHost* host,
        const void* const prev_planes[3], const ptrdiff_t prev_strides[3],
        const void* const next_planes[3], const ptrdiff_t next_strides[3], int continuing,
        void* const out_planes[], const ptrdiff_t out_strides[], char* error, size_t error_capacity) {
    return process_planar(host, prev_planes, prev_strides, next_planes, next_strides, continuing != 0,
                          out_planes, out_strides, error, error_capacity);
}

int lsfg_host_process_staged(LSFGHost* host, int continuing, LSFGHostStage stage, LSFGHostRead read,
                             void* user, char* error, size_t error_capacity) {
    error_text(error, error_capacity, "");
    try {
        if (!host) throw std::runtime_error("LSFG context is missing");
        if (!stage || !read) throw std::runtime_error("LSFG staging callbacks are missing");
        std::lock_guard<std::mutex> lock(host->mutex);
        host->process(continuing != 0,
            [&](uint8_t* staged) { stage(user, 0, staged, host->row_bytes); },
            [&](uint8_t* staged) { stage(user, 1, staged, host->row_bytes); });
        const auto started = host->stamp();
        for (int phase = 0; phase < host->multiplier - 1; ++phase)
            read(user, phase, host->readable_bytes() + size_t(phase) * host->frame_bytes, host->row_bytes);
        host->elapsed(started, host->timings.unpack_ns);
        return 1;
    } catch (const std::exception& failure) { error_text(error, error_capacity, failure.what()); }
    catch (...) { error_text(error, error_capacity, "Unexpected native staged LSFG processing failure"); }
    return 0;
}

int lsfg_host_reset(LSFGHost* host, char* error, size_t error_capacity) {
    error_text(error, error_capacity, "");
    try {
        if (!host) throw std::runtime_error("LSFG context is missing");
        std::lock_guard<std::mutex> lock(host->mutex);
        host->reset();
        return 1;
    } catch (const std::exception& failure) { error_text(error, error_capacity, failure.what()); }
    catch (...) { error_text(error, error_capacity, "Unexpected native LSFG reset failure"); }
    return 0;
}

void lsfg_host_destroy(LSFGHost* host) { delete host; }
uint32_t lsfg_host_abi_version(void) { return 3; }

int lsfg_host_get_timings(LSFGHost* host, LSFGHostTimings* timings, size_t timings_capacity) {
    if (!host || !timings || timings_capacity < sizeof(LSFGHostTimings)) return 0;
    std::lock_guard<std::mutex> lock(host->mutex);
    *timings = host->timings;
    return 1;
}

} // extern "C"
