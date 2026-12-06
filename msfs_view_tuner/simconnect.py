"""Minimal SimConnect client (ctypes) and the controller that places the calibration dome.

Uses the SimConnect.dll already on the PC: the MSFS 2024 SDK, MobiFlight, or a copy
placed next to MSFSViewTuner.exe. The MSFS 2024 DLL adds the camera API, which lets
the dome be centred exactly on the current cockpit camera. Without it the dome is
centred on the aircraft position plus offsets you can adjust.
"""
from __future__ import annotations

import glob
import logging
import math
import os
import queue
import struct
import sys
import threading
import time

IS_WINDOWS = sys.platform == "win32"
log = logging.getLogger("mvt.dome")

EXCEPTION_NAMES = {
    0: "NONE", 1: "ERROR", 2: "SIZE_MISMATCH", 3: "UNRECOGNIZED_ID", 4: "UNOPENED", 5: "VERSION_MISMATCH",
    7: "NAME_UNRECOGNIZED", 11: "TOO_MANY_OBJECTS", 12: "TOO_MANY_REQUESTS", 18: "INVALID_DATA_TYPE",
    19: "INVALID_DATA_SIZE", 20: "DATA_ERROR", 21: "INVALID_ARRAY", 22: "CREATE_OBJECT_FAILED",
    24: "OPERATION_INVALID_FOR_OBJECT_TYPE", 25: "ILLEGAL_OPERATION", 27: "INVALID_ENUM",
    28: "DEFINITION_ERROR", 31: "OUT_OF_BOUNDS", 33: "OBJECT_OUTSIDE_REALITY_BUBBLE",
    34: "OBJECT_CONTAINER", 35: "OBJECT_AI",
}


def setup_log(path):
    """Write the dome connection's diagnostics to a small rotating log file."""
    from logging.handlers import RotatingFileHandler
    if any(isinstance(h, RotatingFileHandler) for h in log.handlers):
        return
    try:
        h = RotatingFileHandler(path, maxBytes=300_000, backupCount=1, encoding="utf-8")
    except OSError:
        return
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.DEBUG)
EARTH_R = 6378137.0
FT = 0.3048

# SIMCONNECT_RECV_ID values
RECV_EXCEPTION, RECV_OPEN, RECV_QUIT, RECV_SIMOBJECT_DATA, RECV_ASSIGNED_OBJECT_ID = 1, 2, 3, 8, 12
RECV_CAMERA_DATA_IDS = (40, 41)  # the 2024 docs disagree by one; accept either if the size fits
PERIOD_ONCE, PERIOD_SECOND = 1, 4
REF_WORLD = 2
USER_OBJECT = 0

DEF_POSE = 1
REQ_USER_POSE, REQ_DOME_POSE, REQ_SPAWN, REQ_REMOVE, REQ_SPAWN_TEST = 1, 2, 10, 11, 12
POSE_VARS = (("PLANE LATITUDE", "degrees"), ("PLANE LONGITUDE", "degrees"), ("PLANE ALTITUDE", "feet"),
             ("PLANE PITCH DEGREES", "degrees"), ("PLANE BANK DEGREES", "degrees"),
             ("PLANE HEADING DEGREES TRUE", "degrees"))


# ------------------------------------------------------------------------------------------ pure maths

def offset_position(lat, lon, alt_ft, heading_deg, forward_m, right_m, up_m):
    """Move a lat/lon/alt by metres along the aircraft's heading (forward), to its right, and up."""
    h = math.radians(heading_deg)
    north = forward_m * math.cos(h) - right_m * math.sin(h)
    east = forward_m * math.sin(h) + right_m * math.cos(h)
    dlat = math.degrees(north / EARTH_R)
    dlon = math.degrees(east / (EARTH_R * max(1e-6, math.cos(math.radians(lat)))))
    return lat + dlat, lon + dlon, alt_ft + up_m / FT


def distance_m(a, b):
    """Rough distance in metres between two (lat, lon, alt_ft) points."""
    dn = math.radians(b[0] - a[0]) * EARTH_R
    de = math.radians(b[1] - a[1]) * EARTH_R * math.cos(math.radians(a[0]))
    du = (b[2] - a[2]) * FT
    return math.sqrt(dn * dn + de * de + du * du)


