-- Upscale Bridge: lets a paired tablet "Continue on tablet" with this video.
--
-- Registers only this process id and its IPC pipe name in %TEMP%
-- (jub-desktop-mpv-<pid>.json). The Bridge engine reads the current file,
-- position and tracks over that pipe in memory, so paths and stream URLs
-- (which can carry Jellyfin API keys) are never written to disk. An IPC
-- server set by another program (for example Jellyfin MPV Shim) is reused,
-- never replaced. Deployed to PlayKit portable_config/scripts.
local utils = require "mp.utils"

local temp = os.getenv("TEMP") or os.getenv("TMP")
if not temp or temp == "" then
    return
end

local pid = utils.getpid()
local registration = temp .. "\\jub-desktop-mpv-" .. pid .. ".json"
local pipe = mp.get_property("input-ipc-server", "")
if pipe == "" then
    pipe = "\\\\.\\pipe\\jub-mpv-" .. pid
    mp.set_property("input-ipc-server", pipe)
end

local function register()
    local file = io.open(registration, "w")
    if file then
        file:write(utils.format_json({version = 1, pid = pid, ipc = mp.get_property("input-ipc-server", pipe)}))
        file:close()
    end
end

register()
mp.register_event("shutdown", function()
    os.remove(registration)
end)
