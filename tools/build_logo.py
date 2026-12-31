"""Build the Tenth Slicer logo as SVG from its geometry.

The mark is a block of sliced powder layers seen from above at an angle, with the
laser hatching its top layer: the one thing an SLS printer does, layer after layer.
The app icon draws it as frosted glass on a graphite tile with a glass rim, lit from
above, with the laser glowing under the frosted top. The plain mark (for the window
header) stays flat white so the app can tint it. Coordinates are in
design units on a 112 x 110 tile (the app draws the icon at that ratio).

    python tools/build_logo.py      # writes src/xeroform/gui/assets/*.svg

Writes (the file names stay, so the app and installers find them):
  xeroform-icon.svg  the mark on the graphite rounded tile (app icon)
  xeroform-mark.svg  the mark alone, transparent; white parts are tinted by the app
"""

import math
import os

ASSETS = os.path.join(os.path.dirname(__file__), os.pardir, "src", "xeroform", "gui", "assets")

LASER = "#ff9f75"  # the app's accent in dark mode
HATCH = "#f28a5c"  # the app's accent in light mode
LAYERS = 7
THICK = 4.0  # height of one layer, with a 1.2 gap showing between layers
SIDE = 27.0  # length of a block edge
COS30 = math.cos(math.radians(30))


def _point(cx: float, cy: float, x: float, y: float, z: float) -> tuple[float, float]:
    """Isometric: x to the lower right, y to the lower left, z up."""
    return cx + (x - y) * SIDE * COS30, cy + (x + y) * SIDE * 0.5 - z


def _poly(points, **attrs) -> str:
    d = "M" + " L".join(f"{x:.2f} {y:.2f}" for x, y in points) + " Z"
    extra = "".join(f' {k.replace("_", "-")}="{v}"' for k, v in attrs.items())
    return f'<path d="{d}"{extra}/>'


def mark(cx: float, cy: float) -> list[str]:
    out = []
    for i in range(LAYERS):
        z0, z1 = i * THICK, i * THICK + THICK - 1.2
        p = lambda x, y, z: _point(cx, cy, x, y, z)  # noqa: E731
        left = [p(0, 1, z0), p(1, 1, z0), p(1, 1, z1), p(0, 1, z1)]
        right = [p(1, 1, z0), p(1, 0, z0), p(1, 0, z1), p(1, 1, z1)]
        out.append(_poly(left, fill="#fff", fill_opacity=f"{0.50 + 0.06 * i:.2f}"))
        out.append(_poly(right, fill="#fff", fill_opacity=f"{0.30 + 0.06 * i:.2f}"))
    top = LAYERS * THICK - 1.2
    p = lambda x, y: _point(cx, cy, x, y, top)  # noqa: E731
    out.append(_poly([p(0, 0), p(1, 0), p(1, 1), p(0, 1)], fill="#fff"))
    # the laser has hatched most of the top layer and is partway along the next line
    lines = 7
    for k in range(1, lines + 1):
        f = k / (lines + 1)
        end = 1.0 if k < lines else 0.5
        (x1, y1), (x2, y2) = p(f, 0.06), p(f, end)
        out.append(
            f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
            f'stroke="{HATCH}" stroke-width="1.5" stroke-linecap="round"/>'
        )
    tx, ty = p(lines / (lines + 1), 0.5)
    out.append(
        f'<line x1="{tx:.2f}" y1="6" x2="{tx:.2f}" y2="{ty:.2f}" stroke="{LASER}" '
        f'stroke-width="1.6" stroke-linecap="round"/>'
    )
    out.append(f'<circle cx="{tx:.2f}" cy="{ty:.2f}" r="2.8" fill="{LASER}"/>')
    return out


def _glass_block(cx: float, cy: float) -> list[str]:
    """The block as frosted glass: layers you can half see through, lit from above, the laser under a frosted top."""
    out = []
    for i in range(LAYERS):
        z0, z1 = i * THICK, i * THICK + THICK - 1.2
        p = lambda x, y, z: _point(cx, cy, x, y, z)  # noqa: E731
        left = [p(0, 1, z0), p(1, 1, z0), p(1, 1, z1), p(0, 1, z1)]
        right = [p(1, 1, z0), p(1, 0, z0), p(1, 0, z1), p(1, 1, z1)]
        lift = 0.05 * i  # higher layers catch more light
        out.append(_poly(left, fill="url(#glassL)", fill_opacity=f"{0.62 + lift:.2f}"))
        out.append(_poly(right, fill="url(#glassR)", fill_opacity=f"{0.50 + lift:.2f}"))
        # a thin bright edge along the top of each slab, like the rim of a glass sheet
        (ax, ay), (bx, by), (dx, dy) = p(0, 1, z1), p(1, 1, z1), p(1, 0, z1)
        out.append(
            f'<path d="M{ax:.2f} {ay:.2f} L{bx:.2f} {by:.2f} L{dx:.2f} {dy:.2f}" fill="none" stroke="#ffffff" '
            f'stroke-opacity="{0.35 + lift:.2f}" stroke-width="0.6" stroke-linejoin="round"/>'
        )
    top = LAYERS * THICK - 1.2
    p = lambda x, y: _point(cx, cy, x, y, top)  # noqa: E731
    face = [p(0, 0), p(1, 0), p(1, 1), p(0, 1)]
    out.append(_poly(face, fill="url(#frostTop)"))
    lines = 7
    for k in range(1, lines + 1):
        f = k / (lines + 1)
        end = 1.0 if k < lines else 0.5
        (x1, y1), (x2, y2) = p(f, 0.06), p(f, end)
        # a soft glow under each line, then the line: light seen through frosted glass
        out.append(
            f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{LASER}" '
            f'stroke-opacity="0.28" stroke-width="3.2" stroke-linecap="round"/>'
        )
        out.append(
            f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{HATCH}" '
            f'stroke-width="1.3" stroke-linecap="round"/>'
        )
    out.append(_poly(face, fill="url(#frostSheen)"))  # the frost over the hatching
    (ax, ay), (bx, by), (dx, dy), (ex, ey) = face
    out.append(
        f'<path d="M{ex:.2f} {ey:.2f} L{ax:.2f} {ay:.2f} L{bx:.2f} {by:.2f}" fill="none" stroke="#ffffff" '
        f'stroke-opacity="0.9" stroke-width="0.8" stroke-linejoin="round"/>'
    )
    tx, ty = p(lines / (lines + 1), 0.5)
    out.append(
        f'<line x1="{tx:.2f}" y1="7" x2="{tx:.2f}" y2="{ty:.2f}" stroke="url(#beam)" '
        f'stroke-width="1.7" stroke-linecap="round"/>'
    )
    out.append(f'<circle cx="{tx:.2f}" cy="{ty:.2f}" r="5.5" fill="url(#spot)"/>')
    out.append(f'<circle cx="{tx:.2f}" cy="{ty:.2f}" r="2.2" fill="#fff4ee"/>')
    return out


