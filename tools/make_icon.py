"""Draws the MSFS View Tuner icon (three wrap-around screens joined by one unbroken horizon line).

Run:  python tools/make_icon.py   ->  msfs_view_tuner/assets/icon.ico and icon.png
Needs Pillow (only for regenerating the icon; the app itself doesn't).
"""
import os

from PIL import Image, ImageDraw

S = 1024  # draw large, scale down for smooth edges
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "msfs_view_tuner", "assets")

BG_TOP, BG_BOTTOM = (24, 38, 58), (10, 16, 26)
FRAME = (210, 222, 236)
GLASS_TOP, GLASS_BOTTOM = (64, 128, 196), (32, 70, 118)
GROUND = (52, 84, 60)
LINE = (60, 255, 140)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def draw():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # rounded tile with a vertical gradient
    grad = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grad)
    for y in range(S):
        gd.line([(0, y), (S, y)], fill=lerp(BG_TOP, BG_BOTTOM, y / S) + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.2), fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)

    horizon = int(S * 0.53)
    # three screens seen from the pilot seat: centre face-on, sides angled in (trapezoids)
    screens = [
        [(int(S * 0.07), int(S * 0.24)), (int(S * 0.31), int(S * 0.30)), (int(S * 0.31), int(S * 0.74)), (int(S * 0.07), int(S * 0.80))],
        [(int(S * 0.34), int(S * 0.30)), (int(S * 0.66), int(S * 0.30)), (int(S * 0.66), int(S * 0.74)), (int(S * 0.34), int(S * 0.74))],
        [(int(S * 0.69), int(S * 0.30)), (int(S * 0.93), int(S * 0.24)), (int(S * 0.93), int(S * 0.80)), (int(S * 0.69), int(S * 0.74))],
    ]
    for quad in screens:
        # glass: sky gradient above the horizon, ground below, clipped to the screen shape
        sm = Image.new("L", (S, S), 0)
        ImageDraw.Draw(sm).polygon(quad, fill=255)
        glass = Image.new("RGBA", (S, S))
        g = ImageDraw.Draw(glass)
        top = min(p[1] for p in quad)
        for y in range(top, horizon):
            g.line([(0, y), (S, y)], fill=lerp(GLASS_TOP, GLASS_BOTTOM, (y - top) / max(1, horizon - top)) + (255,))
        g.rectangle([0, horizon, S, S], fill=GROUND + (255,))
        img.paste(glass, (0, 0), sm)
        d.polygon(quad, outline=FRAME + (255,), width=int(S * 0.022))

    # the unbroken horizon line across all three screens - what the tool is for
    w = int(S * 0.03)
    d.line([(int(S * 0.07), horizon), (int(S * 0.93), horizon)], fill=LINE + (255,), width=w)
    # small crosshair on the centre screen
    cx, cy, r = S // 2, horizon, int(S * 0.07)
    d.line([(cx, cy - r), (cx, cy + r)], fill=LINE + (255,), width=int(w * 0.7))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=LINE + (255,), width=int(w * 0.6))
    return img


def main():
    os.makedirs(OUT, exist_ok=True)
    img = draw()
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    img.resize((256, 256), Image.LANCZOS).save(os.path.join(OUT, "icon.ico"), sizes=[(n, n) for n in sizes])
    img.resize((256, 256), Image.LANCZOS).save(os.path.join(OUT, "icon.png"))
    img.resize((64, 64), Image.LANCZOS).save(os.path.join(OUT, "icon64.png"))
    print("wrote", OUT)


if __name__ == "__main__":
    main()
