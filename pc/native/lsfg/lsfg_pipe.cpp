/* SPDX-License-Identifier: GPL-3.0-or-later
 * jub_lsfg_pipe: streaming LSFG 3.1 / LSFG 4 stage for the Upscale Bridge PC worker.
 *
 * stdin:  raw yuv420p10le frames (BT.709, limited range, left-sited chroma),
 *         exactly --width x --height, as produced by the worker's libplacebo
 *         render (after every GLSL recipe stage).
 * stdout: f0, g0.1 .. g0.(M-1), f1, g1.1 .., i.e. multiplier-1 generated frames
 *         between consecutive originals. Originals pass through byte-exact. The
 *         last original is repeated multiplier-1 times so the output always has
 *         exactly multiplier x the input frame count (duration stays aligned
 *         with copied audio).
 *
 * Generating after the shaders means recipe stages never run on generated
 * frames; motion is estimated at --flow of the frame size. Shaders are read
 * from the owner's Lossless.dll in memory (see lsfg_host.cpp).
 */
#include "lsfg_host.h"

#include <windows.h>
#include <shellapi.h>
#include <immintrin.h>

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <exception>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {

[[noreturn]] void fatal(int code, const std::string& message) {
    std::fprintf(stderr, "jub_lsfg_pipe: %s\n", message.c_str());
    std::fflush(stderr);
    ExitProcess(UINT(code));
}

template <class Body>
void parallel_rows(int rows, Body&& body) {
    const unsigned hardware = std::max(1u, std::thread::hardware_concurrency());
    const int workers = std::clamp(int(std::min(hardware, 8u)), 1, std::max(1, rows / 32));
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
    for (int worker = 1; worker < workers; ++worker) {
        const int begin = worker * chunk, end = std::min(rows, begin + chunk);
        if (begin < end) threads.emplace_back(guarded, begin, end);
    }
    guarded(0, std::min(rows, chunk));
    for (auto& thread : threads) thread.join();
    if (failure) std::rethrow_exception(failure);
}

using Buffer = std::vector<uint8_t>;
using Frame = std::shared_ptr<Buffer>;

/* Recycles frame-sized buffers; queue capacities bound how many exist. */
class Pool {
public:
    explicit Pool(size_t bytes) : bytes(bytes) {}
    Frame get() {
        Buffer* item = nullptr;
        {
            std::lock_guard<std::mutex> lock(mutex);
            if (!free.empty()) { item = free.back().release(); free.pop_back(); }
        }
        if (!item) item = new Buffer(bytes);
        return Frame(item, [this](Buffer* done) {
            std::lock_guard<std::mutex> lock(mutex);
            free.emplace_back(done);
        });
    }
private:
    size_t bytes;
    std::mutex mutex;
    std::vector<std::unique_ptr<Buffer>> free;
};

template <class T>
class Queue {
public:
    explicit Queue(size_t capacity) : capacity(capacity) {}
    void push(T item) {
        std::unique_lock<std::mutex> lock(mutex);
        not_full.wait(lock, [&] { return items.size() < capacity; });
        items.push_back(std::move(item));
        not_empty.notify_one();
    }
    /* Remaining items drain after close(); then an empty optional. */
    std::optional<T> pop() {
        std::unique_lock<std::mutex> lock(mutex);
        not_empty.wait(lock, [&] { return !items.empty() || closed; });
        if (items.empty()) return std::nullopt;
        T item = std::move(items.front());
        items.pop_front();
        not_full.notify_one();
        return item;
    }
    void close() {
        std::lock_guard<std::mutex> lock(mutex);
        closed = true;
        not_empty.notify_all();
    }
private:
    size_t capacity;
    std::mutex mutex;
    std::condition_variable not_full, not_empty;
    std::deque<T> items;
    bool closed = false;
};

/* Returns false only on a clean end of input before the frame's first byte. */
bool read_exact(HANDLE handle, uint8_t* data, size_t size) {
    size_t done = 0;
    while (done < size) {
        const DWORD chunk = DWORD(std::min<size_t>(size - done, size_t(1) << 24));
        DWORD got = 0;
        if (!ReadFile(handle, data + done, chunk, &got, nullptr)) {
            const DWORD code = GetLastError();
            if (code != ERROR_BROKEN_PIPE && code != ERROR_HANDLE_EOF)
                throw std::runtime_error("reading input frames failed (Windows error " + std::to_string(code) + ")");
            got = 0;
        }
        if (!got) {
            if (!done) return false;
            throw std::runtime_error("input ended in the middle of a video frame");
        }
        done += got;
    }
    return true;
}

/* The consumer closed its input (for example an encoder time limit). */
struct OutputClosed {};
constexpr int EXIT_OUTPUT_CLOSED = 5;

void write_all(HANDLE handle, const uint8_t* data, size_t size) {
    size_t done = 0;
    while (done < size) {
        const DWORD chunk = DWORD(std::min<size_t>(size - done, size_t(1) << 24));
        DWORD wrote = 0;
        if (!WriteFile(handle, data + done, chunk, &wrote, nullptr) || !wrote) {
            const DWORD code = GetLastError();
            if (code == ERROR_BROKEN_PIPE || code == ERROR_NO_DATA) throw OutputClosed{};
            throw std::runtime_error("writing output frames failed (Windows error " + std::to_string(code) + ")");
        }
        done += wrote;
    }
}

struct Layout {
    int width{}, height{}, chroma_width{}, chroma_height{};
    size_t luma_samples{}, chroma_samples{}, bytes{};
    Layout(int w, int h) : width(w), height(h), chroma_width(w / 2), chroma_height(h / 2),
        luma_samples(size_t(w) * size_t(h)), chroma_samples(size_t(w / 2) * size_t(h / 2)),
        bytes((luma_samples + 2 * chroma_samples) * 2) {}
};

/* BT.709 limited-range 10-bit, matching the worker's libplacebo output. */
constexpr float KR = 0.2126f, KB = 0.0722f, KG = 1.0f - KR - KB;
constexpr float CR_TO_R = 2.0f * (1.0f - KR);                  // 1.5748
constexpr float CB_TO_B = 2.0f * (1.0f - KB);                  // 1.8556
constexpr float CB_TO_G = 2.0f * KB * (1.0f - KB) / KG;        // 0.187324
constexpr float CR_TO_G = 2.0f * KR * (1.0f - KR) / KG;        // 0.468124

int padded(int count) { return (count + 7) & ~7; }

void floats_to_half(const float* in, uint16_t* out, int count) {
    for (int i = 0; i < count; i += 8)
        _mm_storeu_si128(reinterpret_cast<__m128i*>(out + i),
                         _mm256_cvtps_ph(_mm256_loadu_ps(in + i), _MM_FROUND_TO_NEAREST_INT));
}

void half_to_floats(const uint16_t* in, float* out, int count) {
    for (int i = 0; i < count; i += 8)
        _mm256_storeu_ps(out + i, _mm256_cvtph_ps(_mm_loadu_si128(reinterpret_cast<const __m128i*>(in + i))));
}

uint16_t code(float value) {
    return uint16_t(std::clamp(value, 0.0f, 1023.0f) + 0.5f);
}

/* yuv420p10le -> packed RGBA16F (R'G'B' in display range, alpha 1.0).
 * Chroma: vertically centre-sited, horizontally co-sited with even columns. */
void yuv_to_rgba16f(const Layout& layout, const uint8_t* frame, uint8_t* packed, size_t row_bytes) {
    const auto* Y = reinterpret_cast<const uint16_t*>(frame);
    const auto* U = Y + layout.luma_samples;
    const auto* V = U + layout.chroma_samples;
    const int width = layout.width, cw = layout.chroma_width, ch = layout.chroma_height;
    parallel_rows(layout.height, [&](int first, int last) {
        const int span = padded(width);
        std::vector<float> cb(size_t(cw) + 1), cr(size_t(cw) + 1), r(span), g(span), b(span);
        std::vector<uint16_t> rh(span), gh(span), bh(span);
        for (int y = first; y < last; ++y) {
            const int cy = y >> 1;
            const int other = (y & 1) ? std::min(cy + 1, ch - 1) : std::max(cy - 1, 0);
            const uint16_t *u0 = U + size_t(cy) * cw, *u1 = U + size_t(other) * cw;
            const uint16_t *v0 = V + size_t(cy) * cw, *v1 = V + size_t(other) * cw;
            for (int x = 0; x < cw; ++x) {
                cb[x] = (0.75f * u0[x] + 0.25f * u1[x] - 512.0f) * (1.0f / 896.0f);
                cr[x] = (0.75f * v0[x] + 0.25f * v1[x] - 512.0f) * (1.0f / 896.0f);
            }
            cb[cw] = cb[cw - 1];
            cr[cw] = cr[cw - 1];
            const uint16_t* luma = Y + size_t(y) * width;
            for (int x = 0; x < width; ++x) {
                const int cx = x >> 1;
                const float u = (x & 1) ? 0.5f * (cb[cx] + cb[cx + 1]) : cb[cx];
                const float v = (x & 1) ? 0.5f * (cr[cx] + cr[cx + 1]) : cr[cx];
                const float l = (float(luma[x]) - 64.0f) * (1.0f / 876.0f);
                r[x] = l + CR_TO_R * v;
                g[x] = l - CB_TO_G * u - CR_TO_G * v;
                b[x] = l + CB_TO_B * u;
            }
            for (int x = width; x < span; ++x) r[x] = g[x] = b[x] = 0.0f;
            floats_to_half(r.data(), rh.data(), span);
            floats_to_half(g.data(), gh.data(), span);
            floats_to_half(b.data(), bh.data(), span);
            auto* out = reinterpret_cast<uint16_t*>(packed + size_t(y) * row_bytes);
            for (int x = 0; x < width; ++x) {
                out[4 * x] = rh[x];
                out[4 * x + 1] = gh[x];
                out[4 * x + 2] = bh[x];
                out[4 * x + 3] = 0x3c00;
            }
        }
    });
}

/* Packed RGBA16F -> yuv420p10le with the same siting as the input. */
void rgba16f_to_yuv(const Layout& layout, const uint8_t* packed, size_t row_bytes, uint8_t* frame) {
    auto* Y = reinterpret_cast<uint16_t*>(frame);
    auto* U = Y + layout.luma_samples;
    auto* V = U + layout.chroma_samples;
    const int width = layout.width, cw = layout.chroma_width;
    parallel_rows(layout.chroma_height, [&](int first, int last) {
        const int span = padded(width);
        std::vector<uint16_t> rh(span), gh(span), bh(span);
        std::vector<float> r(span), g(span), b(span);
        std::vector<float> cb(size_t(width) * 2), cr(size_t(width) * 2);
        for (int j = first; j < last; ++j) {
            for (int half = 0; half < 2; ++half) {
                const int y = 2 * j + half;
                const auto* in = reinterpret_cast<const uint16_t*>(packed + size_t(y) * row_bytes);
                for (int x = 0; x < width; ++x) {
                    rh[x] = in[4 * x];
                    gh[x] = in[4 * x + 1];
                    bh[x] = in[4 * x + 2];
                }
                for (int x = width; x < span; ++x) rh[x] = gh[x] = bh[x] = 0;
                half_to_floats(rh.data(), r.data(), span);
                half_to_floats(gh.data(), g.data(), span);
                half_to_floats(bh.data(), b.data(), span);
                uint16_t* luma = Y + size_t(y) * width;
                float* cbr = cb.data() + size_t(half) * width;
                float* crr = cr.data() + size_t(half) * width;
                for (int x = 0; x < width; ++x) {
                    const float l = KR * r[x] + KG * g[x] + KB * b[x];
                    luma[x] = code(64.0f + 876.0f * l);
                    cbr[x] = (b[x] - l) * (1.0f / CB_TO_B);
                    crr[x] = (r[x] - l) * (1.0f / CR_TO_R);
                }
            }
            uint16_t* uo = U + size_t(j) * cw;
            uint16_t* vo = V + size_t(j) * cw;
            for (int cx = 0; cx < cw; ++cx) {
                const int x = 2 * cx, left = std::max(x - 1, 0), right = std::min(x + 1, width - 1);
                float su = 0.0f, sv = 0.0f;
                for (int half = 0; half < 2; ++half) {
                    const float* cbr = cb.data() + size_t(half) * width;
                    const float* crr = cr.data() + size_t(half) * width;
                    su += cbr[left] + 2.0f * cbr[x] + cbr[right];
                    sv += crr[left] + 2.0f * crr[x] + crr[right];
                }
                uo[cx] = code(512.0f + 896.0f * su * 0.125f);
                vo[cx] = code(512.0f + 896.0f * sv * 0.125f);
            }
        }
    });
}

struct PairContext {
    const Layout* layout;
    const Buffer* previous;
    const Buffer* next;
    std::vector<Frame>* outputs;
};

void stage_frame(void* user, int which, uint8_t* packed, size_t row_bytes) {
    const auto* context = static_cast<PairContext*>(user);
    yuv_to_rgba16f(*context->layout, (which ? context->next : context->previous)->data(), packed, row_bytes);
}

void read_frame(void* user, int phase, const uint8_t* packed, size_t row_bytes) {
    const auto* context = static_cast<PairContext*>(user);
    rgba16f_to_yuv(*context->layout, packed, row_bytes, (*context->outputs)[size_t(phase)]->data());
}

std::string utf8(const wchar_t* text) {
    const int size = WideCharToMultiByte(CP_UTF8, 0, text, -1, nullptr, 0, nullptr, nullptr);
    std::string result(size_t(std::max(size, 1)), '\0');
    WideCharToMultiByte(CP_UTF8, 0, text, -1, result.data(), size, nullptr, nullptr);
    result.resize(std::strlen(result.c_str()));
    return result;
}

struct Options {
    int width = 0, height = 0, multiplier = 2;
    float flow = 1.0f;
    bool performance = false;
    int algorithm = LSFG_HOST_LSFG_3_1;
    std::string dll;
};

Options parse_options() {
    int count = 0;
    wchar_t** arguments = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!arguments) fatal(1, "cannot read the command line");
    Options options;
    for (int i = 1; i < count; ++i) {
        const std::string name = utf8(arguments[i]);
        auto value = [&]() -> std::string {
            if (i + 1 >= count) fatal(1, "missing value for " + name);
            return utf8(arguments[++i]);
        };
        try {
            if (name == "--width") options.width = std::stoi(value());
            else if (name == "--height") options.height = std::stoi(value());
            else if (name == "--multiplier") options.multiplier = std::stoi(value());
            else if (name == "--flow") options.flow = std::stof(value());
            else if (name == "--dll") options.dll = value();
            else if (name == "--performance") options.performance = true;
            else if (name == "--lsfg") {
                const std::string version = value();
                if (version == "4") options.algorithm = LSFG_HOST_LSFG_4;
                else if (version != "3.1") fatal(1, "--lsfg must be 3.1 or 4");
            }
            else fatal(1, "unknown option " + name);
        } catch (const std::logic_error&) { fatal(1, "invalid value for " + name); }
    }
    LocalFree(arguments);
    if (options.width < 64 || options.height < 64 || options.width % 2 || options.height % 2)
        fatal(1, "--width and --height must be even and at least 64");
    if (options.multiplier < 2 || options.multiplier > 4) fatal(1, "--multiplier must be 2, 3 or 4");
    if (options.dll.empty()) fatal(1, "--dll is required");
    return options;
}

} // namespace

