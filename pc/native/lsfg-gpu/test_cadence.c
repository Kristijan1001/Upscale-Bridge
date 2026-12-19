/* Bounded production cadence regression checks; no GPU needed. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include "../../../../research/mpv-lsfg-vk/video/out/lsfg/lsfg_cadence.h"

/* Display-matched mode: walk real refresh ticks across many source frames. Every
 * refresh inside a pair must get its own image, placed within 1/2048 of a
 * source period of the refresh's true media time. */
static void check_display_cadence(double display_rate)
{
    const double duration = 1001.0 / 24000.0;
    const double refresh = 1.0 / display_rate;
    int last_pair = -1;
    unsigned last_key = 0;
    int images = 0, originals = 0;
    for (int tick = 0; tick * refresh < duration * 48; tick++) {
        double now = tick * refresh;
        int pair = (int)floor(now / duration + 1e-9);
        double offset = now - pair * duration;
        unsigned key = mp_lsfg_display_phase(offset, duration);
        assert(key < MP_LSFG_DISPLAY_STEPS);
        assert(fabs((double)key / MP_LSFG_DISPLAY_STEPS * duration - offset) <=
               duration / (2.0 * MP_LSFG_DISPLAY_STEPS) + 1e-9);
        for (int redraw = 0; redraw < 10; redraw++)
            assert(mp_lsfg_display_phase(offset, duration) == key);
        if (pair == last_pair)
            assert(key > last_key);
        last_pair = pair;
        last_key = key;
        images++;
        originals += key == 0;
    }
    // One unique image per refresh; the original only where a refresh lands
    // (within rounding) on a source frame.
    assert(images > 0 && originals < images);
}

/* xN modes: walk refreshes with a slightly drifting media step (display-resample
 * speed correction) and check every image is held exactly k refreshes and the
 * output rate is refresh/k, at least N x the source unless the refresh caps it. */
static void check_even_cadence(double display_rate, int multiplier, int expect_k)
{
    const double fps = 24000.0 / 1001.0;
    const double refresh = 1.0 / display_rate;
    int k = mp_lsfg_even_divisor(1 / fps, refresh, multiplier);
    assert(k == expect_k);
    assert(display_rate / k >= multiplier * fps - 1e-6 || k == 1);
    struct mp_lsfg_hold hold = {0};
    double media = 300.0123, last_time = -1;
    int run = 0, images = 0;
    for (int tick = 0; tick < 2000; tick++) {
        double step = refresh * (1.0 + 0.001 * sin(tick * 0.01)); // +-0.1% drift
        double t = mp_lsfg_hold_time(&hold, media, step, k);
        for (int redraw = 0; redraw < 3; redraw++)  // OSD redraws: same image
            assert(mp_lsfg_hold_time(&hold, media, step, k) == t);
        if (t != last_time) {
            if (images > 1)
                assert(run == k);
            images++;
            run = 0;
            last_time = t;
        }
        run++;
        media += step;
    }
    assert(images >= 2000 / k - 1 && images <= 2000 / k + 1);
}

/* exactN: within each source frame the phase steps 0..N-1 monotonically, never
 * cycles on redraws, and every phase appears when the refresh rate allows. */
static void check_exact_cadence(int n, double display_rate)
{
    const double duration = 1001.0 / 24000.0;
    const double refresh = 1.0 / display_rate;
    unsigned previous = 0;
    bool seen[4] = {false};
    for (int tick = 0; tick * refresh < duration; tick++) {
        double offset = tick * refresh;
        unsigned phase = mp_lsfg_exact_phase(n, offset, duration);
        assert(phase < (unsigned)n && phase >= previous);
        for (int redraw = 0; redraw < 10; redraw++)
            assert(mp_lsfg_exact_phase(n, offset, duration) == phase);
        previous = phase;
        seen[phase] = true;
    }
    if (display_rate >= 24 * n)
        for (int i = 0; i < n; i++)
            assert(seen[i]);
}

/* Matroska rounds timestamps to whole milliseconds. Walk refreshes of a screen
 * that shows every source frame for exactly `per_frame` refreshes and check that
 * the rounding does not reach the cadence: xN keeps one hold, exactN shows each
 * image for exactly per_frame / n refreshes. */
