from pathlib import Path
import os,json,re,subprocess,sys
from types import SimpleNamespace
root=Path(__file__).resolve().parents[3]
playkit=Path(r'C:\Library\General\Utilities\Programs\Media Programs\Media Player Video')
api='vulkan' if '--vulkan' in sys.argv else 'd3d11'
wasapi='--wasapi' in sys.argv
proof=root/('.private/lsfg-clock-display2-'+api+('-wasapi' if wasapi else '-silent'))
proof.mkdir(exist_ok=True)
fixture=root/('.private/lsfg-pacing-display2/1080p-patches-motion-silent-pcm.mkv' if wasapi else '.private/lsfg-gpu-combined/1080p-patches-motion.mkv')
assert fixture.is_file()
profiles=(playkit/'portable_config/profiles.conf').read_text(encoding='utf8')
profile=re.search(r'(?ms)^\[vsync_auto\].*?(?=^\[|\Z)',profiles).group(0)
assert 'lsfg-enable' in profile,'Apply the native LSFG auto-profile guard before running this check.'
(proof/'profiles.conf').write_text(profile,encoding='utf8')
out=proof/'runtime.json'
driver=proof/'driver.lua'
driver.write_text('''local utils=require 'mp.utils'
local samples={}
local window=nil
local first_video=nil
local redraws=0
local on_end=nil
local off_switch=nil
local off_window=nil
local off_end=nil
local enabled_once=false
mp.register_event('file-loaded',function()
 if enabled_once then return end
 enabled_once=true
 mp.add_timeout(0.2,function() mp.commandv('script-message','jub-lsfg-mode','2') end)
end)
mp.add_periodic_timer(0.05,function()
 redraws=redraws+1
 mp.osd_message('LSFG OSD redraw regression check '..redraws,0.15)
end)
mp.add_periodic_timer(0.1,function()
 local s={time=mp.get_time(),pos=mp.get_property_number('time-pos'),
  stats=mp.get_property_native('lsfg-stats'),drop=mp.get_property_number('frame-drop-count'),
  decoder=mp.get_property_number('decoder-frame-drop-count'),mistimed=mp.get_property_number('mistimed-frame-count'),
  delayed=mp.get_property_number('vo-delayed-frame-count'),display=mp.get_property_number('display-fps'),
  observed=mp.get_property_number('estimated-display-fps'),jitter=mp.get_property_number('vsync-jitter'),
  sync=mp.get_property('video-sync'),display_sync=mp.get_property_native('display-sync-active'),
  avsync=mp.get_property_number('avsync'),audio_speed=mp.get_property_number('audio-speed-correction'),video_speed=mp.get_property_number('video-speed-correction'),current_ao=mp.get_property('current-ao'),mute=mp.get_property_native('mute'),interpolation=mp.get_property_native('interpolation'),gpu_context=mp.get_property('current-gpu-context'),redraw_requests=redraws,duration=mp.get_property_number('duration'),display_names=mp.get_property_native('display-names')}
 if s.pos and s.stats and s.stats.unique_generated then
  samples[#samples+1]=s
  if not first_video and s.stats.unique_generated>0 then first_video=s end
  if not on_end and not window and s.pos>=3 and s.stats.unique_generated>0 then window=s end
  if window and not on_end and s.time-window.time>=4 then
   on_end=s;off_switch=s.time;mp.commandv('script-message','jub-lsfg-mode','1')
  elseif on_end and not off_window and s.time-off_switch>=0.75 then off_window=s
  elseif off_window and s.time-off_window.time>=4 then off_end=s;mp.commandv('quit') end
 end
end)
mp.add_timeout(40,function()mp.commandv('quit',19)end)
mp.register_event('shutdown',function()
 local f=io.open('''+json.dumps(out.as_posix())+''','w')
 if f then f:write(utils.format_json({first_video=first_video,window_start=window,on_end=on_end,off_window=off_window,off_end=off_end,samples=samples}));f:close()end
end)
''',encoding='utf8')
env=os.environ.copy();env['PATH']=str(root/'.private/mpv-gpu-candidate')+';'+str(playkit)+';'+env['PATH']
env.pop('JUB_LSFG_PROBE_FRAMES',None);env.pop('JUB_LSFG_PROBE_START',None)
cmd=[str(root/'.private/mpv-gpu-candidate/mpv.com'),'--no-config','--load-scripts=no','--terminal=no',*(['--ao=wasapi','--mute=yes'] if wasapi else ['--audio=no']),'--hwdec=no','--vo=gpu-next','--gpu-api='+api,'--focus-on=never','--screen=1','--fs-screen=1','--geometry=960x540+200+100','--loop-file=inf','--no-border','--no-keep-open','--title=LSFG redraw/pacing verification','--include='+str(proof/'profiles.conf'),'--video-sync=audio','--interpolation=no','--gpu-shader-cache-dir='+str(proof/'shader-cache'),'--script='+str(root/'pc/native/lsfg/playkit/Custom_LSFG_3_1.lua'),'--script='+str(driver),'--log-file='+str(proof/'runtime.log'),'--msg-level=all=warn,cplayer=info,vo/gpu-next=info',str(fixture)]
result=SimpleNamespace(returncode=0) if '--read-capture' in sys.argv else subprocess.run(cmd,capture_output=True,timeout=50,env=env,cwd=playkit)
data=json.loads(out.read_text()) if out.exists() else {}
first=data.get('window_start');last=data.get('on_end')
report={'exit_code':result.returncode,'first_video':data.get('first_video'),'window_start':first,'window_end':last,'display_override':False,'gpu_api':api,'audio':'muted actual WASAPI' if wasapi else 'no audio stream clock','scene':'1920x1080 ten-bit SDR, no upscale, native LSFGx2 quality/fullflow, actual target,20HzOSD updates'}
if first and last:
 dt=last['time']-first['time'];keys=['total','interpolated','real','fallback','unique_generated','unique_original','repeated','generated_computed','source_renders','video_invalidations']
 delta={k:last['stats'][k]-first['stats'][k] for k in keys}
 report['steady']={'wall_seconds':dt,'native_deltas':delta,'unique_generated_fps':delta['unique_generated']/dt,'unique_original_fps':delta['unique_original']/dt,'unique_output_fps':(delta['unique_generated']+delta['unique_original'])/dt,'draw_fps':delta['total']/dt,'redraw_requests':last['redraw_requests']-first['redraw_requests'],'drop_delta':last['drop']-first['drop'],'decoder_drop_delta':last['decoder']-first['decoder'],'mistimed_delta':last['mistimed']-first['mistimed'],'delayed_delta':last.get('delayed',0)-first.get('delayed',0),'natural_display_hz':last.get('display'),'observed_hz':last.get('observed'),'jitter':last.get('jitter'),'sync':last['sync'],'interpolation':last['interpolation']}