int main() {
    const Options options = parse_options();
    const Layout layout(options.width, options.height);
    const int generated_per_pair = options.multiplier - 1;
    char error[4096] = {};
    LSFGHost* host = lsfg_host_create_algorithm(options.dll.c_str(), options.width, options.height,
                                                options.multiplier, options.flow, options.performance ? 1 : 0,
                                                LSFG_HOST_RGBA16F, options.algorithm, error, sizeof(error));
    if (!host) fatal(2, std::string("LSFG initialization failed: ") + error);

    const HANDLE input = GetStdHandle(STD_INPUT_HANDLE), output = GetStdHandle(STD_OUTPUT_HANDLE);
    Pool input_pool(layout.bytes), output_pool(layout.bytes);
    Queue<Frame> inputs(3);
    Queue<Frame> outputs(size_t(2 * options.multiplier + 2));

    std::thread reader([&] {
        try {
            for (;;) {
                Frame frame = input_pool.get();
                if (!read_exact(input, frame->data(), frame->size())) break;
                inputs.push(std::move(frame));
            }
        } catch (const std::exception& failure) { fatal(4, failure.what()); }
        inputs.close();
    });
    std::thread writer([&] {
        try {
            while (auto frame = outputs.pop()) write_all(output, (*frame)->data(), (*frame)->size());
        } catch (const OutputClosed&) { fatal(EXIT_OUTPUT_CLOSED, "output closed by the consumer"); }
        catch (const std::exception& failure) { fatal(4, failure.what()); }
    });

    const auto started = std::chrono::steady_clock::now();
    uint64_t originals = 0, pairs = 0, recoveries = 0;
    Frame previous;
    bool continuing = false;
    std::vector<Frame> generated(static_cast<size_t>(generated_per_pair));
    while (auto next = inputs.pop()) {
        ++originals;
        if (previous) {
            for (auto& frame : generated) frame = output_pool.get();
            PairContext context{&layout, previous.get(), next->get(), &generated};
            if (!lsfg_host_process_staged(host, continuing ? 1 : 0, stage_frame, read_frame, &context,
                                          error, sizeof(error))) {
                /* One clean retry: a reset discards history and re-primes. */
                std::fprintf(stderr, "jub_lsfg_pipe: pair %llu failed (%s); resetting\n",
                             static_cast<unsigned long long>(pairs), error);
                ++recoveries;
                if (!lsfg_host_reset(host, error, sizeof(error)) ||
                    !lsfg_host_process_staged(host, 0, stage_frame, read_frame, &context, error, sizeof(error)))
                    fatal(3, std::string("frame generation failed: ") + error);
            }
            for (auto& frame : generated) outputs.push(std::move(frame));
            ++pairs;
            continuing = true;
        }
        outputs.push(*next);
        previous = std::move(*next);
    }
    if (previous)
        for (int i = 0; i < generated_per_pair; ++i) outputs.push(previous);
    outputs.close();
    writer.join();
    reader.join();

    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    LSFGHostTimings timings{};
    const bool timed = lsfg_host_get_timings(host, &timings, sizeof(timings)) != 0;
    std::fprintf(stderr, "jub_lsfg_pipe: %llu originals, %llu generated pairs, %llu resets, %llu recoveries, %.1f pairs/s\n",
                 static_cast<unsigned long long>(originals), static_cast<unsigned long long>(pairs),
                 static_cast<unsigned long long>(timed ? timings.resets : 0),
                 static_cast<unsigned long long>(recoveries), seconds > 0 ? double(pairs) / seconds : 0.0);
    if (timed && timings.pairs && timings.generate_ns) {
        const double n = double(timings.pairs) * 1e6;
        std::fprintf(stderr, "jub_lsfg_pipe: per pair ms stage %.2f upload %.2f generate %.2f readback %.2f convert-out %.2f\n",
                     timings.pack_ns / n, timings.upload_ns / n, timings.generate_ns / n,
                     timings.readback_ns / n, timings.unpack_ns / n);
    }
    std::fflush(stderr);
    lsfg_host_destroy(host);
    return 0;
}
