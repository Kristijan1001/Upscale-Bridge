# PC application

Open **Upscale Bridge.exe** or its Desktop/Start-menu shortcut. To pin it, find
**Upscale Bridge** in Start, right-click it and choose **Pin to taskbar**. The
shortcuts and application share an explicit Windows taskbar identity, keeping
the application grouped with its launcher and custom icon.

The engine starts in the Windows notification area
with no console or control window. Opening the shortcut again shows the existing
application. Its tray menu provides **Show Upscale Bridge**, **Settings**, and
**Exit**. Closing the window or clicking **Hide to tray** keeps the engine online;
**Quit engine** and tray **Exit** stop processing and close the application.

Tablet pairing is in **Settings**. **Upscale Bridge Settings.lnk** opens that page
directly, including when the engine is already running. Existing tablet pairings
are retained.

**Settings → Playback buffering** edits the **16-second rolling render reserve**
and **160-second tablet playback-cache limit**. Save persists the values and
updates a running session without restarting its stream. The tablet cache is
also limited to 1 GiB, so 160 seconds is an upper limit. The two-second paused
reserve stays unchanged. Cache limits are not startup fill requirements.

**Processed video cache history** controls already-delivered video retained on
PC disk: 0–4096 MiB, default 64 MiB. It saves and applies live, preserving the
MKV header and unread data in addition to that history. The overview displays
both actual disk usage and the configured history. Increasing the value does
not recover bytes already reclaimed. Existing custom reserve values are kept.

The overview uses **Engine Online**, suppresses empty error values instead of
showing a red `None`, and counts 58 available processing presets. Diagnostic and
unavailable entries have separate counts.

## Continue on tablet (desktop MPV handoff)

Watching something in normal PlayKit MPV? Keep Upscale Bridge running, open the
tablet app's home screen: a **Playing on your PC** card shows the title and
time, refreshed every 3 seconds. **Continue on tablet** pauses MPV on the PC and
starts the same video on the tablet at that exact position, with MPV's
selected audio/subtitle track and your normal add-on chain (General, LSFG...).
Seeking and track/preset changes on the tablet work as usual. When you close
the tablet player, MPV on the PC jumps to where you stopped and stays paused
("Back from tablet at 12:34" on screen), if the same video is still open.

How it works: `portable_config/scripts/Custom_Upscale_Bridge_Handoff.lua`
(source `pc/playkit/`) enables MPV's IPC pipe unless another program, such as
Jellyfin MPV Shim, already did, and registers only its pid and pipe name as
`%TEMP%\jub-desktop-mpv-<pid>.json`. `pc/desktop_player.py` reads the file,
position and tracks over that pipe in memory. The tablet only receives the
title, times and an opaque reference; it can never name a file. Sources:
local files (served by the loopback source proxy); videos from this PC's
Jellyfin (normal Jellyfin source path); any other direct HTTP(S) stream MPV
opened, using MPV's resolved `stream-open-filename` (TorBox/.torrent, debrid,
magnet/torrent servers, STRM, direct links), through the same proxy with
redirects followed. Not yet: live/segmented HLS/DASH (Twitch, Kick, YouTube),
reported as not supported. With several MPV windows, a playing one wins over
paused ones. API: `GET /api/desktop/playback`;
`POST /api/sessions` with `desktopHandoff: true`, then `desktopSource: <ref>`.

## Shortcuts

The project shortcuts are already created. To add shortcuts to the current
user's Desktop and Start menu, run:

```powershell
& '.\Install Shortcuts.ps1' -Desktop -StartMenu
```

Running the installer without switches creates only the two project-local
shortcuts. They target `Upscale Bridge.exe`, use the application icon, and
do not open a terminal. The 15 KB native Windows launcher uses the installed
Python engine and must stay alongside `desktop.py`; it is not a standalone
bundle of the media runtime. Rebuild it with `tools/Build Launcher.ps1`.
`Start Bridge.cmd` remains available, and `Start Bridge Console.cmd` runs the
separate console diagnostics entry point.

For a visible window on the first launch use `Start Bridge.cmd --show`.
`Start Bridge Settings.cmd` opens Settings. The default does not add a Windows
login-startup entry.

For a graceful updater shutdown, use `pythonw desktop.py --quit` (include the
same `--config` when applicable). This exits the existing tray application and
does not launch an engine when none is running. Private `pc/.private/desktop-status.json`
records the process, startup/shutdown phase, tray initialization, visibility and
engine state without pairing codes or source addresses.

The icon is in `assets/upscale-bridge.ico`, with its vector source alongside it.
Rebuild it with `python tools/build_desktop_icon.py` after changing the mark.

The 9020 correction moves native tray messages onto a queue drained by Tk's
normal callback boundary. Calling Tk directly from the ctypes Windows callback
could abort pythonw when Show or Settings was selected, disconnecting playback.
An isolated native-message regression reproduced the old crash and passed Show,
Settings and Exit with the correction. A live engine Show/hide check preserved
the same healthy engine process. Evidence is in `.private/buffering-9020/`.
