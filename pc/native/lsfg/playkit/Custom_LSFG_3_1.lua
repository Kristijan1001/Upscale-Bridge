-- PlayKit LSFG menu. Prefer the in-renderer GPU path when MPV provides it.
-- The older VapourSynth adapter remains an explicit compatibility path for
-- the owner's unmodified MPV; it is never added on top of native generation.
local mp = require 'mp'
local utils = require 'mp.utils'
local label = 'jub_lsfg_3_1'
local owned_dll = 'C:/Program Files (x86)/Steam/steamapps/common/Lossless Scaling/Lossless.dll'
local saved_options = nil

-- LSFG 4 does most of its work once per source frame and almost none per
-- generated frame: dearer than 3.1 at x2, cheaper from about x4 on. The choice
-- is kept in script-opts/jub_lsfg.conf. An older Lossless Scaling without
-- LSFG 4 makes the renderer use 3.1 by itself.
local version = '4'
local function version_file()
    return mp.command_native({'expand-path', '~~/script-opts/jub_lsfg.conf'})
end
do
    local file = io.open(version_file(), 'r')
    if file then
        local value = file:read('*a'):match('version=([%d%.]+)')
        if value == '4' or value == '3.1' then version = value end
        file:close()
    end
end

local function checked_set(name, value)
    local ok, err
    if name == 'vo' then ok, err = mp.set_property(name, value)
    else ok, err = mp.set_property_native(name, value) end
    if not ok then error(name .. ': ' .. tostring(err), 0) end
end

local function without_compatibility_filter()
    local filters = {}
    for _, filter in ipairs(mp.get_property_native('vf') or {}) do
        if filter.label ~= label then filters[#filters + 1] = filter end
    end
    return filters
end

local function native_supported()
    return mp.get_property_native('option-info/lsfg-enable') ~= nil
end

local function version_supported()
    return mp.get_property_native('option-info/lsfg-version') ~= nil
end

local function version_name()
    return 'LSFG ' .. (version_supported() and version or '3.1')
end

local function same_value(first, second)
    if type(first) ~= type(second) then return false end
    if type(first) ~= 'table' then return first == second end
    for key, value in pairs(first) do
        if not same_value(value, second[key]) then return false end
    end
    for key in pairs(second) do
        if first[key] == nil then return false end
    end
    return true
end

local function presentation_value(name)
    return name == 'vo' and mp.get_property(name) or mp.get_property_native(name)
end

local function restore_presentation_options()
    if not saved_options then return end
    -- Do not overwrite an option the user deliberately changed meanwhile.
    for _, option in ipairs(saved_options) do
        if same_value(presentation_value(option.name), option.forced) then
            checked_set(option.name, option.previous)
        end
    end
    saved_options = nil
end

-- Compute motion at the source's native resolution. An upscaled frame (ESRGAN
-- 1080p -> 4K) has no motion detail beyond its source, but flow cost grows with
-- area; LSFG still warps the full processed frame, so upscaled detail is kept.
local function auto_flow_scale()
    local source = mp.get_property_native('video-dec-params') or {}
    local processed = mp.get_property_native('video-out-params') or {}
    if not (source.w and source.h and processed.w and processed.h) or
        processed.w <= 0 or processed.h <= 0 then return 1.0 end
    local scale = math.max(source.w / processed.w, source.h / processed.h)
    return math.max(0.25, math.min(1.0, scale))
end

