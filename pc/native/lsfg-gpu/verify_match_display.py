"""Short real-GPU check of lsfg-multiplier=display against fixed x2.

Plays the 1080p motion fixture in a small window on whatever display is active,
measures ~3 s of x2, switches to Match display through the real menu script and
measures ~3 s again. Match display should select about one unique image per
refresh (display Hz), x2 about twice the source rate. Counters are renderer
selections before flip, not a hardware scanout measurement.
"""
from pathlib import Path
import json, os, subprocess, sys

root = Path(__file__).resolve().parents[3]
playkit = Path(r'C:\Library\General\Utilities\Programs\Media Programs\Media Player Video')
candidate = root / '.private/mpv-gpu-candidate'
fixture = root / '.private/lsfg-gpu-combined/1080p-patches-motion.mkv'
proof = root / '.private/lsfg-match-display'
proof.mkdir(exist_ok=True)
out = proof / 'runtime.json'
out.unlink(missing_ok=True)
driver = proof / 'driver.lua'
driver.write_text('''local utils = require 'mp.utils'
local windows, stage, started, mark = {}, 'x2', false, nil
local function sample()
  return {time=mp.get_time(), pos=mp.get_property_number('time-pos'),
    stats=mp.get_property_native('lsfg-stats'), mode=mp.get_property('lsfg-multiplier'),
    drop=mp.get_property_number('frame-drop-count'), mistimed=mp.get_property_number('mistimed-frame-count'),
    delayed=mp.get_property_number('vo-delayed-frame-count'), display=mp.get_property_number('display-fps'),
    observed=mp.get_property_number('estimated-display-fps'), jitter=mp.get_property_number('vsync-jitter'),
    sync=mp.get_property('video-sync'), display_sync=mp.get_property_native('display-sync-active'),
    display_names=mp.get_property_native('display-names')}
end
mp.register_event('file-loaded', function()
  if started then return end
  started = true
  mp.add_timeout(0.3, function() mp.commandv('script-message', 'jub-lsfg-mode', '2') end)
end)
mp.add_periodic_timer(0.1, function()
  local s = sample()
  if not (s.pos and s.stats and s.stats.unique_generated and s.stats.unique_generated > 0) then return end
  if stage == 'x2' or stage == 'display' then
    if not mark and s.pos >= 1.5 then mark = s end
    if mark and s.time - mark.time >= 3 then
      windows[stage] = {first=mark, last=s}
      mark = nil
      if stage == 'x2' then
        stage = 'settle'
        mp.commandv('script-message', 'jub-lsfg-mode', 'display')
        mp.add_timeout(1.0, function() stage = 'display' end)
      else
        mp.commandv('quit')
      end
    end
  end
end)
mp.add_timeout(40, function() mp.commandv('quit', 19) end)
mp.register_event('shutdown', function()
  local f = io.open(''' + json.dumps(out.as_posix()) + ''', 'w')
  if f then f:write(utils.format_json(windows)); f:close() end
end)
''', encoding='utf8')
env = os.environ.copy()
env['PATH'] = str(candidate) + ';' + str(playkit) + ';' + env['PATH']
cmd = [str(candidate / 'mpv.com'), '--no-config', '--load-scripts=no', '--terminal=no', '--audio=no',
       '--hwdec=no', '--vo=gpu-next', '--gpu-api=d3d11', '--focus-on=never', '--geometry=480x270+40+40',
       '--loop-file=inf', '--no-border', '--title=LSFG Match display check', '--interpolation=no',
       '--gpu-shader-cache-dir=' + str(proof / 'shader-cache'),
       '--script=' + str(root / 'pc/native/lsfg/playkit/Custom_LSFG_3_1.lua'), '--script=' + str(driver),
       '--log-file=' + str(proof / 'runtime.log'), '--msg-level=all=warn,cplayer=info,vo/gpu-next=info',
       str(fixture)]
result = subprocess.run(cmd, capture_output=True, timeout=60, env=env, cwd=playkit)
data = json.loads(out.read_text()) if out.exists() else {}
report = {'exit_code': result.returncode}
for name, window in data.items():
    a, b = window['first'], window['last']
    dt = b['time'] - a['time']
    d = {k: b['stats'][k] - a['stats'][k] for k in
         ('unique_generated', 'unique_original', 'generated_computed', 'repeated', 'fallback', 'total')}
    report[name] = {'mode': b['mode'], 'seconds': round(dt, 3),
                    'unique_output_fps': round((d['unique_generated'] + d['unique_original']) / dt, 2),
                    'unique_generated_fps': round(d['unique_generated'] / dt, 2),
                    'draws_per_second': round(d['total'] / dt, 2),
                    'computed_per_unique_generated': round(d['generated_computed'] / max(1, d['unique_generated']), 3),
                    'fallback': d['fallback'], 'drop': b['drop'] - a['drop'],
                    'mistimed': (b['mistimed'] or 0) - (a['mistimed'] or 0),
                    'delayed': (b['delayed'] or 0) - (a['delayed'] or 0),
                    'display_hz': b['display'], 'observed_hz': b['observed'], 'vsync_jitter': b['jitter'],
                    'sync': b['sync'], 'display_sync': b['display_sync'], 'display_names': b['display_names']}
(proof / 'proof.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
assert result.returncode == 0 and 'x2' in report and 'display' in report, report
assert report['display']['mode'] == 'display' and report['display']['fallback'] == 0, report
assert report['display']['unique_output_fps'] > report['x2']['unique_output_fps'], report
