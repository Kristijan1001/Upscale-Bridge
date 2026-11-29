"""One bounded General 4K baseline/LSFG check; does not open user sources/config."""
from pathlib import Path
import os, subprocess, json, re, time, sys
root=Path(__file__).resolve().parents[3]
playkit=Path(r'C:\Library\General\Utilities\Programs\Media Programs\Media Player Video')
managed_hdr='--managed-hdr' in sys.argv
proof=root/('.private/lsfg-gpu-combined-hdr' if managed_hdr else '.private/lsfg-gpu-combined')
proof.mkdir(exist_ok=True)
ffmpeg=Path(r'C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Server\ffmpeg.exe')
fixture=root/'.private/lsfg-gpu-combined/1080p-patches-motion.mkv'
if not fixture.exists():
    subprocess.run([str(ffmpeg),'-v','error','-y','-f','lavfi','-i','color=black:s=1920x1080:r=24000/1001,drawbox=x=640:y=0:w=640:h=ih:color=gray:t=fill,drawbox=x=1280:y=0:w=640:h=ih:color=white:t=fill','-f','lavfi','-i','testsrc2=s=1920x216:r=24000/1001','-filter_complex','[0:v][1:v]overlay=0:864,format=yuv420p10le','-t','10','-an','-c:v','ffv1','-colorspace','bt709','-color_trc','bt709','-color_primaries','bt709',str(fixture)],check=True,timeout=30,capture_output=True)

env=os.environ.copy()
env['PATH']=str(root/'.private/mpv-gpu-candidate')+';'+str(playkit)+';'+env['PATH']
vpy=playkit/'portable_config/vs/Upscale/ESRGAN_Light_RealESRGANv2_animevideo_xsx2.vpy'
shader=playkit/'portable_config/shaders/Anime4K/Anime4K_AIO_optQ.glsl'
reports={}
for name,enabled in [('general',False),('general_lsfg_x2',True)]:
    out=proof/(name+'.json')
    driver=proof/(name+'.lua')
    driver.write_text('''local utils=require 'mp.utils'
local samples={}
local first_video=nil
local window=nil
local ended=false
local function snapshot()
 return {wall=mp.get_time(), pos=mp.get_property_number('time-pos'), estimated_vf_fps=mp.get_property_number('estimated-vf-fps'), drops=mp.get_property_number('frame-drop-count'), decoder_drops=mp.get_property_number('decoder-frame-drop-count'), mistimed=mp.get_property_number('mistimed-frame-count'), stats=mp.get_property_native('lsfg-stats'), output=mp.get_property_native('video-out-params'), vsync=mp.get_property_number('vsync-ratio'), display_sync=mp.get_property_native('display-sync-active')}
end
mp.add_periodic_timer(0.1,function()
 local s=snapshot()
 if s.pos and s.pos>0 and s.output then
  if not first_video then first_video=s end
  samples[#samples+1]=s
  if not window and s.pos>=4 then window=s end
  if window and s.wall-window.wall>=4 and not ended then
   ended=true
   mp.commandv('quit')
  end
 end
end)
mp.add_timeout(55,function() mp.commandv('quit',19) end)
mp.register_event('shutdown',function()
 local f=io.open('''+json.dumps(out.as_posix())+''','w')
 if f then f:write(utils.format_json({first_video=first_video,window_start=window,samples=samples})); f:close() end
end)
''',encoding='utf-8')
    runenv=env.copy()
    if enabled:
        runenv['JUB_LSFG_PROBE_FRAMES']='8'
        runenv['JUB_LSFG_PROBE_START']='3'
    vf='vapoursynth=file=%'+str(len(str(vpy).encode()))+'%'+str(vpy)
    command=[str(root/'.private/mpv-gpu-candidate/mpv.com'),'--no-config','--load-scripts=no','--terminal=no','--audio=no','--hwdec=no','--vo=gpu-next','--gpu-api=d3d11','--focus-on=never','--geometry=3840x2160+0+0','--autofit=3840x2160','--no-border','--no-keep-open','--title=General4K bounded GPU validation','--video-sync=display-resample','--interpolation=no','--target-trc='+('pq' if managed_hdr else 'bt.1886'),'--target-prim='+('bt.2020' if managed_hdr else 'bt.709'),'--target-colorspace-hint='+('yes' if managed_hdr else 'no'),'--fbo-format=rgba16f','--scale=lanczos','--dscale=lanczos','--cscale=lanczos','--config-dir='+str(playkit/'portable_config'),'--vf='+vf,'--glsl-shaders-append='+str(shader),'--lsfg-enable='+('yes' if enabled else 'no'),'--lsfg-multiplier=2','--lsfg-flow-scale=1','--lsfg-performance-mode=quality','--lsfg-processing-res=video','--lsfg-strict=yes','--lsfg-dll-path='+r'C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll','--script='+str(driver),'--log-file='+str(proof/(name+'.log')),str(fixture)]
    started=time.monotonic()
    result=subprocess.run(command,capture_output=True,timeout=65,env=runenv,cwd=playkit)
    elapsed=time.monotonic()-started
    data=json.loads(out.read_text()) if out.exists() else {}
    log=(proof/(name+'.log')).read_text(encoding='utf-8',errors='replace')
    report={'exit_code':result.returncode,'total_wall':elapsed,'first_video':data.get('first_video'),'window_start':data.get('window_start'),'window_end':data.get('samples',[None])[-1] if data.get('samples') else None,'errors':[line for line in log.splitlines() if '][e]' in line or 'Failed' in line or 'failed' in line or 'lsfg-probe:' in line or 'GPU-resident' in line][-35:]}
    a,b=report['window_start'],report['window_end']
    if a and b:
        dt=b['wall']-a['wall']; dp=b['pos']-a['pos']
        report['steady']={'wall_seconds':dt,'media_seconds':dp,'source_fps_by_media_clock':dp/dt*(24000/1001),'drop_delta':(b.get('drops')or 0)-(a.get('drops')or 0),'decoder_drop_delta':(b.get('decoder_drops')or 0)-(a.get('decoder_drops')or 0),'mistimed_delta':(b.get('mistimed')or 0)-(a.get('mistimed')or 0)}
        if a.get('stats') and b.get('stats'):
            report['steady']['native_stats_delta']={k:b['stats'][k]-a['stats'][k] for k in ['total','interpolated','real','fallback']}
    reports[name]=report
    (proof/'summary.json').write_text(json.dumps(reports,indent=2)+'\n')
    print(name,json.dumps({k:v for k,v in report.items() if k not in ['first_video','window_start','window_end','errors']},indent=2))
    if result.returncode!=0 or not a:
        print('\n'.join(report['errors'])[-4500:])
        break
print('Proof:',proof/'summary.json')
