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
