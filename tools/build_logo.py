"""Build the Tenth Slicer logo as SVG from its geometry.

The mark is a block of sliced powder layers seen from above at an angle, with the
laser hatching its top layer: the one thing an SLS printer does, layer after layer.
The app icon draws it as layered glass on a graphite squircle with a thin specular
rim, lit from above: crisp edges and varied opacity, no glows or soft shadows. The plain mark (for the window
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


def _squircle(w: float, h: float, inset: float = 0.0, n: float = 4.6, steps: int = 96) -> str:
    """A continuous-curve rounded square (a superellipse), the shape of a macOS icon."""
    a, b = w / 2 - inset, h / 2 - inset
    pts = []
    for k in range(steps):
        t = 2 * math.pi * k / steps
        c, s = math.cos(t), math.sin(t)
        x = w / 2 + a * math.copysign(abs(c) ** (2 / n), c)
        y = h / 2 + b * math.copysign(abs(s) ** (2 / n), s)
        pts.append(f"{x:.2f} {y:.2f}")
    return "M" + " L".join(pts) + " Z"


def _edge(points, opacity: float, width: float = 0.6) -> str:
    d = "M" + " L".join(f"{x:.2f} {y:.2f}" for x, y in points)
    return (
        f'<path d="{d}" fill="none" stroke="#ffffff" stroke-opacity="{opacity:.2f}" '
        f'stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"/>'
    )


def _glass_block(cx: float, cy: float) -> list[str]:
    """The block as layered glass: crisp-edged translucent sheets, each a little clearer than
    the one above, under a frosted top sheet that the laser is hatching. No glows or soft
    shadows: Apple's icon guidance asks for clearly defined edges and varied opacity instead."""
    out = []
    for i in range(LAYERS):
        z0, z1 = i * THICK, i * THICK + THICK - 1.2
        p = lambda x, y, z: _point(cx, cy, x, y, z)  # noqa: E731
        left = [p(0, 1, z0), p(1, 1, z0), p(1, 1, z1), p(0, 1, z1)]
        right = [p(1, 1, z0), p(1, 0, z0), p(1, 0, z1), p(1, 1, z1)]
        lift = 0.045 * i  # higher sheets catch more light
        out.append(_poly(left, fill="url(#glassL)", fill_opacity=f"{0.58 + lift:.2f}"))
        out.append(_poly(right, fill="url(#glassR)", fill_opacity=f"{0.46 + lift:.2f}"))
        out.append(_edge([p(0, 1, z1), p(1, 1, z1), p(1, 0, z1)], 0.45 + lift))
    top = LAYERS * THICK - 1.2
    p = lambda x, y: _point(cx, cy, x, y, top)  # noqa: E731
    face = [p(0, 0), p(1, 0), p(1, 1), p(0, 1)]
    out.append(_poly(face, fill="url(#frostTop)"))
    lines = 7
    for k in range(1, lines + 1):
        f = k / (lines + 1)
        end = 1.0 if k < lines else 0.5
        (x1, y1), (x2, y2) = p(f, 0.06), p(f, end)
        out.append(
            f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{HATCH}" '
            f'stroke-width="1.45" stroke-linecap="round"/>'
        )
    out.append(_poly(face, fill="url(#frostSheen)"))  # the frost over the hatching
    out.append(_edge([face[3], face[0], face[1]], 0.95, 0.8))
    tx, ty = p(lines / (lines + 1), 0.5)
    out.append(
        f'<line x1="{tx:.2f}" y1="9" x2="{tx:.2f}" y2="{ty:.2f}" stroke="url(#beam)" '
        f'stroke-width="1.6" stroke-linecap="round"/>'
    )
    out.append(f'<circle cx="{tx:.2f}" cy="{ty:.2f}" r="2.3" fill="{LASER}"/>')
    out.append(f'<circle cx="{tx:.2f}" cy="{ty:.2f}" r="0.8" fill="#fff6f0"/>')
    return out


def icon_svg() -> str:
    """The app icon: layered glass on a graphite squircle, with a thin specular rim."""
    w, h = 112, 110
    cx, cy = 56, 51
    shape = _squircle(w, h)
    rim = _squircle(w, h, inset=0.7)
    beam_end = _point(cx, cy, 7 / 8, 0.5, LAYERS * THICK - 1.2)[1]
    body = "\n".join(_glass_block(cx, cy))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">
<defs>
<linearGradient id="tile" x1="0" y1="0" x2="0.35" y2="1">
<stop offset="0" stop-color="#43424c"/><stop offset="0.5" stop-color="#2a2930"/><stop offset="1" stop-color="#1a191e"/>
</linearGradient>
<linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.10"/><stop offset="0.55" stop-color="#ffffff" stop-opacity="0"/>
</linearGradient>
<linearGradient id="rim" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.42"/><stop offset="0.35" stop-color="#ffffff" stop-opacity="0.08"/>
<stop offset="0.8" stop-color="#ffffff" stop-opacity="0.04"/><stop offset="1" stop-color="#ffffff" stop-opacity="0.18"/>
</linearGradient>
<linearGradient id="glassL" x1="0" y1="0" x2="1" y2="0">
<stop offset="0" stop-color="#eef1f7"/><stop offset="1" stop-color="#bcc2ce"/>
</linearGradient>
<linearGradient id="glassR" x1="0" y1="0" x2="1" y2="0">
<stop offset="0" stop-color="#a3a9b6"/><stop offset="1" stop-color="#727785"/>
</linearGradient>
<linearGradient id="frostTop" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#e1e5ee"/>
</linearGradient>
<linearGradient id="frostSheen" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.40"/><stop offset="0.6" stop-color="#ffffff" stop-opacity="0.10"/>
<stop offset="1" stop-color="#ffffff" stop-opacity="0.26"/>
</linearGradient>
<linearGradient id="beam" x1="0" y1="9" x2="0" y2="{beam_end:.1f}" gradientUnits="userSpaceOnUse">
<stop offset="0" stop-color="{LASER}" stop-opacity="0"/><stop offset="1" stop-color="{LASER}"/>
</linearGradient>
</defs>
<path d="{shape}" fill="url(#tile)"/>
<path d="{shape}" fill="url(#sheen)"/>
{body}
<path d="{rim}" fill="none" stroke="url(#rim)" stroke-width="1.2"/>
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
