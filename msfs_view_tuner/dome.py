"""Calibration dome: a world-locked wireframe sphere drawn inside the sim.

The dome is centred on the pilot's eye. Lines of constant yaw (left/right) and
pitch (up/down) are drawn every few degrees with numbered labels, so every
render window shows the same grid through its own camera. If the views are set
up correctly, the lines run unbroken across the screen seams and the numbers
sit where the geometry says they should.

This module builds the MSFS package (glTF model + config files) in pure
Python, so no SDK or compiler is needed. Untextured glTF with a layout.json is
loaded by the sim as-is.

Coordinates follow glTF: +Y up, +Z forward (front of the object), -X right.
Yaw is positive to the right, pitch positive up, both in degrees.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import struct
import time
import uuid

from . import __version__

PACKAGE_NAME = "mvt-calibration-dome"
TITLE = "MVT Calibration Dome"
TITLE_MIRRORED = "MVT Calibration Dome Mirrored"
TITLE_MARKER = "MVT Test Marker"
DEFAULT_RADIUS = 120.0  # metres: far enough that small eye-position errors barely matter

# colours (linear RGB)
COLOURS = {
    "minor": (0.15, 0.85, 0.35),   # every 5°
    "major": (0.20, 1.00, 0.45),   # every 10°
    "key": (0.10, 0.75, 1.00),     # 0°, ±30°, ±60°, ±90° ...
    "horizon": (1.00, 0.20, 0.90), # pitch 0
    "label": (1.00, 0.90, 0.20),
    "marker": (1.00, 0.10, 0.60),
}
# line widths in degrees of arc
WIDTHS = {"minor": 0.05, "major": 0.09, "key": 0.14, "horizon": 0.18}

PITCH_MIN, PITCH_MAX = -40, 50


# ------------------------------------------------------------------------------------------ vector maths

def direction(yaw_deg, pitch_deg, mirror=False):
    """Unit vector for a yaw/pitch, in glTF axes (right = -X unless mirrored)."""
    y, p = math.radians(yaw_deg), math.radians(pitch_deg)
    sx = 1.0 if mirror else -1.0
    return (sx * math.sin(y) * math.cos(p), math.sin(p), math.cos(y) * math.cos(p))


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    n = math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2) or 1.0
    return (a[0] / n, a[1] / n, a[2] / n)


def angle_between(a, b):
    d = max(-1.0, min(1.0, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]))
    return math.degrees(math.acos(d))


class Mesh:
    """Triangle soup grouped by colour class."""

    def __init__(self):
        self.parts = {}  # class -> (positions list, normals list, indices list)

    def _part(self, cls):
        return self.parts.setdefault(cls, ([], [], []))

    def quad(self, cls, a, b, c, d):
        pos, nrm, idx = self._part(cls)
        base = len(pos)
        for v in (a, b, c, d):
            pos.append(v)
            nrm.append(_norm(_mul(v, -1.0)))  # facing the centre (the viewer)
        idx.extend((base, base + 1, base + 2, base, base + 2, base + 3))

    def ribbon(self, cls, points, width):
        """A strip of quads along a polyline lying on the sphere, `width` metres wide."""
        for i in range(len(points) - 1):
            p0, p1 = points[i], points[i + 1]
            t = _norm(_sub(p1, p0))
            n0 = _mul(_norm(_cross(t, p0)), width / 2)
            n1 = _mul(_norm(_cross(t, p1)), width / 2)
            self.quad(cls, _sub(p0, n0), _add(p0, n0), _add(p1, n1), _sub(p1, n1))

    def box(self, cls, size):
        """A solid cube centred on the origin (used by the test marker)."""
        h = size / 2
        c = [(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)]
        for a, b, cc, d in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)):
            self.quad(cls, c[a], c[b], c[cc], c[d])

    def counts(self):
        return {k: (len(v[0]), len(v[2]) // 3) for k, v in self.parts.items()}


# ------------------------------------------------------------------------------------------ 7-segment labels

#  segments:  a = top, b = top-right, c = bottom-right, d = bottom, e = bottom-left, f = top-left, g = middle
SEGMENTS = {
    "0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd",
    "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg", "-": "g",
}
# (x0, y0, x1, y1) of each segment in a 1 x 2 cell, origin bottom-left
SEG_BOX = {
    "a": (0.0, 1.85, 1.0, 2.0), "b": (0.85, 1.0, 1.0, 2.0), "c": (0.85, 0.0, 1.0, 1.0),
    "d": (0.0, 0.0, 1.0, 0.15), "e": (0.0, 0.0, 0.15, 1.0), "f": (0.0, 1.0, 0.15, 2.0),
    "g": (0.0, 0.925, 1.0, 1.075),
}


def label(mesh, text, yaw, pitch, radius, height_deg=1.1, mirror=False, anchor="center"):
    """Draw `text` (digits and '-') on the sphere, centred (or left/right-anchored) at yaw/pitch."""
    centre = _mul(direction(yaw, pitch, mirror), radius)
    # screen-right and screen-up directions at that point, as seen from the centre
    right = _norm(_sub(direction(yaw + 0.01, pitch, mirror), direction(yaw - 0.01, pitch, mirror)))
    up = _norm(_sub(direction(yaw, pitch + 0.01, mirror), direction(yaw, pitch - 0.01, mirror)))
    if mirror:
        right = _mul(right, -1.0)  # keep text readable even if the sim flips X
    h = radius * math.radians(height_deg) / 2.0  # one cell unit = half the text height
    adv = 1.5
    total = adv * len(text) - 0.5
    x0 = {"center": -total / 2, "left": 0.0, "right": -total}[anchor]
    y0 = -1.0
    for i, ch in enumerate(text):
        for seg in SEGMENTS.get(ch, ""):
            bx0, by0, bx1, by1 = SEG_BOX[seg]
            cx0, cx1 = x0 + i * adv + bx0, x0 + i * adv + bx1
            cy0, cy1 = y0 + by0, y0 + by1

            def pt(u, v):
                return _add(centre, _add(_mul(right, u * h), _mul(up, v * h)))
            mesh.quad("label", pt(cx0, cy0), pt(cx1, cy0), pt(cx1, cy1), pt(cx0, cy1))


# ------------------------------------------------------------------------------------------ dome geometry

def yaw_class(yaw):
    if yaw % 30 == 0:
        return "key"
    return "major" if yaw % 10 == 0 else "minor"


def pitch_class(pitch):
    if pitch == 0:
        return "horizon"
    if pitch % 30 == 0:
        return "key"
    return "major" if pitch % 10 == 0 else "minor"


def build_mesh(radius=DEFAULT_RADIUS, mirror=False, step=1.0):
    mesh = Mesh()
    w = {k: radius * math.radians(v) for k, v in WIDTHS.items()}
    # lines of constant yaw (vertical lines on screen)
    for yaw in range(-180, 180, 5):
        n = int((PITCH_MAX - PITCH_MIN) / step)
        pts = [_mul(direction(yaw, PITCH_MIN + i * step, mirror), radius) for i in range(n + 1)]
        mesh.ribbon(yaw_class(yaw), pts, w[yaw_class(yaw)])
    # lines of constant pitch (horizontal lines on screen)
    for pitch in range(PITCH_MIN, PITCH_MAX + 1, 5):
        n = int(360 / step)
        pts = [_mul(direction(-180 + i * step, pitch, mirror), radius) for i in range(n + 1)]
        mesh.ribbon(pitch_class(pitch), pts, w[pitch_class(pitch)])
    # yaw labels just above and below the horizon, every 10°
    for yaw in range(-170, 181, 10):
        txt = str(yaw if yaw != 180 else 180)
        label(mesh, txt, yaw, 1.2, radius, mirror=mirror)
        label(mesh, txt, yaw, -2.3, radius, mirror=mirror)
    # pitch labels next to the key yaw lines
    for yaw in range(-150, 181, 30):
        for pitch in range(PITCH_MIN, PITCH_MAX + 1, 10):
            if pitch != 0:
                label(mesh, str(pitch), yaw + 0.6, pitch + 0.4, radius, height_deg=0.9, mirror=mirror, anchor="left")
    return mesh


# ------------------------------------------------------------------------------------------ glTF writer

def write_gltf(mesh: Mesh, folder: str, name: str):
    """Write <name>.gltf + <name>.bin. Returns the two paths."""
    blob = bytearray()
    buffer_views, accessors, materials, primitives = [], [], [], []

    def add_view(data: bytes, target):
        while len(blob) % 4:
            blob.append(0)
        off = len(blob)
        blob.extend(data)
        buffer_views.append({"buffer": 0, "byteOffset": off, "byteLength": len(data), "target": target})
        return len(buffer_views) - 1

    chunks = []
    for cls in ("minor", "major", "key", "horizon", "label", "marker"):
        if cls not in mesh.parts:
            continue
        pos, nrm, idx = mesh.parts[cls]
        # quads were added 4 vertices / 6 indices at a time: split on quad boundaries so every
        # primitive stays under 65,536 vertices and can use 16-bit indices
        per = 60000 // 4
        nquads = len(pos) // 4
        for q0 in range(0, nquads, per):
            q1 = min(nquads, q0 + per)
            v0 = q0 * 4
            chunks.append((cls, pos[v0:q1 * 4], nrm[v0:q1 * 4], [i - v0 for i in idx[q0 * 6:q1 * 6]]))

    material_of = {}
    for cls, pos, nrm, idx in chunks:
        pv = add_view(b"".join(struct.pack("<3f", *p) for p in pos), 34962)
        mins = [min(p[i] for p in pos) for i in range(3)]
        maxs = [max(p[i] for p in pos) for i in range(3)]
        accessors.append({"bufferView": pv, "componentType": 5126, "count": len(pos), "type": "VEC3",
                          "min": mins, "max": maxs})
        pa = len(accessors) - 1
        nv = add_view(b"".join(struct.pack("<3f", *n) for n in nrm), 34962)
        accessors.append({"bufferView": nv, "componentType": 5126, "count": len(nrm), "type": "VEC3"})
        na = len(accessors) - 1
        # texture coordinates and tangents aren't used, but some loaders expect them on every vertex
        uv = add_view(struct.pack(f"<{2 * len(pos)}f", *([0.0] * (2 * len(pos)))), 34962)
        accessors.append({"bufferView": uv, "componentType": 5126, "count": len(pos), "type": "VEC2"})
        ua = len(accessors) - 1
        tv = add_view(struct.pack("<4f", 1.0, 0.0, 0.0, 1.0) * len(pos), 34962)
        accessors.append({"bufferView": tv, "componentType": 5126, "count": len(pos), "type": "VEC4"})
        ta = len(accessors) - 1
        iv = add_view(struct.pack(f"<{len(idx)}H", *idx), 34963)
        accessors.append({"bufferView": iv, "componentType": 5123, "count": len(idx), "type": "SCALAR"})
        ia = len(accessors) - 1
        if cls not in material_of:
            r, g, b = COLOURS[cls]
            materials.append({
                "name": f"mvt_{cls}",
                "doubleSided": True,
                "pbrMetallicRoughness": {"baseColorFactor": [r, g, b, 1.0], "metallicFactor": 0.0,
                                         "roughnessFactor": 1.0},
                "emissiveFactor": [r, g, b],
            })
            material_of[cls] = len(materials) - 1
        primitives.append({"attributes": {"POSITION": pa, "NORMAL": na, "TEXCOORD_0": ua, "TANGENT": ta},
                           "indices": ia, "material": material_of[cls], "mode": 4})

    bin_name = f"{name}.bin"
    gltf = {
        "asset": {"version": "2.0", "generator": f"MSFS View Tuner {__version__}"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": name, "mesh": 0}],
        "meshes": [{"name": name, "primitives": primitives}],
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"uri": bin_name, "byteLength": len(blob)}],
    }
    gp, bp = os.path.join(folder, f"{name}.gltf"), os.path.join(folder, bin_name)
    with open(bp, "wb") as f:
        f.write(blob)
    with open(gp, "w", encoding="utf-8") as f:
        json.dump(gltf, f, separators=(",", ":"))
    return gp, bp


# ------------------------------------------------------------------------------------------ package writer

def _filetime(ts):
    return int(ts * 10_000_000) + 116444736000000000


def write_layout(pkg_dir):
    entries = []
    for dirpath, _, files in os.walk(pkg_dir):
        for fn in files:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, pkg_dir).replace(os.sep, "/")
            if rel in ("layout.json", "manifest.json"):
                continue
            st = os.stat(full)
            entries.append({"path": rel, "size": st.st_size, "date": _filetime(st.st_mtime)})
    entries.sort(key=lambda e: e["path"])
    with open(os.path.join(pkg_dir, "layout.json"), "w", encoding="utf-8") as f:
        json.dump({"content": entries}, f, indent=2)
    return len(entries)


def _simobject(pkg_dir, folder, title, radius, mirror, mesh=None):
    so = os.path.join(pkg_dir, "SimObjects", "Misc", folder)
    model = os.path.join(so, "model")
    os.makedirs(model, exist_ok=True)
    with open(os.path.join(so, "sim.cfg"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("[VERSION]\nMajor=1\nMinor=0\n\n"
                f"[fltsim.0]\ntitle={title}\nmodel=\"\"\ntexture=\"\"\n\n"
                "[General]\ncategory=StaticObject\nIgnoreObjectsCollision=1\n")
    with open(os.path.join(model, "model.cfg"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("[models]\nnormal=mvt_caldome.xml\n")
    guid = uuid.uuid5(uuid.NAMESPACE_URL, f"mvt-caldome-{folder}")
    with open(os.path.join(model, "mvt_caldome.xml"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n'
                f'<ModelInfo guid="{{{guid}}}" version="1.1">\n'
                '  <LODS>\n    <LOD minSize="0" ModelFile="mvt_caldome.gltf"/>\n  </LODS>\n'
                '</ModelInfo>\n')
    mesh = mesh or build_mesh(radius, mirror=mirror)
    write_gltf(mesh, model, "mvt_caldome")
    return mesh


def build_package(out_dir, radius=DEFAULT_RADIUS):
    """Create (or replace) the package folder `out_dir`. Returns a short summary."""
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)
    mesh = _simobject(out_dir, "MVT_CalDome", TITLE, radius, mirror=False)
    _simobject(out_dir, "MVT_CalDome_Mirrored", TITLE_MIRRORED, radius, mirror=True)
    marker = Mesh()
    marker.box("marker", 4.0)
    _simobject(out_dir, "MVT_TestMarker", TITLE_MARKER, radius, mirror=False, mesh=marker)
    manifest = {
        "dependencies": [],
        "content_type": "MISC",
        "title": "MSFS View Tuner - calibration dome",
        "manufacturer": "",
        "creator": "MSFS View Tuner",
        "package_version": __version__ if __version__.count(".") == 2 else "0.1.0",
        "minimum_game_version": "1.37.19",
        "release_notes": {"neutral": {"LastUpdate": time.strftime("%Y-%m-%d"),
                                      "OlderHistory": f"Wireframe calibration dome, radius {radius:g} m."}},
        "total_package_size": "0",
    }
    n = write_layout(out_dir)
    total = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(out_dir) for f in fs)
    manifest["total_package_size"] = str(total).zfill(20)
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    tris = sum(c[1] for c in mesh.counts().values())
    return f"{n} files, {total / 1e6:.1f} MB, {tris} triangles per dome"


# ------------------------------------------------------------------------------------------ finding Community

def community_from_usercfg(usercfg_text: str):
    """UserCfg.opt has a line like: InstalledPackagesPath "D:\\MSFS"."""
    for line in usercfg_text.splitlines():
        s = line.strip()
        if s.startswith("InstalledPackagesPath"):
            path = s[len("InstalledPackagesPath"):].strip().strip('"')
            if path:
                return os.path.join(path, "Community")
    return None


def is_installed(community_dir) -> bool:
    return bool(community_dir) and os.path.isfile(os.path.join(community_dir, PACKAGE_NAME, "manifest.json"))
