local real_mp = require 'mp'
local real_utils = require 'mp.utils'
local script = os.getenv('JUB_LSFG_MENU_SCRIPT')
local function run(native)
    local props = {path='movie.mkv', vf={{name='vapoursynth',label='upscale'}, {name='format'}},
        vo='gpu', ['video-sync']='audio', interpolation=true, ['lsfg-enable']=false}
    local handlers, errors, writes = {}, {}, {}
    local overlays,removed,clock,last_ass=0,0,0,''
    local timers={}
    local deferred={}
    local fake = {
        get_property=function(name) return props[name] end,
        get_property_number=function(name) return tonumber(props[name]) end,
        get_time=function()return clock end,
        add_timeout=function(_,callback)deferred[#deferred+1]=callback;return{kill=function()end}end,
        add_periodic_timer=function(_,callback)timers[#timers+1]=callback;return{kill=function()end}end,
        create_osd_overlay=function()overlays=overlays+1;return{update=function(self)last_ass=self.data end,remove=function()removed=removed+1 end}end,
        set_property=function(name,value) props[name]=value; writes[#writes+1]={name,value}; return true end,
        get_property_native=function(name)
            if name=='option-info/lsfg-enable' or name=='option-info/lsfg-version' then return native and {type='Flag'} or nil end
            return props[name]
        end,
        set_property_native=function(name,value)
            if name=='vo' then return nil,'unsupported format for accessing property' end; props[name]=value; writes[#writes+1]={name,value}; return true
        end,
        command_native=function(cmd) return cmd[2] end,
        osd_message=function() end,
        register_script_message=function(name,callback) handlers[name]=callback end,
        observe_property=function() end,
        msg={error=function(message) errors[#errors+1]=message end,warn=function()end},
    }
    package.loaded.mp=fake
    package.loaded['mp.utils']={file_info=function() return {is_file=true} end}
    assert(loadfile(script))()
    local function settle()for _,callback in ipairs(deferred)do callback()end;deferred={}end
    assert(overlays==0,'status opened automatically')
    handlers['jub-lsfg-mode']('2')
    if not native then
        assert(#errors==1 and errors[1]:find('lacks native LSFG',1,true),'stock MPV silently used compatibility')
        assert(#props.vf==2,'stock MPV silently appended CPU staging')
        errors={}
        handlers['jub-lsfg-compatibility']('2')
    end
    if native then props['video-sync']='audio';props.interpolation=true;settle() end
    assert(#errors==0, errors[1])
    assert(overlays==0,'mode selection automatically opened stats')
    assert(props.vf[1].label=='upscale' and props.vf[2].name=='format', 'existing chain changed')
    if native then
        assert(#props.vf==2, 'GPU path must not append a CPU filter')
        assert(props['lsfg-enable']==true and props['lsfg-multiplier']=='2')
        assert(props['lsfg-flow-scale']==1 and props['lsfg-processing-res']=='video')
        assert(props['lsfg-performance-mode']=='quality' and props['lsfg-strict']==true)
        assert(props.interpolation==false and props['video-sync']=='display-resample')
        handlers['jub-lsfg-mode']('4');settle()
        assert(props['lsfg-multiplier']=='4' and #props.vf==2)
        assert(props['lsfg-version']=='4','LSFG 4 is not the default')
        handlers['jub-lsfg-version']('3.1')
        assert(props['lsfg-version']=='3.1' and props['lsfg-enable']==true and props['lsfg-multiplier']=='4','live switch')
        handlers['jub-lsfg-version']('nonsense')
        assert(props['lsfg-version']=='3.1')
        handlers['jub-lsfg-version']('toggle')
        assert(props['lsfg-version']=='4')
    else
        assert(#props.vf==3 and props.vf[3].label=='jub_lsfg_3_1')
        handlers['jub-lsfg-compatibility']('3')
        assert(#props.vf==3 and props.vf[3].params.file:find('_x3.vpy',1,true))
        assert(props.interpolation==true and props['video-sync']=='audio')
    end
    handlers['jub-lsfg-mode']('1')
    assert(#props.vf==2 and props.vf[1].label=='upscale')
    if native then
        assert(props['lsfg-enable']==false)
        assert(props.interpolation==true and props['video-sync']=='audio', 'original options not restored')
        assert(props.vo=='gpu', 'original VO string not restored')
        handlers['jub-lsfg-mode']('2');settle()
        props['video-sync']='desync' -- user change while active must survive Off
        handlers['jub-lsfg-mode']('1')
        assert(props['video-sync']=='desync')
        props.path=nil
        handlers['jub-lsfg-mode']('1') -- Off remains available with no open file
        assert(props['lsfg-enable']==false)
        props['lsfg-enable']=true
        props['display-sync-active']=true
        props['frame-drop-count']=42
        props['decoder-frame-drop-count']=13
        props['mistimed-frame-count']=100
        props['vo-delayed-frame-count']=500
        props['lsfg-stats']={total=100,unique_generated=40,unique_original=40,fallback=0,video_invalidations=9,generated_computed=40,width=1920,height=1080}
        handlers['jub-lsfg-stats']()
        assert(overlays==1,'optional status did not open')
        clock=2
        props['lsfg-stats']={total=340,unique_generated=88,unique_original=88,fallback=0,video_invalidations=9,generated_computed=88,width=1920,height=1080}
        timers[#timers]()
        assert(last_ass:find('Renderer output 48.0 unique fps',1,true),last_ass)
        assert(last_ass:find('dropped 0',1,true),'cold cumulative drops shown as current errors')
        assert(last_ass:find('mistimed 0',1,true),'cold cumulative mistimes shown as current errors')
        assert(last_ass:find('LSFG 4  ',1,true),last_ass)
        props['lsfg-stats'].version='3.1' -- what an older Lossless Scaling falls back to
        timers[#timers]()
        assert(last_ass:find('LSFG 3.1  ',1,true) and last_ass:find('no LSFG 4 in this',1,true),last_ass)
        handlers['jub-lsfg-stats']()
        assert(removed==1,'optional status did not close')
    end
    return #writes
end
local ok,err=pcall(function()
    local gpu=run(true)
    local compat=run(false)
    real_mp.msg.warn('JUB_LSFG_MENU_PASS gpu_writes='..gpu..' compatibility_writes='..compat)
end)
package.loaded.mp=real_mp
package.loaded['mp.utils']=real_utils
if not ok then real_mp.msg.error('JUB_LSFG_MENU_FAIL '..tostring(err)) end
real_mp.commandv('quit',ok and 0 or 1)
