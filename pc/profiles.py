"""Deterministic imports of the owner's installed PlayKit processing presets.

Models and shaders stay in the existing installation. Never import keyboard
toggle state or write configuration back to that installation.
"""
from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any


def setting(config: Any, name: str, default=None):
    return config.get(name, default) if isinstance(config, dict) else getattr(config, name, default)


def rgb_transport(config=None):
    value = setting(config, "rgb_transport", "planes") if config is not None else "planes"
    if value not in {"planes", "atlas", "ffv1"}:
        raise ValueError("rgb_transport must be 'planes', 'atlas' or the diagnostic 'ffv1' transport")
    return value


def _rgb_metadata(config=None):
    transport = rgb_transport(config)
    if transport == "planes":
        return {
            "rgbTransport": transport,
            "videoFormat": "hevc-main10-lossless-rgb-planes-v2",
            "description": "SDR BT.709. Preserves every rendered RGB10 sample by reversible placement in HEVC Main10's Y/U/V planes. No chroma subsampling or color-matrix conversion is applied to those RGB samples. Requires the Bridge's matching ten-bit decoder and V2 reconstruction shader.",
        }
    return {
        "rgbTransport": transport,
        "videoFormat": "hevc-main10-lossless-rgb-atlas-v1" if transport == "atlas" else "ffv1-gbrp10le-lossless-rgb",
        "description": (
            "SDR BT.709. Preserves all rendered 10-bit RGB samples in a reversible "
            "lossless HEVC Main10 luma atlas. Requires the Bridge's matching raw-luma "
            "decoder and reconstruction shader."
            if transport == "atlas" else
            "Diagnostic SDR BT.709 RGB transport: preserves rendered 10-bit RGB "
            "samples with FFV1; tablet software decoding and high bandwidth required."
        ),
    }


_GENERAL = {
    "vs_script": "portable_config/vs/Upscale/ESRGAN_Light_RealESRGANv2_animevideo_xsx2.vpy",
    "shaders": ["portable_config/shaders/Anime4K/Anime4K_AIO_optQ.glsl"],
}
_GENERAL_TITLE = "GENERAL 1080p ESRGANv2 x2 + Anime4K AIO"
# LSFG runs inside the worker after the selected VapourSynth stages, through the
# installed PlayKit adapter and the owner's own Lossless.dll (never copied).
_LSFG_MODULE = "portable_config/vs/FrameInterpolation/LSFG"
_LSFG_FILES = ("jub_lsfg.py", "jub_lsfg_host.dll")
_LSFG_DLL = r"C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll"
_LSFG_HAS_4 = {}


def _has_lsfg4(path):
    """Whether this Lossless.dll holds LSFG 4 (resource 404, since 3.3)."""
    path = Path(path)
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key not in _LSFG_HAS_4:
            _LSFG_HAS_4.clear()
            _LSFG_HAS_4[key] = _has_resource(path.read_bytes(), 404)
        return _LSFG_HAS_4[key]
    except (OSError, struct.error, StopIteration):
        return False


def _has_resource(data, ident):
    """Find a numbered RT_RCDATA resource in a PE32+ file."""
    u16 = lambda at: struct.unpack_from("<H", data, at)[0]
    u32 = lambda at: struct.unpack_from("<I", data, at)[0]
    pe = u32(0x3C)
    optional, sections = pe + 24, pe + 24 + u16(pe + 20)
    if data[:2] != b"MZ" or u16(optional) != 0x20B:
        return False
    rva = u32(optional + 128)
    base = next(u32(at + 20) + rva - u32(at + 12) for at in range(sections, sections + 40 * u16(pe + 6), 40)
                if u32(at + 12) <= rva < u32(at + 12) + max(u32(at + 8), u32(at + 16)))

    def child(directory, wanted):
        for at in range(directory + 16, directory + 16 + 8 * (u16(directory + 12) + u16(directory + 14)), 8):
            if u32(at) == wanted:
                return u32(at + 4)
        return None

    kind = child(base, 10)
    return kind is not None and child(base + (kind & 0x7FFFFFFF), ident) is not None


_ANIMEJANAI = {
    "vs_script": "portable_config/vs/Upscale/ESRGAN_HEAVY_AnimeJaNaiV3L3_4K.vpy",
    "shaders": [
        "portable_config/shaders/Ani4Kv2_ArtCNN_C4F32_i2.glsl",
        "portable_config/shaders/Anime4K_AIO_optQ.glsl",
        "portable_config/shaders/AMD_FSR_EASU_rgb_RT.glsl",
    ],
}


