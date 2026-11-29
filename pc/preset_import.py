"""Import processing menus from PlayKit as data, never execute input commands.

Preserves stage order within the VS and shader chains. Unsupported desktop-only
filters remain visible with a reason instead of being silently dropped.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

try:
    from .nvidia_vpp import resolve_filters
except ImportError:
    from nvidia_vpp import resolve_filters

_VS = re.compile(r'\bvf\s+(?:toggle|add|append)\s+vapoursynth\s*=\s*["\']([^"\']+)["\']', re.I)
_SHADER = re.compile(r'\bchange-list\s+glsl-shaders\s+(?:toggle|append|add)\s+["\']([^"\']+)["\']', re.I)
_OTHER_VF = re.compile(r'\bvf\s+(?:toggle|add|append)\s+(?!vapoursynth\b)([^;\s]+)', re.I)
_CATEGORIES = {"Combined", "VF Filter", "Frame Interpolation", "Super Resolution", "Shader", "NVIDIA"}


def _get(config, name, default=None):
    return config.get(name, default) if isinstance(config, dict) else getattr(config, name, default)


def _asset(root: Path, value: str):
    if not value.startswith("~~/"):
        return None, "Only files inside the installed PlayKit configuration are supported."
    relative = "portable_config/" + value[3:].replace("\\", "/")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None, "A preset references a file outside the PlayKit installation."
    if candidate.is_file():
        return candidate.relative_to(root.resolve()).as_posix(), None
    # This menu contains a repeated FrameInterpolation component. Resolve the
    # same filename only within its expected asset category, without editing it.
    parts = relative.split("/")
    normalized = "/".join(part for index, part in enumerate(parts) if not index or part != parts[index - 1])
    repaired = root / normalized
    if repaired.is_file():
        return repaired.relative_to(root).as_posix(), None
    return relative, f"Installed file is missing: {Path(relative).name}"


def import_presets(config) -> list[dict]:
    root = Path(_get(config, "mpv_root", "")).resolve()
    source = root / "portable_config" / "input_uosc.conf"
    if not source.is_file():
        return []
    result = []
    for number, original in enumerate(source.read_text(encoding="utf-8-sig").splitlines(), 1):
        if "#!" not in original:
            continue
        binding, label = original.split("#!", 1)
        label = " ".join(label.strip().split())
        category, separator, name = label.partition(">")
        category, name = category.strip(), name.strip()
        if category not in _CATEGORIES or not separator or name in ("", "---", "Clear"):
            continue
        stripped = binding.strip()
        if not stripped or stripped.startswith("#"):
            continue
        split = stripped.split(None, 1)
        if len(split) != 2:
            continue
        shortcut, commands = split
        vs_matches = list(_VS.finditer(commands))
        vs_paths = [match.group(1) for match in vs_matches]
        shader_paths = [match.group(1) for match in _SHADER.finditer(commands)]
        other_matches = list(_OTHER_VF.finditer(commands))
        other_filters = [match.group(1) for match in other_matches]
        if not (vs_paths or shader_paths or other_filters):
            continue
        problems, scripts, shaders = [], [], []
        for target, paths in ((scripts, vs_paths), (shaders, shader_paths)):
            for path in paths:
                relative, error = _asset(root, path)
                if relative:
                    target.append(relative)
                if error:
                    problems.append(error)
        desktop_stage, desktop_problems = resolve_filters(other_filters, config)
        problems.extend(desktop_problems)
        if desktop_stage and vs_matches and other_matches[0].start() < vs_matches[-1].end():
            problems.append("The desktop D3D11 stage precedes a VapourSynth stage; this ordering is unsupported by the streaming worker.")
        digest = hashlib.sha256((shortcut + "\0" + label).encode()).hexdigest()[:10]
        base = "playkit-" + digest
        transport = _get(config, "rgb_transport", "planes")
        if transport not in {"planes", "atlas", "ffv1"}:
            raise ValueError("rgb_transport must be 'planes', 'atlas' or 'ffv1'")
        for rgb in (True, False):
            result.append({
                "id": base + ("-rgb" if rgb else ""),
                "baseId": base,
                "name": name + (" · RGB lossless" if rgb else " · HEVC lossless"),
                "presetName": name,
                "category": category,
                "description": "Imported from your PlayKit menu. " + (
                    ("Preserves every rendered RGB10 sample by reversible placement in HEVC Main10 Y/U/V planes; requires the matching V2 decoder shader." if transport == "planes" else "Preserves rendered 10-bit RGB samples in a reversible lossless HEVC Main10 luma atlas; requires the matching Bridge decoder shader." if transport == "atlas" else "Diagnostic lossless FFV1 RGB transport; requires tablet software decoding.")
                    if rgb else "Hardware HEVC lossless preserves final 10-bit 4:2:0 samples; RGB chroma conversion is part of this compatibility mode."
                ),
                "shortcut": shortcut,
                "sourceFile": "portable_config/input_uosc.conf",
                "sourceLine": number,
                "vs_script": scripts[0] if scripts else None,
                "vs_scripts": scripts,
                "shaders": shaders,
                "desktopFilters": other_filters,
                **({"desktopStage": desktop_stage} if desktop_stage else {}),
                "rgb": rgb,
                "default": False,
                "diagnostic": False,
                "videoFormat": ("hevc-main10-lossless-rgb-planes-v2" if transport == "planes" else "hevc-main10-lossless-rgb-atlas-v1" if transport == "atlas" else "ffv1-gbrp10le-lossless-rgb") if rgb else "hevc-main10-lossless-yuv420",
                **({"rgbTransport": transport} if rgb else {}),
                "available": not problems,
                **({"unavailableReason": " ".join(dict.fromkeys(problems))} if problems else {}),
            })
    return result