static void check_rounded_timestamps(double fps, int per_frame, int multiplier)
{
    enum { FRAMES = 400, KNOWN = 4 };
    static double pts[FRAMES];
    for (int i = 0; i < FRAMES; i++)
        pts[i] = floor(i / fps * 1000 + 0.5) / 1000;
    const double refresh = 1 / (fps * per_frame);
    const int hold = per_frame / multiplier < 1 ? 1 : per_frame / multiplier;
    for (int i = 0; i + KNOWN <= FRAMES; i++)
        assert(mp_lsfg_even_divisor(mp_lsfg_frame_duration(pts + i, KNOWN), refresh, multiplier) == hold);
    if (per_frame % multiplier)
        return;
    int last = -1, run = 0, images = 0;
    for (int tick = 0; tick < per_frame * (FRAMES - 8); tick++) {
        double now = tick * refresh;
        int from = tick / per_frame > 1 ? tick / per_frame - 1 : 0; // what the renderer still holds
        int pair = from + mp_lsfg_pair_index(pts + from, KNOWN, now + MP_LSFG_PTS_ROUNDING);
        double d = pts[pair + 1] - pts[pair];
        int image = pair * multiplier + (int)mp_lsfg_exact_phase(multiplier, now - pts[pair], d);
        if (image != last) {
            assert(image == last + 1); // none skipped, none shown twice
            assert(!images || run == hold);
            images++;
            run = 0;
            last = image;
        }
        run++;
    }
    assert(images > 100);
}