def icon_svg() -> str:
    """The app icon: frosted glass layers on a graphite tile with a glass rim, lit from the top."""
    cx, cy = 56, 54
    base = _point(cx, cy, 0.5, 0.5, 0)
    beam_end = _point(cx, cy, 7 / 8, 0.5, LAYERS * THICK - 1.2)[1]
    body = "\n".join(_glass_block(cx, cy))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 112 110">
<defs>
<linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#3a3942"/><stop offset="0.55" stop-color="#25242b"/><stop offset="1" stop-color="#18171c"/>
</linearGradient>
<radialGradient id="glow" cx="{base[0]:.1f}" cy="{base[1] - 6:.1f}" r="46" gradientUnits="userSpaceOnUse">
<stop offset="0" stop-color="{LASER}" stop-opacity="0.30"/><stop offset="1" stop-color="{LASER}" stop-opacity="0"/>
</radialGradient>
<linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.16"/><stop offset="0.45" stop-color="#ffffff" stop-opacity="0.03"/>
<stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
</linearGradient>
<linearGradient id="rim" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.38"/><stop offset="0.5" stop-color="#ffffff" stop-opacity="0.06"/>
<stop offset="1" stop-color="#ffffff" stop-opacity="0.10"/>
</linearGradient>
<linearGradient id="glassL" x1="0" y1="0" x2="1" y2="0">
<stop offset="0" stop-color="#e9edf5"/><stop offset="1" stop-color="#b9bfcc"/>
</linearGradient>
<linearGradient id="glassR" x1="0" y1="0" x2="1" y2="0">
<stop offset="0" stop-color="#9ea4b2"/><stop offset="1" stop-color="#6d7280"/>
</linearGradient>
<linearGradient id="frostTop" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#dde2ec"/>
</linearGradient>
<linearGradient id="frostSheen" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.42"/><stop offset="0.6" stop-color="#ffffff" stop-opacity="0.12"/>
<stop offset="1" stop-color="#ffffff" stop-opacity="0.28"/>
</linearGradient>
<linearGradient id="beam" x1="0" y1="7" x2="0" y2="{beam_end:.1f}" gradientUnits="userSpaceOnUse">
<stop offset="0" stop-color="{LASER}" stop-opacity="0"/><stop offset="1" stop-color="{LASER}"/>
</linearGradient>
<radialGradient id="spot" cx="0.5" cy="0.5" r="0.5">
<stop offset="0" stop-color="{LASER}" stop-opacity="0.95"/><stop offset="1" stop-color="{LASER}" stop-opacity="0"/>
</radialGradient>
</defs>
<rect x="0" y="0" width="112" height="110" rx="24" fill="url(#tile)"/>
<rect x="0" y="0" width="112" height="110" rx="24" fill="url(#glow)"/>
<ellipse cx="{base[0]:.1f}" cy="{base[1] + 3:.1f}" rx="22" ry="5.5" fill="#000000" fill-opacity="0.22"/>
{body}
<path d="M24 0 H88 A24 24 0 0 1 112 24 V40 C80 50 32 50 0 40 V24 A24 24 0 0 1 24 0 Z" fill="url(#sheen)"/>
<rect x="0.7" y="0.7" width="110.6" height="108.6" rx="23.3" fill="none" stroke="url(#rim)" stroke-width="1.4"/>
</svg>
"""


def mark_svg() -> str:
    # the block spans about 47 x 61 units; a tight box keeps the header logo the right size
    body = "\n".join(mark(26, 46))
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 2 52 74">\n{body}\n</svg>\n'


if __name__ == "__main__":
    for name, svg in (("xeroform-icon.svg", icon_svg()), ("xeroform-mark.svg", mark_svg())):
        with open(os.path.join(ASSETS, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(svg)
        print("wrote", name)
