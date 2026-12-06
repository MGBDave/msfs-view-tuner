"""Reading and writing the Multi Window entries in MSFS's UserCfg.opt.

Each extra render window is stored as a set of lines like:

    WindowCustom0.Monitor 1
    WindowCustom0.PosX 3840
    WindowCustom0.PosY 0
    WindowCustom0.Resolution 3840x2160
    WindowCustom0.CameraDegRotationAdd 0.000000 91.400002 -0.600000

CameraDegRotationAdd is (vertical, lateral, roll) in degrees.
"Window 1" in the sim's menu is WindowCustom0.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass, field

# (label, path template, process name)
CANDIDATES = [
    ("MSFS 2024 (Store / Game Pass)",
     r"%LOCALAPPDATA%\Packages\Microsoft.Limitless_8wekyb3d8bbwe\LocalCache\UserCfg.opt",
     "FlightSimulator2024.exe"),
    ("MSFS 2024 (Steam)",
     r"%APPDATA%\Microsoft Flight Simulator 2024\UserCfg.opt",
     "FlightSimulator2024.exe"),
    ("MSFS 2020 (Store / Game Pass)",
     r"%LOCALAPPDATA%\Packages\Microsoft.FlightSimulator_8wekyb3d8bbwe\LocalCache\UserCfg.opt",
     "FlightSimulator.exe"),
    ("MSFS 2020 (Steam)",
     r"%APPDATA%\Microsoft Flight Simulator\UserCfg.opt",
     "FlightSimulator.exe"),
]

_LINE = re.compile(r"^\s*WindowCustom(\d+)\.(\w+)[ \t]+(.*?)\s*$")
_ROT_LINE = re.compile(r"^(\s*WindowCustom(\d+)\.CameraDegRotationAdd[ \t]+)(.*?)(\s*)$")


@dataclass
class WindowCfg:
    idx: int
    raw: dict = field(default_factory=dict)

    def _num(self, key, default=0.0):
        try:
            return float(self.raw.get(key, default))
        except ValueError:
            return default

    @property
    def posx(self) -> int:
        return int(round(self._num("PosX")))

    @property
    def posy(self) -> int:
        return int(round(self._num("PosY")))

    @property
    def monitor(self) -> str:
        return self.raw.get("Monitor", "?")

    @property
    def resolution(self) -> str:
        size = parse_size(self.raw.get("Resolution") or self.raw.get("FullScreenResolution", ""))
        return f"{size[0]}x{size[1]}" if size else "?"

    @property
    def mode(self) -> str:
        return describe_mode(self.raw)

    @property
    def active(self) -> bool:
        return self.raw.get("WindowActive", "1").strip() not in ("0", "false", "False")

    @property
    def has_geometry(self) -> bool:
        """A real render window entry has a position or a rotation; bare stubs are leftovers."""
        return any(k in self.raw for k in ("PosX", "PosY", "CameraDegRotationAdd", "Resolution"))

    @property
    def triple(self) -> tuple:
        parts = self.raw.get("CameraDegRotationAdd", "0 0 0").split()
        vals = []
        for p in parts[:3]:
            try:
                vals.append(float(p))
            except ValueError:
                vals.append(0.0)
        while len(vals) < 3:
            vals.append(0.0)
        return tuple(vals)


def parse_size(text):
    """'3440 1440' or '3440x1440' -> (3440, 1440); None if unreadable."""
    parts = re.split(r"[xX\s]+", (text or "").strip())
    try:
        w, h = int(float(parts[0])), int(float(parts[1]))
        return (w, h) if w > 0 and h > 0 else None
    except (ValueError, IndexError):
        return None


def describe_mode(raw: dict) -> str:
    """How the sim shows a window. 'Windowed 1' wins; the borderless flag only matters in full screen."""
    def on(k):
        return str(raw.get(k, "")).strip() in ("1", "true", "True")
    if "Windowed" not in raw and "FullscreenBorderless" not in raw:
        return "-"
    if on("Windowed"):
        return "Windowed"
    return "Borderless full screen" if on("FullscreenBorderless") else "Exclusive full screen"


def expand(path_template: str) -> str:
    return os.path.expandvars(path_template)


def find_configs() -> list:
    """Return [(label, path, exe, mtime)] for every UserCfg.opt that exists, newest first."""
    found = []
    for label, tmpl, exe in CANDIDATES:
        p = expand(tmpl)
        if os.path.isfile(p):
            found.append((label, p, exe, os.path.getmtime(p)))
    found.sort(key=lambda t: t[3], reverse=True)
    return found


def exe_for_path(path: str) -> str:
    low = path.lower()
    if "limitless" in low or "2024" in low:
        return "FlightSimulator2024.exe"
    return "FlightSimulator.exe"


def read_text(path: str) -> str:
    # latin-1 round-trips every byte, and newline='' keeps CRLF intact.
    with open(path, "r", encoding="latin-1", newline="") as f:
        return f.read()


def parse(text: str) -> list:
    wins = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        idx, key, val = int(m.group(1)), m.group(2), m.group(3)
        wins.setdefault(idx, WindowCfg(idx)).raw[key] = val
    return [wins[k] for k in sorted(wins)]


_MAIN_KEYS = ("Monitor", "Resolution", "FullScreenResolution", "Windowed", "FullscreenBorderless",
              "PosX", "PosY", "SizeX", "SizeY")
_PLAIN = re.compile(r"^\s*(\w+)[ \t]+(.*?)\s*$")


def parse_main(text: str) -> dict:
    """Main-window display settings from the {Video section (lines without a WindowCustomN prefix)."""
    out, in_video = {}, False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("{"):
            in_video = s[1:].strip().lower() == "video"
            continue
        if s.startswith("}"):
            in_video = False
            continue
        if not in_video or s.startswith("WindowCustom"):
            continue
        m = _PLAIN.match(line)
        if m and m.group(1) in _MAIN_KEYS:
            out[m.group(1)] = m.group(2).strip('"')
    return out


def load(path: str) -> list:
    return parse(read_text(path))


WINDOW_KEYS = ("Monitor", "Windowed", "FullscreenBorderless", "WindowActive", "Resolution",
               "FullScreenResolution", "PosX", "PosY", "CameraDegRotationAdd")


def window_lines(idx, monitor, x, y, w, h, triple, borderless=True, indent="\t", nl="\r\n"):
    vals = {"Monitor": str(monitor), "Windowed": "0" if borderless else "1",
            "FullscreenBorderless": "1" if borderless else "0", "WindowActive": "1",
            "Resolution": f"{w} {h}", "FullScreenResolution": f"{w} {h}", "PosX": str(x), "PosY": str(y),
            "CameraDegRotationAdd": fmt_triple(triple)}
    return [f"{indent}WindowCustom{idx}.{k} {vals[k]}{nl}" for k in WINDOW_KEYS]


def free_slot(windows) -> int:
    """Reuse the first slot the sim marked unused (WindowActive 0), else the next number."""
    for w in windows:
        if not w.active:
            return w.idx
    return max((w.idx for w in windows), default=-1) + 1


def add_window(text, monitor, x, y, w, h, triple, borderless=True):
    """Return (new_text, slot). Writes a complete WindowCustomN block in the {Video section."""
    wins = parse(text)
    slot = free_slot(wins)
    lines = text.splitlines(keepends=True)
    nl = "\r\n" if "\r\n" in text else "\n"
    # drop any old lines of that slot, remember where the WindowCustom block ends
    keep, last_custom, video_start, video_end = [], None, None, None
    depth = 0
    for line in lines:
        s = line.strip()
        m = _LINE.match(line.rstrip("\r\n"))
        if m and int(m.group(1)) == slot:
            continue
        keep.append(line)
        i = len(keep) - 1
        if s.startswith("{"):
            depth += 1
            if s[1:].strip().lower() == "video" and depth == 1:
                video_start = i
        elif s.startswith("}"):
            if depth == 1 and video_start is not None and video_end is None:
                video_end = i
            depth -= 1
        if m and video_start is not None and video_end is None:
            last_custom = i
    if video_start is None or video_end is None:
        raise ValueError("No {Video section found in UserCfg.opt")
    indent = "\t"
    sample = keep[last_custom] if last_custom is not None else (keep[video_start + 1] if video_start + 1 < len(keep) else "")
    if sample.strip():
        indent = sample[: len(sample) - len(sample.lstrip())]
    at = (last_custom + 1) if last_custom is not None else video_end
    block = window_lines(slot, monitor, x, y, w, h, triple, borderless, indent, nl)
    return "".join(keep[:at] + block + keep[at:]), slot


def set_active(text, idx, active: bool):
    """Turn a window slot on or off the way the sim does (WindowActive 1/0)."""
    pat = re.compile(rf"^(\s*WindowCustom{idx}\.WindowActive[ \t]+)\S+(.*)$")
    out, found = [], False
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = pat.match(body)
        if m:
            body = m.group(1) + ("1" if active else "0") + m.group(2)
            found = True
        out.append(body + line[len(line.rstrip("\r\n")):])
    if not found:
        raise ValueError(f"WindowCustom{idx} has no WindowActive line")
    return "".join(out)


def write_text(path, text):
    """Replace UserCfg.opt, keeping a timestamped backup. Returns the backup path."""
    backup = f"{path}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
    shutil.copy2(path, backup)
    with open(path, "w", encoding="latin-1", newline="") as f:
        f.write(text)
    return backup


def fmt_triple(t) -> str:
    return " ".join(f"{float(v):.6f}" for v in t)


def replace_rotations(text: str, rotations: dict) -> tuple:
    """Return (new_text, set_of_indices_written). rotations: {idx: (v, l, r)}."""
    written = set()
    out = []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        nl = line[len(body):]
        m = _ROT_LINE.match(body)
        if m and int(m.group(2)) in rotations:
            idx = int(m.group(2))
            body = m.group(1) + fmt_triple(rotations[idx]) + m.group(4)
            written.add(idx)
        out.append(body + nl)
    return "".join(out), written


def write_rotations(path: str, rotations: dict) -> tuple:
    """Write rotations into UserCfg.opt, keeping a timestamped backup. Returns (backup_path, written)."""
    text = read_text(path)
    new_text, written = replace_rotations(text, rotations)
    backup = f"{path}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
    shutil.copy2(path, backup)
    with open(path, "w", encoding="latin-1", newline="") as f:
        f.write(new_text)
    return backup, written
