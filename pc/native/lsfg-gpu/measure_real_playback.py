"""Measure presentation smoothness on real media with the installed PlayKit mpv.

Plays one file fullscreen and muted with --no-config (no resume/state writes),
replicating the owner's render options, and measures fixed windows per mode.
--shim launches like Jellyfin MPV Shim instead (full owner config + shim args).
Usage: measure_real_playback.py FILE [--start S] [--modes off,x2,display,off]
       [--seconds N] [--tag NAME] [--shim] [--extra=--opt=value ...]
"""
from pathlib import Path
import argparse, json, os, subprocess

root = Path(__file__).resolve().parents[3]
playkit = Path(r'C:\Library\General\Utilities\Programs\Media Programs\Media Player Video')
ap = argparse.ArgumentParser()
ap.add_argument('file')
ap.add_argument('--start', type=float, default=300)
ap.add_argument('--modes', default='off,x2,display,off')
ap.add_argument('--seconds', type=float, default=6)
ap.add_argument('--tag', default='run')
ap.add_argument('--extra', action='append', default=[])
ap.add_argument('--exe', default=str(playkit / 'mpv.com'))
ap.add_argument('--shim', action='store_true', help='launch like Jellyfin MPV Shim (full owner config)')
a = ap.parse_args()
proof = root / '.private/lsfg-real-playback' / a.tag
proof.mkdir(parents=True, exist_ok=True)
out = proof / 'runtime.json'
out.unlink(missing_ok=True)
modes = a.modes.split(',')
driver = proof / 'driver.lua'
driver.write_text('''local utils = require 'mp.utils'
local modes = utils.parse_json(''' + json.dumps(json.dumps(modes)) + ''')
local seconds = ''' + str(a.seconds) + '''
local results, index, mark, settle_until, started = {}, 0, nil, nil, false
local function sample()
  local passes = mp.get_property_native('vo-passes') or {}
  local fresh_peak, fresh_avg = 0, 0
  for _, pass in ipairs(passes.fresh or {}) do
    fresh_peak = fresh_peak + (pass.peak or 0); fresh_avg = fresh_avg + (pass.avg or 0)
  end
  return {time=mp.get_time(), pos=mp.get_property_number('time-pos'),
    stats=mp.get_property_native('lsfg-stats') or {}, mode=mp.get_property('lsfg-multiplier'),
    enabled=mp.get_property_native('lsfg-enable'), flow=mp.get_property_number('lsfg-flow-scale'),
    drop=mp.get_property_number('frame-drop-count'), mistimed=mp.get_property_number('mistimed-frame-count'),
    delayed=mp.get_property_number('vo-delayed-frame-count'), display=mp.get_property_number('display-fps'),
    observed=mp.get_property_number('estimated-display-fps'), jitter=mp.get_property_number('vsync-jitter'),
    sync=mp.get_property('video-sync'), display_sync=mp.get_property_native('display-sync-active'),
    interpolation=mp.get_property_native('interpolation'), fresh_peak_ns=fresh_peak, fresh_avg_ns=fresh_avg,
    vsync_ratio=mp.get_property_number('vsync-ratio'), fs=mp.get_property_native('fullscreen'),
    display_names=mp.get_property_native('display-names')}
end
local function apply(mode)
  if mode == 'off' then
    mp.commandv('script-message', 'jub-lsfg-mode', '1')
    mp.add_timeout(0.1, function()
      mp.set_property('video-sync', 'display-resample'); mp.set_property_native('interpolation', false)
    end)
  elseif mode == 'x2' or mode == 'x3' or mode == 'x4' then
    mp.commandv('script-message', 'jub-lsfg-mode', mode:sub(2))
  else
    mp.commandv('script-message', 'jub-lsfg-mode', mode)
  end
end
local function next_mode()
  index = index + 1
  if index > #modes then mp.commandv('quit'); return end
  apply(modes[index]); mark = nil; settle_until = mp.get_time() + 1.5
end
mp.register_event('file-loaded', function()
  if started then return end
  started = true
  mp.add_timeout(0.5, next_mode)
end)
mp.add_periodic_timer(0.1, function()
  if index == 0 or index > #modes or mp.get_time() < settle_until then return end
  local s = sample()
  if not mark then mark = s; return end
  if s.time - mark.time >= seconds then
    results[#results + 1] = {mode=modes[index], first=mark, last=s}
    next_mode()
  end
end)
mp.add_timeout(120, function() mp.commandv('quit', 19) end)
mp.register_event('shutdown', function()
  local f = io.open(''' + json.dumps(out.as_posix()) + ''', 'w')
  if f then f:write(utils.format_json(results)); f:close() end
end)
''', encoding='utf8')
env = os.environ.copy()
env['PATH'] = str(playkit) + ';' + env['PATH']
common = ['--terminal=no', '--mute=yes', '--fs', '--focus-on=never', '--start=' + str(a.start),
          '--save-position-on-quit=no', '--resume-playback=no', '--script=' + str(driver),
          '--log-file=' + str(proof / 'runtime.log'), '--msg-level=all=warn,cplayer=info,vo/gpu-next=info']
