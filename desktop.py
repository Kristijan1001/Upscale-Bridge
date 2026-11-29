"""Windows tray application for the paired tablet processing engine."""
import argparse
import ctypes
import errno
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import messagebox
import webbrowser

from pc.config import load_config, save_buffer_settings
from pc.service import create_server
from pc.windows_tray import SingleInstance, WindowsTray, instance_identity
from pc.desktop_presentation import (ActionButton, BufferMeter, PageStack, RenderVisual, Surface,
                                     BORDER, CYAN, DIM, GREEN, INK, MUTED, RAISED, RED,
                                     SIDEBAR, SURFACE, VIOLET, WHITE, apply_dark_chrome, icon)


ICON_PATH = Path(__file__).resolve().parent / "assets" / "upscale-bridge.ico"


def display_error(*values):
    """Ignore empty wire values while retaining the first actual failure."""
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text.lower() not in ("", "none", "null"):
            return text
    return ""


def preset_catalog_summary(profiles):
    """Count recipes once, separately from quality aliases and setup cards."""
    available, diagnostic, unavailable = set(), set(), set()
    for profile in profiles:
        identifier = str(profile.get("id") or "").strip()
        if not identifier:
            continue
        base = str(profile.get("baseId") or identifier.removesuffix("-rgb").removesuffix("-hq"))
        if profile.get("diagnostic"):
            diagnostic.add(base)
        elif profile.get("available", True):
            available.add(base)
        else:
            unavailable.add(base)
    return {"available": available, "diagnostic": diagnostic - available,
            "unavailable": unavailable - available}


