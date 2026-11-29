from pathlib import Path
import os, subprocess, json
root = Path(__file__).resolve().parents[3]
proof = root / '.private/lsfg-gpu-proof'
proof.mkdir(exist_ok=True)
ffmpeg = Path(r'C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Server\ffmpeg.exe')
fixture=proof/'stationary-10bit.mkv'
subprocess.run([str(ffmpeg),'-v','error','-y','-f','lavfi','-i','color=white:size=512x288:rate=24000/1001','-t','3','-an','-c:v','ffv1','-pix_fmt','yuv420p10le','-colorspace','bt709','-color_trc','bt709','-color_primaries','bt709',str(fixture)],check=True,timeout=20,capture_output=True)
out=proof/'runtime.json'
driver=proof/'driver.lua'
driver.write_text('''local utils = require 'mp.utils'
local samples = {}
mp.add_periodic_timer(0.1, function()
 local stats=mp.get_property_native('lsfg-stats')
 if stats then
  samples[#samples+1]={time=mp.get_time(), stats=stats, pos=mp.get_property_number('time-pos'), vo=mp.get_property('current-vo'), output=mp.get_property_native('video-out-params'), drops=mp.get_property_number('frame-drop-count')}
 end
end)
mp.register_event('shutdown',function()
 local f=io.open('''+repr(out.as_posix())+''','w')
 if f then f:write(utils.format_json(samples)); f:close() end
end)
''',encoding='utf-8')
env=os.environ.copy()
env['JUB_LSFG_PROBE_FRAMES']='8'
env['PATH']=str(root/'.private/toolchains/mpv-gpu-deps/sysroot/ucrt64/bin')+';'+r'C:\Library\General\Utilities\Programs\Media Programs\Media Player Video'+';'+env['PATH']
command=[str(root/'.private/mpv-gpu-candidate/mpv.com'),'--no-config','--load-scripts=no','--terminal=no','--audio=no','--hwdec=no','--vo=gpu-next','--gpu-api=d3d11','--focus-on=never','--geometry=512x288+0+0','--no-border','--no-keep-open','--title=LSFG GPU validation','--video-sync=display-resample','--interpolation=no','--target-trc=bt.1886','--target-prim=bt.709','--target-colorspace-hint=no','--lsfg-enable=yes','--lsfg-multiplier=3','--lsfg-flow-scale=1','--lsfg-performance-mode=quality','--lsfg-processing-res=video','--lsfg-strict=yes','--lsfg-dll-path='+r'C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll','--script='+str(driver),'--log-file='+str(proof/'runtime.log'),str(fixture)]
result=subprocess.run(command,capture_output=True,timeout=40,env=env,cwd=root)
log=(proof/'runtime.log').read_text(encoding='utf-8',errors='replace')
samples=json.loads(out.read_text()) if out.exists() else []
samples=[s for s in samples if s.get('stats',{}).get('total',0)>0]
report={'exit_code':result.returncode,'samples':len(samples),'last':samples[-1] if samples else None,'lsfg_log':[line for line in log.splitlines() if '][vo/gpu-next] lsfg:' in line.lower() or '][vo/gpu-next] lsfg ' in line.lower() or 'lsfg-probe:' in line or '][e]' in line][-15:]}
(proof/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
assert result.returncode == 0, report
assert samples and samples[-1]['stats']['interpolated'] > 0, report
assert samples[-1]['drops'] == 0, report
assert samples[-1]['output']['pixelformat'] == 'yuv420p10', report
assert 'GPU-resident 512x288 rgba16hf' in log, report
assert not any('][e]' in line for line in report['lsfg_log']), report
print(json.dumps(report,indent=2))
