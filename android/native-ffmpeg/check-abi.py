"""Verify the replacement keeps every exported symbol used by the player bundle."""
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
BUNDLE = ROOT.parent / "app/src/main/jniLibs/arm64-v8a"
READELF = r"C:\Tools\android-sdk\ndk\28.2.13676358\toolchains\llvm\prebuilt\windows-x86_64\bin\llvm-readelf.exe"

def symbols(path):
    result = subprocess.run([READELF, "--dyn-syms", "--wide", str(path)], check=True, capture_output=True, text=True)
    defined, undefined = set(), set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 8 or parts[4] not in ("GLOBAL", "WEAK"):
            continue
        name = parts[7].split("@")[0]
        (undefined if parts[6] == "UND" else defined).add(name)
    return defined, undefined

old, _ = symbols(BUNDLE / "libavcodec.so")
new, imports = symbols(ROOT / "full-libs/libavcodec.so")
required = set()
for file in BUNDLE.glob("*.so"):
    if file.name != "libavcodec.so":
        required |= symbols(file)[1] & old
missing = sorted(required - new)
old_util, _ = symbols(BUNDLE / "libavutil.so")
rebuilt_util, _ = symbols(ROOT / "build-arm64/libavutil/libavutil.so")
util_missing = sorted((imports & rebuilt_util) - old_util)
old_swr, _ = symbols(BUNDLE / "libswresample.so")
rebuilt_swr, _ = symbols(ROOT / "build-arm64/libswresample/libswresample.so")
swr_missing = sorted((imports & rebuilt_swr) - old_swr)
report = {"allPlayerCodecImportsAvailable": not missing, "existingAvutilCompatible": not util_missing,
          "existingSwresampleCompatible": not swr_missing, "requiredPlayerCodecSymbols": len(required),
          "missingCodecSymbols": missing, "missingAvutilSymbols": util_missing, "missingSwresampleSymbols": swr_missing,
          "removedExports": sorted(old-new), "addedExports": sorted(new-old)}
(ROOT / "abi-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
raise SystemExit(bool(missing or util_missing or swr_missing))
