"""Short native/graph latency sample using PlayKit's installed Python runtime."""
import ctypes as C
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import vapoursynth as vs

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'pc/native/lsfg/playkit'))
from jub_lsfg import _Host, interpolate
os.environ['JUB_LSFG_DIAGNOSTICS'] = '1'

width, height = 1920, 1080
core = vs.core
core.num_threads = 2
base = core.std.BlankClip(width=width, height=height, format=vs.RGBH,
                          length=8, fpsnum=24000, fpsden=1001)


def picture(n, f):
    out = f.copy()
    for p in range(3):
        a = np.asarray(out[p])
        a[:] = 0.1 + p * 0.1
        a[200:700, 200 + n * 12:900 + n * 12] = 0.8 - p * 0.1
    return out


source = core.std.ModifyFrame(base, base, picture)
start = time.perf_counter()
host = _Host(width, height, 2,
             r'C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll', 1.0, False)
evidence = {'resolution': [width, height], 'mode': 'x2 RGBH quality',
            'initialize_ms': (time.perf_counter() - start) * 1000,
            'native_pairs_ms': []}
for index in range(4):
    a, b = source.get_frame(index), source.get_frame(index + 1)
    output = [a.copy()]
    start = time.perf_counter()
    host.generate(a, b, output)
    evidence['native_pairs_ms'].append((time.perf_counter() - start) * 1000)
if hasattr(host, 'timings'):
    evidence['native_timings'] = host.timings()
host.close()
events = []
original_reset, original_generate = _Host.reset, _Host.generate


def reset(self):
    start = time.perf_counter()
    result = original_reset(self)
    events.append({'reset_ms': (time.perf_counter() - start) * 1000})
    return result


def generate(self, *args):
    start = time.perf_counter()
    result = original_generate(self, *args)
    events.append({'generate_ms': (time.perf_counter() - start) * 1000})
    return result


_Host.reset, _Host.generate = reset, generate
output = interpolate(source, 2)
start = time.perf_counter()
for frame in range(12):
    output.get_frame(frame)
evidence['graph_ms'] = (time.perf_counter() - start) * 1000
evidence['graph_events'] = events
evidence['warm_native_mean_ms'] = float(np.mean(evidence['native_pairs_ms'][1:]))
evidence['budget_per_source_pair_ms'] = 1001 / 24
folder = root / '.private/lsfg-performance'
folder.mkdir(parents=True, exist_ok=True)
tag = sys.argv[1] if len(sys.argv) > 1 else 'sample'
(folder / f'{tag}.json').write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
print(json.dumps(evidence, indent=2), flush=True)