def interpret_camera_world(xyz, pose):
    """Turn the camera API's WORLD position into (lat, lon, alt_ft).

    The docs don't pin down the axis order or units, so try the plausible readings and
    keep the one that puts the camera next to the aircraft. Returns None if the camera
    isn't near the aircraft (e.g. an outside view).
    """
    lat0, lon0, alt0 = pose[0], pose[1], pose[2]
    best = None
    for la, lo in ((xyz[0], xyz[1]), (xyz[1], xyz[0])):
        for k in (1.0, 180.0 / math.pi):
            d = abs(la * k - lat0) + abs(lo * k - lon0)
            if best is None or d < best[0]:
                best = (d, la * k, lo * k)
    if best[0] > 0.01:  # more than ~1 km away: not the cockpit camera
        return None
    alt = min((xyz[2], xyz[2] / FT), key=lambda a: abs(a - alt0))
    if abs(alt - alt0) > 300:
        return None
    return best[1], best[2], alt


def parse_camera(payload: bytes):
    """(x, y, z, fov_deg) from a SIMCONNECT_RECV_CAMERA_DATA payload (after the 12-byte header)."""
    if len(payload) < 84:
        return None
    x, y, z = struct.unpack_from("<3d", payload, 0)
    fov = struct.unpack_from("<d", payload, len(payload) - 8)[0]
    return x, y, z, math.degrees(fov)


# ------------------------------------------------------------------------------------------ DLL discovery

def candidate_dlls(extra=None):
    paths = []
    if extra:
        paths.append(extra)
    here = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else \
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    paths.append(os.path.join(here, "SimConnect.dll"))
    for env in ("MSFS2024_SDK", "MSFS_SDK", "MSFS2020_SDK"):
        root = os.environ.get(env)
        if root:
            paths.append(os.path.join(root, "SimConnect SDK", "lib", "SimConnect.dll"))
    for root in (r"C:\MSFS 2024 SDK", r"C:\MSFS SDK", r"D:\MSFS 2024 SDK", r"D:\MSFS SDK"):
        paths.append(os.path.join(root, "SimConnect SDK", "lib", "SimConnect.dll"))
    local = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    for pattern in (os.path.join(local, "MobiFlight", "*", "SimConnect.dll"),
                    os.path.join(pf, "MobiFlight*", "SimConnect.dll"),
                    os.path.join(pf, "*", "*", "SimConnect.dll")):
        paths.extend(sorted(glob.glob(pattern)))
    seen, out = set(), []
    for p in paths:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen and os.path.isfile(p):
            seen.add(key)
            out.append(p)
    return out


def load_dll(extra=None):
    """Load the best SimConnect.dll found. Returns (dll, path, has_camera_api) or (None, None, False)."""
    if not IS_WINDOWS:
        return None, None, False
    import ctypes
    fallback = None
    for p in candidate_dlls(extra):
        try:
            dll = ctypes.WinDLL(p)
        except OSError:
            continue  # wrong bitness or missing dependencies
        if hasattr(dll, "SimConnect_CameraGet"):
            return dll, p, True
        if fallback is None:
            fallback = (dll, p, False)
    return fallback or (None, None, False)


# ------------------------------------------------------------------------------------------ SimConnect wrapper

