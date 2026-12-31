"""Build the Tenth Slicer logo as SVG from its geometry.

The mark is a block of sliced powder layers seen from above at an angle, with the
laser hatching its top layer: the one thing an SLS printer does, layer after layer.
White layers on a graphite tile, laser orange for the beam. Coordinates are in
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


def icon_svg() -> str:
    body = "\n".join(mark(56, 54))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 112 110">
<defs><linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#2f2e36"/><stop offset="1" stop-color="#1b1a20"/></linearGradient></defs>
<rect x="0" y="0" width="112" height="110" rx="24" fill="url(#tile)"/>
<rect x="0.75" y="0.75" width="110.5" height="108.5" rx="23.3" fill="none" stroke="#ffffff" stroke-opacity="0.09"
 stroke-width="1.5"/>
{body}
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
