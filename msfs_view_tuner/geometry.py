"""Starting-point calculator for a wrap-around screen layout.

Seen from above, eye at the origin looking straight at the centre screen.
The side screen is hinged at the edge of the centre screen (after the bezel
gap) and folded towards the pilot by `wrap_deg` (0 = flat, 90 = at right angles).
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class WrapResult:
    centre_fov: float        # horizontal angle the centre screen covers from the eye
    side_direction: float    # direction from the eye to the side screen's centre  -> starting lateral offset
    side_fov: float          # horizontal angle the side screen covers from the eye
    side_plane: float        # angle of the side screen's surface (= wrap angle)
    total_fov: float         # total horizontal field covered by all three screens


def wrap(eye_dist, centre_width, side_width, wrap_deg, gap=0.0) -> WrapResult:
    if eye_dist <= 0 or centre_width <= 0 or side_width <= 0:
        raise ValueError("Distances and widths must be positive.")
    th = math.radians(wrap_deg)
    hx, hy = centre_width / 2 + gap, eye_dist                    # hinge (inner edge of side screen)
    ux, uy = math.cos(th), -math.sin(th)                         # direction along the side screen
    fx, fy = hx + side_width * ux, hy + side_width * uy          # far edge
    cx, cy = hx + side_width / 2 * ux, hy + side_width / 2 * uy  # centre
    if fy <= 0:
        raise ValueError("The far edge of the side screen ends up beside or behind your eye.")
    a_inner = math.degrees(math.atan2(hx, hy))
    a_outer = math.degrees(math.atan2(fx, fy))
    centre_fov = 2 * math.degrees(math.atan2(centre_width / 2, eye_dist))
    return WrapResult(
        centre_fov=centre_fov,
        side_direction=math.degrees(math.atan2(cx, cy)),
        side_fov=a_outer - a_inner,
        side_plane=wrap_deg,
        total_fov=2 * a_outer,
    )


# ------------------------------------------------------------------------------------------ camera zoom
# MSFS keeps the VERTICAL field of view fixed and widens or narrows the horizontal one to suit each window's
# shape, so every render window shares the main camera's vertical FOV. The picture is life-size when that
# vertical FOV equals the angle your screen really covers vertically from your eye.
#
# The Camera panel "Zoom level" (0-100) has no published formula. This community measurement of the default
# cockpit camera (16:9 window, horizontal FOV in degrees by zoom level) is turned into vertical FOV and
# interpolated on tan(vFOV/2), which is close to linear in the slider. 50 is the aircraft's own default
# (cameras.cfg InitialZoom), so add-ons with a different InitialZoom shift the scale.
MSFS_ZOOM_TABLE_16_9 = (
    (0, 106), (5, 103), (10, 101), (15, 98), (20, 96), (25, 93), (30, 90), (35, 87), (40, 84), (45, 81),
    (50, 78), (55, 74), (60, 69), (65, 65), (70, 60), (75, 56), (80, 51), (85, 46), (90, 41), (95, 36), (100, 30))


def vfov_from_hfov(hfov_deg, aspect):
    """Vertical FOV of a window `aspect` (= width/height) wide that shows `hfov_deg` across."""
    return 2 * math.degrees(math.atan(math.tan(math.radians(hfov_deg) / 2) / aspect))


def hfov_from_vfov(vfov_deg, aspect):
    return 2 * math.degrees(math.atan(math.tan(math.radians(vfov_deg) / 2) * aspect))


def _zoom_curve():
    return [(z, math.tan(math.radians(vfov_from_hfov(h, 16 / 9)) / 2)) for z, h in MSFS_ZOOM_TABLE_16_9]


def msfs_zoom_for_vfov(vfov_deg):
    """Estimated Camera panel zoom level (0-100) for a vertical FOV, and whether it had to be clamped."""
    t = math.tan(math.radians(vfov_deg) / 2)
    curve = _zoom_curve()                       # tan falls as the zoom level rises
    if t >= curve[0][1]:
        return 0.0, True
    if t <= curve[-1][1]:
        return 100.0, True
    for (z0, t0), (z1, t1) in zip(curve, curve[1:]):
        if t1 <= t <= t0:
            return z0 + (t0 - t) / (t0 - t1) * (z1 - z0), False
    return 50.0, True   # unreachable


def vfov_for_msfs_zoom(zoom):
    curve = _zoom_curve()
    zoom = min(100.0, max(0.0, zoom))
    for (z0, t0), (z1, t1) in zip(curve, curve[1:]):
        if z0 <= zoom <= z1:
            t = t0 + (zoom - z0) / (z1 - z0) * (t1 - t0)
            return 2 * math.degrees(math.atan(t))
    return 2 * math.degrees(math.atan(curve[-1][1]))


@dataclass
class ZoomResult:
    vfov: float              # vertical FOV the sim should use, degrees (= what the centre screen really covers)
    vfov_rad: float          # same in radians: the "Fov" value in Developer Mode > Camera Infos
    centre_hfov: float       # horizontal FOV the centre window then shows
    msfs_zoom: float         # estimated Camera panel zoom level (default aircraft cameras)
    msfs_clamped: bool       # needed value is outside 0-100
    side_vfov: float | None  # vertical angle the side screen covers at its centre (None if no height given)
    side_scale: float | None # side picture size vs life-size with the shared vertical FOV (1.0 = perfect)


def zoom(eye_dist, centre_width, centre_height, side_width=0.0, side_height=0.0, wrap_deg=0.0, gap=0.0) -> ZoomResult:
    if eye_dist <= 0 or centre_width <= 0 or centre_height <= 0:
        raise ValueError("Eye distance and centre screen width and height must be positive.")
    v = 2 * math.degrees(math.atan2(centre_height / 2, eye_dist))
    z, clamped = msfs_zoom_for_vfov(v)
    side_v = side_scale = None
    if side_width > 0 and side_height > 0:
        th = math.radians(wrap_deg)
        cx = centre_width / 2 + gap + side_width / 2 * math.cos(th)
        cy = eye_dist - side_width / 2 * math.sin(th)
        if cy <= 0:
            raise ValueError("The side screen ends up beside or behind your eye.")
        side_v = 2 * math.degrees(math.atan2(side_height / 2, math.hypot(cx, cy)))
        # how big things look on the side screen compared with real life, with the vertical FOV shared
        side_scale = math.tan(math.radians(side_v) / 2) / math.tan(math.radians(v) / 2)
    return ZoomResult(vfov=v, vfov_rad=math.radians(v),
                      centre_hfov=2 * math.degrees(math.atan2(centre_width / 2, eye_dist)),
                      msfs_zoom=z, msfs_clamped=clamped, side_vfov=side_v, side_scale=side_scale)