class SimConnect:
    def __init__(self, dll):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        self.dll = dll
        self.h = wintypes.HANDLE()

        class InitPos(ctypes.Structure):
            _pack_ = 1
            _fields_ = [("Latitude", ctypes.c_double), ("Longitude", ctypes.c_double),
                        ("Altitude", ctypes.c_double), ("Pitch", ctypes.c_double),
                        ("Bank", ctypes.c_double), ("Heading", ctypes.c_double),
                        ("OnGround", wintypes.DWORD), ("Airspeed", wintypes.DWORD)]
        self.InitPos = InitPos
        d = dll
        d.SimConnect_Open.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.c_char_p, wintypes.HWND,
                                      wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD]
        d.SimConnect_Close.argtypes = [wintypes.HANDLE]
        d.SimConnect_GetNextDispatch.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p),
                                                 ctypes.POINTER(wintypes.DWORD)]
        d.SimConnect_AddToDataDefinition.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_char_p,
                                                     ctypes.c_char_p, wintypes.DWORD, ctypes.c_float,
                                                     wintypes.DWORD]
        d.SimConnect_RequestDataOnSimObject.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                                        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                                        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        d.SimConnect_SetDataOnSimObject.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                                    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                                    ctypes.c_void_p]
        d.SimConnect_AICreateSimulatedObject.argtypes = [wintypes.HANDLE, ctypes.c_char_p, InitPos, wintypes.DWORD]
        d.SimConnect_AIRemoveObject.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
        for name in ("SimConnect_Open", "SimConnect_Close", "SimConnect_GetNextDispatch",
                     "SimConnect_AddToDataDefinition", "SimConnect_RequestDataOnSimObject",
                     "SimConnect_SetDataOnSimObject", "SimConnect_AICreateSimulatedObject",
                     "SimConnect_AIRemoveObject"):
            getattr(d, name).restype = ctypes.c_long
        self.has_camera = hasattr(d, "SimConnect_CameraGet")
        if self.has_camera:
            d.SimConnect_CameraGet.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            d.SimConnect_CameraGet.restype = ctypes.c_long

    def open(self, name="MSFS View Tuner"):
        return self.dll.SimConnect_Open(self.ct.byref(self.h), name.encode(), None, 0, None, 0) == 0

    def close(self):
        if self.h:
            self.dll.SimConnect_Close(self.h)
        self.h = self.ct.c_void_p()

    def define_pose(self):
        for name, unit in POSE_VARS:
            self.dll.SimConnect_AddToDataDefinition(self.h, DEF_POSE, name.encode(), unit.encode(), 4, 0.0,
                                                    0xFFFFFFFF)

    def request_pose(self, req, obj, period):
        return self.dll.SimConnect_RequestDataOnSimObject(self.h, req, DEF_POSE, obj, period, 0, 0, 0, 0) == 0

    def set_pose(self, obj, pose):
        buf = struct.pack("<6d", *pose)
        cbuf = self.ct.create_string_buffer(buf, len(buf))
        return self.dll.SimConnect_SetDataOnSimObject(self.h, DEF_POSE, obj, 0, 0, len(buf), cbuf) == 0

    def spawn(self, title, pose, req=REQ_SPAWN):
        ip = self.InitPos(*(float(v) for v in pose[:6]), 0, 0)
        hr = self.dll.SimConnect_AICreateSimulatedObject(self.h, title.encode(), ip, req)
        log.info("AICreateSimulatedObject(%r, %s) -> hr=0x%08X", title, ", ".join(f"{v:.6f}" for v in pose), hr & 0xFFFFFFFF)
        return hr == 0

    def remove(self, obj):
        return self.dll.SimConnect_AIRemoveObject(self.h, obj, REQ_REMOVE) == 0

    def camera_get(self):
        if not self.has_camera:
            return False
        hr = self.dll.SimConnect_CameraGet(self.h, REF_WORLD)
        log.debug("CameraGet(WORLD) -> hr=0x%08X", hr & 0xFFFFFFFF)
        return hr == 0

    def messages(self):
        """Yield (recv_id, payload_bytes) for every queued message."""
        p = self.ct.c_void_p()
        n = self.ct.c_ulong(0)
        while self.dll.SimConnect_GetNextDispatch(self.h, self.ct.byref(p), self.ct.byref(n)) == 0 and p.value:
            raw = self.ct.string_at(p.value, n.value)
            size, _ver, rid = struct.unpack_from("<3I", raw, 0)
            yield rid, raw[12:size]


# ------------------------------------------------------------------------------------------ dome controller