a,b=data.get('off_window'),data.get('off_end')
if a and b:
    dt=b['time']-a['time'];dp=b['pos']-a['pos']
    if dp<0: dp+=b['duration']
    stage=[sample for sample in data['samples'] if a['time']<=sample['time']<=b['time']]
    def recent_counter(name):
        available=[sample.get(name) for sample in stage if isinstance(sample.get(name),(int,float))]
        if len(available)<2:return None
        return sum(max(0,current-previous) for previous,current in zip(available,available[1:]))
    report['off']={'wall_seconds':dt,'source_fps_by_media_clock':dp/dt*(24000/1001),'drop_delta':recent_counter('drop'),'decoder_drop_delta':recent_counter('decoder'),'mistimed_delta':recent_counter('mistimed'),'delayed_delta':recent_counter('delayed'),'sync':b['sync'],'natural_display_hz':b.get('display'),'last_observed_hz_stale_when_display_sync_inactive':b.get('observed'),'jitter_stale_when_display_sync_inactive':b.get('jitter'),'display_names':b.get('display_names')}
    report['steady']['display_names']=last.get('display_names')
    media_progress=last['pos']-first['pos']
    if media_progress<0:media_progress+=last['duration']
    report['steady']['media_clock_source_fps']=media_progress/(last['time']-first['time'])*(24000/1001)
    av=[abs(sample['avsync']) for sample in data['samples'] if first['time']<=sample['time']<=last['time'] and isinstance(sample.get('avsync'),(int,float))]
    report['steady']['max_abs_avsync']=max(av) if av else None
    report['steady']['current_ao']=last.get('current_ao')
    report['steady']['muted']=last.get('mute')
steady=report.get('steady',{})
report['content_clock_restored']=bool(23.4<=steady.get('media_clock_source_fps',0)<=24.6 and steady.get('unique_output_fps',0)>46 and steady.get('native_deltas',{}).get('fallback',1)==0 and steady.get('drop_delta',1)==0 and steady.get('mistimed_delta',1)==0)
report['audio_clock_checked']=wasapi and steady.get('current_ao')=='wasapi'
report['audio_within_25ms']=None if not wasapi else isinstance(steady.get('max_abs_avsync'),(int,float)) and steady['max_abs_avsync']<=0.025
# Keep physical-refresh pacing separate; missed repeated refreshes remain visible.
report['pacing_resolved']=bool(report.get('steady',{}).get('delayed_delta',1)==0 and report.get('steady',{}).get('unique_output_fps',0)>46)
report['counter_semantics']='unique images selected by renderer before flip; not a hardware scanout measurement'
(proof/'proof.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k in ['steady','off']},indent=2))
assert result.returncode==0 and first and last and a and b,report
assert any('DISPLAY2' in name for name in (last.get('display_names') or [])),report
assert abs(last.get('display',0)-165)<1,report
assert last['sync']=='display-resample' and last['interpolation']==False,report
assert delta['unique_generated']>0 and delta['fallback']==0,report
assert delta['video_invalidations']==0,'OSD redraw invalidated video state: '+str(report)
assert delta['generated_computed']<=delta['unique_generated']+2,'Repeated OSD draw recomputed LSFG phase: '+str(report)
assert delta['source_renders']<=delta['unique_original']+6,'Repeated OSD draw rerendered processed sources: '+str(report)
print('GPU cache/OSD checks pass; evaluate media progress and A/V below. No scanout-FPS guarantee.')
