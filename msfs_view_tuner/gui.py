"""Desktop window: live sliders, on-screen display, alignment lines, window placement, presets."""
from __future__ import annotations

import json
import os
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, dome, dome_build, geometry, updater, usercfg, win32
from .simconnect import DomeController
from .core import AXES, AXIS_LABEL, LIMITS, STEPS, Tuner
from .webremote import RemoteServer

DEFAULT_SETTINGS = {
    "hotkeys": {
        "lateral-": "ctrl+alt+num4",
        "lateral+": "ctrl+alt+num6",
        "vertical+": "ctrl+alt+num8",
        "vertical-": "ctrl+alt+num2",
        "roll-": "ctrl+alt+num7",
        "roll+": "ctrl+alt+num9",
        "next_window": "ctrl+alt+num5",
        "step_up": "ctrl+alt+num+",
        "step_down": "ctrl+alt+num-",
        "toggle_overlay": "ctrl+alt+num0",
        "toggle_dome": "ctrl+alt+num1",
        "mirror": "ctrl+alt+num*",
        "revert": "ctrl+alt+num.",
    },
    "remote": {"enabled": True, "lan": False, "port": 8765},
    "overlay": {"lines": "50", "color": "#00ff66", "width": 2, "centre_mark": True, "edge_marks": True},
    "osd": True,
    "update": {"mode": "auto", "token": "", "repo": updater.REPO},
    "auto_attach": True,
    "dome": {"source": "camera", "orientation": "aircraft", "mirrored": False, "follow": True,
             "radius": dome.DEFAULT_RADIUS, "community": "", "simconnect_dll": "",
             "offsets_camera": {"forward": 0.0, "right": 0.0, "up": 0.0},
             "offsets_aircraft": {"forward": 0.0, "right": 0.0, "up": 0.0}},
}

AXIS_HELP = {
    "vertical": "Tilts this view up (+) or down (−) in degrees. Use it if the horizon on this screen sits "
                "higher or lower than on the centre screen.",
    "lateral": "Turns this view left (−) or right (+) in degrees. This is the main setting for a wrap: the "
               "right screen is typically around +45 to +90, the left one the same value negative.",
    "roll": "Rotates this view clockwise (+) or anticlockwise (−) in degrees. Use small values if the "
            "horizon is level on the centre screen but slopes on this one.",
}
HOTKEY_FOR = {"vertical": ("Ctrl+Alt+Num2", "Ctrl+Alt+Num8"), "lateral": ("Ctrl+Alt+Num4", "Ctrl+Alt+Num6"),
              "roll": ("Ctrl+Alt+Num7", "Ctrl+Alt+Num9")}

GEOMETRY_DEFAULTS = {"eye": 1500.0, "cw": 1430.0, "ch": 804.0, "sw": 1430.0, "sh": 804.0, "wrap": 45.0, "gap": 30.0}
GEOMETRY_FIELDS = (
    ("eye", "Eye to centre screen", "mm",
     "Straight-line distance from your eyes (normal seated position) to the centre screen's surface, "
     "measured at right angles to the screen. Typically 1000-2000 mm in a full cockpit."),
    ("cw", "Centre screen picture width", "mm",
     "Width of the lit picture area of the centre screen, not including the bezel. "
     "A 65\" 16:9 TV is about 1430 mm, a 75\" about 1650 mm."),
    ("ch", "Centre screen picture height", "mm",
     "Height of the lit picture area of the centre screen, not including the bezel. Sets the camera zoom: "
     "the sim's vertical field of view should equal the angle this height covers from your eye. "
     "A 65\" 16:9 TV is about 804 mm, a 34\" 3440x1440 ultrawide about 335 mm."),
    ("sw", "Side screen picture width", "mm",
     "Width of the lit picture area of each side screen, not including the bezel. "
     "Same as the centre width if all three screens are the same model."),
    ("sh", "Side screen picture height", "mm",
     "Height of the lit picture area of each side screen. Only used to check whether the side screens can "
     "match the centre: every render window shares the main camera's vertical field of view, so a side "
     "screen that looks smaller or larger from your eye shows things smaller or larger. 0 = skip the check."),
    ("wrap", "Side screen wrap angle", "°",
     "How far each side screen is turned in towards you from flat. 0° = all three screens in one flat line; "
     "90° = side screens at right angles to the centre one. Measure with an angle finder or work it out from "
     "the gap between the far screen edges."),
    ("gap", "Gap between pictures", "mm",
     "Distance from the edge of the centre picture to the edge of the side picture where they meet: both "
     "bezels plus any space between the screens."),
)

def zoom_text(z) -> str:
    if z.msfs_clamped:
        msfs = "0 (wider needed)" if z.msfs_zoom == 0 else "100 (narrower needed)"
    else:
        msfs = f"{z.msfs_zoom:.0f}  (estimate)"
    lines = [
        f"Vertical FOV        {z.vfov:5.1f}°",
        f"Centre horizontal   {z.centre_hfov:5.1f}°",
        "",
        f"MSFS zoom level     {msfs}",
        f"MSFS Dev Mode Fov   {z.vfov_rad:.3f} rad  (exact)",
        "ChasePlane zoom     match the dome check",
        "",
        "Dome check, view centred:",
        f"  top/bottom edge   pitch ±{z.vfov / 2:.1f}°",
        f"  left/right edge   yaw   ±{z.centre_hfov / 2:.1f}°",
    ]
    if z.side_scale is not None:
        pct = (z.side_scale - 1) * 100
        lines.append("")
        if abs(pct) >= 3:
            lines.append(f"Side screens show {abs(pct):.0f}% {'too large' if pct > 0 else 'too small'}")
        else:
            lines.append("Side screens match (within 3%)")
    return "\n".join(lines)


ZOOM_HELP = (
    "MSFS zoom level: the Camera panel Zoom slider (0-100). There is no published formula, so this is "
    "estimated from community measurements of the default cockpit cameras; 50 is each aircraft's own default "
    "(cameras.cfg InitialZoom), so add-on aircraft can be off.\n\n"
    "MSFS Dev Mode Fov: the exact way. Developer Mode > Debug > Aircraft > Camera Blend shows a Camera Infos "
    "panel with 'Fov' (vertical, in radians). Zoom until it shows this number, then save the view "
    "(Ctrl+F10 VFR / Ctrl+F9 IFR).\n\n"
    "ChasePlane drives the same sim camera, so the field of view to aim for is the same; its zoom number "
    "isn't documented in degrees, so zoom in ChasePlane until the dome check matches and save the view.\n\n"
    "Dome check: show the calibration dome, centre the view with no offsets, and zoom until the dome's "
    "pitch lines at these angles sit exactly on the centre screen's top and bottom edges. This works for "
    "any aircraft and either camera system.\n\n"
    "Side screens: every render window shares the main camera's vertical FOV, so a side screen that looks "
    "smaller from your eye (further away, or shorter) shows things smaller than life. Wrapping it in or "
    "moving it closer fixes that; the angles can't.")


HOTKEY_HELP = {
    "lateral-": "Turn selected view left", "lateral+": "Turn selected view right",
    "vertical+": "Tilt view up", "vertical-": "Tilt view down",
    "roll-": "Roll view anticlockwise", "roll+": "Roll view clockwise",
    "next_window": "Select next render window", "step_up": "Bigger step", "step_down": "Smaller step",
    "toggle_overlay": "Alignment lines on / off", "toggle_dome": "In-sim calibration dome on / off", "mirror": "Copy to opposite-side window (mirrored)",
    "revert": "Revert selected window to loaded values",
}