class DomeController(threading.Thread):
    """Background thread that owns the SimConnect connection and the dome object."""

    def __init__(self, settings: dict, on_change=None):
        super().__init__(daemon=True)
        self.s = settings              # the "dome" section of settings.json (shared, edited by the GUI)
        self.on_change = on_change or (lambda: None)
        self.cmds = queue.Queue()
        self.stop_flag = threading.Event()
        self.lock = threading.Lock()
        # state shown in the GUI
        self.dll_path = None
        self.camera_api = False
        self.connected = False
        self.visible = False
        self.status = "Not connected"
        self.source = "-"
        self.fov = None
        self.clamped = False
        # internals
        self.sc = None
        self.pose = None
        self.obj = None
        self.placed = None
        self.respawn_mode = False
        self.cam_reply = None
        self.last_follow = 0.0
        self.pending_since = None
        self.last_exception = None
        self.logged_pose = False
        self.test_obj = None
        self.test_kind = None

    # ---- called from the GUI / hotkeys / remote
    def command(self, name, *args):
        log.info("command %s %s", name, args)
        self.cmds.put((name, args))
        if name == "show":
            self.pending_since = time.monotonic()

    def toggle(self):
        self.command("hide" if self.visible else "show")

    def stop(self):
        self.stop_flag.set()

    # ---- helpers
    def _set(self, status=None, **kw):
        with self.lock:
            if status is not None:
                self.status = status
            for k, v in kw.items():
                setattr(self, k, v)
        self.on_change()

    def _title(self):
        from .dome import TITLE, TITLE_MIRRORED
        return TITLE_MIRRORED if self.s.get("mirrored") else TITLE

    def _offsets(self):
        key = "offsets_camera" if self._use_camera() else "offsets_aircraft"
        o = self.s.setdefault(key, {"forward": 0.0, "right": 0.0, "up": 0.0})
        return o["forward"], o["right"], o["up"]

    def _use_camera(self):
        return self.s.get("source", "camera") == "camera" and self.camera_api

    # ---- main loop
    def run(self):
        if not IS_WINDOWS:
            self._set("SimConnect needs Windows")
            return
        dll, path, cam = load_dll(self.s.get("simconnect_dll") or None)
        if not dll:
            self._set("SimConnect.dll not found - install the MSFS 2024 SDK, or put SimConnect.dll next to "
                      "MSFSViewTuner.exe, or choose it with 'Find SimConnect.dll'")
            return
        log.info("using %s (camera API: %s)", path, cam)
        self._set(dll_path=path, camera_api=cam)
        next_try = 0.0
        while not self.stop_flag.is_set():
            try:
                if not self.connected and time.monotonic() >= next_try:
                    next_try = time.monotonic() + 5
                    self._connect(dll)
                if self.connected:
                    self._pump()
                    self._commands()
                    self._follow()
                else:
                    self._drain_commands_offline()
            except Exception as e:  # report it and reconnect rather than dying silently
                log.exception("dome loop error")
                self._drop(f"Dome error: {type(e).__name__}: {e} (details in dome.log)")
                next_try = time.monotonic() + 2
            time.sleep(0.05)
        if self.connected:
            self._remove()
            self.sc.close()

    def _connect(self, dll):
        try:
            sc = SimConnect(dll)
            if not sc.open():
                self._set("Waiting for the sim (SimConnect not available yet)")
                return
            sc.define_pose()
            sc.request_pose(REQ_USER_POSE, USER_OBJECT, PERIOD_SECOND)
            log.info("connected")
            self.sc = sc
            self._set("Connected to the sim", connected=True, camera_api=sc.has_camera)
        except Exception as e:
            log.exception("connect failed")
            self._set(f"SimConnect error: {type(e).__name__}: {e}")

    def _drop(self, msg):
        try:
            if self.sc:
                self.sc.close()
        except Exception:
            pass
        self.sc, self.obj, self.placed, self.pose = None, None, None, None
        self._set(msg, connected=False, visible=False)

    def _drain_commands_offline(self):
        try:
            while True:
                name, _ = self.cmds.get_nowait()
                if name == "show":
                    self._set("Can't show the dome: not connected to the sim yet")
        except queue.Empty:
            pass

    def _pump(self):
        for rid, data in self.sc.messages():
            if rid == RECV_QUIT:
                self._drop("Sim closed")
                return
            if rid == RECV_SIMOBJECT_DATA and len(data) >= 28 + 48:
                req = struct.unpack_from("<I", data, 0)[0]
                vals = struct.unpack_from("<6d", data, 28)
                if req == REQ_USER_POSE:
                    self.pose = vals
                    if not self.logged_pose:
                        self.logged_pose = True
                        log.info("aircraft pose %s", ", ".join(f"{v:.6f}" for v in vals))
                elif req == REQ_DOME_POSE and self.placed:
                    self._check_placement(vals)
            elif rid == RECV_ASSIGNED_OBJECT_ID and len(data) >= 8:
                req, obj = struct.unpack_from("<2I", data, 0)
                log.info("assigned object id %s for request %s", obj, req)
                if req == REQ_SPAWN:
                    self.obj = obj
                    self.pending_since = None
                    self._set(visible=True)
                    self.sc.request_pose(REQ_DOME_POSE, obj, PERIOD_ONCE)
                elif req == REQ_SPAWN_TEST:
                    self.test_obj = obj
                    self.pending_since = None
                    self._set(visible=True)
            elif rid in RECV_CAMERA_DATA_IDS and len(data) >= 84:
                self.cam_reply = parse_camera(data)
                log.debug("camera data %s", self.cam_reply)
            elif rid == RECV_EXCEPTION and len(data) >= 4:
                code = struct.unpack_from("<I", data, 0)[0]
                send_id, index = struct.unpack_from("<2I", data, 4) if len(data) >= 12 else (0, 0)
                name = EXCEPTION_NAMES.get(code, str(code))
                log.warning("SimConnect exception %s (%s) send_id=%s index=%s", code, name, send_id, index)
                self.last_exception = name
                if self.pending_since is not None and code in (22, 34, 35, 7):
                    self.pending_since = None
                    self._set(f"The sim couldn't create the dome ({name}). Check the package is in Community and "
                              "the sim was restarted after installing it.")
                else:
                    self._set(f"SimConnect reported {name}")
            elif rid not in (RECV_OPEN,):
                log.debug("message id %s (%d bytes)", rid, len(data))

    def _commands(self):
        try:
            while True:
                name, args = self.cmds.get_nowait()
                if name == "show":
                    self._place(force_spawn=self.obj is None)
                elif name == "hide":
                    self._remove()
                elif name in ("marker", "preview"):
                    self._spawn_test(name)
                elif name == "replace":  # offsets / orientation changed (args[0]=True: recreate, e.g. mirror)
                    if self.obj is not None:
                        self._place(force_spawn=bool(args and args[0]))
        except queue.Empty:
            pass

    def _dome_target(self):
        """(pose tuple, source text) where the dome should be, or (None, reason)."""
        if not self.pose:
            self.sc.request_pose(REQ_USER_POSE, USER_OBJECT, PERIOD_ONCE)
            deadline = time.monotonic() + 1.0
            while not self.pose and time.monotonic() < deadline:
                self._pump()
                time.sleep(0.02)
            if not self.pose:
                return None, "no aircraft data yet - load a flight first"
        lat, lon, alt, pitch, bank, hdg = self.pose
        source = "aircraft position + offsets"
        if self._use_camera():
            self.cam_reply = None
            if self.sc.camera_get():
                deadline = time.monotonic() + 0.6
                while self.cam_reply is None and time.monotonic() < deadline:
                    self._pump()
                    time.sleep(0.02)
            if self.cam_reply:
                x, y, z, fov = self.cam_reply
                cam = interpret_camera_world((x, y, z), self.pose)
                self._set(fov=fov)
                if cam:
                    lat, lon, alt = cam
                    source = "cockpit camera"
                else:
                    source = "aircraft position + offsets (camera isn't in the cockpit)"
            else:
                source = "aircraft position + offsets (camera position unavailable)"
        f, r, u = self._offsets()
        lat, lon, alt = offset_position(lat, lon, alt, hdg, f, r, u)
        if self.s.get("orientation", "aircraft") == "level":
            pitch, bank = 0.0, 0.0
        return (lat, lon, alt, pitch, bank, hdg), source

    def _place(self, force_spawn=False):
        target, source = self._dome_target()
        log.info("target %s via %s", target, source)
        if target is None:
            self.pending_since = None
            self._set(f"Can't place the dome: {source}")
            return
        if force_spawn or self.respawn_mode or self.obj is None:
            if self.obj is not None:
                self.sc.remove(self.obj)
                self.obj = None
            if not self.sc.spawn(self._title(), target):
                self.pending_since = None
                self._set("SimConnect refused the request to create the dome (see dome.log).")
                return
        else:
            self.sc.set_pose(self.obj, target)
            self.sc.request_pose(REQ_DOME_POSE, self.obj, PERIOD_ONCE)
        self.placed = target
        self.last_follow = time.monotonic()
        self._set(f"Dome placed at the {source}", source=source)

    def _check_placement(self, actual):
        target = self.placed
        d = distance_m(target[:3], actual[:3])
        log.info("dome readback %s (%.2f m from target)", ", ".join(f"{v:.6f}" for v in actual), d)
        if d > 1.0:
            dz = (actual[2] - target[2]) * FT
            if abs(dz) > 1.0 and distance_m(target[:2] + (0.0,), actual[:2] + (0.0,)) < 1.0:
                self._set(f"The sim moved the dome {dz:+.1f} m vertically (it may be snapping it to the ground). "
                          "Try it with the aircraft in slew mode or paused in the air.", clamped=True)
            elif not self.respawn_mode:
                # moving the object in place didn't work: recreate it on every change instead
                self.respawn_mode = True
                self._place(force_spawn=True)
        else:
            self._set(clamped=False)

    def check_pending(self):
        """Called by the GUI: report a show request the sim never answered."""
        if self.pending_since is not None and time.monotonic() - self.pending_since > 6:
            self.pending_since = None
            log.warning("no answer to the show request")
            self._set("The sim didn't answer the request to create the dome. Check dome.log (Open log) - the "
                      "package may not be loaded (restart the sim after installing).")

    def _follow(self):
        if self.obj is None or not self.s.get("follow", True) or not self.pose:
            return
        now = time.monotonic()
        if now - self.last_follow < 1.0:
            return
        self.last_follow = now
        target, _ = self._dome_target()
        if target and self.placed and (distance_m(target[:3], self.placed[:3]) > 0.3
                                       or abs(target[5] - self.placed[5]) > 0.2):
            self._place()

    def _spawn_test(self, kind):
        """Diagnostics: a solid cube 30 m ahead, or the whole dome ahead of you seen from outside."""
        from .dome import TITLE_MARKER
        target, source = self._dome_target()
        if target is None:
            self._set(f"Can't place it: {source}")
            return
        if self.obj is not None:
            self.sc.remove(self.obj)
            self.obj, self.placed = None, None
        if self.test_obj is not None:
            self.sc.remove(self.test_obj)
            self.test_obj = None
        lat, lon, alt, pitch, bank, hdg = target
        ahead = 30.0 if kind == "marker" else 3.0 * float(self.s.get("radius", 120.0))
        lat, lon, alt = offset_position(lat, lon, alt, hdg, ahead, 0.0, 0.0)
        title = TITLE_MARKER if kind == "marker" else self._title()
        pose = (lat, lon, alt, 0.0, 0.0, hdg)
        log.info("test %s: %s at %s (%.0f m ahead of the %s)", kind, title, pose, ahead, source)
        self.pending_since = time.monotonic()
        self.test_kind = kind
        if not self.sc.spawn(title, pose, REQ_SPAWN_TEST):
            self.pending_since = None
            self._set("SimConnect refused the request (see dome.log).")
            return
        what = "a magenta 4 m cube 30 m straight ahead" if kind == "marker" else \
            f"the dome {ahead:.0f} m straight ahead, seen from outside"
        self._set(f"Test: look for {what}. Press Hide dome to remove it.", source=f"test ({kind})")

    def _remove(self):
        if self.obj is not None and self.sc:
            self.sc.remove(self.obj)
        if self.test_obj is not None and self.sc:
            self.sc.remove(self.test_obj)
        self.obj, self.placed, self.test_obj = None, None, None
        self._set("Dome hidden", visible=False)
