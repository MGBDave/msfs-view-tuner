"""Tuner: the shared state behind the GUI, hotkeys and tablet remote."""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field

from . import memscan, usercfg

AXES = ("vertical", "lateral", "roll")
AXIS_LABEL = {"vertical": "Vertical (pitch)", "lateral": "Lateral (yaw)", "roll": "Roll"}
LIMITS = {"vertical": (-90.0, 90.0), "lateral": (-180.0, 180.0), "roll": (-180.0, 180.0)}
STEPS = [0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 5.0]


def data_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    d = os.path.join(base, "MSFSViewTuner")
    os.makedirs(d, exist_ok=True)
    return d


@dataclass
class View:
    idx: int
    cfg: usercfg.WindowCfg
    values: list
    loaded: list
    addrs: list = field(default_factory=list)

    @property
    def name(self):
        return f"Window {self.idx + 1}"

    @property
    def linked(self):
        return bool(self.addrs)


class Tuner:
    def __init__(self, link=None, ddir=None):
        self.ddir = ddir or data_dir()
        self.link = link if link is not None else memscan.SimLink(os.path.join(self.ddir, "cache.json"))
        self.lock = threading.RLock()
        self.views: list[View] = []
        self.hidden: list[View] = []   # in UserCfg.opt but inactive or not present in the running sim
        self.main_cfg: dict = {}       # main window settings from UserCfg.opt
        self.selected = 0
        self.step_i = STEPS.index(0.1)
        self.version = 0
        self.cfg_path = None
        self.cfg_label = None
        self.exe_names = ["FlightSimulator2024.exe", "FlightSimulator.exe"]
        self.status = "Not attached"
        self.busy = False
        self.progress = (0.0, "")
        self.event = None          # (text, monotonic time, view idx) for the on-screen display
        self.overlay_requests = 0  # bumped by hotkey / remote, consumed by the GUI
        self.dome_requests = 0
        self.dome_visible = False
        self.session = self._load_json("session.json")
        self.presets = self._load_json("presets.json")

    # ------------------------------------------------------------------ persistence helpers
    def _load_json(self, name):
        try:
            with open(os.path.join(self.ddir, name), "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_json(self, name, data):
        try:
            with open(os.path.join(self.ddir, name), "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError:
            pass

    def _bump(self):
        self.version += 1

    def _announce(self, text, idx=None):
        self.event = (text, time.monotonic(), self.selected if idx is None else idx)

    # ------------------------------------------------------------------ config
    def load_cfg(self, path=None):
        with self.lock:
            if path is None:
                found = usercfg.find_configs()
                if not found:
                    self.status = "No UserCfg.opt found - use 'Open UserCfg...'"
                    self._bump()
                    return False
                label, path, exe, _ = found[0]
            else:
                label, exe = os.path.basename(os.path.dirname(path)), usercfg.exe_for_path(path)
            text = usercfg.read_text(path)
            wins = usercfg.parse(text)
            self.main_cfg = usercfg.parse_main(text)
            self.cfg_path, self.cfg_label = path, label
            self.exe_names = [exe] + [e for e in ("FlightSimulator2024.exe", "FlightSimulator.exe") if e != exe]
            old = {v.idx: v for v in self.views}
            self.views, self.hidden = [], []
            for w in wins:
                vals = list(w.triple)
                v = View(w.idx, w, vals, list(vals))
                if w.idx in old and old[w.idx].linked:
                    v.addrs = old[w.idx].addrs
                    v.values = list(old[w.idx].values)
                (self.views if w.active and w.has_geometry else self.hidden).append(v)
            self.selected = min(self.selected, max(0, len(self.views) - 1))
            self.status = f"Loaded {len(self.views)} render window(s) from {label}"
            if self.hidden:
                self.status += f" ({len(self.hidden)} inactive entry/entries ignored)"
            self._bump()
            return True

    def save_to_cfg(self):
        """Write current values into UserCfg.opt (only sensible while the sim is closed)."""
        with self.lock:
            if not self.cfg_path:
                raise RuntimeError("No UserCfg.opt loaded.")
            pid = memscan.find_pid(self.exe_names)
            if pid:
                raise RuntimeError("The sim is running. It saves the live values itself when it exits, "
                                   "and would overwrite this file. Close the sim first.")
            backup, written = usercfg.write_rotations(self.cfg_path, {v.idx: v.values for v in self.views})
            self.status = f"Saved {len(written)} window(s). Backup: {os.path.basename(backup)}"
            self._bump()
            return backup

    # ------------------------------------------------------------------ adding / removing render windows
    def _require_sim_closed(self, what):
        if not self.cfg_path:
            raise RuntimeError("No UserCfg.opt loaded.")
        if memscan.find_pid(self.exe_names):
            raise RuntimeError(f"Close the sim first to {what}. The sim rewrites UserCfg.opt when it exits, "
                               "so a change made while it runs would be lost.")

    def monitor_numbering(self, monitors):
        """Map Windows monitors to the sim's monitor numbers, learned from existing entries where possible.

        monitors: list from win32.monitors() (each with an 'enum' index). Returns {enum_index: sim_number}.
        """
        known = {}
        entries = [(self.main_cfg.get("Monitor"), self.main_cfg.get("PosX"), self.main_cfg.get("PosY"))]
        entries += [(v.cfg.raw.get("Monitor"), v.cfg.raw.get("PosX"), v.cfg.raw.get("PosY"))
                    for v in self.views + self.hidden if v.cfg.active]
        for mon, x, y in entries:
            try:
                mon, x, y = int(mon), int(float(x)), int(float(y))
            except (TypeError, ValueError):
                continue
            for m in monitors:
                if m["x"] <= x + 8 < m["x"] + m["w"] and m["y"] <= y + 8 < m["y"] + m["h"]:
                    known[m["enum"]] = mon
        out = dict(known)
        used = set(known.values())
        # everything else: the sim counts like Windows enumerates (primary first), skipping numbers in use
        order = sorted(monitors, key=lambda m: (not m["primary"], m["enum"]))
        nxt = 0
        for m in order:
            if m["enum"] in out:
                continue
            while nxt in used:
                nxt += 1
            out[m["enum"]] = nxt
            used.add(nxt)
        return out

    def add_render_window(self, monitor, triple, borderless=True, sim_number=None):
        """Add a render window covering `monitor` (a win32.monitors() entry). Takes effect at next sim start."""
        with self.lock:
            self._require_sim_closed("add a render window")
            text = usercfg.read_text(self.cfg_path)
            num = sim_number if sim_number is not None else monitor.get("enum", 0)
            new, slot = usercfg.add_window(text, num, monitor["x"], monitor["y"], monitor["w"], monitor["h"],
                                           triple, borderless)
            backup = usercfg.write_text(self.cfg_path, new)
        self.load_cfg(self.cfg_path)
        self.status = (f"Added Window {slot + 1} on {monitor.get('name', 'monitor')} - it opens the next time the "
                       f"sim starts (backup: {os.path.basename(backup)})")
        self._bump()
        return slot

    def remove_render_window(self, idx):
        with self.lock:
            self._require_sim_closed("remove a render window")
            text = usercfg.read_text(self.cfg_path)
            backup = usercfg.write_text(self.cfg_path, usercfg.set_active(text, idx, False))
        self.load_cfg(self.cfg_path)
        self.status = f"Removed Window {idx + 1} (backup: {os.path.basename(backup)})"
        self._bump()

    # ------------------------------------------------------------------ sim link
    def sim_running(self):
        return memscan.find_pid(self.exe_names)

    def attach(self, deep=False, cancel=None):
        """Find the running sim and locate every window's live rotation block. Blocking."""
        with self.lock:
            if self.busy:
                return
            self.busy = True
            self.status = "Looking for the sim..."
            self._bump()
        try:
            found = memscan.find_pid(self.exe_names)
            if not found:
                with self.lock:
                    for v in self.views:
                        v.addrs = []
                    self.status = "Sim not running"
                return
            pid, exe = found
            if self.link.pid != pid:
                self.link.attach(pid, exe)
            targets = []
            with self.lock:
                for v in self.views + self.hidden:
                    # values from UserCfg.opt, plus the ones last written live (UserCfg.opt only catches up
                    # when the sim exits, e.g. after the tool restarted for an update). The locator only
                    # trusts the live ones where they fit the learned window layout.
                    extra = []
                    if v.linked:
                        extra.append(tuple(v.values))
                    last = self.session.get(str(v.idx))
                    if last and len(last) == 3:
                        extra.append(tuple(last))
                    targets.append({"idx": v.idx, "pos": (v.cfg.posx, v.cfg.posy),
                                    "res": usercfg.parse_size(v.cfg.raw.get("Resolution", "")),
                                    "fsres": usercfg.parse_size(v.cfg.raw.get("FullScreenResolution", "")),
                                    "triples": [tuple(v.cfg.triple)],
                                    "extra": [e for e in dict.fromkeys(extra) if e != tuple(v.cfg.triple)]})

            def prog(frac, label):
                self.progress = (frac, label)
                self._bump()

            res = self.link.locate(targets, deep=deep, progress=prog, cancel=cancel)
            with self.lock:
                n = 0
                for v in self.views + self.hidden:
                    v.addrs = res.get(v.idx, [])
                    if v.addrs:
                        n += 1
                        live = self.link.read_triple(v.addrs[0])
                        if memscan.plausible(live):
                            v.values = [round(x, 4) for x in live]
                # An entry the running sim doesn't have (while others link fine) is a leftover from a
                # removed render window: hide it rather than show it as "not linked".
                if n and any(not v.linked for v in self.views):
                    gone = [v for v in self.views if not v.linked]
                    self.views = [v for v in self.views if v.linked]
                    self.hidden += gone
                    self.selected = min(self.selected, max(0, len(self.views) - 1))
                back = [v for v in self.hidden if v.linked]
                if back:
                    self.hidden = [v for v in self.hidden if not v.linked]
                    self.views = sorted(self.views + back, key=lambda v: v.idx)
                miss = [v.name for v in self.views if not v.linked]
                self.status = f"Attached to {exe} (PID {pid}) - {n}/{len(self.views)} window(s) linked"
                if miss:
                    self.status += f"; not found: {', '.join(miss)}" + ("" if deep else " (try Deep scan)")
                    if n == 0:
                        self.status += (". If the sim has values UserCfg.opt doesn't have yet, open and close the "
                                        "sim's Multi Window settings once (that saves them), then Reload UserCfg")
                if self.hidden:
                    self.status += (f"; hidden {', '.join(v.name for v in self.hidden)} "
                                    "(in UserCfg.opt but not in the running sim)")
        except PermissionError as e:
            self.status = str(e)
        except Exception as e:  # keep the GUI alive whatever happens
            self.status = f"Attach failed: {e}"
        finally:
            with self.lock:
                self.busy = False
                self.progress = (0.0, "")
                self._bump()

    def check_alive(self):
        with self.lock:
            if self.link.proc and not self.link.alive():
                self.link.detach()
                for v in self.views:
                    v.addrs = []
                self.status = "Sim closed"
                self._bump()

    def _push(self, v: View):
        if not v.addrs:
            return
        good = []
        for a in v.addrs:
            cur = self.link.read_triple(a)
            if memscan.plausible(cur) and self.link.write_triple(a, v.values):
                good.append(a)
        if len(good) != len(v.addrs):
            v.addrs = good
            if not good:
                self.status = f"{v.name}: lost the live link - press Attach / Rescan"
        self.session[str(v.idx)] = list(v.values)

    def persist_session(self):
        self._save_json("session.json", self.session)

    # ------------------------------------------------------------------ editing
    def view(self, idx):
        for v in self.views:
            if v.idx == idx:
                return v
        return None

    @property
    def step(self):
        return STEPS[self.step_i]

    def set_value(self, idx, axis, value, announce=False):
        with self.lock:
            v = self.view(idx)
            if v is None:
                return
            lo, hi = LIMITS[axis]
            value = max(lo, min(hi, round(float(value), 3)))
            v.values[AXES.index(axis)] = value
            self._push(v)
            if announce:
                self._announce(f"{v.name}  {AXIS_LABEL[axis]}  {value:+.2f}°   (step {self.step:g})", idx)
            self._bump()

    def set_triple(self, idx, triple):
        with self.lock:
            v = self.view(idx)
            if v is None:
                return
            v.values = [max(LIMITS[a][0], min(LIMITS[a][1], round(float(x), 3))) for a, x in zip(AXES, triple)]
            self._push(v)
            self._bump()

    def nudge(self, axis, direction, idx=None, mult=1.0):
        with self.lock:
            idx = self.selected_idx() if idx is None else idx
            v = self.view(idx)
            if v is None:
                return
            cur = v.values[AXES.index(axis)]
            self.set_value(idx, axis, cur + direction * self.step * mult, announce=True)

    def selected_idx(self):
        if not self.views:
            return None
        return self.views[min(self.selected, len(self.views) - 1)].idx

    def select(self, idx=None, delta=0):
        with self.lock:
            if not self.views:
                return
            if idx is not None:
                for i, v in enumerate(self.views):
                    if v.idx == idx:
                        self.selected = i
            else:
                self.selected = (self.selected + delta) % len(self.views)
            v = self.views[self.selected]
            self._announce(f"Selected {v.name}  ({'live' if v.linked else 'NOT linked'})")
            self._bump()

    def change_step(self, delta):
        with self.lock:
            self.step_i = max(0, min(len(STEPS) - 1, self.step_i + delta))
            self._announce(f"Step {self.step:g}°")
            self._bump()

    def set_step(self, value):
        with self.lock:
            if value in STEPS:
                self.step_i = STEPS.index(value)
                self._bump()

    def revert(self, idx=None):
        with self.lock:
            idx = self.selected_idx() if idx is None else idx
            v = self.view(idx)
            if v:
                self.set_triple(idx, v.loaded)
                self._announce(f"{v.name} reverted to {usercfg.fmt_triple(v.loaded)}", idx)

    def mirror(self, idx=None):
        """Copy the selected window to its opposite-side partner (lateral and roll negated)."""
        with self.lock:
            idx = self.selected_idx() if idx is None else idx
            v = self.view(idx)
            if not v:
                return
            lat = v.values[1]
            others = [o for o in self.views if o.idx != idx and (o.values[1] * lat < 0 or len(self.views) == 2)]
            if len(others) != 1:
                self._announce("Mirror: could not find a single opposite-side window")
                self._bump()
                return
            o = others[0]
            self.set_triple(o.idx, (v.values[0], -v.values[1], -v.values[2]))
            self._announce(f"Mirrored {v.name} → {o.name}")

    def request_overlay_toggle(self):
        with self.lock:
            self.overlay_requests += 1
            self._bump()

    def request_dome_toggle(self):
        with self.lock:
            self.dome_requests += 1
            self._bump()

    # ------------------------------------------------------------------ presets
    def save_preset(self, name):
        with self.lock:
            self.presets[name] = {str(v.idx): list(v.values) for v in self.views}
            self._save_json("presets.json", self.presets)
            self._bump()

    def apply_preset(self, name):
        with self.lock:
            p = self.presets.get(name, {})
            for k, t in p.items():
                self.set_triple(int(k), t)
            self._announce(f"Preset '{name}' applied")

    def delete_preset(self, name):
        with self.lock:
            self.presets.pop(name, None)
            self._save_json("presets.json", self.presets)
            self._bump()

    # ------------------------------------------------------------------ remote API snapshot
    def snapshot(self):
        with self.lock:
            return {
                "status": self.status,
                "step": self.step,
                "steps": STEPS,
                "selected": self.selected_idx(),
                "busy": self.busy,
                "presets": sorted(self.presets),
                "dome": self.dome_visible,
                "windows": [{
                    "idx": v.idx, "name": v.name, "linked": v.linked, "active": v.cfg.active,
                    "monitor": v.cfg.monitor, "pos": [v.cfg.posx, v.cfg.posy],
                    "values": dict(zip(AXES, v.values)),
                } for v in self.views],
            }
