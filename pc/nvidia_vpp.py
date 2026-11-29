"""Explicit offscreen export of the installed D3D11 NVIDIA VSR stage.

Only the known SDR VSR recipe is supported. TrueHDR is deliberately rejected:
the current driver accepts its extension but produces unchanged SDR pixels.
"""
from fractions import Fraction
from pathlib import Path


VSR_FILTER = "d3d11vpp=scale=2:scaling-mode=nvidia"
# The actual Worker VSR->RGB atlas path was decoded successfully for both
# installed recipes; the combined RIFE recipe retained its doubled 48 fps.
# Reports: .private/vsr-worker-proof-playkit-{51a412c4da,8b585f9f05}-rgb/proof.json
VSR_WORKER_VALIDATED = True


def helper_path(config=None):
    default = Path(__file__).with_name("native") / "vpp-export.exe"
    if config is None:
        return default
    value = config.get("nvidia_vpp_path", default) if isinstance(config, dict) else getattr(config, "nvidia_vpp_path", default)
    return Path(value).resolve()


def resolve_filters(filters, config=None):
    """Return a deterministic VSR stage and unavailable reasons as plain data."""
    if not filters:
        return None, []
    if filters == [VSR_FILTER]:
        path = helper_path(config)
        stage = {"kind": "nvidia-vsr", "scale": 2, "inputFormat": "yuv420p10le", "outputFormat": "x2bgr10le", "executable": str(path)}
        problems = [] if path.is_file() else ["The offscreen D3D11 NVIDIA VSR helper must be built on this PC."]
        if not VSR_WORKER_VALIDATED:
            problems.append("The offscreen NVIDIA VSR streaming stage is awaiting integration validation.")
        return stage, problems
    if any("nvidia-true-hdr" in item.lower() for item in filters):
        return None, ["NVIDIA TrueHDR via D3D11 is unavailable: this driver accepted the extension but did not render HDR pixels."]
    return None, ["This preset requires unsupported desktop D3D11/NVIDIA processing; its stages cannot be silently omitted."]


def export_command(config, stage, width, height, fps):
    """Build one pipe stage before GLSL rendering, preserving VSR's exact 2x."""
    if not stage or stage.get("kind") != "nvidia-vsr" or stage.get("scale") != 2:
        raise ValueError("Unsupported NVIDIA processing stage")
    width, height = int(width), int(height)
    if width <= 0 or height <= 0 or width % 2 or height % 2 or width * 2 > 8192 or height * 2 > 8192:
        raise ValueError("NVIDIA VSR requires even source dimensions no larger than 4096")
    rate = Fraction(str(fps)).limit_denominator(1_001_000)
    if not 0 < rate <= 240:
        raise ValueError("NVIDIA VSR frame rate is unsupported")
    path = helper_path(config)
    if not path.is_file():
        raise ValueError("The offscreen NVIDIA VSR helper is missing")
    return [str(path), "--width", str(width), "--height", str(height), "--out-width", str(width * 2), "--out-height", str(height * 2), "--fps", str(rate), "--mode", "vsr", "--input", "yuv420p10le", "--output", "x2bgr10le"]