def load_settings(ddir):
    path = os.path.join(ddir, "settings.json")
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        with open(path, "r", encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(s.get(k), dict):
                s[k].update(v)
            else:
                s[k] = v
    except (OSError, ValueError):
        pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    return s, path


class Tooltip:
    """Hover help for a widget: appears after a short delay, follows nothing, never takes focus."""

    def __init__(self, widget, text, delay=450):
        self.widget, self.text, self.delay = widget, text, delay
        self.tip = self.job = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self.job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None

    def _show(self):
        if self.tip or not self.text:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.tip = tw = tk.Toplevel(self.widget)
        tw.overrideredirect(True)
        tw.attributes("-topmost", True)
        tk.Label(tw, text=self.text, justify="left", wraplength=380, bg="#ffffe6", fg="#222",
                 relief="solid", borderwidth=1, padx=8, pady=5, font=("Segoe UI", 9)).pack()
        tw.update_idletasks()
        # keep it on the same screen as the widget
        sw = self.widget.winfo_screenwidth() + self.widget.winfo_vrootx()
        if x + tw.winfo_width() > sw:
            x = max(0, sw - tw.winfo_width() - 8)
        tw.geometry(f"+{x}+{y}")

    def _hide(self, _e=None):
        self._cancel()
        if self.tip:
            self.tip.destroy()
            self.tip = None


def tip(widget, text):
    """Attach a tooltip and return the widget, so it can wrap widget creation inline."""
    Tooltip(widget, text)
    return widget


class OSD:
    """Small heads-up text shown on the monitor of the window being adjusted. Never takes focus."""

    def __init__(self, root):
        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.attributes("-alpha", 0.0)
        self.top.configure(bg="#101010")
        self.label = tk.Label(self.top, text="", fg="#7CFFB2", bg="#101010",
                              font=("Segoe UI", 20, "bold"), padx=18, pady=10)
        self.label.pack()
        self.top.geometry("+-3000+-3000")
        self.top.update_idletasks()
        try:
            win32.make_click_through(int(self.top.wm_frame(), 16))
        except (ValueError, tk.TclError):
            pass
        self.hide_at = 0

    def show(self, text, x, y):
        self.label.config(text=text)
        self.top.geometry(f"+{x}+{y}")
        self.top.attributes("-alpha", 0.88)
        self.hide_at = time.monotonic() + 2.0

    def tick(self):
        if self.hide_at and time.monotonic() > self.hide_at:
            self.top.attributes("-alpha", 0.0)
            self.hide_at = 0


class Overlay:
    """Click-through alignment lines drawn across every monitor."""

    KEY = "#010203"

    def __init__(self, root, settings):
        self.root, self.settings = root, settings
        self.tops = []

    @property
    def visible(self):
        return bool(self.tops)

    def toggle(self):
        self.hide() if self.visible else self.show()

    def show(self):
        prev = win32.foreground()
        o = self.settings["overlay"]
        try:
            fracs = [float(x) / 100 for x in str(o["lines"]).replace(";", ",").split(",") if x.strip()]
        except ValueError:
            fracs = [0.5]
        col, wd = o.get("color", "#00ff66"), int(o.get("width", 2))
        for m in win32.monitors():
            t = tk.Toplevel(self.root)
            t.overrideredirect(True)
            t.attributes("-topmost", True)
            t.geometry(f"{m['w']}x{m['h']}+{m['x']}+{m['y']}")
            t.configure(bg=self.KEY)
            try:
                t.attributes("-transparentcolor", self.KEY)
            except tk.TclError:
                pass
            c = tk.Canvas(t, bg=self.KEY, highlightthickness=0, width=m["w"], height=m["h"])
            c.pack(fill="both", expand=True)
            for f in fracs:
                y = int(m["h"] * f)
                c.create_line(0, y, m["w"], y, fill=col, width=wd)
            if o.get("centre_mark", True):
                cx, cy = m["w"] // 2, m["h"] // 2
                c.create_line(cx, cy - 40, cx, cy + 40, fill=col, width=wd)
            if o.get("edge_marks", True):
                for x in (wd, m["w"] - wd - 1):
                    c.create_line(x, 0, x, m["h"], fill=col, width=wd, dash=(12, 12))
            c.create_text(14, 14, anchor="nw", fill=col, font=("Segoe UI", 11),
                          text=f"{m['name']}  {m['w']}x{m['h']} @ {m['x']},{m['y']}")
            t.update_idletasks()
            try:
                win32.make_click_through(int(t.wm_frame(), 16))
            except (ValueError, tk.TclError):
                pass
            self.tops.append(t)
        # showing a window can pull focus off the sim - hand it straight back
        self.root.after(50, lambda: win32.restore_foreground(prev))

    def hide(self):
        for t in self.tops:
            t.destroy()
        self.tops = []


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.tuner = Tuner()
        self.settings, self.settings_path = load_settings(self.tuner.ddir)
        self.seen_version = -1
        self.views_sig = None
        self.rows = {}  # (idx, axis) -> (DoubleVar scale, StringVar entry, Entry widget)
        self.sel_var = tk.IntVar(value=-1)
        self.step_var = tk.StringVar(value=str(self.tuner.step))
        self.seen_overlay_req = 0
        self.last_event_t = 0
        self.last_alive_check = 0
        self.last_auto_attach = 0
        self.last_win_refresh = 0
        self.mons = []
        self.last_session_save = time.monotonic()

        root.title(f"MSFS View Tuner {__version__}")
        root.minsize(760, 480)
        self._fitted = False
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.dome_dirty = True
        from .simconnect import setup_log
        self.dome_log = os.path.join(self.tuner.ddir, "dome.log")
        self.dome_build_log = os.path.join(self.tuner.ddir, "dome-build.log")
        self.dm_build_result = None
        self.dm_build_progress = None
        setup_log(self.dome_log)
        self._start_dome()
        self.seen_dome_req = 0
        self.osd = OSD(root)
        self.overlay = Overlay(root, self.settings)
        self._build()

        self.tuner.load_cfg()
        self.hotkeys = win32.HotkeyThread(self.settings["hotkeys"], self.on_hotkey)
        self.hotkeys.start()
        self.hotkeys.ready.wait(2)
        self._fill_hotkey_tab()
        self.remote = None
        self._restart_remote()

        if self.settings.get("auto_attach", True):
            self.attach()
        self.update_msg = None   # set by the update thread, shown by _tick
        self.pending_restart = False
        updater.cleanup_old_exe()
        self.root.after(30000, updater.cleanup_old_exe)  # again once an old copy has had time to exit
        if self.settings["update"].get("mode", "auto") != "off":
            self.root.after(3000, lambda: self.check_updates(manual=False))
        self.root.after(100, self._tick)

    # ------------------------------------------------------------------ layout
    def _build(self):
        top = ttk.Frame(self.root, padding=(8, 8, 8, 0))
        top.pack(fill="x")
        if not win32.is_admin():
            bar = tk.Frame(top, bg="#fff3cd")
            bar.pack(fill="x", pady=(0, 6))
            tk.Label(bar, bg="#fff3cd", text="Not running as administrator - the sim's memory may not be "
                                             "writable.").pack(side="left", padx=6, pady=4)
            tip(ttk.Button(bar, text="Restart as administrator", command=self._elevate),
                "Closes this copy and starts it again with administrator rights, which are needed to change "
                "the views inside the running sim.").pack(side="right", padx=4, pady=2)

        self.upd_bar = tk.Frame(top, bg="#d7ecff")
        self.upd_lbl = tk.Label(self.upd_bar, bg="#d7ecff", text="")
        self.upd_lbl.pack(side="left", padx=6, pady=4)
        self.upd_btn = tip(ttk.Button(self.upd_bar, text="Install and restart", command=self.install_update),
                           "Downloads the new version, checks it, replaces this program and restarts it. "
                           "Your settings and presets are kept.")
        self.upd_btn.pack(side="right", padx=4, pady=2)
        self.upd_rel = None

        bar = ttk.Frame(top)
        bar.pack(fill="x")
        self.top_bar = bar
        tip(ttk.Button(bar, text="Attach / Rescan", command=self.attach),
            "Finds the running sim and links each render window so changes show up live. "
            "Press again if a window shows 'not linked' or after restarting the sim.").pack(side="left")
        tip(ttk.Button(bar, text="Deep scan", command=lambda: self.attach(deep=True)),
            "Slow, thorough search of all the sim's memory. Use only if Attach / Rescan leaves a "
            "window 'not linked'. Can take a minute or more.").pack(side="left", padx=4)
        tip(ttk.Button(bar, text="Reload UserCfg", command=self.reload_cfg),
            "Re-reads the render windows from UserCfg.opt, e.g. after adding or removing a window in the "
            "sim (open and close the sim's Multi Window panel first so it saves them).").pack(side="left")
        tip(ttk.Button(bar, text="Open UserCfg...", command=self.open_cfg),
            "Pick a UserCfg.opt by hand if the tool didn't find the right one automatically.").pack(side="left", padx=4)
        tip(ttk.Button(bar, text="Save to UserCfg.opt", command=self.save_cfg),
            "Writes the current values into UserCfg.opt (a backup is made first). Only works with the sim "
            "closed - while it runs, the sim saves the live values itself when it exits.").pack(side="left")
        ttk.Label(bar, text="Step°").pack(side="left", padx=(16, 4))
        cb = tip(ttk.Combobox(bar, width=6, state="readonly", textvariable=self.step_var, values=[str(s) for s in STEPS]),
                 "How many degrees each − / + press (or hotkey press) moves a view. "
                 "The −− / ++ buttons move 10 steps. Ctrl+Alt+Num+ / Num− change it from the cockpit.")
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.tuner.set_step(float(self.step_var.get())))
        self.overlay_btn = tip(ttk.Button(bar, text="Alignment lines", command=self.tuner.request_overlay_toggle),
                               "Shows or hides reference lines drawn across every monitor (Ctrl+Alt+Num0). "
                               "Set them up on the 'Alignment lines' tab.")
        self.overlay_btn.pack(side="right")

        self.cfg_lbl = ttk.Label(top, foreground="#666")
        self.cfg_lbl.pack(fill="x", pady=(4, 0))

        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=8, pady=8)

        # Views tab (scrollable)
        outer = ttk.Frame(self.nb)
        self.nb.add(outer, text="Views")
        canvas = tk.Canvas(outer, highlightthickness=0, height=200)
        self.views_canvas = canvas
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        self.views_frame = ttk.Frame(canvas)
        self.views_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=self.views_frame, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.root.bind_all("<MouseWheel>", self._wheel)

        self._build_overlay_tab()
        self._build_windows_tab()
        self._build_presets_tab()
        self._build_geometry_tab()
        self._build_dome_tab()
        self._build_hotkey_tab()

        st = ttk.Frame(self.root, padding=(8, 0, 8, 6))
        st.pack(fill="x")
        self.status_lbl = ttk.Label(st, text="")
        self.status_lbl.pack(side="left", fill="x", expand=True)
        self.prog = ttk.Progressbar(st, length=200, mode="determinate", maximum=1.0)
        self.prog.pack(side="right")

    def _fit_window(self):
        """Size the window so every tab fits without scrolling (within the screen), centred the first time.

        Only ever grows it: a size the user picked themselves is kept if it's already big enough.
        """
        root = self.root
        root.update_idletasks()
        self.views_canvas.configure(height=self.views_frame.winfo_reqheight(),
                                    width=self.views_frame.winfo_reqwidth())
        root.update_idletasks()
        need_w, need_h = root.winfo_reqwidth() + 4, root.winfo_reqheight() + 4
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        max_w, max_h = int(sw * 0.95), int(sh * 0.90)
        cur_w, cur_h = root.winfo_width(), root.winfo_height()
        w = min(max(need_w, cur_w if self._fitted else 0), max_w)
        h = min(max(need_h, cur_h if self._fitted else 0), max_h)
        if self._fitted and (w, h) == (cur_w, cur_h):
            return
        if not self._fitted:
            x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 3)
            root.geometry(f"{w}x{h}+{x}+{y}")
        else:
            root.geometry(f"{w}x{h}")
        self._fitted = True

    def _wheel(self, e):
        """Scroll whichever scrollable tab is under the mouse pointer."""
        w = self.root.winfo_containing(e.x_root, e.y_root)
        while w is not None:
            if isinstance(w, tk.Canvas) and w.cget("yscrollcommand"):
                w.yview_scroll(int(-e.delta / 120), "units")
                return
            w = w.master

    def _build_views(self):
        for w in self.views_frame.winfo_children():
            w.destroy()
        self.rows.clear()
        self.headers = {}
        bar = ttk.Frame(self.views_frame)
        bar.pack(fill="x", padx=6, pady=(6, 0))
        tip(ttk.Button(bar, text="Add render window...", command=self._add_window_dialog),
            "Adds a new render window on a monitor you choose, with a starting angle. MSFS only creates render "
            "windows when it starts, so this needs the sim closed and appears the next time you start it. "
            "UserCfg.opt is backed up first.").pack(side="left")
        ttk.Label(bar, foreground="#777", text="  Adding or removing windows needs the sim closed; it takes "
                                               "effect at the next sim start.").pack(side="left")
        self._build_main_card()
        if not self.tuner.views:
            ttk.Label(self.views_frame, padding=20, wraplength=700, text=(
                "No extra render windows found in UserCfg.opt.\n\nIn the sim, add your side views under "
                "Options → General → Advanced Options → Multi Window (Add new render window), put each one "
                "on its monitor, open and close that panel once so the sim saves them, then press "
                "'Reload UserCfg' here.")).pack(anchor="w")
            return
        for v in self.tuner.views:
            lf = ttk.LabelFrame(self.views_frame, padding=(8, 4, 8, 6))
            lf.pack(fill="x", padx=6, pady=4)
            head = ttk.Frame(lf)
            head.pack(fill="x", pady=(0, 2))
            tip(ttk.Radiobutton(head, text=v.name, value=v.idx, variable=self.sel_var,
                                command=lambda i=v.idx: self.tuner.select(idx=i)),
                f"Makes {v.name} the one the hotkeys adjust (Ctrl+Alt+Num5 cycles windows). "
                f"{v.name} in the sim's Multi Window menu = WindowCustom{v.idx} in UserCfg.opt.").pack(side="left")
            info = ttk.Label(head, foreground="#666")
            info.pack(side="left", padx=10)
            self.headers[v.idx] = info
            tools = head  # window actions sit on the header line to keep each card short
            for a in AXES:
                lo, hi = LIMITS[a]
                row = ttk.Frame(lf)
                row.pack(fill="x", pady=1)
                tip(ttk.Label(row, text=AXIS_LABEL[a], width=16), AXIS_HELP[a]).pack(side="left")
                dv = tk.DoubleVar(value=v.values[AXES.index(a)])
                sv = tk.StringVar(value=f"{v.values[AXES.index(a)]:.3f}")
                for txt, d, m in (("−−", -1, 10), ("−", -1, 1)):
                    tip(ttk.Button(row, text=txt, width=3,
                                   command=lambda i=v.idx, ax=a, d=d, m=m: self.tuner.nudge(ax, d, idx=i, mult=m)),
                        f"Decrease by {'10 steps' if m == 10 else 'one step'} (step size is set at the top). "
                        f"Hotkey: {HOTKEY_FOR[a][0]}" + ("" if m == 1 else " with a bigger step")).pack(side="left")
                sc = tip(ttk.Scale(row, from_=lo, to=hi, variable=dv,
                                   command=lambda val, i=v.idx, ax=a: self.tuner.set_value(i, ax, float(val))),
                         f"Drag for big moves ({lo:g}° to {hi:g}°). The view updates live as you drag. "
                         "Use the buttons, hotkeys or the number box for fine adjustment.")
                sc.pack(side="left", fill="x", expand=True, padx=6)
                for txt, d, m in (("+", 1, 1), ("++", 1, 10)):
                    tip(ttk.Button(row, text=txt, width=3,
                                   command=lambda i=v.idx, ax=a, d=d, m=m: self.tuner.nudge(ax, d, idx=i, mult=m)),
                        f"Increase by {'10 steps' if m == 10 else 'one step'} (step size is set at the top). "
                        f"Hotkey: {HOTKEY_FOR[a][1]}" + ("" if m == 1 else " with a bigger step")).pack(side="left")
                ent = tip(ttk.Entry(row, textvariable=sv, width=10, justify="right"),
                          f"Type an exact value in degrees and press Enter. Range {lo:g}° to {hi:g}°.")
                ent.pack(side="left", padx=(8, 0))
                ent.bind("<Return>", lambda e, i=v.idx, ax=a, s=sv: self._entry_set(i, ax, s))
                ent.bind("<FocusOut>", lambda e, i=v.idx, ax=a, s=sv: self._entry_set(i, ax, s))
                ttk.Label(row, text="°").pack(side="left")
                self.rows[(v.idx, a)] = (dv, sv, ent)
            for text, cmd, help_text in (
                    ("Remove window", lambda i=v.idx: self._remove_window(i),
                     "Removes this render window the way the sim does (marks its slot unused in UserCfg.opt). "
                     "Needs the sim closed; a backup of UserCfg.opt is made first."),
                    ("Mirror to other side", lambda i=v.idx: self.tuner.mirror(i),
                     "Copies this window to the window on the opposite side: same vertical, lateral and roll "
                     "flipped. Tune one side, then mirror it (Ctrl+Alt+Num*)."),
                    ("Zero roll", lambda i=v.idx: self.tuner.set_value(i, "roll", 0.0),
                     "Sets roll back to 0°, so the view is level again."),
                    ("Revert", lambda i=v.idx: self.tuner.revert(i),
                     "Puts this window back to the values it had when they were loaded from UserCfg.opt "
                     "(Ctrl+Alt+Num. for the selected window).")):
                tip(ttk.Button(tools, text=text, command=cmd), help_text).pack(side="right", padx=(4, 0))
        if self.tuner.hidden:
            names = ", ".join(v.name for v in self.tuner.hidden)
            tip(ttk.Label(self.views_frame, foreground="#777", padding=(8, 4), text=(
                f"Hidden: {names} - listed in UserCfg.opt but inactive or not present in the running sim "
                "(usually a render window you removed). It reappears if the sim has it again.")),
                "The sim keeps settings for render windows you've deleted. They're hidden so hotkeys, Mirror "
                "and the remote only act on windows that really exist. Press Attach / Rescan after adding a "
                "window in the sim.").pack(anchor="w")

    def _build_main_card(self):
        """Read-only reference card for the sim's main window (the centre view)."""
        lf = tip(ttk.LabelFrame(self.views_frame, text="Main view  (reference - not adjustable)", padding=(8, 2, 8, 6)),
                 "The sim's main window, which the side views are aimed relative to. It has no offsets of its "
                 "own: its direction is the cockpit camera, and its field of view comes from the sim's zoom.")
        lf.pack(fill="x", padx=6, pady=4)
        self.main_lbls = {}
        fields = (("monitor", "Monitor", "Which display the main window is on, numbered left to right as Windows "
                                         "arranges them, with the Windows display name."),
                  ("resolution", "Resolution", "Size of the main window in pixels (from the running sim if it's "
                                               "open, otherwise from UserCfg.opt)."),
                  ("position", "Desktop position", "Top-left corner of the main window on the Windows desktop, "
                                                   "in pixels. Side views are usually one screen width either side."),
                  ("mode", "Mode", "Full screen, borderless or windowed, as set in the sim's display settings. "
                                   "The alignment lines and on-screen readout need borderless or windowed."),
                  ("source", "Read from", "Where this information came from."))
        lf.columnconfigure(1, weight=1)
        lf.columnconfigure(3, weight=1)
        for n, (k, label, h) in enumerate(fields):
            r, c = (n // 2, (n % 2) * 2) if k != "source" else (2, 0)
            tip(ttk.Label(lf, text=label, foreground="#555"), h).grid(row=r, column=c, sticky="w", padx=(0, 10))
            v = ttk.Label(lf, text="-")
            v.grid(row=r, column=c + 1, sticky="w", padx=(0, 20), columnspan=3 if k == "source" else 1)
            self.main_lbls[k] = v
        self._refresh_main_card()

    def _main_info(self):
        """Best available description of the main window: live from the sim, else UserCfg.opt."""
        mons = win32.monitors()
        t = self.tuner
        found = t.sim_running()
        if found:
            custom = [(v.cfg.posx, v.cfg.posy) for v in t.views + t.hidden]
            wins = win32.process_windows(found[0])
            # the main window is the sim window that isn't sitting where a render window was put
            cands = [w for w in wins if not any(abs(w["x"] - x) <= 16 and abs(w["y"] - y) <= 40 for x, y in custom)]
            cands.sort(key=lambda w: ("flight simulator" not in (w["title"] or "").lower(), -w["w"] * w["h"]))
            if cands:
                w = cands[0]
                return {"x": w["x"], "y": w["y"], "w": w["w"], "h": w["h"], "source": "running sim window"}, mons
        c = t.main_cfg
        res = c.get("Resolution") or c.get("FullScreenResolution") or ""
        info = {"source": "UserCfg.opt (sim not running)", "res_text": res or "not in UserCfg.opt",
                "cfg_monitor": c.get("Monitor")}
        try:
            info.update(x=int(float(c["PosX"])), y=int(float(c["PosY"])))
        except (KeyError, ValueError):
            pass
        size = usercfg.parse_size(res)
        if size:
            info["w"], info["h"] = size
        return info, mons

    def _monitor_text(self, x, y, w, h, mons):
        m = win32.monitor_at(x + w // 2, y + h // 2, mons) if w and h else win32.monitor_at(x + 10, y + 10, mons)
        if not m:
            return "-"
        n = mons.index(m) + 1
        return (f"{n} of {len(mons)}  ({m['name']}{', primary' if m['primary'] else ''}, "
                f"{m['w']}x{m['h']})")

    def _refresh_main_card(self):
        if not getattr(self, "main_lbls", None):
            return
        try:
            if not self.main_lbls["source"].winfo_exists():
                return
        except tk.TclError:
            return
        info, mons = self._main_info()
        c = self.tuner.main_cfg
        L = self.main_lbls
        if "x" in info:
            L["monitor"].config(text=self._monitor_text(info["x"], info["y"], info.get("w", 0), info.get("h", 0), mons))
            L["position"].config(text=f"{info['x']}, {info['y']}")
        else:
            L["monitor"].config(text=f"monitor {info['cfg_monitor']} (from UserCfg.opt)" if info.get("cfg_monitor")
                                else "unknown until the sim is running")
            L["position"].config(text="-")
        L["resolution"].config(text=f"{info['w']} x {info['h']}" if "w" in info else info.get("res_text", "-"))
        L["mode"].config(text=usercfg.describe_mode(c))
        L["source"].config(text=info["source"])

    def _remove_window(self, idx):
        if not messagebox.askyesno("Remove render window",
                                   f"Remove Window {idx + 1} from UserCfg.opt?\n\nIt disappears the next time the "
                                   "sim starts. A backup of UserCfg.opt is made first."):
            return
        try:
            self.tuner.remove_render_window(idx)
        except Exception as e:
            messagebox.showwarning("Remove render window", str(e))

    def _suggest_lateral(self, mon):
        """Starting lateral angle for a new window on `mon`: mirror an existing side view, else the geometry helper."""
        t = self.tuner
        size = usercfg.parse_size(t.main_cfg.get("Resolution", ""))
        try:
            main_cx = int(float(t.main_cfg.get("PosX", 0))) + (size[0] // 2 if size else 0)
        except ValueError:
            main_cx = 0
        side = 1 if mon["x"] + mon["w"] / 2 > main_cx else -1
        others = [abs(v.values[1]) for v in t.views if v.values[1] * side < 0 and abs(v.values[1]) > 1]
        if others:
            return side * others[0], "mirrors the window on the other side"
        try:
            r = geometry.wrap(*(self.g[k].get() for k in ("eye", "cw", "sw", "wrap")), self.g["gap"].get())
            return side * round(r.side_direction, 2), "from the Geometry helper"
        except (ValueError, tk.TclError):
            return side * 45.0, "a rough default"

    def _add_window_dialog(self):
        if self.tuner.sim_running():
            messagebox.showwarning("Add render window", "Close the sim first. MSFS only creates render windows "
                                                        "when it starts, and it rewrites UserCfg.opt on exit.")
            return
        mons = win32.monitors()
        numbering = self.tuner.monitor_numbering(mons)
        used = {}
        for v in self.tuner.views:
            m = win32.monitor_at(v.cfg.posx + 8, v.cfg.posy + 8, mons)
            if m:
                used[m["enum"]] = v.name
        main = self._main_info()[0]
        if "x" in main:
            m = win32.monitor_at(main["x"] + 8, main["y"] + 8, mons)
            if m:
                used.setdefault(m["enum"], "main view")

        d = tk.Toplevel(self.root)
        d.title("Add render window")
        d.transient(self.root)
        d.grab_set()
        f = ttk.Frame(d, padding=12)
        f.pack(fill="both", expand=True)
        labels = []
        for i, m in enumerate(mons, start=1):
            note = f"  - in use by {used[m['enum']]}" if m["enum"] in used else ""
            labels.append(f"{i}: {m['name']}  {m['w']}x{m['h']} at {m['x']},{m['y']}"
                          f"{', primary' if m['primary'] else ''}{note}")
        ttk.Label(f, text="Monitor").grid(row=0, column=0, sticky="w")
        mon_var = tk.StringVar()
        cb = tip(ttk.Combobox(f, textvariable=mon_var, values=labels, state="readonly", width=62),
                 "The screen the new render window will fill. Monitors that already show a view are marked.")
        cb.grid(row=0, column=1, columnspan=3, sticky="w", pady=2)
        free = [i for i, m in enumerate(mons) if m["enum"] not in used]
        cb.current(free[0] if free else 0)
        mode = tk.StringVar(value="borderless")
        ttk.Label(f, text="Mode").grid(row=1, column=0, sticky="w")
        tip(ttk.Radiobutton(f, text="Borderless full screen", value="borderless", variable=mode),
            "Fills the monitor exactly, no title bar. Recommended for a wrap-around setup.").grid(row=1, column=1, sticky="w")
        tip(ttk.Radiobutton(f, text="Windowed", value="windowed", variable=mode),
            "A normal window with a title bar, sized to the monitor.").grid(row=1, column=2, sticky="w")
        lat = tk.StringVar()
        why = ttk.Label(f, foreground="#666")

        def suggest(_e=None):
            v, reason = self._suggest_lateral(mons[cb.current()])
            lat.set(f"{v:.2f}")
            why.config(text=f"({reason}; right = +, left = −)")
        cb.bind("<<ComboboxSelected>>", suggest)
        suggest()
        ttk.Label(f, text="Starting lateral").grid(row=2, column=0, sticky="w")
        tip(ttk.Entry(f, textvariable=lat, width=10, justify="right"),
            "Starting left/right angle in degrees. Fine-tune it live on the Views tab once the sim is running.").grid(
            row=2, column=1, sticky="w")
        why.grid(row=2, column=2, columnspan=2, sticky="w")
        sim_num = ttk.Label(f, foreground="#666")
        sim_num.grid(row=3, column=1, columnspan=3, sticky="w", pady=(4, 0))

        def show_num(_e=None):
            sim_num.config(text=f"Written as Monitor {numbering[mons[cb.current()]['enum']]} in UserCfg.opt "
                                "(the sim's own numbering, matched to your existing windows).")
            suggest()
        cb.bind("<<ComboboxSelected>>", show_num)
        show_num()

        def ok():
            try:
                lateral = float(lat.get())
            except ValueError:
                messagebox.showwarning("Add render window", "The starting lateral must be a number.", parent=d)
                return
            m = mons[cb.current()]
            try:
                slot = self.tuner.add_render_window(m, (0.0, lateral, 0.0), mode.get() == "borderless",
                                                    numbering[m["enum"]])
            except Exception as e:
                messagebox.showwarning("Add render window", str(e), parent=d)
                return
            d.destroy()
            messagebox.showinfo("Add render window", f"Added Window {slot + 1}. Start the sim and it opens on "
                                                     f"{m['name']}. If it lands on the wrong screen, move it with the "
                                                     "sim's Multi Window settings once and the tool will learn "
                                                     "the numbering.")
        d.keep = (mon_var, mode, lat)  # Tk variables vanish when Python drops them; keep them with the dialog
        b = ttk.Frame(f)
        b.grid(row=4, column=0, columnspan=4, sticky="e", pady=(12, 0))
        ttk.Button(b, text="Add window", command=ok).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=d.destroy).pack(side="left")

    def _entry_set(self, idx, axis, sv):
        try:
            self.tuner.set_value(idx, axis, float(sv.get().replace("°", "").strip()))
        except ValueError:
            self.seen_version = -1  # force the entry back to the real value

    def _build_overlay_tab(self):
        f = ttk.Frame(self.nb, padding=12)
        self.nb.add(f, text="Alignment lines")
        o = self.settings["overlay"]
        self.ov_lines = tk.StringVar(value=str(o["lines"]))
        self.ov_color = tk.StringVar(value=o["color"])
        self.ov_width = tk.IntVar(value=int(o["width"]))
        self.ov_centre = tk.BooleanVar(value=o["centre_mark"])
        self.ov_edges = tk.BooleanVar(value=o["edge_marks"])
        ttk.Label(f, wraplength=760, text=(
            "Draws click-through reference lines across every monitor, on top of the sim. Use them to check that "
            "the horizon, a runway edge or the glareshield line runs straight across the bezels while you nudge "
            "the side views. Works over borderless/windowed views; exclusive full screen hides overlays.")
                  ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        rows = [("Horizontal lines at (% of screen height, comma separated)",
                 tip(ttk.Entry(f, textvariable=self.ov_lines, width=24),
                     "Where to draw horizontal lines, as a percentage of each monitor's height from the top. "
                     "50 = middle. Several are allowed, e.g. 35, 50, 65. Every monitor gets lines at the "
                     "same percentages, so identical screens mounted level get one continuous line.")),
                ("Colour", tip(ttk.Entry(f, textvariable=self.ov_color, width=12),
                               "Line colour as a hex code (#00ff66 = bright green) or a name such as red, "
                               "yellow or magenta. Pick one that stands out against sky and terrain.")),
                ("Line width (px)", tip(ttk.Spinbox(f, from_=1, to=10, textvariable=self.ov_width, width=6),
                                        "Thickness of the lines in screen pixels (1-10)."))]
        for r, (lbl, w) in enumerate(rows, start=1):
            ttk.Label(f, text=lbl).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w")
        tip(ttk.Checkbutton(f, text="Centre mark on each monitor", variable=self.ov_centre),
            "Draws a short vertical line in the middle of each monitor.").grid(row=4, column=0, sticky="w")
        tip(ttk.Checkbutton(f, text="Dashed lines at each monitor's left/right edge", variable=self.ov_edges),
            "Marks the edges of each picture, which helps you see the seams where the bezels are.").grid(row=5, column=0, sticky="w")
        tip(ttk.Button(f, text="Apply and show", command=self._apply_overlay),
            "Saves these settings and redraws the lines. Hide them again with the 'Alignment lines' "
            "button or Ctrl+Alt+Num0.").grid(row=6, column=0, sticky="w", pady=10)

    def _apply_overlay(self):
        self.settings["overlay"] = {"lines": self.ov_lines.get(), "color": self.ov_color.get(),
                                    "width": self.ov_width.get(), "centre_mark": self.ov_centre.get(),
                                    "edge_marks": self.ov_edges.get()}
        self._save_settings()
        self.overlay.hide()
        self.overlay.show()

    def _build_windows_tab(self):
        f = ttk.Frame(self.nb, padding=12)
        self.nb.add(f, text="Window placement")
        ttk.Label(f, wraplength=760, text=(
            "The sim's own top-level windows. Select one to snap it exactly onto a monitor or nudge it by pixels. "
            "Handy when a render window lands a few pixels off or keeps a border. Experimental: the sim may move "
            "a window back if its own settings disagree.")).pack(anchor="w")
        cols = ("title", "x", "y", "w", "h", "monitor")
        self.wtree = ttk.Treeview(f, columns=cols, show="headings", height=8)
        for c, wd in zip(cols, (300, 70, 70, 70, 70, 140)):
            self.wtree.heading(c, text=c.title())
            self.wtree.column(c, width=wd, anchor="w")
        tip(self.wtree, "Visible windows belonging to the sim, with position and size in screen pixels and the "
                        "monitor each one is on. Click one to select it.")
        self.wtree.pack(fill="x", pady=8)
        b = ttk.Frame(f)
        b.pack(fill="x")
        tip(ttk.Button(b, text="Refresh", command=self._refresh_windows),
            "Re-reads the sim's windows and the monitor list.").pack(side="left")
        ttk.Label(b, text="Monitor").pack(side="left", padx=(16, 4))
        self.mon_var = tk.StringVar()
        self.mon_cb = tip(ttk.Combobox(b, textvariable=self.mon_var, state="readonly", width=34),
                          "The monitor to snap the selected window onto, with its resolution and position "
                          "on the Windows desktop.")
        self.mon_cb.pack(side="left")
        tip(ttk.Button(b, text="Fill monitor (borderless)", command=self._fill_monitor),
            "Removes the selected window's title bar and border and sizes it to exactly cover the chosen "
            "monitor.").pack(side="left", padx=6)
        n = ttk.Frame(f)
        n.pack(fill="x", pady=8)
        for field in ("x", "y", "w", "h"):
            g = ttk.Frame(n)
            g.pack(side="left", padx=10)
            ttk.Label(g, text=field.upper()).pack(side="left")
            what = {"x": "Moves the selected window left (−) or right (+)",
                    "y": "Moves the selected window up (−) or down (+)",
                    "w": "Makes the selected window narrower (−) or wider (+)",
                    "h": "Makes the selected window shorter (−) or taller (+)"}[field]
            for d in (-10, -1, 1, 10):
                tip(ttk.Button(g, text=f"{d:+d}", width=4, command=lambda fl=field, d=d: self._nudge_window(fl, d)),
                    f"{what} by {abs(d)} pixel{'s' if abs(d) > 1 else ''}.").pack(side="left")
        self.win_list = []

    def _refresh_windows(self):
        mons = win32.monitors()
        self.mons = mons
        self.mon_cb["values"] = [f"{m['name']}  {m['w']}x{m['h']} @ {m['x']},{m['y']}" for m in mons]
        if mons and not self.mon_var.get():
            self.mon_cb.current(0)
        self.wtree.delete(*self.wtree.get_children())
        found = self.tuner.sim_running()
        self.win_list = win32.process_windows(found[0]) if found else []
        for i, w in enumerate(self.win_list):
            m = win32.monitor_at(w["x"] + w["w"] // 2, w["y"] + w["h"] // 2, mons)
            self.wtree.insert("", "end", iid=str(i), values=(w["title"] or "(untitled)", w["x"], w["y"], w["w"], w["h"],
                                                              m["name"] if m else "-"))

    def _sel_window(self):
        s = self.wtree.selection()
        if not s:
            messagebox.showinfo("Window placement", "Select a sim window in the list first.")
            return None
        return self.win_list[int(s[0])]

    def _fill_monitor(self):
        w = self._sel_window()
        if not w or not self.mon_cb.get():
            return
        m = self.mons[self.mon_cb.current()]
        win32.move_window(w["hwnd"], m["x"], m["y"], m["w"], m["h"], borderless=True)
        self.root.after(300, self._refresh_windows)

    def _nudge_window(self, field, d):
        w = self._sel_window()
        if not w:
            return
        w[field] += d
        win32.move_window(w["hwnd"], w["x"], w["y"], w["w"], w["h"])
        sel = self.wtree.selection()
        self._refresh_windows()
        if sel:
            self.wtree.selection_set(sel)

    def _build_presets_tab(self):
        f = ttk.Frame(self.nb, padding=12)
        self.nb.add(f, text="Presets")
        ttk.Label(f, wraplength=760, text=(
            "Save the current offsets of every window under a name (for example per aircraft or seat position) "
            "and apply them live later. Presets can also be applied from the tablet remote.")).pack(anchor="w")
        self.preset_list = tip(tk.Listbox(f, height=10),
                               "Saved presets with the vertical / lateral / roll values of each window. "
                               "Click one, then Apply or Delete.")
        self.preset_list.pack(fill="x", pady=8)
        b = ttk.Frame(f)
        b.pack(fill="x")
        self.preset_name = tk.StringVar()
        tip(ttk.Entry(b, textvariable=self.preset_name, width=30),
            "Name for the new preset, e.g. 'Fenix - seat forward'. Using an existing name replaces it.").pack(side="left")
        tip(ttk.Button(b, text="Save current as", command=self._save_preset),
            "Saves the current values of every window under the name on the left.").pack(side="left", padx=4)
        tip(ttk.Button(b, text="Apply selected", command=self._apply_preset),
            "Sends the selected preset's values to the sim straight away.").pack(side="left", padx=(20, 4))
        tip(ttk.Button(b, text="Delete selected", command=self._delete_preset),
            "Deletes the selected preset (asks first).").pack(side="left")
        self._fill_presets()

    def _fill_presets(self):
        self.preset_list.delete(0, "end")
        for n in sorted(self.tuner.presets):
            vals = "   ".join(f"W{int(k) + 1}: {usercfg.fmt_triple(t)}" for k, t in sorted(self.tuner.presets[n].items()))
            self.preset_list.insert("end", f"{n}    —    {vals}")

    def _preset_sel(self):
        s = self.preset_list.curselection()
        return sorted(self.tuner.presets)[s[0]] if s else None

    def _save_preset(self):
        n = self.preset_name.get().strip()
        if n:
            self.tuner.save_preset(n)
            self._fill_presets()

    def _apply_preset(self):
        n = self._preset_sel()
        if n:
            self.tuner.apply_preset(n)

    def _delete_preset(self):
        n = self._preset_sel()
        if n and messagebox.askyesno("Delete preset", f"Delete preset '{n}'?"):
            self.tuner.delete_preset(n)
            self._fill_presets()

    def _build_geometry_tab(self):
        f = ttk.Frame(self.nb, padding=12)
        self.nb.add(f, text="Geometry helper")
        ttk.Label(f, wraplength=760, text=(
            "Starting values for a three-screen wrap. All distances are in millimetres, measured from your eye "
            "position in the seat. Hover over a box for how to measure it. The lateral offset that lines up best "
            "is usually close to 'side screen centre "
            "direction'; fine-tune it live from there. Set the camera zoom first (right), since the offsets that "
            "line up depend on it.")
                  ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))
        saved = self.settings.get("geometry", {})
        self.g = {k: tk.DoubleVar(value=saved.get(k, v)) for k, v in GEOMETRY_DEFAULTS.items()}
        for r, (k, lbl, unit, help_text) in enumerate(GEOMETRY_FIELDS, start=1):
            tip(ttk.Label(f, text=lbl), help_text).grid(row=r, column=0, sticky="w", pady=2)
            tip(ttk.Entry(f, textvariable=self.g[k], width=10, justify="right"), help_text).grid(row=r, column=1, sticky="w")
            ttk.Label(f, text=unit).grid(row=r, column=2, sticky="w", padx=4)
        tip(ttk.Button(f, text="Calculate", command=self._calc),
            "Works out the angles and the camera zoom below from these measurements (and remembers them)."
            ).grid(row=len(GEOMETRY_FIELDS) + 1, column=0, sticky="w", pady=8)
        outs = ttk.Frame(f)
        outs.grid(row=len(GEOMETRY_FIELDS) + 2, column=0, columnspan=4, sticky="w")
        self.g_out = ttk.Label(outs, text="", font=("Consolas", 10), justify="left")
        self.g_out.pack(side="left", anchor="n")
        zf = ttk.LabelFrame(outs, text=" Camera zoom ", padding=6)
        zf.pack(side="left", anchor="n", padx=(16, 0))
        self.z_out = tip(ttk.Label(zf, text="Press Calculate.", font=("Consolas", 10), justify="left"),
                         "The camera setting that makes the picture life-size on your centre screen at your eye "
                         "distance. One setting covers every render window.\n\n" + ZOOM_HELP)
        self.z_out.pack(anchor="w")
        a = ttk.Frame(f)
        a.grid(row=len(GEOMETRY_FIELDS) + 3, column=0, columnspan=4, sticky="w", pady=10)
        ttk.Label(a, text="Apply to  left window").pack(side="left")
        self.g_left = tip(ttk.Combobox(a, state="readonly", width=12),
                          "The render window on your left monitor. It gets the negative lateral offset.")
        self.g_left.pack(side="left", padx=4)
        ttk.Label(a, text="right window").pack(side="left")
        self.g_right = tip(ttk.Combobox(a, state="readonly", width=12),
                           "The render window on your right monitor. It gets the positive lateral offset.")
        self.g_right.pack(side="left", padx=4)
        tip(ttk.Button(a, text="Set lateral offsets", command=self._apply_geom),
            "Sends the calculated 'side screen centre direction' to both windows live (left −, right +). "
            "Vertical and roll are left alone. Fine-tune from there.").pack(side="left", padx=8)
        self.g_result = None
        self._calc(save=False)

    def _calc(self, save=True):
        try:
            r = geometry.wrap(self.g["eye"].get(), self.g["cw"].get(), self.g["sw"].get(),
                              self.g["wrap"].get(), self.g["gap"].get())
            z = geometry.zoom(self.g["eye"].get(), self.g["cw"].get(), self.g["ch"].get(), self.g["sw"].get(),
                              self.g["sh"].get(), self.g["wrap"].get(), self.g["gap"].get())
        except (ValueError, tk.TclError) as e:
            self.g_out.config(text=f"Can't calculate: {e}")
            self.z_out.config(text="")
            return
        self.z_out.config(text=zoom_text(z))
        self.g_result = r
        if save:
            self.settings["geometry"] = {k: v.get() for k, v in self.g.items()}
            self._save_settings()
            if getattr(self, "_fitted", False):
                self._fit_window()
        self.g_out.config(text=(
            f"Centre screen covers         {r.centre_fov:6.1f}°\n"
            f"Side screen centre direction {r.side_direction:6.1f}°   ← starting lateral offset (±)\n"
            f"Side screen covers           {r.side_fov:6.1f}°\n"
            f"Side screen surface angle    {r.side_plane:6.1f}°   (alternative starting value)\n"
            f"Total field of view          {r.total_fov:6.1f}°"))

    def _apply_geom(self):
        if not self.g_result:
            self._calc()
        if not self.g_result:
            return
        names = {v.name: v.idx for v in self.tuner.views}
        val = round(self.g_result.side_direction, 2)
        if self.g_left.get() in names:
            self.tuner.set_value(names[self.g_left.get()], "lateral", -val)
        if self.g_right.get() in names:
            self.tuner.set_value(names[self.g_right.get()], "lateral", val)

    # ------------------------------------------------------------------ calibration dome
    def _build_dome_tab(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Calibration dome")
        d = self.settings["dome"]

        ttk.Label(f, wraplength=880, text=(
            "A wireframe dome drawn inside the sim around your eye: lines every 5°, numbers every 10°. Every render "
            "window sees it through its own camera, so when the views are right the lines run unbroken across the "
            "seams. Use it parked, or paused in slew a few hundred feet up so the ground doesn't hide the lower lines.")
                  ).pack(anchor="w", pady=(0, 6))

        top = ttk.Frame(f)
        top.pack(fill="x")
        top.columnconfigure(0, weight=3, uniform="top")
        top.columnconfigure(1, weight=2, uniform="top")

        # step 1: package
        p = ttk.LabelFrame(top, text="1. Install the package (then restart the sim)", padding=(8, 4, 8, 6))
        p.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        r1 = ttk.Frame(p)
        r1.pack(fill="x")
        ttk.Label(r1, text="Community").pack(side="left")
        self.dm_comm = tk.StringVar(value=d.get("community") or self._guess_community() or "")
        tip(ttk.Entry(r1, textvariable=self.dm_comm, width=30),
            "Your MSFS Community folder. Found automatically from InstalledPackagesPath in UserCfg.opt; "
            "change it if your add-ons live somewhere else.").pack(side="left", padx=6, fill="x", expand=True)
        tip(ttk.Button(r1, text="Browse...", command=self._dome_browse_comm),
            "Pick the Community folder by hand.").pack(side="left")
        r2 = ttk.Frame(p)
        r2.pack(fill="x", pady=(4, 0))
        ttk.Label(r2, text="Radius").pack(side="left")
        self.dm_radius = tk.DoubleVar(value=float(d.get("radius", dome.DEFAULT_RADIUS)))
        tip(ttk.Spinbox(r2, from_=30, to=1000, increment=10, textvariable=self.dm_radius, width=6),
            "Distance from your eye to the dome in metres. Bigger = small eye-position errors matter less, but "
            "buildings, terrain and clouds closer than this hide parts of it. 120 m suits a parked aircraft; "
            "use 300-500 m in the air.").pack(side="left", padx=4)
        ttk.Label(r2, text="m").pack(side="left")
        tip(ttk.Button(r2, text="Build log", command=self._open_build_log),
            "Shows the output of the last package build.").pack(side="right")
        self.dm_install_btn = tip(ttk.Button(r2, text="Install / update package", command=self._dome_install),
                                  "Builds the 'mvt-calibration-dome' package with the MSFS SDK's package tool and "
                                  "installs it into the Community folder (replacing an older copy). Waits for the sim "
                                  "to close first. The sim only loads new packages at start-up, so restart it "
                                  "afterwards.")
        self.dm_install_btn.pack(side="right", padx=6)
        self.dm_pkg = ttk.Label(p, foreground="#555", wraplength=500, justify="left")
        self.dm_pkg.pack(anchor="w", pady=(4, 0))

        # step 2: connection
        c = ttk.LabelFrame(top, text="2. Connection to the sim", padding=(8, 4, 8, 6))
        c.grid(row=0, column=1, sticky="nsew")
        self.dm_conn = ttk.Label(c, wraplength=330, justify="left")
        self.dm_conn.pack(anchor="w")
        bb = ttk.Frame(c)
        bb.pack(anchor="w", pady=(4, 0))
        tip(ttk.Button(bb, text="Open log", command=self._open_dome_log),
            "Opens dome.log: every step of talking to the sim (connection, camera position, create requests and "
            "any errors the sim reports). Send it over if the dome doesn't appear.").pack(side="left", padx=(0, 6))
        tip(ttk.Button(bb, text="Find SimConnect.dll...", command=self._dome_pick_dll),
            "The tool uses the SimConnect.dll already on your PC (MSFS 2024 SDK, MobiFlight, ...). Pick one by "
            "hand if it wasn't found, or to use the MSFS 2024 SDK copy, which adds exact camera placement. "
            "Takes effect after restarting the tool.").pack(side="left")

        # step 3: show and adjust
        s3 = ttk.LabelFrame(f, text="3. Show and adjust", padding=(8, 4, 8, 6))
        s3.pack(fill="x", pady=(6, 0))
        r = ttk.Frame(s3)
        r.pack(fill="x")
        self.dm_btn = tip(ttk.Button(r, text="Show dome", command=self.tuner.request_dome_toggle),
                          "Shows or hides the dome in the sim (Ctrl+Alt+Num1, or the tablet remote). It's placed "
                          "at your eye position at that moment.")
        self.dm_btn.pack(side="left")
        tip(ttk.Button(r, text="Test marker", command=lambda: self.dome_ctl.command("marker")),
            "Places a solid magenta 4 m cube 30 m straight ahead. If you can see it, the package loads and draws; "
            "if not, the sim isn't drawing our models at all. Remove it with Hide dome.").pack(side="left", padx=(8, 0))
        tip(ttk.Button(r, text="Preview from outside", command=lambda: self.dome_ctl.command("preview")),
            "Places the whole dome three radii straight ahead so you see it from the outside, like a big "
            "wireframe ball. Tells apart 'the dome doesn't draw' from 'it draws but isn't around me'.").pack(side="left", padx=4)
        self.dm_state = ttk.Label(r, foreground="#555")
        self.dm_state.pack(side="left", padx=10)

        self.dm_source = tk.StringVar(value=d.get("source", "camera"))
        self.dm_orient = tk.StringVar(value=d.get("orientation", "aircraft"))
        self.dm_mirror = tk.BooleanVar(value=bool(d.get("mirrored")))
        self.dm_follow = tk.BooleanVar(value=bool(d.get("follow", True)))
        g = ttk.Frame(s3)
        g.pack(fill="x", pady=(6, 0))
        ttk.Label(g, text="Centre on").grid(row=0, column=0, sticky="w")
        tip(ttk.Radiobutton(g, text="Cockpit camera (exact, MSFS 2024)", value="camera", variable=self.dm_source,
                            command=self._dome_opts), "Asks the sim where the cockpit camera is and centres the dome "
            "there. Needs the MSFS 2024 SimConnect.dll. Falls back to the aircraft position if unavailable."
            ).grid(row=0, column=1, sticky="w")
        tip(ttk.Radiobutton(g, text="Aircraft position + offsets", value="aircraft", variable=self.dm_source,
                            command=self._dome_opts), "Centres the dome on the aircraft's reference point moved by "
            "the offsets below. Use the offsets to bring it to your eye position.").grid(row=0, column=2, sticky="w")
        ttk.Label(g, text="Orientation").grid(row=1, column=0, sticky="w")
        tip(ttk.Radiobutton(g, text="Follow aircraft attitude", value="aircraft", variable=self.dm_orient,
                            command=self._dome_opts), "The 0°/0° point is straight ahead along the aircraft's nose, "
            "tilted with the aircraft. Matches how the cockpit views are aimed.").grid(row=1, column=1, sticky="w")
        tip(ttk.Radiobutton(g, text="Level with the horizon", value="level", variable=self.dm_orient,
                            command=self._dome_opts), "The pitch-0 ring lies on the true horizon; only the heading "
            "follows the aircraft.").grid(row=1, column=2, sticky="w")
        tip(ttk.Checkbutton(g, text="Keep following the aircraft", variable=self.dm_follow, command=self._dome_opts),
            "Re-centres the dome every second if the aircraft or camera moved (e.g. while slewing).").grid(
            row=2, column=1, sticky="w")
        tip(ttk.Checkbutton(g, text="Mirrored (numbers read backwards / negatives on the right)",
                            variable=self.dm_mirror, command=lambda: self._dome_opts(respawn=True)),
            "Swaps to the mirrored dome. Tick this only if the numbers in the sim read backwards or the negative "
            "numbers appear on your right.").grid(row=2, column=2, sticky="w")

        o = ttk.Frame(s3)
        o.pack(fill="x", pady=(6, 0))
        tip(ttk.Label(o, text="Fine position"), "Moves the dome centre in metres, relative to the aircraft. "
            "Use it if the 0/0 crossing isn't on the centre screen's centre mark.").pack(side="left")
        self.dm_step = tk.StringVar(value="0.25")
        tip(ttk.Combobox(o, textvariable=self.dm_step, state="readonly", width=5, values=["0.05", "0.25", "1", "5"]),
            "How far each − / + press moves the dome centre, in metres.").pack(side="left", padx=(4, 10))
        self.dm_off_lbl = {}
        for k, lbl, h in (("forward", "Fwd", "Moves the dome centre forward (+) or back (−) along the aircraft."),
                          ("right", "Right", "Moves the dome centre right (+) or left (−)."),
                          ("up", "Up", "Moves the dome centre up (+) or down (−).")):
            tip(ttk.Label(o, text=lbl), h).pack(side="left", padx=(8, 2))
            tip(ttk.Button(o, text="−", width=2, command=lambda k=k: self._dome_nudge(k, -1)), h).pack(side="left")
            v = ttk.Label(o, width=8, anchor="center")
            v.pack(side="left")
            self.dm_off_lbl[k] = v
            tip(ttk.Button(o, text="+", width=2, command=lambda k=k: self._dome_nudge(k, 1)), h).pack(side="left")
        tip(ttk.Button(o, text="Reset", command=self._dome_reset),
            "Sets all three offsets for the current 'Centre on' mode back to 0.").pack(side="left", padx=(12, 0))

        tip(ttk.Label(f, wraplength=880, foreground="#444", text=(
            "How to use it: show the dome and the alignment lines. On the centre screen the 0/0 crossing should sit on "
            "the centre mark (fine position fixes it). At each seam, a step sideways means that view's lateral is "
            "off, a step up/down its vertical, tilted lines its roll.")),
            "Adjust the side views on the Views tab or with the hotkeys while looking at the seams.").pack(anchor="w", pady=(8, 0))

    def _start_dome(self):
        self.dome_ctl = DomeController(self.settings["dome"], on_change=lambda: setattr(self, "dome_dirty", True))
        self.dome_ctl.start()

    def _open_build_log(self):
        if os.path.isfile(self.dome_build_log) and hasattr(os, "startfile"):
            os.startfile(self.dome_build_log)
        else:
            messagebox.showinfo("Calibration dome", f"No build log yet. It will be written to:\n{self.dome_build_log}")

    def _open_dome_log(self):
        if os.path.isfile(self.dome_log) and hasattr(os, "startfile"):
            os.startfile(self.dome_log)
        else:
            messagebox.showinfo("Calibration dome", f"No log yet. It will be written to:\n{self.dome_log}")

    def _guess_community(self):
        try:
            return dome.community_from_usercfg(usercfg.read_text(self.tuner.cfg_path)) if self.tuner.cfg_path else None
        except OSError:
            return None

    def _dome_browse_comm(self):
        p = filedialog.askdirectory(title="Choose your MSFS Community folder")
        if p:
            self.dm_comm.set(p)

    def _dome_install(self):
        comm = self.dm_comm.get().strip() or self._guess_community()
        if not comm or not os.path.isdir(comm):
            messagebox.showwarning("Calibration dome", "Choose your Community folder first.")
            return
        radius = max(30.0, min(1000.0, float(self.dm_radius.get())))
        self.settings["dome"]["community"] = comm
        self.settings["dome"]["radius"] = radius
        self._save_settings()
        tool = dome_build.find_package_tool([self.dome_ctl.dll_path, self.settings["dome"].get("simconnect_dll")])
        if not tool:
            try:
                info = dome.build_package(os.path.join(comm, dome.PACKAGE_NAME), radius)
            except OSError as e:
                messagebox.showerror("Calibration dome", f"Couldn't write the package: {e}")
                return
            self.dm_pkg.config(text=f"Installed an uncompiled package ({info}). The sim creates these objects but "
                                    "doesn't draw them: install the MSFS 2024 SDK so the tool can compile it.")
            return
        if getattr(self, "dm_building", False):
            return
        self.dm_building = True
        self.dm_pkg.config(text="Compiling with the MSFS SDK package tool - this can take a few minutes…")
        self.dm_install_btn.state(["disabled"])

        def work():
            build_dir = os.path.join(self.tuner.ddir, "dome-build")
            try:
                # the package tool starts its own background copy of MSFS: the sim must be fully closed
                waited, gone_at = 0, None
                while waited < 600:
                    if self.tuner.sim_running():
                        gone_at = None
                        self.dm_build_progress = ("Waiting for the sim to close completely before building "
                                                  f"({waited} s)… The package tool needs to start its own copy.")
                    elif gone_at is None:
                        gone_at = waited
                    elif waited - gone_at >= 5:
                        break
                    time.sleep(1)
                    waited += 1
                else:
                    self.dm_build_result = (False, "The sim was still running after 10 minutes - close it and "
                                                   "press Install / update package again.")
                    return
                self.dm_build_progress = "Compiling with the MSFS SDK package tool - this can take a few minutes…"
                project = dome_build.build_sources(build_dir, radius)
                ok, out_pkg, log = dome_build.compile_package(
                    tool, project, sim_running=self.tuner.sim_running,
                    progress=lambda m: setattr(self, "dm_build_progress", m))
                with open(self.dome_build_log, "w", encoding="utf-8") as f:
                    f.write(f"tool: {tool}\nproject: {project}\n\n{log}")
                if ok:
                    dest, n = dome_build.install_compiled(out_pkg, comm)
                    msg = (True, f"Compiled and installed ({n} files in {dest}). Restart the sim so it loads the "
                                 "new package, then try Test marker.")
                else:
                    msg = (False, "The SDK package tool reported a problem - press 'Open build log'. If the sim is "
                                  "running, close it and try again.")
            except Exception as e:  # report anything, keep the GUI alive
                msg = (False, f"Build failed: {type(e).__name__}: {e}")
            self.dm_build_result = msg
        threading.Thread(target=work, daemon=True).start()

    def _dome_pick_dll(self):
        p = filedialog.askopenfilename(title="Find SimConnect.dll", filetypes=[("SimConnect.dll", "SimConnect.dll")])
        if p:
            self.settings["dome"]["simconnect_dll"] = p
            self._save_settings()
            messagebox.showinfo("Calibration dome", "Saved. Restart MSFS View Tuner to use this SimConnect.dll.")

    def _dome_opts(self, respawn=False):
        d = self.settings["dome"]
        d["source"], d["orientation"] = self.dm_source.get(), self.dm_orient.get()
        d["mirrored"], d["follow"] = self.dm_mirror.get(), self.dm_follow.get()
        self._save_settings()
        self.dome_ctl.command("replace", respawn)
        self._refresh_dome()

    def _dome_offsets(self):
        key = "offsets_camera" if self.settings["dome"].get("source") == "camera" and self.dome_ctl.camera_api \
            else "offsets_aircraft"
        return self.settings["dome"].setdefault(key, {"forward": 0.0, "right": 0.0, "up": 0.0})

    def _dome_nudge(self, k, sign):
        o = self._dome_offsets()
        o[k] = round(o[k] + sign * float(self.dm_step.get()), 3)
        self._save_settings()
        self.dome_ctl.command("replace", False)
        self._refresh_dome()

    def _dome_reset(self):
        o = self._dome_offsets()
        o.update(forward=0.0, right=0.0, up=0.0)
        self._save_settings()
        self.dome_ctl.command("replace", False)
        self._refresh_dome()

    def _refresh_dome(self):
        c = self.dome_ctl
        if not self.dm_comm.get().strip():
            self.dm_comm.set(self._guess_community() or "")
        comm = self.dm_comm.get().strip()
        if not self.dm_pkg.cget("text").startswith(("Installed", "Compil", "The SDK", "Build failed")):
            self.dm_pkg.config(text="Package installed in this Community folder." if dome.is_installed(comm)
                               else "Package not installed yet.")
        lines = [f"Status: {c.status}",
                 f"SimConnect.dll: {c.dll_path or 'not found'}",
                 "Exact camera placement: " + ("available" if c.camera_api else
                                               "not available (older SimConnect.dll) - aircraft position + offsets")]
        if c.fov is not None:
            lines.append(f"Cockpit camera field of view: {c.fov:.1f}°")
        self.dm_conn.config(text="\n".join(lines))
        self.dm_btn.config(text="Hide dome" if c.visible else "Show dome")
        if c.visible and c.test_obj is not None:
            state = "Test object placed - see the status line"
        elif c.visible:
            state = "Visible - centred on the " + c.source
        elif c.pending_since is not None:
            state = "Asking the sim to create the dome…"
        else:
            state = "Hidden"
        self.dm_state.config(text=state)
        for k, v in self._dome_offsets().items():
            if k in self.dm_off_lbl:
                self.dm_off_lbl[k].config(text=f"{v:+.2f} m")
        self.tuner.dome_visible = c.visible

    def _build_hotkey_tab(self):
        f = ttk.Frame(self.nb, padding=12)
        self.nb.add(f, text="Hotkeys and remote")
        self.hk_frame = f

    def _fill_hotkey_tab(self):
        outer = self.hk_frame
        for w in outer.winfo_children():
            w.destroy()
        outer.columnconfigure(0, weight=1, uniform="hk")
        outer.columnconfigure(1, weight=1, uniform="hk")
        f = ttk.Frame(outer)
        f.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        rcol = ttk.Frame(outer)
        rcol.grid(row=0, column=1, sticky="nsew")
        ttk.Label(f, text="Global hotkeys", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(f, wraplength=420, text=(
            "Work while the sim has focus (keep NumLock on); holding a key repeats. They act on the selected "
            "window. A StreamDeck, MobiFlight or button box that sends keystrokes can trigger them too. Change "
            "them in settings.json, then restart the tool.")).pack(anchor="w")
        t = tip(ttk.Treeview(f, columns=("key", "action"), show="headings", height=len(self.settings["hotkeys"])),
                "Hotkeys currently active. A ⚠ means Windows wouldn't give that key to this tool, usually "
                "because another program already uses it - pick a different key in settings.json.")
        t.heading("key", text="Key")
        t.heading("action", text="Action")
        t.column("key", width=120, stretch=False)
        t.column("action", width=300)
        failed = {a: why for a, _, why in self.hotkeys.failed}
        for action, key in self.settings["hotkeys"].items():
            desc = HOTKEY_HELP.get(action, action)
            if action in failed:
                desc += f"   ⚠ {failed[action]}"
            t.insert("", "end", values=(key, desc))
        t.pack(fill="x", pady=6)
        tip(ttk.Button(f, text="Open settings folder", command=lambda: os.startfile(self.tuner.ddir)
                       if hasattr(os, "startfile") else None),
            "Opens the folder with settings.json (hotkeys, remote, overlay, update options) and your presets.").pack(anchor="w")

        f = rcol
        ttk.Label(f, text="Tablet / phone remote", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        r = self.settings["remote"]
        self.rem_on = tk.BooleanVar(value=r["enabled"])
        self.rem_lan = tk.BooleanVar(value=r["lan"])
        tip(ttk.Checkbutton(f, text="Enable web remote", variable=self.rem_on, command=self._remote_changed),
            "Runs a small web page with big buttons for adjusting the views. Off = nothing is served.").pack(anchor="w")
        tip(ttk.Checkbutton(f, text="Allow phones/tablets on my network\n(Windows may ask to allow it through the firewall)",
                            variable=self.rem_lan, command=self._remote_changed),
            "Off: only this PC can open the remote. On: any device on your home network can, using the "
            "address shown below. There is no password, so only turn this on for a network you trust.").pack(anchor="w")
        self.rem_lbl = ttk.Label(f, text="", foreground="#1a5fb4", font=("Segoe UI", 10), wraplength=420,
                                 justify="left")
        self.rem_lbl.pack(anchor="w", pady=6)

        ttk.Separator(f).pack(fill="x", pady=12)
        ttk.Label(f, text=f"Updates  (this is version {__version__})", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        u = ttk.Frame(f)
        u.pack(anchor="w", pady=4)
        ttk.Label(u, text="New releases:").pack(side="left")
        mode = "off" if self.settings["update"].get("mode") == "off" else "auto"
        self.upd_mode = tk.StringVar(value={"auto": "Check at start-up, install and restart",
                                            "off": "Don't check automatically"}[mode])
        cb = tip(ttk.Combobox(u, textvariable=self.upd_mode, state="readonly", width=32,
                              values=["Check at start-up, install and restart", "Don't check automatically"]),
                 "Whether to look for a newer release a few seconds after start-up. Whenever a check finds one "
                 "(automatic or 'Check now'), it is installed and the tool restarts by itself. Your settings, "
                 "presets and the sim's live view values are kept.")
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", self._upd_mode_changed)
        tip(ttk.Button(u, text="Check now", command=lambda: self.check_updates(manual=True)),
            "Asks GitHub for the latest release now. If there's a newer one it is installed and the tool "
            "restarts by itself.").pack(side="left")
        self.upd_status = ttk.Label(f, text="", foreground="#555")
        self.upd_status.pack(anchor="w")

    def _remote_changed(self):
        self.settings["remote"]["enabled"] = self.rem_on.get()
        self.settings["remote"]["lan"] = self.rem_lan.get()
        self._save_settings()
        self._restart_remote()

    def _restart_remote(self):
        if self.remote:
            self.remote.stop()
            self.remote = None
        r = self.settings["remote"]
        if r["enabled"]:
            self.remote = RemoteServer(self.tuner, "0.0.0.0" if r["lan"] else "127.0.0.1", int(r["port"]))
            if not self.remote.start():
                self.rem_lbl.config(text=f"Remote failed to start: {self.remote.error}")
                return
            self.rem_lbl.config(text="Open on the tablet:\n" + "\n".join(self.remote.urls()))
        else:
            self.rem_lbl.config(text="Remote off")

    def _save_settings(self):
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, indent=2)

    # ------------------------------------------------------------------ updates
    def _upd_mode_changed(self, _e=None):
        self.settings["update"]["mode"] = {"Check at start-up, install and restart": "auto",
                                           "Don't check automatically": "off"}[self.upd_mode.get()]
        self._save_settings()

    def _updater(self):
        u = self.settings["update"]
        return updater.Updater(repo=u.get("repo") or updater.REPO, token=u.get("token"))

    def check_updates(self, manual=False):
        def run():
            try:
                rel = self._updater().check()
            except updater.UpdateError as e:
                self.update_msg = ("status", f"Update check failed: {e}")
                return
            if not rel:
                self.update_msg = ("status", f"Up to date ({__version__}).")
                return
            # any check that finds a newer release installs it and restarts straight away
            self.update_msg = ("status", f"Installing {rel['tag']}…")
            self._do_install(rel)
        threading.Thread(target=run, daemon=True).start()

    def install_update(self):
        if self.upd_rel:
            rel = self.upd_rel
            self.upd_btn.state(["disabled"])
            threading.Thread(target=self._do_install, args=(rel,), daemon=True).start()

    def _do_install(self, rel):
        try:
            msg = self._updater().install(rel, progress=lambda m: setattr(self, "update_msg", ("status", m + "…")))
        except (updater.UpdateError, OSError) as e:
            self.update_msg = ("status", f"Update failed: {e}")
            return
        self.update_msg = ("restart", msg)

    def _handle_update_msg(self):
        kind, val = self.update_msg
        self.update_msg = None
        if kind == "available":
            self.upd_rel = val
            self.upd_lbl.config(text=f"Version {val['tag']} is available (you have {__version__}).")
            self.upd_btn.state(["!disabled"])
            self.upd_bar.pack(fill="x", pady=(0, 6), before=self.top_bar)
            self.upd_status.config(text=f"{val['tag']} available")
        elif kind == "status":
            self.upd_status.config(text=val)
            if self.upd_bar.winfo_ismapped():
                self.upd_lbl.config(text=val)
        elif kind == "restart":
            self.upd_status.config(text=val + " - restarting")
            self.tuner.status = val + " - restarting…"
            self.tuner._bump()
            self.root.after(800, self._restart)

    def _restart(self):
        self.on_close()
        updater.restart()
        # make sure this old copy is really gone so it can't keep the old exe locked
        import logging
        logging.shutdown()
        os._exit(0)

    # ------------------------------------------------------------------ actions
    def _elevate(self):
        if win32.relaunch_as_admin():
            self.on_close()

    def attach(self, deep=False):
        if self.tuner.busy:
            return
        if deep and not messagebox.askyesno("Deep scan", "Deep scan reads all of the sim's memory and can take "
                                                         "a minute or more while the sim keeps running. Continue?"):
            return
        threading.Thread(target=self.tuner.attach, kwargs={"deep": deep}, daemon=True).start()

    def reload_cfg(self):
        self.tuner.load_cfg(self.tuner.cfg_path)
        self.attach()

    def open_cfg(self):
        p = filedialog.askopenfilename(title="Open UserCfg.opt", filetypes=[("UserCfg.opt", "UserCfg.opt"), ("All", "*.*")])
        if p:
            self.tuner.load_cfg(p)
            self.attach()

    def save_cfg(self):
        try:
            backup = self.tuner.save_to_cfg()
            messagebox.showinfo("Saved", f"UserCfg.opt updated.\nBackup: {backup}")
        except Exception as e:
            messagebox.showwarning("Not saved", str(e))

    def on_hotkey(self, action):
        t = self.tuner
        if action.endswith("+") or action.endswith("-"):
            axis, sign = action[:-1], (1 if action.endswith("+") else -1)
            if axis in AXES:
                t.nudge(axis, sign)
                return
        {"next_window": lambda: t.select(delta=1), "step_up": lambda: t.change_step(1),
         "step_down": lambda: t.change_step(-1), "toggle_overlay": t.request_overlay_toggle,
         "mirror": t.mirror, "revert": t.revert,
         "toggle_dome": t.request_dome_toggle}.get(action, lambda: None)()

    # ------------------------------------------------------------------ periodic refresh
    def _tick(self):
        t = self.tuner
        now = time.monotonic()
        try:
            if now - self.last_alive_check > 2:
                self.last_alive_check = now
                t.check_alive()
                self._refresh_main_card()
                if not self.win_list and now - self.last_win_refresh > 5:
                    self.last_win_refresh = now
                    self._refresh_windows()
                if (self.settings.get("auto_attach", True) and not t.busy and now - self.last_auto_attach > 10
                        and t.views and not any(v.linked for v in t.views) and t.sim_running()):
                    self.last_auto_attach = now
                    self.attach()
            if now - self.last_session_save > 5:
                self.last_session_save = now
                t.persist_session()

            if t.version != self.seen_version:
                self.seen_version = t.version
                self._sync()

            if t.overlay_requests != self.seen_overlay_req:
                self.seen_overlay_req = t.overlay_requests
                self.overlay.toggle()

            if self.update_msg:
                self._handle_update_msg()

            if t.dome_requests != self.seen_dome_req:
                self.seen_dome_req = t.dome_requests
                self.dome_ctl.toggle()
                self.dome_dirty = True
            self.dome_ctl.check_pending()
            if self.dm_build_progress:
                self.dm_pkg.config(text=self.dm_build_progress)
                self.dm_build_progress = None
            if self.dm_build_result:
                ok, text = self.dm_build_result
                self.dm_build_result = None
                self.dm_building = False
                self.dm_install_btn.state(["!disabled"])
                self.dm_pkg.config(text=text)
                if not ok:
                    messagebox.showwarning("Calibration dome", text)
            if not self.dome_ctl.is_alive() and self.dome_ctl.status != "SimConnect needs Windows" \
                    and not self.dome_ctl.status.startswith("SimConnect.dll not found"):
                old = self.dome_ctl.status
                self._start_dome()
                self.dome_ctl.status = f"Restarted the dome connection after: {old}"
            if self.dome_dirty:
                self.dome_dirty = False
                self._refresh_dome()

            ev = t.event
            if ev and ev[1] != self.last_event_t and self.settings.get("osd", True):
                self.last_event_t = ev[1]
                v = t.view(ev[2])
                x, y = (v.cfg.posx, v.cfg.posy) if v else (0, 0)
                m = win32.monitor_at(x + 10, y + 10) or (win32.monitors() or [{"x": 0, "y": 0, "w": 800}])[0]
                self.osd.show(ev[0], m["x"] + 60, m["y"] + 60)
            self.osd.tick()
        except Exception as e:  # never let the refresh loop die
            self.status_lbl.config(text=f"UI error: {e}")
        self.root.after(60, self._tick)

    def _sync(self):
        t = self.tuner
        sig = (tuple(v.idx for v in t.views), tuple(v.idx for v in t.hidden))
        if sig != self.views_sig:
            self.views_sig = sig
            self._build_views()
            self.root.after(80, self._fit_window)
            names = [v.name for v in t.views]
            self.g_left["values"] = names
            self.g_right["values"] = names
            left = [v.name for v in t.views if v.values[1] < 0]
            right = [v.name for v in t.views if v.values[1] > 0]
            if left:
                self.g_left.set(left[0])
            if right:
                self.g_right.set(right[0])
        focus = self.root.focus_get()
        for v in t.views:
            for a in AXES:
                row = self.rows.get((v.idx, a))
                if not row:
                    continue
                dv, sv, ent = row
                val = v.values[AXES.index(a)]
                if abs(dv.get() - val) > 1e-6:
                    dv.set(val)
                if focus is not ent:
                    sv.set(f"{val:.3f}")
            h = self.headers.get(v.idx)
            if h:
                mon = self._monitor_text(v.cfg.posx, v.cfg.posy, 0, 0, self.mons or win32.monitors())
                mon = (f"{mon.split('  (')[0]} ({mon.split('  (')[1].split(',')[0].rstrip(')')})"
                       if "  (" in mon else f"{v.cfg.monitor} (per UserCfg.opt)")
                h.config(text=f"monitor {mon}  •  "
                              f"at {v.cfg.posx},{v.cfg.posy}  •  "
                              f"{v.cfg.resolution}  •  " + ("LIVE" if v.linked else "not linked")
                              + ("" if v.cfg.active else "  •  inactive"),
                         foreground="#1e7b34" if v.linked else "#a33")
        sel = t.selected_idx()
        self.sel_var.set(-1 if sel is None else sel)
        self.step_var.set(str(t.step))
        self.status_lbl.config(text=t.status)
        self.cfg_lbl.config(text=f"Config: {t.cfg_path or '-'}")
        frac, label = t.progress
        self.prog["value"] = frac
        if t.busy and label:
            self.status_lbl.config(text=f"{label}… {frac * 100:.0f}%")

    def on_close(self):
        try:
            self.dome_ctl.stop()
            self.dome_ctl.join(timeout=1.5)
            self.tuner.persist_session()
            self.hotkeys.stop()
            if self.remote:
                self.remote.stop()
            self.overlay.hide()
        finally:
            self.root.destroy()


ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def set_icon(root):
    """Window and taskbar icon (also used by every dialog and tooltip window)."""
    ico, png = os.path.join(ASSETS, "icon.ico"), os.path.join(ASSETS, "icon.png")
    try:
        if win32.IS_WINDOWS and os.path.isfile(ico):
            root.iconbitmap(default=ico)
        elif os.path.isfile(png):
            img = tk.PhotoImage(file=png)
            root.iconphoto(True, img)
            root._icon_ref = img
    except tk.TclError:
        pass


def main():
    import sys
    if "--selftest" in sys.argv:  # used by the release workflow, see updater.selftest
        i = sys.argv.index("--selftest")
        updater.selftest(sys.argv[i + 1], sys.argv[i + 2])
        return
    if "--after-update" in sys.argv:
        time.sleep(2)  # let the old copy release its hotkeys and remote port
    win32.set_dpi_aware()
    win32.set_app_id("MGBDave.MSFSViewTuner")  # taskbar uses our icon, not Python's
    root = tk.Tk()
    set_icon(root)
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
