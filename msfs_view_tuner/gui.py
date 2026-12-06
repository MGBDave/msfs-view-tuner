"""Desktop window: live sliders, on-screen display, alignment lines, window placement, presets."""
from __future__ import annotations

import json
import os
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, geometry, updater, usercfg, win32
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
        "mirror": "ctrl+alt+num*",
        "revert": "ctrl+alt+num.",
    },
    "remote": {"enabled": True, "lan": False, "port": 8765},
    "overlay": {"lines": "50", "color": "#00ff66", "width": 2, "centre_mark": True, "edge_marks": True},
    "osd": True,
    "update": {"mode": "auto", "token": "", "repo": updater.REPO},
    "auto_attach": True,
}

HOTKEY_HELP = {
    "lateral-": "Turn selected view left", "lateral+": "Turn selected view right",
    "vertical+": "Tilt view up", "vertical-": "Tilt view down",
    "roll-": "Roll view anticlockwise", "roll+": "Roll view clockwise",
    "next_window": "Select next render window", "step_up": "Bigger step", "step_down": "Smaller step",
    "toggle_overlay": "Alignment lines on / off", "mirror": "Copy to opposite-side window (mirrored)",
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
        root.geometry("980x760")
        root.minsize(820, 560)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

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
            ttk.Button(bar, text="Restart as administrator", command=self._elevate).pack(side="right", padx=4, pady=2)

        self.upd_bar = tk.Frame(top, bg="#d7ecff")
        self.upd_lbl = tk.Label(self.upd_bar, bg="#d7ecff", text="")
        self.upd_lbl.pack(side="left", padx=6, pady=4)
        self.upd_btn = ttk.Button(self.upd_bar, text="Install and restart", command=self.install_update)
        self.upd_btn.pack(side="right", padx=4, pady=2)
        self.upd_rel = None

        bar = ttk.Frame(top)
        bar.pack(fill="x")
        self.top_bar = bar
        ttk.Button(bar, text="Attach / Rescan", command=self.attach).pack(side="left")
        ttk.Button(bar, text="Deep scan", command=lambda: self.attach(deep=True)).pack(side="left", padx=4)
        ttk.Button(bar, text="Reload UserCfg", command=self.reload_cfg).pack(side="left")
        ttk.Button(bar, text="Open UserCfg...", command=self.open_cfg).pack(side="left", padx=4)
        ttk.Button(bar, text="Save to UserCfg.opt", command=self.save_cfg).pack(side="left")
        ttk.Label(bar, text="Step°").pack(side="left", padx=(16, 4))
        cb = ttk.Combobox(bar, width=6, state="readonly", textvariable=self.step_var, values=[str(s) for s in STEPS])
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.tuner.set_step(float(self.step_var.get())))
        self.overlay_btn = ttk.Button(bar, text="Alignment lines", command=self.tuner.request_overlay_toggle)
        self.overlay_btn.pack(side="right")

        self.cfg_lbl = ttk.Label(top, foreground="#666")
        self.cfg_lbl.pack(fill="x", pady=(4, 0))

        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=8, pady=8)

        # Views tab (scrollable)
        outer = ttk.Frame(self.nb)
        self.nb.add(outer, text="Views")
        canvas = tk.Canvas(outer, highlightthickness=0)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        self.views_frame = ttk.Frame(canvas)
        self.views_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=self.views_frame, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        self._build_overlay_tab()
        self._build_windows_tab()
        self._build_presets_tab()
        self._build_geometry_tab()
        self._build_hotkey_tab()

        st = ttk.Frame(self.root, padding=(8, 0, 8, 6))
        st.pack(fill="x")
        self.status_lbl = ttk.Label(st, text="")
        self.status_lbl.pack(side="left", fill="x", expand=True)
        self.prog = ttk.Progressbar(st, length=200, mode="determinate", maximum=1.0)
        self.prog.pack(side="right")

    def _build_views(self):
        for w in self.views_frame.winfo_children():
            w.destroy()
        self.rows.clear()
        self.headers = {}
        if not self.tuner.views:
            ttk.Label(self.views_frame, padding=20, wraplength=700, text=(
                "No extra render windows found in UserCfg.opt.\n\nIn the sim, add your side views under "
                "Options → General → Advanced Options → Multi Window (Add new render window), put each one "
                "on its monitor, open and close that panel once so the sim saves them, then press "
                "'Reload UserCfg' here.")).pack(anchor="w")
            return
        for v in self.tuner.views:
            lf = ttk.LabelFrame(self.views_frame, padding=8)
            lf.pack(fill="x", padx=6, pady=6)
            head = ttk.Frame(lf)
            head.pack(fill="x")
            ttk.Radiobutton(head, text=v.name, value=v.idx, variable=self.sel_var,
                            command=lambda i=v.idx: self.tuner.select(idx=i)).pack(side="left")
            info = ttk.Label(head, foreground="#666")
            info.pack(side="left", padx=10)
            self.headers[v.idx] = info
            for a in AXES:
                lo, hi = LIMITS[a]
                row = ttk.Frame(lf)
                row.pack(fill="x", pady=2)
                ttk.Label(row, text=AXIS_LABEL[a], width=16).pack(side="left")
                dv = tk.DoubleVar(value=v.values[AXES.index(a)])
                sv = tk.StringVar(value=f"{v.values[AXES.index(a)]:.3f}")
                for txt, d, m in (("−−", -1, 10), ("−", -1, 1)):
                    ttk.Button(row, text=txt, width=3,
                               command=lambda i=v.idx, ax=a, d=d, m=m: self.tuner.nudge(ax, d, idx=i, mult=m)
                               ).pack(side="left")
                sc = ttk.Scale(row, from_=lo, to=hi, variable=dv,
                               command=lambda val, i=v.idx, ax=a: self.tuner.set_value(i, ax, float(val)))
                sc.pack(side="left", fill="x", expand=True, padx=6)
                for txt, d, m in (("+", 1, 1), ("++", 1, 10)):
                    ttk.Button(row, text=txt, width=3,
                               command=lambda i=v.idx, ax=a, d=d, m=m: self.tuner.nudge(ax, d, idx=i, mult=m)
                               ).pack(side="left")
                ent = ttk.Entry(row, textvariable=sv, width=10, justify="right")
                ent.pack(side="left", padx=(8, 0))
                ent.bind("<Return>", lambda e, i=v.idx, ax=a, s=sv: self._entry_set(i, ax, s))
                ent.bind("<FocusOut>", lambda e, i=v.idx, ax=a, s=sv: self._entry_set(i, ax, s))
                ttk.Label(row, text="°").pack(side="left")
                self.rows[(v.idx, a)] = (dv, sv, ent)
            tools = ttk.Frame(lf)
            tools.pack(fill="x", pady=(4, 0))
            ttk.Button(tools, text="Revert", command=lambda i=v.idx: self.tuner.revert(i)).pack(side="left")
            ttk.Button(tools, text="Zero roll",
                       command=lambda i=v.idx: self.tuner.set_value(i, "roll", 0.0)).pack(side="left", padx=4)
            ttk.Button(tools, text="Mirror to other side", command=lambda i=v.idx: self.tuner.mirror(i)).pack(side="left")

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
        rows = [("Horizontal lines at (% of screen height, comma separated)", ttk.Entry(f, textvariable=self.ov_lines, width=24)),
                ("Colour", ttk.Entry(f, textvariable=self.ov_color, width=12)),
                ("Line width (px)", ttk.Spinbox(f, from_=1, to=10, textvariable=self.ov_width, width=6))]
        for r, (lbl, w) in enumerate(rows, start=1):
            ttk.Label(f, text=lbl).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w")
        ttk.Checkbutton(f, text="Centre mark on each monitor", variable=self.ov_centre).grid(row=4, column=0, sticky="w")
        ttk.Checkbutton(f, text="Dashed lines at each monitor's left/right edge", variable=self.ov_edges).grid(row=5, column=0, sticky="w")
        ttk.Button(f, text="Apply && show", command=self._apply_overlay).grid(row=6, column=0, sticky="w", pady=10)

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
        self.wtree.pack(fill="x", pady=8)
        b = ttk.Frame(f)
        b.pack(fill="x")
        ttk.Button(b, text="Refresh", command=self._refresh_windows).pack(side="left")
        ttk.Label(b, text="Monitor").pack(side="left", padx=(16, 4))
        self.mon_var = tk.StringVar()
        self.mon_cb = ttk.Combobox(b, textvariable=self.mon_var, state="readonly", width=34)
        self.mon_cb.pack(side="left")
        ttk.Button(b, text="Fill monitor (borderless)", command=self._fill_monitor).pack(side="left", padx=6)
        n = ttk.Frame(f)
        n.pack(fill="x", pady=8)
        for field in ("x", "y", "w", "h"):
            g = ttk.Frame(n)
            g.pack(side="left", padx=10)
            ttk.Label(g, text=field.upper()).pack(side="left")
            for d in (-10, -1, 1, 10):
                ttk.Button(g, text=f"{d:+d}", width=4,
                           command=lambda fl=field, d=d: self._nudge_window(fl, d)).pack(side="left")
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
        self.preset_list = tk.Listbox(f, height=10)
        self.preset_list.pack(fill="x", pady=8)
        b = ttk.Frame(f)
        b.pack(fill="x")
        self.preset_name = tk.StringVar()
        ttk.Entry(b, textvariable=self.preset_name, width=30).pack(side="left")
        ttk.Button(b, text="Save current as", command=self._save_preset).pack(side="left", padx=4)
        ttk.Button(b, text="Apply selected", command=self._apply_preset).pack(side="left", padx=(20, 4))
        ttk.Button(b, text="Delete selected", command=self._delete_preset).pack(side="left")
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
            "Starting values for a three-screen wrap. Measure from your eye point in the seat (any unit, as long as "
            "they all match). The lateral offset that lines up best is usually close to 'side screen centre "
            "direction'; fine-tune it live from there. For seams to match, the sim's horizontal field of view on "
            "the centre screen should be close to 'centre screen covers' (adjust with the sim's zoom).")
                  ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))
        self.g = {k: tk.DoubleVar(value=v) for k, v in
                  (("eye", 150.0), ("cw", 143.0), ("sw", 143.0), ("wrap", 45.0), ("gap", 3.0))}
        labels = (("eye", "Eye to centre screen (perpendicular)"), ("cw", "Centre screen visible width"),
                  ("sw", "Side screen visible width"), ("wrap", "Wrap angle of side screens (°, 0 = flat)"),
                  ("gap", "Gap between images (both bezels)"))
        for r, (k, lbl) in enumerate(labels, start=1):
            ttk.Label(f, text=lbl).grid(row=r, column=0, sticky="w", pady=2)
            ttk.Entry(f, textvariable=self.g[k], width=10).grid(row=r, column=1, sticky="w")
        ttk.Button(f, text="Calculate", command=self._calc).grid(row=6, column=0, sticky="w", pady=8)
        self.g_out = ttk.Label(f, text="", font=("Consolas", 11), justify="left")
        self.g_out.grid(row=7, column=0, columnspan=4, sticky="w")
        a = ttk.Frame(f)
        a.grid(row=8, column=0, columnspan=4, sticky="w", pady=10)
        ttk.Label(a, text="Apply to  left window").pack(side="left")
        self.g_left = ttk.Combobox(a, state="readonly", width=12)
        self.g_left.pack(side="left", padx=4)
        ttk.Label(a, text="right window").pack(side="left")
        self.g_right = ttk.Combobox(a, state="readonly", width=12)
        self.g_right.pack(side="left", padx=4)
        ttk.Button(a, text="Set lateral offsets", command=self._apply_geom).pack(side="left", padx=8)
        self.g_result = None

    def _calc(self):
        try:
            r = geometry.wrap(self.g["eye"].get(), self.g["cw"].get(), self.g["sw"].get(),
                              self.g["wrap"].get(), self.g["gap"].get())
        except (ValueError, tk.TclError) as e:
            self.g_out.config(text=f"Can't calculate: {e}")
            return
        self.g_result = r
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

    def _build_hotkey_tab(self):
        f = ttk.Frame(self.nb, padding=12)
        self.nb.add(f, text="Hotkeys && remote")
        self.hk_frame = f

    def _fill_hotkey_tab(self):
        f = self.hk_frame
        for w in f.winfo_children():
            w.destroy()
        ttk.Label(f, wraplength=760, text=(
            "Global hotkeys work while the sim has focus (keep NumLock on). Holding a key repeats. "
            "They act on the selected window. A StreamDeck, MobiFlight or button box that sends keystrokes "
            "can trigger them too. Change them in settings.json, then restart the tool.")).pack(anchor="w")
        t = ttk.Treeview(f, columns=("key", "action"), show="headings", height=12)
        t.heading("key", text="Key")
        t.heading("action", text="Action")
        t.column("key", width=180)
        t.column("action", width=420)
        failed = {a: why for a, _, why in self.hotkeys.failed}
        for action, key in self.settings["hotkeys"].items():
            desc = HOTKEY_HELP.get(action, action)
            if action in failed:
                desc += f"   ⚠ {failed[action]}"
            t.insert("", "end", values=(key, desc))
        t.pack(fill="x", pady=8)
        ttk.Button(f, text="Open settings folder", command=lambda: os.startfile(self.tuner.ddir)
                   if hasattr(os, "startfile") else None).pack(anchor="w")

        ttk.Separator(f).pack(fill="x", pady=12)
        ttk.Label(f, text="Tablet / phone remote", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        r = self.settings["remote"]
        self.rem_on = tk.BooleanVar(value=r["enabled"])
        self.rem_lan = tk.BooleanVar(value=r["lan"])
        ttk.Checkbutton(f, text="Enable web remote", variable=self.rem_on, command=self._remote_changed).pack(anchor="w")
        ttk.Checkbutton(f, text="Allow other devices on my network (phone or tablet in the cockpit). "
                                "Windows may ask to allow Python/the tool through the firewall.",
                        variable=self.rem_lan, command=self._remote_changed).pack(anchor="w")
        self.rem_lbl = ttk.Label(f, text="", foreground="#1a5fb4", font=("Segoe UI", 11))
        self.rem_lbl.pack(anchor="w", pady=6)

        ttk.Separator(f).pack(fill="x", pady=12)
        ttk.Label(f, text=f"Updates  (this is version {__version__})", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        u = ttk.Frame(f)
        u.pack(anchor="w", pady=4)
        ttk.Label(u, text="When a new release is out:").pack(side="left")
        self.upd_mode = tk.StringVar(value={"auto": "Install automatically at start-up", "notify": "Just tell me",
                                            "off": "Don't check"}[self.settings["update"].get("mode", "auto")])
        cb = ttk.Combobox(u, textvariable=self.upd_mode, state="readonly", width=34,
                          values=["Install automatically at start-up", "Just tell me", "Don't check"])
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", self._upd_mode_changed)
        ttk.Button(u, text="Check now", command=lambda: self.check_updates(manual=True)).pack(side="left")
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
            self.rem_lbl.config(text="Open on the tablet:  " + "   ".join(self.remote.urls()))
        else:
            self.rem_lbl.config(text="Remote off")

    def _save_settings(self):
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, indent=2)

    # ------------------------------------------------------------------ updates
    def _upd_mode_changed(self, _e=None):
        self.settings["update"]["mode"] = {"Install automatically at start-up": "auto", "Just tell me": "notify",
                                           "Don't check": "off"}[self.upd_mode.get()]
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
            if not manual and self.settings["update"].get("mode") == "auto":
                self._do_install(rel)
            else:
                self.update_msg = ("available", rel)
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
         "mirror": t.mirror, "revert": t.revert}.get(action, lambda: None)()

    # ------------------------------------------------------------------ periodic refresh
    def _tick(self):
        t = self.tuner
        now = time.monotonic()
        try:
            if now - self.last_alive_check > 2:
                self.last_alive_check = now
                t.check_alive()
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
        sig = tuple(v.idx for v in t.views)
        if sig != self.views_sig:
            self.views_sig = sig
            self._build_views()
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
                h.config(text=f"WindowCustom{v.idx}  •  monitor {v.cfg.monitor}  •  at {v.cfg.posx},{v.cfg.posy}  •  "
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
            self.tuner.persist_session()
            self.hotkeys.stop()
            if self.remote:
                self.remote.stop()
            self.overlay.hide()
        finally:
            self.root.destroy()


def main():
    import sys
    if "--after-update" in sys.argv:
        time.sleep(2)  # let the old copy release its hotkeys and remote port
    win32.set_dpi_aware()
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