def list_profiles(config=None) -> list[dict]:
    """The user's General 1080p preset is deliberately first/default."""
    try:
        from .preset_import import import_presets
    except ImportError:
        from preset_import import import_presets
    imported_rows = import_presets(config) if config is not None else []
    general_rows = {
        row["rgb"]: row for row in imported_rows
        if row.get("category") == "Combined" and row.get("presetName") == _GENERAL_TITLE
    }
    rows = []
    for ident, title, chain in [
        ("general", _GENERAL_TITLE, _GENERAL),
        ("animejanai-v3", "AnimeJaNai V3 L3 + ArtCNN + Anime4K + FSR", _ANIMEJANAI),
        ("reference", "Reference: scaling only (diagnostic)", {"vs_script": None, "shaders": []}),
    ]:
        for rgb in (True, False):
            row = {
                "id": ident + ("-rgb" if rgb else ""),
                "name": title + (" · RGB lossless" if rgb else " · HEVC lossless"),
                "description": "SDR BT.709. NVIDIA lossless HEVC Main10 preserves the final 4:2:0 10-bit samples; RGB-to-4:2:0 conversion is not RGB-lossless.",
                "rgb": rgb,
                "default": False,
                "diagnostic": ident == "reference",
                "videoFormat": "ffv1-gbrp10le-lossless-rgb" if rgb else "hevc-main10-lossless-yuv420",
                **chain,
            }
            if rgb:
                row.update(_rgb_metadata(config))
            if config is not None:
                root = Path(setting(config, "mpv_root", ""))
                required = ([row["vs_script"]] if row["vs_script"] else []) + row["shaders"]
                missing = [part for part in required if not (root / part).is_file()]
                row["available"] = not missing
                if missing:
                    row["unavailableReason"] = "Required installed profile or shader file is missing."
            if ident == "general":
                # Keep the stable API ID, but use the owner's actual menu chain,
                # including every ordered stage and its availability/provenance.
                if rgb in general_rows:
                    row = {**general_rows[rgb], "id": row["id"], "default": False}
                    if rgb:
                        row.update(_rgb_metadata(config))
                row.update(baseId="general", presetName=_GENERAL_TITLE, category="Combined")
            rows.append(row)
    if imported_rows:
        known = {row["id"] for row in rows}
        for imported in imported_rows:
            if imported["id"] not in known:
                if imported in general_rows.values():
                    # Retain existing imported API IDs without showing a second
                    # General card in clients that group variants by baseId.
                    imported["baseId"] = "general"
                imported.setdefault("rgb", False)
                imported.setdefault("videoFormat", "ffv1-gbrp10le-lossless-rgb" if imported["rgb"] else "hevc-main10-lossless-yuv420")
                imported.setdefault("available", True)
                imported.setdefault("default", False)
                imported.setdefault("diagnostic", False)
                imported.setdefault("description", "Imported installed PlayKit processing preset")
                if imported["rgb"]:
                    imported.update(_rgb_metadata(config))
                rows.append(imported)
                known.add(imported["id"])
    for version, multiplier in ((version, multiplier) for version in ("4", "3.1") for multiplier in (2, 3, 4)):
        for rgb in (True, False):
            title = f"LSFG {version} x{multiplier}"
            # The 3.1 ids predate LSFG 4 and are stored on the tablet.
            base = f"lsfg-x{multiplier}" if version == "3.1" else f"lsfg{version}-x{multiplier}"
            row = {
                "id": base + ("-rgb" if rgb else ""),
                "baseId": base,
                "name": title + (" · RGB lossless" if rgb else " · HEVC lossless"),
                "presetName": title,
                "category": "Frame Interpolation",
                "description": f"Lossless Scaling frame generation on the PC: exactly {multiplier}x the video frame rate, after the selected VapourSynth upscalers and before shaders (exact RGB transport). Motion is estimated at the source resolution.",
                "rgb": rgb,
                "default": False,
                "diagnostic": False,
                "videoFormat": "hevc-main10-lossless-yuv420",
                "vs_script": None,
                "vs_scripts": [],
                "shaders": [],
                "lsfg": {"multiplier": multiplier, **({} if version == "3.1" else {"version": version})},
            }
            if rgb:
                row.update(_rgb_metadata(config))
            if config is not None:
                module = Path(setting(config, "mpv_root", "")) / _LSFG_MODULE
                missing = [name for name in _LSFG_FILES if not (module / name).is_file()]
                if missing:
                    row.update(available=False, unavailableReason="The PlayKit LSFG adapter is not installed.")
                elif not Path(setting(config, "lsfg_dll_path", _LSFG_DLL)).is_file():
                    row.update(available=False, unavailableReason="Lossless Scaling (Lossless.dll) is not installed on this PC.")
                elif version == "4" and not _has_lsfg4(setting(config, "lsfg_dll_path", _LSFG_DLL)):
                    row.update(available=False, unavailableReason="LSFG 4 needs Lossless Scaling 3.3 or newer. Update it in Steam.")
                else:
                    row["available"] = True
            rows.append(row)
    high_quality = []
    for row in rows:
        row["quality"] = "strict-rgb" if row["rgb"] else "lossless-yuv"
        if row["rgb"]:
            continue
        title = row.get("presetName") or row["name"].removesuffix(" · HEVC lossless")
        high_quality.append({
            **row,
            "id": row["id"] + "-hq",
            "baseId": row.get("baseId", row["id"]),
            "presetName": title,
            "name": title + " · High quality HEVC",
            "quality": "high",
            "rgb": False,
            "default": row["id"] == "general",
            "videoFormat": "hevc-main10-high-quality-yuv420",
            "description": (
                f"Lossless Scaling frame generation on the PC: exactly {row['lsfg']['multiplier']}x the video frame rate, "
                "generated after every selected upscaler and shader, then streamed to the tablet as high-quality "
                "10-bit HEVC. Original frames are unchanged; motion is estimated at the source resolution. "
                "Combine it with an upscaling preset in the add-on chain."
                if row.get("lsfg") else
                "SDR BT.709. The same PC upscaling preset, streamed as high-quality 10-bit HEVC using NVENC constant-quality VBR with a 100 Mbps video ceiling. Designed for smooth hardware playback; this mode uses lossy compression and 4:2:0 chroma, not mathematically lossless RGB."),
        })
    return high_quality + rows


