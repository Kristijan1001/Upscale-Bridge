"""Normalize copied source tracks to the processed video's zero-based clock."""


def timestamp_options(start_seconds=0):
    # Input -ss can return packets from an earlier seek point. With stream
    # copying, FFmpeg otherwise retains them, and make_zero shifts *video* to
    # compensate for their negative timestamps. Discard earlier audio packets
    # and preserve the following original packets at their correct offsets.
    # Keep subtitles on their original source clock. Clipping an already active
    # ASS cue would restart karaoke, fades and movement. The tablet applies the
    # matching negative sub-delay, retaining the cue's original elapsed time.
    result = ["-copypriorss:a", "0", "-copypriorss:s", "1"]
    if start_seconds:
        offset = f"{float(start_seconds):.9f}"
        subtitles = (
            rf"setts=pts=if(eq(PTS\,NOPTS)\,NOPTS\,PTS+{offset}/TB):"
            rf"dts=if(eq(DTS\,NOPTS)\,NOPTS\,DTS+{offset}/TB)"
        )
        result += ["-bsf:s", subtitles]
    return result + ["-avoid_negative_ts", "disabled"]
