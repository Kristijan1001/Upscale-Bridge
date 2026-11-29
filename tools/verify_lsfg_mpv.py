"""One isolated, short PlayKit playback check. No user IPC or windows are used."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
playkit = Path(r"C:\Library\General\Utilities\Programs\Media Programs\Media Player Video")
ffmpeg = Path(r"C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Server\ffmpeg.exe")
proof = root / ".private/lsfg-proof"
stage = proof / "portable_config"
filters = stage / "vs/FrameInterpolation"
assets = root / "pc/native/lsfg/playkit"
(filters / "LSFG").mkdir(parents=True, exist_ok=True)
(stage / "scripts").mkdir(exist_ok=True)
(stage / "mpv.conf").write_text("# Isolated LSFG proof configuration\n", encoding="utf-8")
for name in ("jub_lsfg.py", "jub_lsfg_host.dll"):
    shutil.copy2(assets / name, filters / "LSFG" / name)
for multiplier in (2, 3, 4):
    shutil.copy2(assets / f"LSFG_3_1_x{multiplier}.vpy", filters)
shutil.copy2(assets / "Custom_LSFG_3_1.lua", stage / "scripts")
fixture = proof / "fixture.mkv"
stationary = "--static" in sys.argv
generator = ("color=white:size=256x192:rate=24000/1001" if stationary
             else "testsrc2=size=256x192:rate=24000/1001")
subprocess.run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                "-i", generator, "-t", "0.6", "-an",
                "-c:v", "ffv1", "-pix_fmt", "yuv420p10le", "-colorspace", "bt709",
                "-color_trc", "bt709", "-color_primaries", "bt709", str(fixture)],
               check=True, timeout=20, capture_output=True)
driver = proof / "driver.lua"
driver.write_text("""
mp.register_event('file-loaded', function()
    mp.commandv('script-message', 'jub-lsfg-mode', '3')
end)
mp.observe_property('video-out-params', 'native', function(_, value)
    if value then
        mp.msg.warn('LSFG_PROOF_OUTPUT ' .. require('mp.utils').format_json(value))
    end
end)
""", encoding="utf-8")
log = proof / "mpv-integration.log"
command = [str(playkit / "bridge-engine/mpv.com"), "--config=yes", "--load-scripts=no", "--terminal=no",
           "--ovc=rawvideo", "--of=image2", "--ofopts=update=1", "--o=pipe:1",
           "--hwdec=no", "--audio=no", "--frames=18",
           "--no-save-position-on-quit", "--msg-level=all=warn,cplayer=info,vf=debug",
           "--script=" + str(stage / "scripts/Custom_LSFG_3_1.lua"), "--script=" + str(driver),
           "--config-dir=" + str(stage), "--log-file=" + str(log), str(fixture)]
import os
result = subprocess.run(command, capture_output=True, timeout=45, cwd=playkit, env=dict(os.environ, PATH=str(playkit)+";"+os.environ.get("PATH","")))
contents = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
assert result.returncode == 0, result.stderr[-3000:]
frame_bytes = 256 * 192 * 3  # yuv420p10: 2 bytes * (Y + half-sized U/V)
assert len(result.stdout) == 18 * frame_bytes, (len(result.stdout), contents[-5000:])
assert "[vapoursynth] initialized." in contents, contents[-5000:]
levels = None
if stationary:
    (proof / "stationary-output.bin").write_bytes(result.stdout)
    levels = []
    reference = None
    for frame in range(18):
        y = memoryview(result.stdout)[frame * frame_bytes:frame * frame_bytes + 256 * 192 * 2].cast('H')
        # LSFG's optical-flow edge handling can modify its outer few pixels.
        # The range regression is global: compare the stationary interior with
        # the actual original-frame export rather than assuming encoder codes.
        interior = [y[row * 256 + col] for row in range(8, 184) for col in range(8, 248)]
        levels.append([min(interior), max(interior)])
        if reference is None:
            reference = interior[len(interior) // 2]
    assert all(reference - 1 <= low <= high <= reference + 1 for low, high in levels), ("alternating luma levels", levels)
assert "LSFG_PROOF_OUTPUT" in contents and "256" in contents and "192" in contents
for failure in ("Traceback", "Failed to initialize", "Filter failed", "LSFG filter failed"):
    assert failure not in contents, contents[-5000:]
(proof / "mpv-integration.json").write_text(json.dumps({
    "exit_code": result.returncode, "input": "256x192 yuv420p10 BT.709 24000/1001",
    "filter": "LSFG 3.1 x3 through actual menu Lua command",
    "output_frames_checked": 18, "raw_output_bytes": len(result.stdout), "window": False,
    "stationary_white_luma_codes": levels
}, indent=2) + "\n", encoding="utf-8")
print("Actual PlayKit MPV + Lua selection + VapourSynth + LSFG x3 passed")