int main(void)
{
    // 30 fps on 120 Hz, 29.97 on 119.88, 60 on 120, 24 on 144 and 96, 25 on 100.
    for (int n = 2; n <= 4; n++) {
        check_rounded_timestamps(30, 4, n);
        check_rounded_timestamps(30000 / 1001.0, 4, n);
        check_rounded_timestamps(24, 6, n);
        check_rounded_timestamps(24000 / 1001.0, 6, n);
        check_rounded_timestamps(24, 4, n);
        check_rounded_timestamps(25, 4, n);
    }
    check_rounded_timestamps(60, 2, 2);
    check_rounded_timestamps(60000 / 1001.0, 2, 2);
    {
        // Variable frame rate: only frames of the same length are averaged.
        const double vfr[] = {0, 0.033, 0.083, 0.133};
        assert(mp_lsfg_frame_duration(vfr, 4) == 0.033);
        assert(mp_lsfg_frame_duration(vfr, 1) == 0);
    }
    for (int n = 2; n <= 4; n++) {
        check_exact_cadence(n, 60);
        check_exact_cadence(n, 120);
        check_exact_cadence(n, 144);
        check_exact_cadence(n, 165);
        const double d = 1001.0 / 24000.0;
        for (int j = 0; j < n; j++)
            assert(mp_lsfg_exact_phase(n, d * j / n, d) == (unsigned)j);
        assert(mp_lsfg_exact_phase(n, -0.1, d) == 0);
        assert(mp_lsfg_exact_phase(n, d * 20, d) == (unsigned)n - 1);
        assert(mp_lsfg_exact_multiplier(-n) == n);
        // exactN never uses the even hold.
        assert(mp_lsfg_even_divisor(d, 1 / 120.0, -n) == 1);
    }
    assert(mp_lsfg_exact_multiplier(2) == 0 && mp_lsfg_exact_multiplier(0) == 0);
    {
        // Exact x2 on 120 Hz (5 refreshes per 23.976 fps frame): held 3 then 2.
        const double d = 1001.0 / 24000.0;
        unsigned phases[5];
        for (int t = 0; t < 5; t++)
            phases[t] = mp_lsfg_exact_phase(2, t * d / 5, d);
        assert(phases[0] == 0 && phases[1] == 0 && phases[2] == 0 &&
               phases[3] == 1 && phases[4] == 1);
    }
    const double hz48 = 48000.0 / 1001.0;  // TV 48 Hz mode
    // x2: 60 fps on 120 Hz, exact 48 on 144 Hz, 55 on 165 Hz, exact 48 at 48 Hz.
    check_even_cadence(120, 2, 2);
    check_even_cadence(144, 2, 3);
    check_even_cadence(165, 2, 3);
    check_even_cadence(60, 2, 1);
    check_even_cadence(hz48, 2, 1);
    // x3: 120 on 120 Hz, exact 72 on 144 Hz, 82.5 on 165 Hz; 60/48 Hz cap.
    check_even_cadence(120, 3, 1);
    check_even_cadence(144, 3, 2);
    check_even_cadence(165, 3, 2);
    check_even_cadence(60, 3, 1);
    check_even_cadence(hz48, 3, 1);
    // x4: one image per refresh on every listed screen.
    check_even_cadence(120, 4, 1);
    check_even_cadence(144, 4, 1);
    check_even_cadence(165, 4, 1);
    assert(mp_lsfg_even_divisor(1 / 23.976, 1 / 120.0, MP_LSFG_MATCH_DISPLAY) == 1);
    assert(mp_lsfg_even_divisor(NAN, 1 / 120.0, 2) == 1);
    {
        struct mp_lsfg_hold hold = {0};
        assert(mp_lsfg_hold_time(&hold, 10.0, 1 / 120.0, 2) == 10.0);
        // Seek backwards and forward jumps start a new hold immediately.
        assert(mp_lsfg_hold_time(&hold, 5.0, 1 / 120.0, 2) == 5.0);
        assert(mp_lsfg_hold_time(&hold, 50.0, 1 / 120.0, 2) == 50.0);
        assert(mp_lsfg_hold_time(&hold, 50.0 + 1 / 120.0, 1 / 120.0, 1) == 50.0 + 1 / 120.0);
    }
    check_display_cadence(66);
    check_display_cadence(120);
    check_display_cadence(144);
    check_display_cadence(165);
    check_display_cadence(59.94);
    assert(mp_lsfg_display_phase(0, 0.04) == 0);
    assert(mp_lsfg_display_phase(-0.003, 0.04) == 0);
    assert(mp_lsfg_display_phase(0.0399999, 0.04) == MP_LSFG_DISPLAY_STEPS - 1);
    assert(mp_lsfg_display_phase(1, 0) == 0);
    assert(mp_lsfg_display_phase(NAN, 0.04) == 0);
    assert(mp_lsfg_display_phase(0.02, 0.04) == MP_LSFG_DISPLAY_STEPS / 2);

    const double duration = 1001.0 / 24000.0;
    const double pts[] = {0, duration, 2 * duration, 3 * duration};
    // A negative ideal-vsync offset must finish the preceding pair rather
    // than exposing the next original frame before its media timestamp.
    assert(mp_lsfg_pair_index(pts, 4, duration - 0.003) == 0);
    assert(mp_lsfg_pair_index(pts, 4, duration + 0.003) == 1);
    assert(mp_lsfg_display_phase(duration - 0.003, duration) > MP_LSFG_DISPLAY_STEPS / 2);
    assert(mp_lsfg_pair_index(pts, 4, -0.003) == -1);
    // History primes once on start, advances once per new real pair, and is
    // reused by every generated phase and display repeat of that source pair.
    assert(mp_lsfg_temporal_action(false, 0, 100) == 2);
    for (int phase = 1; phase < 4; phase++)
        assert(mp_lsfg_temporal_action(true, 100, 100) == 0);
    assert(mp_lsfg_temporal_action(true, 100, 101) == 1);
    assert(mp_lsfg_temporal_action(true, 100, 103) == 2);
    assert(mp_lsfg_temporal_action(true, 100, 50) == 2);
    puts("LSFG production cadence checks passed: exact video-FPS x2/x3/x4 at 60/120/144/165 Hz, even-hold x2/x3/x4 at 120/144/165/60/48 Hz with speed drift, every-refresh 59.94/66/120/144/165 Hz, negative-vsync source boundary, redraw reuse, source-pair history, seeks/drops, millisecond timestamps at 24/25/30/60 fps.");
    return 0;
}