local function configure_native(mode, filters)
    if mode == 1 then
        checked_set('lsfg-enable', false)
        if not same_value(mp.get_property_native('vf'),filters) then checked_set('vf',filters) end
        restore_presentation_options()
        return
    end
    if not utils.file_info(owned_dll) then error('The owned Lossless.dll was not found', 0) end
    local first_enable = saved_options == nil
    local presentation = saved_options or {
        {name = 'vo', forced = 'gpu-next', previous = mp.get_property('vo')},
        {name = 'video-sync', forced = 'display-resample', previous = mp.get_property_native('video-sync')},
        {name = 'interpolation', forced = false, previous = mp.get_property_native('interpolation')},
    }
    checked_set('lsfg-enable', false)
    checked_set('lsfg-dll-path', owned_dll)
    checked_set('lsfg-multiplier', tostring(mode))
    checked_set('lsfg-flow-scale', auto_flow_scale())
    checked_set('lsfg-performance-mode', 'quality')
    if version_supported() then checked_set('lsfg-version', version) end
    checked_set('lsfg-processing-res', 'video')
    checked_set('lsfg-strict', true)
    if not same_value(mp.get_property_native('vf'),filters) then checked_set('vf',filters) end
    saved_options = presentation
    for _, option in ipairs(presentation) do
        if not same_value(presentation_value(option.name),option.forced) then checked_set(option.name,option.forced) end
    end
    local ok, err = pcall(checked_set, 'lsfg-enable', true)
    if not ok then
        if first_enable then restore_presentation_options() end
        error(err, 0)
    end
    -- The auto-profile process restores its previous sync/interpolation after
    -- lsfg-enable changes. Apply the native presentation once after that event
    -- settles; this is not a persistent override of later explicit user edits.
    if mp.add_timeout then mp.add_timeout(0.05, function()
        if mp.get_property_native('lsfg-enable') and
            tostring(mp.get_property_native('lsfg-multiplier')) == tostring(mode) then
            local restored, detail = pcall(function()
                if mp.get_property_native('video-sync')~='display-resample' then checked_set('video-sync','display-resample') end
                if mp.get_property_native('interpolation')~=false then checked_set('interpolation',false) end
            end)
            if not restored then mp.msg.warn('LSFG presentation: ' .. tostring(detail)) end
        end
    end) end
end

local function configure_compatibility(mode, filters)
    if mode > 1 then
        local path = mp.command_native({'expand-path',
            '~~/vs/FrameInterpolation/LSFG_3_1_x' .. mode .. '.vpy'})
        local native = mp.command_native({'expand-path',
            '~~/vs/FrameInterpolation/LSFG/jub_lsfg_host.dll'})
        if not utils.file_info(path) or not utils.file_info(native) then
            error('LSFG compatibility filter is not installed', 0)
        end
        filters[#filters + 1] = {
            name = 'vapoursynth', label = label,
            params = {file = path, ['buffered-frames'] = '8', ['concurrent-frames'] = '1'}
        }
    end
    checked_set('vf', filters)
end

-- Native xN = the lowest rate >= N x the video FPS that divides the refresh
-- rate, so every image is held equally long (24 fps on 120 Hz: x2 60 fps,
-- x3/x4 120). 'exactN' = exactly N x the video FPS, uneven unless the refresh
-- rate is a multiple of it. 'display' = one image per refresh. Mirrors
-- mp_lsfg_even_divisor / mp_lsfg_exact_phase.
local function output_rate(mode)
    local fps = mp.get_property_number('container-fps')
    local hz = mp.get_property_number('display-fps')
    if not fps or not hz or fps <= 0 or hz <= 0 then return nil end
    if mode == 'display' then return hz end
    local exact = type(mode) == 'string' and tonumber(mode:match('^exact(%d)$'))
    if exact then return math.min(hz, exact * fps) end
    return hz / math.max(1, math.floor(hz / (mode * fps) + 1e-3))
end

local function mode_label(mode)
    if mode == 1 then return 'off' end
    local exact = type(mode) == 'string' and mode:match('^exact(%d)$')
    local name = mode == 'display' and 'every refresh' or exact and 'x' .. exact .. ' video FPS' or 'x' .. mode
    local rate = output_rate(mode)
    if not rate then return name end
    return string.format(exact and '%s — %.0f fps' or '%s — %.0f fps, even on this screen', name, rate)
end

local function select_mode(value)
    local mode = (value == 'display' or tostring(value):match('^exact[234]$')) and value or tonumber(value)
    if type(mode) ~= 'string' and (not mode or mode < 1 or mode > 4 or mode % 1 ~= 0) then return end
    if mode ~= 1 and not mp.get_property_native('path') then
        mp.osd_message('Open a video before selecting LSFG', 3)
        return
    end
    local native = native_supported()
    -- Re-selecting the running mode would cycle lsfg-enable, resetting the
    -- model and re-rendering sources: a visible 2-3 refresh hitch.
    if native and saved_options and mode ~= 1 and mp.get_property_native('lsfg-enable') and
        tostring(mp.get_property_native('lsfg-multiplier')) == tostring(mode) then
        mp.osd_message(version_name() .. ' ' .. mode_label(mode) .. ' is already on', 2)
        return
    end
    local ok, err = pcall(function()
        local filters = without_compatibility_filter()
        if type(mode) == 'string' and native then
            local found = false
            for _, choice in ipairs(mp.get_property_native('option-info/lsfg-multiplier/choices') or {}) do
                found = found or choice == mode
            end
            if not found then error('This mpv.exe predates LSFG ' .. mode .. '. Rebuild the LSFG-enabled mpv.exe.', 0) end
        end
        if native then configure_native(mode, filters)
        elseif mode == 1 then configure_compatibility(mode, filters)
        else error('This mpv.exe lacks native LSFG (stock update?). Restore or rebuild the LSFG-enabled mpv.exe.', 0) end
    end)
    if not ok then
        mp.msg.error('LSFG could not start: ' .. tostring(err))
        mp.osd_message('LSFG could not start. See the mpv log.\n' .. tostring(err), 5)
        return
    end
    mp.osd_message(mode == 1 and 'LSFG off (original FPS)'
        or version_name() .. ' ' .. mode_label(mode) .. (native and '' or ' — VapourSynth compatibility path'), 3)