MAX_COMPOSED_PROFILES = 16
MAX_COMPOSED_VS_STAGES = 16
MAX_COMPOSED_SHADERS = 32


def public_quality(profile):
    if profile.get("quality") == "high":
        return "high"
    return "exact" if profile.get("rgb") else "lossless-yuv"


def compose_profiles(config, ids, quality=None, *, catalog=None):
    """Compose only trusted catalog entries; never consume request asset paths.

    Order is the existing worker order: selected VS stages, optional desktop
    stage, then selected GLSL stages. Shared file paths run once, first seen.
    A desktop stage followed by a new VS stage cannot be represented faithfully
    and is rejected instead of silently moving that stage across D3D11.
    """
    if not isinstance(ids, list) or len(ids) > MAX_COMPOSED_PROFILES:
        raise ValueError(f"profileIds must be a list of at most {MAX_COMPOSED_PROFILES} preset IDs")
    if any(not isinstance(ident, str) or not ident or len(ident) > 160 for ident in ids):
        raise ValueError("Every enabled preset must be a catalog preset ID")
    if quality is not None and not isinstance(quality, str):
        raise ValueError("quality must be 'high' or 'exact'")
    identifiers = list(dict.fromkeys(ids))
    rows = list_profiles(config) if catalog is None else catalog
    by_id = {row["id"]: row for row in rows}
    selected = []
    for ident in identifiers:
        row = by_id.get(ident)
        if row is None:
            raise ValueError("An enabled preset is not present in this PC's catalog")
        if not row.get("available", True):
            raise ValueError(row.get("unavailableReason", "An enabled preset is unavailable on this PC"))
        selected.append(row)
    qualities = {public_quality(row) for row in selected}
    if quality is None:
        quality = next(iter(qualities)) if len(qualities) == 1 else "high" if not qualities else None
    if quality not in {"high", "exact"}:
        raise ValueError("Choose one quality for all add-ons: 'high' or 'exact'")
    if qualities - {quality}:
        raise ValueError("Enabled presets must use the same quality; choose their high-quality or exact-RGB variants")
    reference_id = "reference-hq" if quality == "high" else "reference-rgb"
    reference = by_id.get(reference_id)
    if reference is None:
        raise ValueError("The PC's reference rendering profile is unavailable")

    scripts, shaders, desktop_filters = [], [], []
    script_stages, shader_stages = {}, {}
    desktop_stage, desktop_sources = None, []
    lsfg, lsfg_sources = None, []
    provenance = []

    def append_asset(path, kind, assets, stages, component):
        normalized = str(path).replace("\\", "/")
        key = normalized.casefold()
        if key in stages:
            if component not in stages[key]["sourceProfiles"]:
                stages[key]["sourceProfiles"].append(component)
            return False
        assets.append(normalized)
        stages[key] = {"kind": kind, "path": normalized, "name": Path(normalized).stem, "sourceProfiles": [component]}
        return True

    for row in selected:
        ident = row["id"]
        source_scripts = row.get("vs_scripts") or ([row["vs_script"]] if row.get("vs_script") else [])
        for path in source_scripts:
            key = str(path).replace("\\", "/").casefold()
            if desktop_stage is not None and key not in script_stages:
                raise ValueError("A VapourSynth add-on follows NVIDIA desktop processing; move that add-on before the NVIDIA preset")
            append_asset(path, "vapoursynth", scripts, script_stages, ident)
        row_filters = row.get("desktopFilters") or []
        row_desktop = row.get("desktopStage")
        if row_filters or row_desktop:
            if not row_desktop or not row_filters:
                raise ValueError("This combination contains unsupported desktop processing")
            for item in row_filters:
                if item not in desktop_filters:
                    desktop_filters.append(item)
            if len(desktop_filters) != 1 or (desktop_stage is not None and desktop_stage != row_desktop):
                raise ValueError("Multiple different NVIDIA desktop stages cannot be combined in this pipeline")
            desktop_stage = dict(row_desktop)
            desktop_sources.append(ident)
        if row.get("lsfg"):
            if lsfg is not None and lsfg != row["lsfg"]:
                raise ValueError("Choose one LSFG version and multiplier")
            lsfg = dict(row["lsfg"])
            lsfg_sources.append(ident)
        for path in row.get("shaders", []):
            append_asset(path, "glsl", shaders, shader_stages, ident)
        item = {"profileId": ident, "name": row.get("presetName") or row.get("name", ident)}
        for key in ("sourceFile", "sourceLine", "shortcut", "category"):
            if key in row:
                item[key] = row[key]
        provenance.append(item)
    if len(scripts) > MAX_COMPOSED_VS_STAGES or len(shaders) > MAX_COMPOSED_SHADERS:
        raise ValueError(f"Choose fewer add-ons: a composition supports at most {MAX_COMPOSED_VS_STAGES} distinct VapourSynth stages and {MAX_COMPOSED_SHADERS} shaders")
    stages = list(script_stages.values())
    lsfg_stage = {"kind": "lsfg", "name": f"LSFG {lsfg.get('version', '3.1')} x{lsfg['multiplier']}", "sourceProfiles": lsfg_sources} if lsfg else None
    if lsfg_stage and quality != "high":
        # Exact RGB: after every VapourSynth stage, before NVIDIA/GLSL processing.
        stages.append(lsfg_stage)
    if desktop_stage:
        stages.append({"kind": "desktop", "name": desktop_stage["kind"], "filters": desktop_filters, "sourceProfiles": desktop_sources})
    stages += list(shader_stages.values())
    if lsfg_stage and quality == "high":
        # High quality: the worker's streaming stage after the final render.
        stages.append(lsfg_stage)
    identity = {"version": 1, "ids": identifiers, "quality": quality, "vs": scripts, "shaders": shaders, "desktopFilters": desktop_filters, "desktopStage": desktop_stage, "lsfg": lsfg}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
    result = {
        **reference,
        "id": "composed-" + digest + ("-hq" if quality == "high" else "-rgb") if identifiers else reference_id,
        "name": " + ".join(item["name"] for item in provenance) if provenance else "All add-ons off",
        "presetName": " + ".join(item["name"] for item in provenance) if provenance else "All add-ons off",
        "description": "Selected processing add-ons run together. " + reference.get("description", "") if identifiers else "All processing add-ons are off. " + reference.get("description", ""),
        "category": "Composition",
        "baseId": "composition-" + digest,
        "default": False,
        "diagnostic": False,
        "available": True,
        "compositionVersion": 1,
        "compositionIds": identifiers,
        "compositionQuality": quality,
        "compositionStages": stages,
        "compositionProvenance": provenance,
        "vs_script": scripts[0] if scripts else None,
        "vs_scripts": scripts,
        "shaders": shaders,
        "desktopFilters": desktop_filters,
    }
    if desktop_stage:
        result["desktopStage"] = desktop_stage
    else:
        result.pop("desktopStage", None)
    if lsfg:
        result["lsfg"] = lsfg
    else:
        result.pop("lsfg", None)
    return result