class BridgeWindow:
    def __init__(self, root, config, *, start_hidden=True, start_settings=False, identity=None):
        self.root, self.config, self.server = root, config, None
        self.http_thread = None
        self.log_handler = None
        self.stopping = False
        self.tray = None
        self.desktop_phase = "starting"
        root.title("Upscale Bridge")
        root.geometry("1080x780")
        root.minsize(980, 740)
        root.configure(bg=INK)
        root.after_idle(lambda: apply_dark_chrome(root))
        try:
            root.iconbitmap(str(ICON_PATH))
        except tk.TclError:
            pass
        self.status = tk.StringVar(value="Starting the PC engine…")
        self.address = tk.StringVar(value="")
        self.code = tk.StringVar(value="— — — — — —")
        self.preset_count = tk.StringVar(value="Loading installed presets…")
        self.session = tk.StringVar(value="Ready for Jellyfin playback on your tablet")
        self.processing = tk.StringVar(value="")
        self.error = tk.StringVar(value="")
        self.error_summary = tk.StringVar(value="")
        self.availability_note = tk.StringVar(value="")
        self.render_reserve = tk.StringVar(value=f"{config.render_ahead_seconds:g}")
        self.playback_reserve = tk.StringVar(value=f"{config.playback_cache_seconds:g}")
        self.processed_cache_history = tk.StringVar(value=f"{config.cache_retain_bytes / 1024**2:g}")
        self.buffer_settings_feedback = tk.StringVar(value="")
        self._availability_signature = ()
        self._dismissed_availability = None
        self._error_identity = ""
        self._dismissed_error = None
        self.page_title = tk.StringVar(value="Engine overview")
        self.profile_label = tk.StringVar(value="Your tablet controls playback and processing presets.")
        self.session_state = tk.StringVar(value="STANDING BY")
        self.metric_values = {key: tk.StringVar(value="—") for key in ("render", "buffer", "resolution", "cache", "delivery")}
        self.metric_notes = {key: tk.StringVar(value=value) for key, value in
                             (("render", "Waiting for playback"), ("buffer", "Frames ready to play"),
                              ("resolution", "Full processed output"))}
        self.feedback = tk.StringVar(value="")
        self._animation = self._feedback_timer = None
        self._playing, self._buffer_target, self._buffer_display = False, 0., 0.
        self._last_profile = ""
        self._animation_started = time.monotonic()
        self._nav = {}

        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)
        sidebar = tk.Frame(root, bg=SIDEBAR, width=196)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.pack_propagate(False)
        brand = tk.Canvas(sidebar, height=98, bg=SIDEBAR, bd=0, highlightthickness=0)
        brand.pack(fill="x", padx=22, pady=(18, 12))
        icon(brand, "layers", 0, 6, 28, CYAN, 1.8)
        brand.create_text(0, 54, text="Upscale Bridge", anchor="w", font=("Segoe UI", 15, "bold"), fill=WHITE)
        brand.create_text(1, 77, text="PC COMPANION", anchor="w", font=("Segoe UI", 8, "bold"), fill=DIM)
        navigation = tk.Frame(sidebar, bg=SIDEBAR)
        navigation.pack(fill="x", padx=12)
        self._nav["overview"] = ActionButton(navigation, "Overview", lambda: self.pages.select(self.overview_page),
                                              glyph="overview", kind="ghost", width=172, height=46)
        self._nav["settings"] = ActionButton(navigation, "Settings", self.show_settings,
                                              glyph="settings", kind="ghost", width=172, height=46)
        for button in self._nav.values():
            button.pack(fill="x", pady=3)
        bottom = tk.Frame(sidebar, bg=SIDEBAR)
        bottom.pack(side="bottom", fill="x", padx=20, pady=24)
        self.label(bottom, "ALWAYS WITHIN REACH", size=8, weight="bold", color=DIM, bg=SIDEBAR).pack(anchor="w")
        self.label(bottom, "The engine stays online\nin your notification area.", size=10, color=MUTED,
                   bg=SIDEBAR, wraplength=160).pack(anchor="w", pady=(9, 16))
        ActionButton(bottom, "Hide to tray", self.hide, glyph="tray", kind="ghost", width=156).pack(fill="x")

        main = tk.Frame(root, bg=INK, padx=28, pady=25)
        main.grid(row=0, column=1, sticky="nsew")
        header = tk.Frame(main, bg=INK)
        header.pack(fill="x", pady=(0, 23))
        self.label(header, "DESKTOP COMPANION", size=8, weight="bold", color=DIM).pack(anchor="w")
        title_row = tk.Frame(header, bg=INK)
        title_row.pack(fill="x", pady=(7, 0))
        self.label(title_row, variable=self.page_title, size=23, weight="bold").pack(side="left")
        self.status_badge = tk.Label(title_row, textvariable=self.status, font=("Segoe UI", 9, "bold"),
                                     fg=GREEN, bg="#122A2A", padx=12, pady=7)
        self.status_badge.pack(side="right", pady=2)
        self.status_badge.bind("<Button-1>", lambda _: self._show_error_details())

        footer = tk.Frame(main, bg=INK)
        footer.pack(side="bottom", fill="x", pady=(14, 0))
        self.label(footer, variable=self.feedback, color=CYAN, size=9).pack(side="left")
        self.label(footer, "PC → tablet", color=DIM, size=9).pack(side="right")
        self.error_surface = Surface(main, color="#291D29", border="#56303F", padding=14, radius=14, height=81)
        error_actions = tk.Frame(self.error_surface.body, bg="#291D29")
        error_actions.pack(side="right", padx=(14, 0))
        ActionButton(error_actions, "Details", self._show_error_details, kind="ghost", height=34).pack(side="left")
        ActionButton(error_actions, "", self._dismiss_error, glyph="close", kind="ghost", width=30, height=30).pack(side="left", padx=(5, 0))
        self.label(self.error_surface.body, "Engine needs attention", size=10, weight="bold", bg="#291D29", color=RED).pack(anchor="w")
        self.error_label = self.label(self.error_surface.body, variable=self.error_summary, size=9, bg="#291D29", color="#E2B5C0", wraplength=500)
        self.error_label.pack(anchor="w", pady=(5, 0), fill="x")
        self.error_surface.bind("<Configure>", lambda event: self.error_label.configure(wraplength=max(200, event.width - 150)), add="+")
        self.error.trace_add("write", lambda *_: self._sync_error())

        self.pages = PageStack(main, self._page_selected)
        self.pages.pack(fill="both", expand=True)
        self.overview_page = tk.Frame(self.pages, bg=INK)
        self.settings_page = tk.Frame(self.pages, bg=INK)
        self.pages.add(self.overview_page, text="Overview")
        self.pages.add(self.settings_page, text="Settings")
        self._build_overview()
        self._build_settings()
        root.protocol("WM_DELETE_WINDOW", self.hide)
        root.bind("<Map>", lambda event: self._start_animation() if event.widget is root else None)
        root.bind("<Unmap>", lambda event: self._stop_animation() if event.widget is root else None)
        try:
            self.tray = WindowsTray(root, identity or instance_identity(config), ICON_PATH, self.show, self.show_settings, self.close)
        except (OSError, ctypes.ArgumentError):
            self.error.set("The notification-area icon is unavailable. Keep this window open while processing.")
        if start_settings:
            self.show_settings()
        elif start_hidden and self.tray:
            root.withdraw()
        else:
            self.show()
        self._write_desktop_status()
        root.after(50, self.start)

    def label(self, parent, text=None, *, variable=None, size=11, weight="normal", color=WHITE, bg=INK, **kwargs):
        return tk.Label(parent, text=text, textvariable=variable, font=("Segoe UI", size, weight), fg=color, bg=bg,
                        justify="left", anchor="w", bd=0, highlightthickness=0, **kwargs)

    def _build_overview(self):
        hero = Surface(self.overview_page, height=230, padding=24)
        hero.pack(fill="x")
        self.render_visual = RenderVisual(hero.body)
        self.render_visual.pack(side="right", padx=(18, 0), pady=10)
        details = tk.Frame(hero.body, bg=SURFACE)
        details.pack(side="left", fill="both", expand=True)
        self.label(details, variable=self.session_state, size=8, weight="bold", color=CYAN, bg=SURFACE).pack(anchor="w")
        self.session_label = self.label(details, variable=self.session, size=19, weight="bold", bg=SURFACE,
                                        wraplength=440)
        self.session_label.pack(anchor="w", fill="x", pady=(15, 12))
        profile = self.label(details, variable=self.profile_label, size=10, color=MUTED, bg=SURFACE, wraplength=440)
        profile.pack(anchor="w", fill="x")
        details.bind("<Configure>", lambda event: (self.session_label.configure(wraplength=max(220, event.width)),
                                                    profile.configure(wraplength=max(220, event.width))))

        metrics = tk.Frame(self.overview_page, bg=INK)
        metrics.pack(fill="x", pady=14)
        for index, (key, title) in enumerate((("render", "RENDER RATE"), ("buffer", "PROCESSED BUFFER"), ("resolution", "OUTPUT RESOLUTION"))):
            metrics.columnconfigure(index, weight=1, uniform="metrics")
            card = Surface(metrics, height=130, padding=18, radius=16)
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 7, 0 if index == 2 else 7))
            self.label(card.body, title, size=8, weight="bold", color=DIM, bg=SURFACE).pack(anchor="w")
            self.label(card.body, variable=self.metric_values[key], size=22 if key != "resolution" else 18,
                       weight="bold", color=VIOLET if key == "resolution" else WHITE, bg=SURFACE).pack(anchor="w", pady=(11, 4))
            self.label(card.body, variable=self.metric_notes[key], size=9, color=MUTED, bg=SURFACE).pack(anchor="w")

        cache = Surface(self.overview_page, height=78, padding=17, radius=15)
        cache.pack(fill="x")
        row = tk.Frame(cache.body, bg=SURFACE)
        row.pack(fill="x")
        self.label(row, "Processed video cache", size=10, color=MUTED, bg=SURFACE).pack(side="left")
        self.label(row, variable=self.metric_values["cache"], size=9, color=WHITE, bg=SURFACE).pack(side="right")
        self.buffer_meter = BufferMeter(cache.body)
        self.buffer_meter.pack(fill="x", pady=(12, 0))

        library = tk.Frame(self.overview_page, bg=INK)
        library.pack(fill="x", pady=(16, 0))
        self.label(library, variable=self.preset_count, size=9, color=MUTED, wraplength=690).pack(anchor="w")
        self.availability_notice = tk.Frame(library, bg=INK)
        availability_label = self.label(self.availability_notice, variable=self.availability_note, size=9, color=MUTED, wraplength=620)
        availability_label.pack(side="left", fill="x", expand=True)
        ActionButton(self.availability_notice, "", self._dismiss_availability, glyph="close", kind="ghost", width=28, height=28).pack(side="right", padx=(8, 0))
        self.availability_notice.bind("<Configure>", lambda event: availability_label.configure(wraplength=max(200, event.width - 42)))
        actions = tk.Frame(library, bg=INK)
        self.library_actions = actions
        actions.pack(fill="x", pady=(14, 0))
        ActionButton(actions, "Open Jellyfin", lambda: webbrowser.open(self.config.jellyfin_base_url),
                     glyph="external", kind="primary").pack(side="left")
        ActionButton(actions, "Project folder", self.open_folder, glyph="folder", kind="ghost").pack(side="left", padx=(10, 0))

    def _build_settings(self):
        pairing = Surface(self.settings_page, padding=25, height=320)
        pairing.pack(fill="x")
        self.label(pairing.body, "PAIR A TABLET", size=8, weight="bold", color=VIOLET, bg=SURFACE).pack(anchor="w")
        self.label(pairing.body, "One connection. Every session.", size=20, weight="bold", bg=SURFACE).pack(anchor="w", pady=(12, 7))
        self.label(pairing.body, "Enter these details in Upscale Bridge on your tablet.", color=MUTED, bg=SURFACE, size=10).pack(anchor="w")
        self.label(pairing.body, "SERVER ADDRESS", size=8, weight="bold", color=DIM, bg=SURFACE).pack(anchor="w", pady=(21, 7))
        self.label(pairing.body, variable=self.address, size=15, bg=SURFACE).pack(anchor="w")
        self.label(pairing.body, variable=self.code, size=34, weight="bold", color=CYAN, bg=SURFACE).pack(anchor="w", pady=(9, 13))
        buttons = tk.Frame(pairing.body, bg=SURFACE)
        buttons.pack(fill="x")
        ActionButton(buttons, "Copy address", lambda: self.copy(self.address.get(), "Server address copied"), glyph="copy").pack(side="left")
        ActionButton(buttons, "Copy pairing code", lambda: self.copy(self.code.get().replace(" ", ""), "Pairing code copied"), glyph="copy").pack(side="left", padx=(10, 0))

        buffers = Surface(self.settings_page, padding=23, height=392)
        buffers.pack(fill="x", pady=(15, 0))
        self.label(buffers.body, "Playback buffering", size=15, weight="bold", bg=SURFACE).pack(anchor="w")
        self.label(buffers.body, "Tune read-ahead and the processed video retained on your PC.",
                   size=10, color=MUTED, bg=SURFACE).pack(anchor="w", pady=(7, 16))
        rows = tk.Frame(buffers.body, bg=SURFACE)
        rows.pack(fill="x")
        rows.columnconfigure(0, weight=1)
        minimum = max(.25, self.config.paused_buffer_seconds)
        for index, (title, note, variable, unit) in enumerate((
                ("Rolling render reserve", f"PC frames ahead of playback · {minimum:g}–120 seconds", self.render_reserve, "s"),
                ("Tablet playback cache limit", "Tablet read-ahead limit · 5–600 seconds, also capped at 1 GiB", self.playback_reserve, "s"),
                ("Processed video cache history", "Already delivered video kept on PC disk · 0–4096 MiB", self.processed_cache_history, "MiB"))):
            self.label(rows, title, size=11, weight="bold", bg=SURFACE).grid(row=index * 2, column=0, sticky="w", pady=(0 if index == 0 else 17, 4))
            self.label(rows, note, size=9, color=MUTED, bg=SURFACE, wraplength=450).grid(row=index * 2 + 1, column=0, sticky="w", padx=(0, 14))
            field = tk.Frame(rows, bg=RAISED, padx=10, pady=8, highlightbackground=BORDER, highlightthickness=1)
            field.grid(row=index * 2, column=1, rowspan=2, sticky="e", pady=(0 if index == 0 else 17, 0))
            entry = tk.Entry(field, textvariable=variable, width=6, justify="right", bg=RAISED, fg=WHITE,
                             insertbackground=CYAN, selectbackground="#304A67", bd=0, font=("Segoe UI", 14), highlightthickness=0)
            entry.pack(side="left")
            entry.bind("<Return>", lambda _: self._save_buffer_settings())
            self.label(field, unit, size=10, color=MUTED, bg=RAISED).pack(side="left", padx=(7, 0))
        self.label(buffers.body, "Playback starts without filling these reserves. Disk history is additional to the MKV header and unread video. Increasing it cannot restore video already reclaimed.",
                   size=9, color=MUTED, bg=SURFACE, wraplength=650).pack(anchor="w", pady=(17, 12))
        buffer_actions = tk.Frame(buffers.body, bg=SURFACE)
        buffer_actions.pack(fill="x")
        ActionButton(buffer_actions, "Save buffer settings", self._save_buffer_settings, kind="primary", glyph="check").pack(side="left")
        self.buffer_settings_feedback_label = self.label(buffer_actions, variable=self.buffer_settings_feedback,
                                                       size=9, color=GREEN, bg=SURFACE, wraplength=400)
        self.buffer_settings_feedback_label.pack(side="left", padx=(14, 0), fill="x", expand=True)

        behavior = Surface(self.settings_page, height=170, padding=23)
        behavior.pack(fill="x", pady=(15, 0))
        self.label(behavior.body, "Quietly working in the background", size=14, weight="bold", bg=SURFACE).pack(anchor="w")
        self.label(behavior.body, "Paired tablets reconnect automatically. Closing this window keeps the engine online.",
                   size=10, color=MUTED, bg=SURFACE, wraplength=650).pack(anchor="w", pady=(9, 17))
        controls = tk.Frame(behavior.body, bg=SURFACE)
        controls.pack(fill="x")
        ActionButton(controls, "Hide to tray", self.hide, glyph="tray").pack(side="left")
        ActionButton(controls, "Quit engine", self.close, glyph="power", kind="danger").pack(side="right")

    def _save_buffer_settings(self):
        try:
            render = float(self.render_reserve.get().strip())
            playback = float(self.playback_reserve.get().strip())
            processed_cache = float(self.processed_cache_history.get().strip())
        except ValueError:
            self.buffer_settings_feedback_label.configure(fg=RED)
            self.buffer_settings_feedback.set("Enter seconds for the reserves and MiB for disk history.")
            return
        try:
            if self.server is not None:
                self.server.manager.set_buffer_settings(render, playback, processed_cache)
            else:
                save_buffer_settings(self.config, render, playback, processed_cache)
        except (OSError, ValueError) as error:
            self.buffer_settings_feedback_label.configure(fg=RED)
            self.buffer_settings_feedback.set(str(error).replace("render_ahead_seconds", "Rolling render reserve")
                                              .replace("playback_cache_seconds", "Tablet playback cache limit")
                                              .replace("cache_retain_bytes", "Processed video cache history"))
            return
        self.render_reserve.set(f"{self.config.render_ahead_seconds:g}")
        self.playback_reserve.set(f"{self.config.playback_cache_seconds:g}")
        self.processed_cache_history.set(f"{self.config.cache_retain_bytes / 1024**2:g}")
        self.buffer_settings_feedback_label.configure(fg=GREEN)
        self.buffer_settings_feedback.set("Saved · applies to current playback" if self.server else "Saved · applies when the engine starts")

    def _page_selected(self, page):
        selected = "settings" if page is getattr(self, "settings_page", None) else "overview"
        self.page_title.set("Connection settings" if selected == "settings" else "Engine overview")
        for key, button in self._nav.items():
            button.normal = RAISED if key == selected else SIDEBAR
            button.foreground = CYAN if key == selected else MUTED
            button._draw()

    def _sync_error(self):
        value = display_error(self.error.get())
        if value != self.error.get():
            self.error.set(value)
        if value != self._error_identity:
            self._error_identity, self._dismissed_error = value, None
        if value and value != self._dismissed_error:
            first = value.splitlines()[0]
            self.error_summary.set(first[:130] + ("…" if len(first) > 130 else ""))
            self.error_surface.pack(side="bottom", fill="x", pady=(12, 0), before=self.pages)
        else:
            self.error_surface.pack_forget()
        self._update_status_badge()

    def _dismiss_error(self):
        self._dismissed_error = display_error(self.error.get())
        self._sync_error()

    def _set_availability(self, profiles, available):
        if not hasattr(self, "availability_notice"):
            return
        missing = {}
        for profile in profiles:
            key = profile.get("baseId") or profile["id"].removesuffix("-rgb").removesuffix("-hq")
            if key not in available and not profile.get("diagnostic"):
                missing[key] = profile.get("presetName") or profile.get("name", key).split(" · ")[0]
        signature = tuple(sorted(missing.items()))
        if signature != self._availability_signature:
            self._availability_signature, self._dismissed_availability = signature, None
        self.availability_note.set("Optional preset unavailable: " + ", ".join(missing.values()) if len(missing) == 1 else
                                   "Optional presets unavailable: " + ", ".join(missing.values()) if missing else "")
        if signature and signature != self._dismissed_availability:
            self.availability_notice.pack(fill="x", pady=(6, 0), before=self.library_actions)
        else:
            self.availability_notice.pack_forget()

    def _dismiss_availability(self):
        self._dismissed_availability = self._availability_signature
        self.availability_notice.pack_forget()

    def _update_status_badge(self):
        if not hasattr(self, "status_badge"):
            return
        online = self.server is not None and self.http_thread is not None and self.http_thread.is_alive()
        issue = bool(display_error(self.error.get()))
        if issue:
            self.status_badge.configure(textvariable="", text="View engine details", fg=RED, bg="#291D29", cursor="hand2")
        else:
            self.status_badge.configure(textvariable=self.status, fg=GREEN if online else MUTED,
                                         bg="#122A2A" if online else RAISED, cursor="arrow")

    def _show_error_details(self):
        error = display_error(self.error.get())
        if not error:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Upscale Bridge · Engine details")
        dialog.configure(bg=INK)
        dialog.geometry("720x430")
        dialog.minsize(560, 320)
        dialog.transient(self.root)
        dialog.after_idle(lambda: apply_dark_chrome(dialog))
        try:
            dialog.iconbitmap(str(ICON_PATH))
        except tk.TclError:
            pass
        container = tk.Frame(dialog, bg=INK, padx=24, pady=22)
        container.pack(fill="both", expand=True)
        self.label(container, "Engine details", size=19, weight="bold").pack(anchor="w", pady=(0, 16))
        actions = tk.Frame(container, bg=INK)
        actions.pack(side="bottom", fill="x", pady=(16, 0))
        ActionButton(actions, "Copy details", lambda: self.copy(error, "Engine details copied"), glyph="copy").pack(side="left")
        ActionButton(actions, "Done", dialog.destroy, kind="primary").pack(side="right")
        area = tk.Frame(container, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        area.pack(fill="both", expand=True)
        details = tk.Text(area, bg=SURFACE, fg=WHITE, insertbackground=CYAN, selectbackground="#304A67",
                          font=("Consolas", 10), wrap="word", bd=0, padx=15, pady=14,
                          highlightthickness=0, spacing3=6, relief="flat")
        scroll = tk.Scrollbar(area, command=details.yview, bg=RAISED, troughcolor=SURFACE, activebackground=DIM,
                              width=12, bd=0, relief="flat", highlightthickness=0)
        scroll.pack(side="right", fill="y")
        details.pack(fill="both", expand=True)
        details.configure(yscrollcommand=scroll.set)
        details.insert("1.0", error)
        details.configure(state="disabled")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.lift()
        details.focus_set()

    def _sync_visual_state(self, state=None):
        if not hasattr(self, "metric_values"):
            return
        online = self.server is not None and self.http_thread is not None and self.http_thread.is_alive()
        self._update_status_badge()
        self._playing = bool(state and state.get("state") not in ("stopped", "error", "ended"))
        if not state:
            self.session_state.set("STANDING BY" if online else "PC ENGINE")
            self.profile_label.set("Play something from Jellyfin on your tablet. Your presets are ready.")
            for key in ("render", "buffer", "resolution"):
                self.metric_values[key].set("—")
            self.metric_values["cache"].set("Waiting for playback")
            self.metric_notes["render"].set("Waiting for playback")
            self.metric_notes["buffer"].set("Frames ready to play")
            self.metric_notes["resolution"].set("Full processed output")
            self._buffer_target = 0
            return
        processing = state.get("processing") or {}
        label = state.get("state", "starting").replace("_", " ").upper()
        self.session_state.set("NOW PLAYING  /  " + label)
        self.profile_label.set(self._last_profile or "Processing for your tablet")
        fps, target = processing.get("recentEncodedFps"), processing.get("outputFps")
        paused = processing.get("processingPaused") or processing.get("processingPauseRequested")
        self.metric_values["render"].set("Ready" if paused else f"{fps:.1f} fps" if isinstance(fps, (float, int)) else "Starting")
        self.metric_notes["render"].set("Render buffer full" if paused else f"{target:g} fps playback" if isinstance(target, (float, int)) else "Preparing the pipeline")
        lead = max(0, processing.get("bufferedSeconds") or 0)
        self.metric_values["buffer"].set(f"{lead:.1f} s")
        reserve = processing.get("activeRenderTargetSeconds") or processing.get("renderAheadTargetSeconds") or self.config.render_ahead_seconds
        self.metric_notes["buffer"].set(f"{reserve:g} s rolling reserve")
        self._buffer_target = min(1, lead / max(1, reserve))
        width = processing.get("encodedWidth") or processing.get("width")
        height = processing.get("encodedHeight") or processing.get("height")
        self.metric_values["resolution"].set(f"{width} × {height}" if width and height else "Preparing")
        self.metric_notes["resolution"].set("Full processed output")
        ready = max(0, processing.get("cacheBytesOnDisk", processing.get("bytesReady", 0)) or 0) / 1024**2
        history = processing.get("cacheHistoryBytes", self.config.cache_retain_bytes) / 1024**2
        self.metric_values["cache"].set(f"{ready:.0f} MiB on disk  ·  {history:g} MiB history")

    def _start_animation(self):
        if self.stopping or self._animation is not None or not self.root.winfo_viewable():
            return
        self._animate()

    def _stop_animation(self):
        timer, self._animation = getattr(self, "_animation", None), None
        if timer:
            self.root.after_cancel(timer)

    def _animate(self):
        self._animation = None
        if self.stopping or not self.root.winfo_viewable():
            return
        self._buffer_display += (self._buffer_target - self._buffer_display) * .16
        if self.pages.select() == self.overview_page:
            self.buffer_meter.paint(self._buffer_display)
            self.render_visual.paint(time.monotonic() - self._animation_started, self._playing)
        self._animation = self.root.after(80 if self._playing else 160, self._animate)

    def copy(self, value, feedback="Copied to clipboard"):
        if value:
            self.root.clipboard_clear()
            self.root.clipboard_append(value)
            self.feedback.set(feedback)
            if self._feedback_timer:
                self.root.after_cancel(self._feedback_timer)
            self._feedback_timer = self.root.after(2600, lambda: self.feedback.set(""))

    def open_folder(self):
        os.startfile(Path(__file__).resolve().parent)

    def show(self):
        if self.stopping:
            return
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()
        self._start_animation()
        self._write_desktop_status()

    def show_settings(self):
        self.pages.select(self.settings_page)
        self.show()

    def hide(self):
        self._stop_animation()
        if self.tray:
            self.root.withdraw()
        else:
            # Keep a taskbar entry when Explorer cannot host the tray icon.
            self.root.iconify()
        self._write_desktop_status()

    def _write_desktop_status(self, phase=None):
        if phase is not None:
            self.desktop_phase = phase
        private_dir = getattr(getattr(self, "config", None), "private_dir", None)
        if not private_dir:
            return
        try:
            root = getattr(self, "root", None)
            state = root.state() if root is not None else "withdrawn"
            data = {"pid": os.getpid(), "phase": getattr(self, "desktop_phase", "starting"),
                    "trayInitialized": getattr(self, "tray", None) is not None,
                    "windowVisible": state not in ("withdrawn", "iconic"),
                    "engineOnline": self.server is not None and self.http_thread is not None and self.http_thread.is_alive(),
                    "port": self.config.port, "updatedUnixSeconds": time.time()}
            folder = Path(private_dir)
            folder.mkdir(parents=True, exist_ok=True)
            temporary = folder / "desktop-status.partial.json"
            temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
            temporary.replace(folder / "desktop-status.json")
        except (OSError, tk.TclError):
            pass

    def start(self):
        try:
            log_dir = Path(self.config.private_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            self.log_handler = RotatingFileHandler(log_dir / "engine.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
            self.log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logging.getLogger("jellyfin_upscale_bridge").addHandler(self.log_handler)
            self.server = create_server(self.config)
            profiles = self.server.manager.profiles()
            catalog = preset_catalog_summary(profiles)
            available = catalog["available"]
            counts = [f"{len(available)} processing presets available"]
            if catalog["diagnostic"]:
                counts.append(f"{len(catalog['diagnostic'])} diagnostic")
            if catalog["unavailable"]:
                counts.append(f"{len(catalog['unavailable'])} requires setup")
            self.preset_count.set(" · ".join(counts))
            self._set_availability(profiles, available)
            self.http_thread = threading.Thread(target=self.server.serve_forever, name="bridge-http", daemon=True)
            self.http_thread.start()
            self.status.set("Engine Online")
            self.address.set(self.server.manager.public_base())
            self._write_desktop_status("online")
            self.refresh()
        except Exception as error:
            try:
                self._stop_server()
            except Exception:
                pass
            self.status.set("Engine could not start")
            if isinstance(error, OSError) and (error.errno == errno.EADDRINUSE or getattr(error, "winerror", None) in (10013, 10048)):
                self.error.set(f"Port {self.config.port} is unavailable. If Upscale Bridge is already open, use the existing window. Otherwise close the app using this port and try again.")
            else:
                self.error.set(str(error) if isinstance(error, OSError) else "Check the PC configuration and installed player paths.")
            self._write_desktop_status("error")
            self._sync_visual_state()
            if getattr(self, "root", None) is not None:
                self.show()

    def _stop_server(self):
        server, self.server = self.server, None
        try:
            if server:
                try:
                    if self.http_thread and self.http_thread.is_alive():
                        server.shutdown()
                finally:
                    server.server_close()
        except Exception:
            logging.getLogger("jellyfin_upscale_bridge").error("The engine could not finish shutdown cleanly")
            raise
        finally:
            self.http_thread = None
            if self.log_handler is not None:
                logging.getLogger("jellyfin_upscale_bridge").removeHandler(self.log_handler)
                self.log_handler.close()
                self.log_handler = None

    def refresh(self):
        if self.stopping or not self.server:
            return
        self.code.set(" ".join(str(self.server.pairing.current_code())))
        manager = self.server.manager
        with manager.lock:
            active = manager.sessions.get(manager.active)
            state = manager.describe(active) if active and active.generation else None
        if state:
            self.session.set(state.get("title", "Tablet playback"))
            processing = state.get("processing", {})
            profile = active.profile.get("presetName") or active.profile.get("name", "")
            self._last_profile = profile
            fps, output_fps = processing.get("recentEncodedFps"), processing.get("outputFps")
            producing_paused = processing.get("processingPaused") or processing.get("processingPauseRequested")
            rate_text = " · render buffer full" if producing_paused else f" · {fps:.1f} / {output_fps:.1f} fps" if fps is not None and output_fps else ""
            ready = processing.get("cacheBytesOnDisk", processing.get("bytesReady", 0)) / 1024**2
            lead = processing.get("bufferedSeconds", 0)
            self.processing.set(f"{profile}\n{state.get('state', 'starting').capitalize()}{rate_text} · {lead:.1f} s processed ahead\n{ready:.0f} MiB retained on disk (consumed data is reclaimed)")
            self.error.set(display_error(state.get("error"), processing.get("error")))
        else:
            self.session.set("Ready when you are")
            self.processing.set("The engine stays online in the tray. Open Settings when pairing a new tablet.")
        self._sync_visual_state(state)
        self.root.after(1000, self.refresh)

    def close(self):
        if self.stopping:
            return
        self.stopping = True
        self._stop_animation()
        self.status.set("Stopping processing…")
        self._write_desktop_status("stopping")
        done = threading.Event()
        def stop():
            try:
                self._stop_server()
            except Exception:
                pass
            finally:
                done.set()
        threading.Thread(target=stop, name="bridge-stop", daemon=True).start()
        def poll():
            if done.is_set():
                if getattr(self, "tray", None) is not None:
                    self.tray.destroy()
                    self.tray = None
                self._write_desktop_status("stopped")
                self.root.destroy()
            else:
                self.root.after(100, poll)
        poll()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--show", action="store_true", help="Open the control window instead of starting in the tray")
    parser.add_argument("--settings", action="store_true", help="Open Settings and tablet pairing")
    parser.add_argument("--quit", action="store_true", help="Gracefully stop the existing tray app; do not start an engine")
    args = parser.parse_args()
    if os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Kristijan1001.UpscaleBridge")
    root = tk.Tk()
    root.withdraw()
    try:
        config = load_config(args.config)
    except Exception as error:
        root.withdraw()
        messagebox.showerror("Upscale Bridge could not start", f"Cannot read the PC configuration.\n\n{error}", parent=root)
        root.destroy()
        return 1
    try:
        instance = SingleInstance(instance_identity(config))
    except OSError:
        messagebox.showerror("Upscale Bridge could not start", "Windows could not reserve the PC application instance.", parent=root)
        root.destroy()
        return 1
    try:
        if args.quit:
            sent = not instance.already_running
            if instance.already_running:
                for _ in range(12):
                    if instance.request_existing(3):
                        sent = True
                        break
                    time.sleep(.05)
            root.destroy()
            return 0 if sent else 1
        if instance.already_running:
            # Allow a just-launched first instance to finish creating its tray
            # window before a rapid second shortcut invocation asks to show it.
            for _ in range(12):
                if instance.show_existing(settings=args.settings):
                    break
                time.sleep(.05)
            root.destroy()
            return 0
        BridgeWindow(root, config, start_hidden=not args.show, start_settings=args.settings, identity=instance.identity)
        root.mainloop()
    finally:
        instance.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