end

mp.register_script_message('jub-lsfg-mode', select_mode)

-- "4", "3.1" or "toggle". Applies at once while LSFG is running.
local function select_version(value)
    if value == 'toggle' then value = version == '4' and '3.1' or '4' end
    if value ~= '4' and value ~= '3.1' then return end
    if not version_supported() then
        mp.osd_message('This mpv.exe only has LSFG 3.1', 3)
        return
    end
    version = value
    local file = io.open(version_file(), 'w')
    if file then file:write('version=' .. version .. '\n'); file:close()
    else mp.msg.warn('LSFG version choice could not be saved') end
    if not mp.get_property_native('lsfg-enable') then
        mp.osd_message(version_name() .. ' selected. Choose x2, x3 or x4 to start it.', 3)
        return
    end
    local ok, err = pcall(checked_set, 'lsfg-version', version)
    if not ok then
        mp.msg.error('LSFG version: ' .. tostring(err))
        mp.osd_message('LSFG could not switch. See the mpv log.', 4)
        return
    end
    local mode = tostring(mp.get_property_native('lsfg-multiplier'))
    mp.osd_message(version_name() .. ' ' .. mode_label(tonumber(mode) or mode), 3)
end
mp.register_script_message('jub-lsfg-version', select_version)
-- Toggling an upscaler while LSFG is on changes the processed size.
mp.observe_property('video-out-params', 'native', function()
    if not saved_options or not mp.get_property_native('lsfg-enable') then return end
    local scale = auto_flow_scale()
    if math.abs((tonumber(mp.get_property_native('lsfg-flow-scale')) or 1) - scale) > 0.001 then
        local ok, err = pcall(checked_set, 'lsfg-flow-scale', scale)
        if not ok then mp.msg.warn('LSFG flow scale: ' .. tostring(err)) end
    end
end)
-- Legacy staging is opt-in only; replacing mpv.exe with a stock update must
-- never silently switch the user's native selection to the slower CPU path.
mp.register_script_message('jub-lsfg-compatibility', function(value)
    local mode=tonumber(value)
    if not mode or mode<1 or mode>4 or mode%1~=0 then return end
    if mode>1 and not mp.get_property_native('path') then return end
    local ok,detail=pcall(function()
        if native_supported() then
            checked_set('lsfg-enable',false)
            restore_presentation_options()
        end
        configure_compatibility(mode,without_compatibility_filter())
    end)
    if not ok then mp.msg.error(tostring(detail));mp.osd_message(tostring(detail),5);return end
    mp.osd_message('LSFG explicit VapourSynth compatibility path x'..mode,3)
end)


-- Optional LSFG-only status. Opening a mode never opens full builtin Stats.
-- Rates use UNIQUE source/generated images selected by the renderer, not the number
-- of refresh draws which reuse them; this is not a hardware scanout measurement.
-- Drop/late numbers are recent
-- deltas, so cold model/shader initialization does not remain as a false alarm.
local status_overlay = nil
local status_timer = nil
local samples = {}
local function number(name)
    return mp.get_property_number(name)
end
local function difference(now, before)
    if type(now) ~= 'number' or type(before) ~= 'number' then return nil end
    return math.max(0, now - before)
end
local function count_text(value)
    return value and string.format('%d', value) or 'n/a'
end
local function rate_text(value)
    return value and string.format('%.1f', value) or 'warming up'