if a.shim:
    # Exactly how Jellyfin MPV Shim starts PlayKit mpv (mpv_ext, mpv_ext_no_ovr):
    # the owner's full config and scripts, plus the shim's own arguments.
    # Only persistence is switched off so the test writes none of the owner's state.
    shim = Path(r'C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin MPV Shim\_internal\jellyfin_mpv_shim')
    cmd = [a.exe, '--input-default-bindings=yes', '--input-vo-keyboard=yes', '--input-media-keys=yes',
           '--player-operation-mode=cplayer', '--hwdec=no', '--osc=no', '--script=' + str(shim / 'mouse.lua'),
           '--audio-display=no', '--auto-window-resize=no', '--idle=yes',
           '--script-opts-append=save_global_props-load=no', *common, *a.extra, a.file]
else:
    cmd = [a.exe, '--no-config', '--load-scripts=no', '--vo=gpu-next', '--hwdec=auto-copy',
           '--scale=lanczos', '--cscale=lanczos', '--dscale=lanczos', '--correct-downscaling=yes',
           '--sigmoid-upscaling=yes', '--dither-depth=auto', '--target-colorspace-hint=no', '--ao=wasapi',
           '--keep-open=yes', '--gpu-shader-cache-dir=' + str(playkit / 'portable_config/_cache/shader'),
           '--script=' + str(playkit / 'portable_config/scripts/Custom_LSFG_3_1.lua'),
           *common, *a.extra, a.file]
result = subprocess.run(cmd, capture_output=True, timeout=180, env=env, cwd=playkit)
data = json.loads(out.read_text()) if out.exists() else []
report = {'exit_code': result.returncode, 'file': Path(a.file).name, 'extra': a.extra, 'windows': []}
for w in data:
    f, l = w['first'], w['last']
    dt = l['time'] - f['time']
    st = {k: (l['stats'].get(k) or 0) - (f['stats'].get(k) or 0) for k in
          ('unique_generated', 'unique_original', 'generated_computed', 'repeated', 'fallback', 'total')}
    report['windows'].append({
        'mode': w['mode'], 'seconds': round(dt, 2),
        'observed_hz': l['observed'], 'display_hz': l['display'], 'vsync_jitter': l['jitter'],
        'delayed': (l['delayed'] or 0) - (f['delayed'] or 0),
        'mistimed': (l['mistimed'] or 0) - (f['mistimed'] or 0), 'drop': (l['drop'] or 0) - (f['drop'] or 0),
        'unique_fps': round((st['unique_generated'] + st['unique_original']) / dt, 2) if st['total'] else None,
        'draws_per_s': round(st['total'] / dt, 2) if st['total'] else None,
        'flow_scale': l.get('flow'),
        'media_speed': round(((l['pos'] or 0) - (f['pos'] or 0)) / dt, 3),
        'lsfg_size': f"{l['stats'].get('width')}x{l['stats'].get('height')}" if st['total'] else None,
        'fallback': st['fallback'], 'fresh_peak_ms': round((l['fresh_peak_ns'] or 0) / 1e6, 3),
        'fresh_avg_ms': round((l['fresh_avg_ns'] or 0) / 1e6, 3), 'sync': l['sync'],
        'display_sync': l['display_sync'], 'lsfg': l['enabled'], 'fullscreen': l['fs'],
        'display_names': l['display_names']})
(proof / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=1))