def resolve_profile(config, value) -> dict:
    if isinstance(value, dict) and "compositionIds" in value:
        if value.get("compositionVersion") != 1:
            raise ValueError("Unsupported preset composition version")
        # Re-derive every path/stage from trusted IDs. Ignore caller-supplied
        # shaders, VS paths, desktop executables and other composed metadata.
        return compose_profiles(config, value["compositionIds"], value.get("compositionQuality"))
    ident = value.get("id", "general-hq") if isinstance(value, dict) else (value or "general-hq")
    for row in list_profiles(config):
        if row["id"] == ident:
            if not row["available"]:
                raise ValueError(row["unavailableReason"])
            return row
    raise ValueError("Unknown processing profile")


def prepare_profile(config, profile: dict, directory: Path) -> dict:
    """Snapshot this generation's scripts/shaders, recording exact provenance."""
    root = Path(setting(config, "mpv_root")).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {"profile": profile["id"], "files": [], "rgb": profile["rgb"]}
    if "compositionIds" in profile:
        manifest["composition"] = {
            "profileIds": profile["compositionIds"], "quality": profile["compositionQuality"],
            "stages": profile["compositionStages"], "provenance": profile["compositionProvenance"],
        }
    if profile.get("desktopStage"):
        stage = dict(profile["desktopStage"])
        executable = Path(stage["executable"])
        manifest["files"].append({"path": str(executable), "sha256": hashlib.sha256(executable.read_bytes()).hexdigest()})
        manifest["desktopStage"] = stage
    shader_parts = []
    for relative in profile["shaders"]:
        path = root / relative
        data = path.read_bytes()
        manifest["files"].append({"path": str(path), "sha256": hashlib.sha256(data).hexdigest()})
        shader_parts.append(data.decode("utf-8-sig"))
    if profile["rgb"]:
        clamp_path = Path(__file__).with_name("rgb_clamp.glsl")
        clamp_data = clamp_path.read_bytes()
        manifest["files"].append({"path": str(clamp_path.resolve()), "sha256": hashlib.sha256(clamp_data).hexdigest()})
        shader_parts.append(clamp_data.decode("utf-8"))
        manifest["rgbReference"] = "Shader output clipped to display RGB [0,1], then quantized once to full-range 10-bit RGB"
    # One libplacebo user-shader parser accepts an ordered set of mpv HOOK blocks.
    shader = directory / "processing.glsl"
    if shader_parts:
        shader.write_text("\n\n".join(shader_parts) + "\n", encoding="utf-8")
    manifest["shader_path"] = str(shader) if shader_parts else None
    scripts = []
    source_scripts = profile.get("vs_scripts") or ([profile["vs_script"]] if profile.get("vs_script") else [])
    for index, relative in enumerate(source_scripts):
        original = root / relative
        data = original.read_bytes()
        script = directory / f"processing-{index}.vpy"
        script.write_bytes(data)
        manifest["files"].append({"path": str(original), "sha256": hashlib.sha256(data).hexdigest()})
        scripts.append(str(script))
    manifest["vs_script_path"] = scripts[0] if len(scripts) == 1 else None
    manifest["vs_script_paths"] = scripts
    if profile.get("lsfg"):
        module = root / _LSFG_MODULE
        for name in _LSFG_FILES:
            data = (module / name).read_bytes()
            manifest["files"].append({"path": str(module / name), "sha256": hashlib.sha256(data).hexdigest()})
        manifest["lsfg"] = {"multiplier": int(profile["lsfg"]["multiplier"]),
                            "version": str(profile["lsfg"].get("version", "3.1")), "module_dir": str(module),
                            "dll_path": str(setting(config, "lsfg_dll_path", _LSFG_DLL))}
    return manifest