end
local function status_sample()
    return {time=mp.get_time(), stats=mp.get_property_native('lsfg-stats') or {},
        dropped=number('frame-drop-count'), decoder=number('decoder-frame-drop-count'),
        mistimed=number('mistimed-frame-count'), delayed=number('vo-delayed-frame-count')}
end
local function draw_status()
    if not status_overlay then return end
    local current = status_sample()
    local previous = samples[#samples]
    if previous and current.stats.total and previous.stats.total and
        current.stats.total < previous.stats.total then samples = {} end
    samples[#samples+1] = current
    while #samples > 2 and samples[2].time < current.time-2 do table.remove(samples,1) end
    local first = samples[1]
    local elapsed = current.time-first.time
    local function per_second(field)
        local delta = difference(current.stats[field], first.stats[field])
        return delta and elapsed >= 0.4 and delta/elapsed or nil
    end
    local generated = per_second('unique_generated')
    local original = per_second('unique_original')
    local total = generated and original and generated+original or nil
    local enabled = mp.get_property_native('lsfg-enable') == true
    local multiplier = tostring(mp.get_property_native('lsfg-multiplier') or '1')
    local mode = mode_label(tonumber(multiplier) or multiplier)
    local flow = tonumber(mp.get_property_native('lsfg-flow-scale'))
    local quality = mp.get_property('lsfg-performance-mode') or 'unknown'
    local width = current.stats.width or 0
    local height = current.stats.height or 0
    local state = not enabled and 'Off' or mp.get_property_native('pause') and 'Paused' or 'GPU renderer'
    if enabled and not mp.get_property_native('pause') then
        if not mp.get_property_native('display-sync-active') then state='Waiting for display sync'
        elseif (per_second('fallback') or 0)>0 and (generated or 0)==0 then state='Fallback - see mpv log'
        elseif generated==0 and elapsed>=1 then state='No generated frames in recent window' end
    end
    local display = number('display-fps')
    local observed = number('estimated-display-fps')
    local running = current.stats.version
    if running == nil or running == '' then running = version_supported() and version or '3.1' end
    if running == '4' then quality = 'quality' end
    if enabled and version == '4' and version_supported() and running == '3.1' then quality = quality .. ', no LSFG 4 in this Lossless Scaling' end
    local lines = {
        string.format('LSFG %s  %s  %s  %s  flow %s', running,state,mode,quality,flow and string.format('%.0f%%',flow*100) or 'n/a'),
        string.format('Processing %d x %d  |  Sync %s',width,height,mp.get_property('video-sync') or 'n/a'),
        string.format('Renderer output %s unique fps  =  source %s + generated %s',rate_text(total),rate_text(original),rate_text(generated)),
        string.format('Display %s Hz  |  observed %s Hz',display and string.format('%.2f',display) or 'n/a',observed and string.format('%.2f',observed) or 'n/a'),
        string.format('Recent %.1fs: dropped %s  decoder %s  mistimed %s  delayed %s',elapsed,
            count_text(difference(current.dropped,first.dropped)),count_text(difference(current.decoder,first.decoder)),
            count_text(difference(current.mistimed,first.mistimed)),count_text(difference(current.delayed,first.delayed))),
        string.format('Recent: fallback %s  video invalidations %s  computed phases %s',
            count_text(difference(current.stats.fallback,first.stats.fallback)),
            count_text(difference(current.stats.video_invalidations,first.stats.video_invalidations)),
            count_text(difference(current.stats.generated_computed,first.stats.generated_computed))),
        'LSFG menu: Status closes this panel. Full mpv Stats remains on I.'
    }
    status_overlay.res_x=1280
    status_overlay.res_y=720
    -- Top-right, so builtin Stats (top-left, I) never overlaps it.
    status_overlay.data='{\\an9\\pos(1256,24)\\fs17\\bord1.5\\shad0\\1c&HFFFFFF&\\3c&H101820&}'..table.concat(lines,'\\N')
    status_overlay:update()
end
local function toggle_status()
    if status_overlay then
        status_overlay:remove()
        status_overlay=nil
        if status_timer then status_timer:kill();status_timer=nil end
        samples={}
        return
    end
    status_overlay=mp.create_osd_overlay('ass-events')
    samples={}
    draw_status()
    status_timer=mp.add_periodic_timer(0.5,draw_status)
end
mp.register_script_message('jub-lsfg-stats',toggle_status)
mp.register_script_message('jub-lsfg-stats-reset',function() samples={};draw_status() end)
if mp.register_event then mp.register_event('file-loaded',function() samples={} end) end
