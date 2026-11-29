"""Verify candidate identity, packaged source hashes and every native ELF page alignment."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parent

def sha256(body):
    return hashlib.sha256(body).hexdigest()

def verify(apk, sdk, report):
    badging = subprocess.run([str(sdk / "build-tools/36.0.0/aapt.exe"), "dump", "badging", str(apk)],
                             check=True, capture_output=True, text=True).stdout
    package = re.search(r"package: name='([^']+)' versionCode='([^']+)' versionName='([^']+)'", badging)
    if not package or package[1] != "io.github.kristijan1001.upscalebridge":
        raise RuntimeError("Unexpected candidate package identity")
    libraries = []
    with zipfile.ZipFile(apk) as archive:
        for name in sorted(archive.namelist()):
            if not name.startswith("lib/") or not name.endswith(".so"):
                continue
            body = archive.read(name)
            if body[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H",body,18)[0] != 183:
                raise RuntimeError(f"Expected little-endian ARM64 ELF: {name}")
            offset = struct.unpack_from("<Q",body,32)[0]
            size, count = struct.unpack_from("<HH",body,54)
            alignments = [struct.unpack_from("<Q",body,offset+i*size+48)[0] for i in range(count)
                          if struct.unpack_from("<I",body,offset+i*size)[0] == 1]
            if not alignments or any(value < 16384 for value in alignments):
                raise RuntimeError(f"Native LOAD alignment is below 16 KiB: {name}")
            libraries.append({"name":name,"sha256":sha256(body),"loadAlignments":alignments})
        codec_hash = sha256(archive.read("lib/arm64-v8a/libavcodec.so"))
        shader_names=["bridge-rgb-atlas-v1.glsl"]
        if int(package[2]) >= 9006:
            shader_names.append("bridge-rgb-planes-v2.glsl")
        shader_hashes={name:sha256(archive.read("assets/"+name)) for name in shader_names}
    if codec_hash != sha256((ROOT / "native-ffmpeg/full-libs/libavcodec.so").read_bytes()):
        raise RuntimeError("Candidate does not contain the current patched P010 decoder")
    for name,value in shader_hashes.items():
        if value != sha256((ROOT / "app/src/main/assets" / name).read_bytes()):
            raise RuntimeError(f"Candidate transport shader differs from source: {name}")
    result = {"scope":"Candidate artifact verification; tablet runtime evidence is recorded separately",
              "applicationId":package[1],"versionCode":int(package[2]),"versionName":package[3],
              "apkBytes":apk.stat().st_size,"apkSha256":sha256(apk.read_bytes()),
              "codecSha256":codec_hash,"shaderSha256":shader_hashes["bridge-rgb-atlas-v1.glsl"],"shaderHashes":shader_hashes,"nativeLibraries":libraries,
              "runtimeEvidenceDirectory":"../.private/p010-device-proof",
              "deviceInstallationPerformedByThisCheck":False,"deviceDisplayTestPerformedByThisCheck":False}
    report.write_text(json.dumps(result,indent=2),encoding="utf-8")
    print(json.dumps({key:value for key,value in result.items() if key != "nativeLibraries"}))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk",type=Path,default=ROOT / "Upscale Bridge Candidate.apk")
    parser.add_argument("--sdk",type=Path,default=Path(r"C:\Tools\android-sdk"))
    parser.add_argument("--report",type=Path,default=ROOT / "native-ffmpeg/candidate-artifact.json")
    args = parser.parse_args()
    verify(args.apk,args.sdk,args.report)
