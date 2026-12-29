"""Generates the CM-1 cooling-module drawing set (vector PDF + PNG per sheet) and DXF cut files.
All geometry comes from ../cad/params.py so the drawings always match the CAD."""
import os, sys, math, datetime
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, Circle, Polygon, FancyBboxPatch, FancyArrowPatch, Arc
from matplotlib.backends.backend_pdf import PdfPages
import ezdxf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "cad"))
from params import *

OUT_PNG = os.path.join(HERE, "png"); os.makedirs(OUT_PNG, exist_ok=True)
OUT_DXF = os.path.join(HERE, "dxf"); os.makedirs(OUT_DXF, exist_ok=True)
DATE = "2026-11-22"
INK = "#1b1f24"; DIM = "#2f5d9e"; CUT = "#c0392b"; HID = "#8a8f96"; HOT = "#d9480f"; COLD = "#1c7ed6"; FILL = "#e9ecef"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8})


# ----------------------------------------------------------------------------- sheet helpers
import textwrap


def notes_block(ax, notes, x=165.0, ytop=128.0, width=78, fs=6.3, lh=3.5):
    ax.text(x, ytop, "NOTES", fontsize=7.5, weight="bold", va="top")
    y = ytop - 5.0
    for i, n in enumerate(notes):
        lines = textwrap.wrap(n, width)
        for j, ln in enumerate(lines):
            ax.text(x + (0 if j == 0 else 3.2), y, (f"{i+1}. " if j == 0 else "") + ln, fontsize=fs, va="top")
            y -= lh
        y -= 0.9
    return y


def sheet(title, number, scale="NTS", material="", qty="", process="", notes=None, figsize=(11, 8.5),
          notes_xy=(165.0, 128.0), notes_width=78):
    fig = plt.figure(figsize=figsize)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 279.4); ax.set_ylim(0, 215.9); ax.axis("off")
    ax.add_patch(Rectangle((6, 6), 267.4, 203.9, fill=False, lw=1.2, ec=INK))
    tb_x, tb_y, tb_w, tb_h = 165.0, 6.0, 108.4, 34.0
    ax.add_patch(Rectangle((tb_x, tb_y), tb_w, tb_h, fill=False, lw=1.0, ec=INK))
    for yy in (tb_y + 11, tb_y + 22):
        ax.plot([tb_x, tb_x + tb_w], [yy, yy], lw=0.6, c=INK)
    xr = tb_x + 70
    ax.plot([xr, xr], [tb_y, tb_y + 22], lw=0.6, c=INK)
    ax.text(tb_x + 2, tb_y + 28, title, fontsize=9.6 if len(title) < 46 else 8.4, weight="bold", va="center", color=INK)
    def two(txt, y):
        ls = textwrap.wrap(txt, 52)[:2]
        if len(ls) == 1:
            ax.text(tb_x + 2, y, ls[0], fontsize=6.2, va="center")
        else:
            ax.text(tb_x + 2, y + 2.0, ls[0], fontsize=5.8, va="center"); ax.text(tb_x + 2, y - 2.0, ls[1], fontsize=5.8, va="center")
    two(("Material: " + material) if material else "SLS PoC rev2 / CM-1 cooling module", tb_y + 16.5)
    two(("Process: " + process) if process else "Units mm unless noted", tb_y + 5.5)
    ax.text(xr + 2, tb_y + 18.5, f"Dwg {number}", fontsize=8, va="center", weight="bold")
    ax.text(xr + 2, tb_y + 14.0, f"Qty {qty}" if qty else "", fontsize=6.0, va="center")
    ax.text(xr + 2, tb_y + 7.5, f"Scale {scale}   units mm", fontsize=6.0, va="center")
    ax.text(xr + 2, tb_y + 3.5, f"{DATE}   rev A", fontsize=6.0, va="center")
    ax.text(10, 206.5, "SLS PoC rev2 / CM-1 forced-air cake cooling module.  Units mm.  General tolerance +/-0.2 (cut parts), "
                       "+/-0.5 (hand-formed parts).  Break all edges 0.3.", fontsize=5.6, color="#666", va="center")
    if notes:
        notes_block(ax, notes, notes_xy[0], notes_xy[1], notes_width)
    return fig, ax


def view(ax, x0, y0, s):
    """returns a transform f(x, y) -> sheet coords for a view placed at (x0, y0) with scale s"""
    return lambda x, y: (x0 + s * x, y0 + s * y)


def dim_h(ax, f, x1, x2, y, off, text=None, fs=6.8):
    (a, ya), (b, _) = f(x1, y), f(x2, y)
    yy = ya + off
    ax.plot([a, a], [ya, yy + (1.2 if off > 0 else -1.2)], lw=0.4, c=DIM)
    ax.plot([b, b], [ya, yy + (1.2 if off > 0 else -1.2)], lw=0.4, c=DIM)
    ax.annotate("", (a, yy), (b, yy), arrowprops=dict(arrowstyle="<|-|>", lw=0.5, color=DIM, mutation_scale=6))
    ax.text((a + b) / 2, yy + (1.0 if off > 0 else -1.0), text or f"{abs(x2 - x1):.2f}".rstrip("0").rstrip("."),
            ha="center", va="bottom" if off > 0 else "top", fontsize=fs, color=DIM,
            bbox=dict(fc="white", ec="none", pad=0.3))


def dim_v(ax, f, y1, y2, x, off, text=None, fs=6.8):
    (xa, a), (_, b) = f(x, y1), f(x, y2)
    xx = xa + off
    ax.plot([xa, xx + (1.2 if off > 0 else -1.2)], [a, a], lw=0.4, c=DIM)
    ax.plot([xa, xx + (1.2 if off > 0 else -1.2)], [b, b], lw=0.4, c=DIM)
    ax.annotate("", (xx, a), (xx, b), arrowprops=dict(arrowstyle="<|-|>", lw=0.5, color=DIM, mutation_scale=6))
    ax.text(xx + (1.0 if off > 0 else -1.0), (a + b) / 2, text or f"{abs(y2 - y1):.2f}".rstrip("0").rstrip("."),
            ha="left" if off > 0 else "right", va="center", fontsize=fs, color=DIM, rotation=90,
            bbox=dict(fc="white", ec="none", pad=0.3))


def leader(ax, xy, txt, dxy=(12, 8), fs=6.6, color=DIM):
    ax.annotate(txt, xy, (xy[0] + dxy[0], xy[1] + dxy[1]), fontsize=fs, color=color,
                arrowprops=dict(arrowstyle="-|>", lw=0.5, color=color, mutation_scale=6),
                bbox=dict(fc="white", ec="none", pad=0.4))


def rect(ax, f, cx, cy, w, h, **kw):
    (x, y) = f(cx - w / 2, cy - h / 2); (x2, y2) = f(cx + w / 2, cy + h / 2)
    ax.add_patch(Rectangle((x, y), x2 - x, y2 - y, **kw))


def circ(ax, f, cx, cy, d, s, **kw):
    x, y = f(cx, cy)
    ax.add_patch(Circle((x, y), d / 2 * s, **kw))


def poly(ax, f, pts, **kw):
    ax.add_patch(Polygon([f(*p) for p in pts], closed=True, **kw))


def centerline(ax, p1, p2):
    ax.plot([p1[0], p2[0]], [p1[1], p2[1]], lw=0.35, c=HID, ls=(0, (8, 2, 1.5, 2)))


def save(fig, pdf, name):
    pdf.savefig(fig)
    fig.savefig(os.path.join(OUT_PNG, name + ".png"), dpi=170)
    plt.close(fig)


def perf_pts():
    off = PERF_SPAN / 2
    return [(-off + i * HOLE_PITCH, -off + j * HOLE_PITCH) for i in range(HOLE_N) for j in range(HOLE_N)]


SCR_C = [(sx * SCREW_C, sy * SCREW_C) for sx in (-1, 1) for sy in (-1, 1)]
SCR_M = [(0, SCREW_C), (0, -SCREW_C), (SCREW_C, 0), (-SCREW_C, 0)]


# ============================================================================= D-01 flow schematic
def d01(pdf):
    fig, ax = sheet("Flow schematic (P&ID)", "D-01", notes=[
        "Air is PULLED DOWN through the powder. Upward flow would lift the cake at only ~0.5 kPa.",
        "Hot side (red) up to 130-170 C: brass, copper, silicone only. Cold side (blue) after the coil: <= 45 C.",
        "Stage 1: pump OFF (no air above 130 C: oxidation and crystallisation window).",
        "Stage 2: pump ON; the hood lamps hold the inlet (top surface) on a falling ramp.",
        "Stage 3: lamps and heaters OFF, full flow, until T1 < 45 C and T0 < 50 C.",
        "TS1 (KSD301 60 C, N.C.) cuts pump power in hardware if the cooler fails.",
        "HEPA filter = safety witness: weigh it before and after every run (0.1 g).",
    ], notes_xy=(12.0, 56.0), notes_width=118)

    def blk(x, y, w, h, t, c=INK, fc="white", fs=6.6):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.6,rounding_size=2", fc=fc, ec=c, lw=1.0))
        ax.text(x + w / 2, y + h / 2, t, ha="center", va="center", fontsize=fs, color=INK)

    def pipe(pts, c, lw=2.2):
        xs, ys = zip(*pts); ax.plot(xs, ys, c=c, lw=lw, solid_capstyle="round", zorder=0)
        (x1, y1), (x2, y2) = pts[-2], pts[-1]
        ax.annotate("", (x2, y2), ((x1 + x2) / 2, (y1 + y2) / 2),
                    arrowprops=dict(arrowstyle="-|>", color=c, lw=0, mutation_scale=11))

    def sig(p1, p2):
        ax.plot([p1[0], p2[0]], [p1[1], p2[1]], lw=0.6, ls=":", c="#2b8a3e", zorder=0)

    ax.add_patch(Rectangle((14, 84), 56, 112, fill=False, ls="--", lw=0.6, ec="#888"))
    ax.text(16, 192, "rev2 build cartridge + hood", fontsize=6.2, color="#666")
    blk(18, 166, 46, 20, "HOOD (rev2)\nIR lamps 4 x 150 W, MLX90614\npurge inlet port", fc="#fff4e6")
    ax.annotate("", (41, 165), (41, 200), arrowprops=dict(arrowstyle="-|>", color=COLD, lw=1.6, mutation_scale=10))
    ax.text(44, 199, "room air in (hood leaks + purge port)", fontsize=6.0, color=COLD)
    blk(18, 122, 46, 38, "POWDER CAKE\n95 x 95 x up to 115 mm, ~0.5 kg PA12\n\nair flows DOWN\nthrough the powder", fc="#f1f3f5")
    blk(18, 104, 46, 12, "CM-102/103 felt + mesh (filter)\nCM-101 perforated piston, 81 x 3.2", fs=6.0, fc="#fffbe6")
    blk(18, 88, 46, 12, "PLENUM (sealed space under piston)\nT0 = rev2 piston thermistor", fs=6.0)
    pipe([(41, 88), (41, 72), (86, 72)], HOT)
    ax.text(43, 78, "CM-111 1/4 NPT bulkhead", fontsize=5.8)
    ax.text(44, 67, "CM-113 silicone 3/8 ID (hot)", fontsize=5.8, color=HOT)
    blk(86, 64, 26, 16, "T1 gas-in\nthermistor", fs=6.2)
    pipe([(112, 72), (126, 72)], HOT)
    blk(126, 60, 36, 24, "CM-202 COOLER\n3/8 in copper coil 2.5 m\ncounter-flow, CM-205 fan", fc="#fff0e6", fs=6.2)
    pipe([(162, 72), (176, 72), (176, 98)], COLD)
    blk(166, 98, 22, 12, "TS1 KSD301\n60 C N.C.", fs=6.0, fc="#ffe3e3")
    blk(166, 116, 22, 10, "T2 gas-out", fs=6.0)
    ax.plot([176, 176], [110, 116], c=COLD, lw=2.2); ax.plot([176, 176], [126, 134], c=COLD, lw=2.2)
    blk(164, 134, 26, 16, "CM-206 HEPA\nBF400\n(weigh each run)", fs=6.0, fc="#e7f5ff")
    pipe([(190, 142), (204, 142)], COLD)
    blk(204, 132, 32, 20, "CM-207 manifold\nP1 XGZP6847A\nV2 bleed needle valve", fs=6.0)
    pipe([(236, 142), (248, 142), (248, 124)], COLD)
    blk(234, 100, 30, 24, "CM-209 PUMP\n24 V diaphragm\nVN-C4, PWM", fs=6.2, fc="#f1f3f5")
    pipe([(249, 100), (249, 88), (266, 88)], "#495057")
    ax.text(236, 82, "exhaust > muffler or fume filter", fontsize=5.8)
    blk(86, 120, 64, 34, "CM-212 COOLING MCU\nArduino Nano = Klipper 2nd MCU\nreads T1, T2, P1 (+ T3, T4 test probes)\n"
                        "PWM: pump D5, fan D6\nthe Pi also sets lamps + wall heaters\nCOOLDOWN macro: stages + interlocks",
        fs=6.0, fc="#ebfbee")
    sig((99, 80), (99, 120)); sig((166, 121), (150, 130)); sig((204, 138), (150, 140)); sig((234, 112), (150, 124))
    sig((86, 150), (64, 172))
    ax.text(68, 156, "lamp set-point\n= inlet ramp", fontsize=5.8, color="#2b8a3e")
    ax.plot([200, 212], [200, 200], c=HOT, lw=2.2); ax.text(214, 200, "hot gas", va="center", fontsize=6.2)
    ax.plot([200, 212], [195, 195], c=COLD, lw=2.2); ax.text(214, 195, "cooled gas / room air", va="center", fontsize=6.2)
    ax.plot([200, 212], [190, 190], c="#2b8a3e", lw=0.8, ls=":"); ax.text(214, 190, "signal", va="center", fontsize=6.2)
    save(fig, pdf, "D-01_flow_schematic")


# ============================================================================= D-02 perforated top plate
def d02(pdf):
    fig, ax = sheet("CM-101 Perforated piston top plate", "D-02", scale="1:1", material="6061-T6 aluminium, 1/4 in (6.35)",
                    qty="1 per build cartridge", process="Wazer or drill press; hand-tap M4", notes=[
        "Cut from the 1/4 in 6061 offcut left from the bed order (same stock as the rev2 piston top).",
        "81 holes 3.2 THRU (1/8 in drill) on a 6.35 grid. Deburr BOTH faces: the felt sits on the top face.",
        "8 x M4 blind from the UNDERSIDE: drill 3.3 x 7 deep, tap 5.0 full thread. Do not break through.",
        "Thermistor pocket 3.0 x 4.5 deep from the underside, clear of the hole field and the bars.",
        "Top face flat to 0.1. No paint or anodise: bare aluminium keeps the underside low-emissivity.",
        "If not waterjet cut: print the 1:1 template (D-09), centre-punch through it, drill on a drill press.",
        "Corner chamfers 0.8 x 45 deg (clear the JB Weld fillets in the bore corners).",
        "Outline, holes and M4 positions match the rev2 piston top, so every other piston part is reused.",
    ])
    s = 1.0
    f = view(ax, 78, 138, s)
    h = PLATE / 2
    outline = [(-h + 0.8, -h), (h - 0.8, -h), (h, -h + 0.8), (h, h - 0.8), (h - 0.8, h), (-h + 0.8, h), (-h, h - 0.8), (-h, -h + 0.8)]
    poly(ax, f, outline, fc=FILL, ec=INK, lw=0.9)
    for (x, y) in perf_pts():
        circ(ax, f, x, y, HOLE_D, s, fc="white", ec=INK, lw=0.5)
    for (x, y) in SCR_C + SCR_M:
        circ(ax, f, x, y, 3.3, s, fc="none", ec=HID, lw=0.5, ls="--")
    circ(ax, f, THERM_XY[0], THERM_XY[1], 3.0, s, fc="none", ec=HID, lw=0.5, ls="--")
    rect(ax, f, 0, 0, WINDOW, WINDOW, fill=False, ec=HID, lw=0.4, ls=(0, (2, 2)))
    centerline(ax, f(-h - 6, 0), f(h + 6, 0)); centerline(ax, f(0, -h - 6), f(0, h + 6))
    dim_h(ax, f, -h, h, -h, -8, f"{PLATE}")
    dim_v(ax, f, -h, h, -h, -8, f"{PLATE}")
    dim_h(ax, f, -PERF_SPAN / 2, PERF_SPAN / 2, h, 5, f"{PERF_SPAN:.1f} (8 x {HOLE_PITCH})")
    dim_h(ax, f, -SCREW_C, SCREW_C, h, 12, f"{2*SCREW_C:.1f}")
    dim_v(ax, f, -SCREW_C, SCREW_C, h, 7, f"{2*SCREW_C:.1f}")
    dim_h(ax, f, THERM_XY[0], 0, -h, -15, f"{abs(THERM_XY[0])}")
    dim_v(ax, f, 0, THERM_XY[1], -h, -16, f"{THERM_XY[1]}")
    leader(ax, f(*perf_pts()[-1]), f"81 x {HOLE_D} THRU, 9 x 9 on {HOLE_PITCH} grid", (16, 14))
    leader(ax, f(SCREW_C, -SCREW_C), "8 x M4 BLIND from underside\n3.3 drill x 7, thread 5.0", (14, -16))
    leader(ax, f(*THERM_XY), "thermistor pocket 3.0 x 4.5 (underside)", (16, 30))
    ax.text(*f(-h, -h - 24), "TOP VIEW (felt side up)", fontsize=7.5, weight="bold")
    g = view(ax, 78, 54, s)
    rect(ax, g, 0, T_PLATE / 2, PLATE, T_PLATE, fc=FILL, ec=INK, lw=0.8, hatch="////")
    for x in [-PERF_SPAN / 2 + i * HOLE_PITCH for i in range(HOLE_N)]:
        rect(ax, g, x, T_PLATE / 2, HOLE_D, T_PLATE, fc="white", ec=INK, lw=0.4)
    for x in (-SCREW_C, SCREW_C):
        rect(ax, g, x, 2.5, 3.3, 5.0, fc="white", ec=INK, lw=0.4)
    dim_v(ax, g, 0, T_PLATE, PLATE / 2, 6, f"{T_PLATE}")
    dim_v(ax, g, 0, 5.0, -SCREW_C, -12, "5.0 thread")
    ax.text(*g(-h, -11), "SECTION A-A through the centre row and two M4 holes", fontsize=7.0, weight="bold")
    save(fig, pdf, "D-02_CM-101_perforated_top_plate")
    doc = ezdxf.new(); msp = doc.modelspace()
    msp.add_lwpolyline(outline + [outline[0]], dxfattribs={"layer": "CUT"})
    for (x, y) in perf_pts():
        msp.add_circle((x, y), HOLE_D / 2, dxfattribs={"layer": "CUT"})
    for (x, y) in SCR_C + SCR_M:
        msp.add_circle((x, y), 0.6, dxfattribs={"layer": "PUNCH_M4_BLIND_FROM_BACK"})
    msp.add_circle(THERM_XY, 0.6, dxfattribs={"layer": "PUNCH_THERMISTOR_BLIND_FROM_BACK"})
    doc.saveas(os.path.join(OUT_DXF, "CM-101_perforated_top_plate_6.35mm_6061.dxf"))


# ============================================================================= D-03 soft parts
def felt_outline():
    e = PLATE / 2
    band = T_PLATE + T_FELT + T_MESH
    u = FELT_UNDER
    wf = PLATE - 2 * u
    pts = []
    pts += [(-e, -e), (-e, -e - band), (-wf / 2, -e - band), (-wf / 2, -e - band - u), (wf / 2, -e - band - u),
            (wf / 2, -e - band), (e, -e - band), (e, -e)]
    pts += [(e + band, -e), (e + band, -wf / 2), (e + band + u, -wf / 2), (e + band + u, wf / 2), (e + band, wf / 2),
            (e + band, e), (e, e)]
    pts += [(e, e + band), (wf / 2, e + band), (wf / 2, e + band + u), (-wf / 2, e + band + u), (-wf / 2, e + band),
            (-e, e + band), (-e, e)]
    pts += [(-e - band, e), (-e - band, wf / 2), (-e - band - u, wf / 2), (-e - band - u, -wf / 2), (-e - band, -wf / 2),
            (-e - band, -e), (-e, -e)]
    return pts, band, u


def felt_holes():
    e = PLATE / 2
    band = T_PLATE + T_FELT + T_MESH
    r = e + band + (e - SCREW_C)
    return [(0, r), (0, -r), (r, 0), (-r, 0)]


def wiper_pts():
    o = WIPER_OUT / 2; c = WIPER_CHAMF
    return [(-o + c, -o), (o - c, -o), (o, -o + c), (o, o - c), (o - c, o), (-o + c, o), (-o, o - c), (-o, -o + c)]


def d03(pdf):
    fig, ax = sheet("CM-102 felt, CM-103 mesh, CM-104 wiper ring", "D-03", scale="1:1.5",
                    material="Nomex felt 1.27 mm (PTFE felt preferred); 304 SS 120 mesh; 1/16 in silicone",
                    qty="1 each per piston", process="Knife or scissors on the 1:1 DXF print; hot-awl the holes", notes=[
        "Felt top square = the filter face. Fold the four flaps DOWN over the plate edges and UNDER the plate.",
        "The under-flaps are clamped between the plate and the wiper ring by the clamp bars. No glue: PTFE and Nomex do not bond.",
        "Dry-fit, then pierce the 4 screw holes 4.5 with a hot awl. Dab RTV into the 4 corner seams.",
        "The mesh square sits UNDER the felt over the hole field only. It stops the felt bulging into the holes.",
        "Wiper ring: 0.6 mm interference per side (96.45 in the 95.25 bore), same as the rev2 wiper but with a window.",
        "Wiper corners chamfered 3 x 45 deg to clear the JB Weld fillets.",
        "Cut felt OUTSIDE wearing an N95; keep offcuts out of the powder.",
    ])
    s = 1 / 1.5
    f = view(ax, 66, 142, s)
    pts, band, u = felt_outline()
    poly(ax, f, pts, fc="#f8f9fa", ec=INK, lw=0.8)
    rect(ax, f, 0, 0, PLATE, PLATE, fill=False, ec=HID, lw=0.5, ls="--")
    for p in felt_holes():
        circ(ax, f, p[0], p[1], 4.5, s, fc="white", ec=INK, lw=0.5)
    e = PLATE / 2
    tot = PLATE + 2 * (band + u)
    dim_h(ax, f, -e, e, e + band + u, 5, f"{PLATE} (top face)")
    dim_v(ax, f, -tot / 2, tot / 2, -tot / 2, -6, f"{tot:.1f}")
    dim_v(ax, f, e, e + band, e + band, 6, f"{band:.2f} edge wrap")
    dim_v(ax, f, e + band, e + band + u, PLATE * 0.0 + (PLATE - 2 * u) / 2, 6, f"{u:.0f} under-flap")
    dim_h(ax, f, -(PLATE - 2 * u) / 2, (PLATE - 2 * u) / 2, -e - band - u, -6, f"{PLATE - 2*u:.1f}")
    ax.text(*f(-tot / 2, -tot / 2 - 16), "CM-102 FELT BLANK, flat pattern (dashed = fold lines)", fontsize=7.2, weight="bold")
    g = view(ax, 216, 170, s)
    rect(ax, g, 0, 0, MESH, MESH, fc="#dee2e6", ec=INK, lw=0.8, hatch="++++")
    dim_h(ax, g, -MESH / 2, MESH / 2, -MESH / 2, -5, f"{MESH:.0f}")
    dim_v(ax, g, -MESH / 2, MESH / 2, MESH / 2, 5, f"{MESH:.0f}")
    ax.text(*g(-MESH / 2, -MESH / 2 - 15), "CM-103 SUPPORT MESH", fontsize=7.2, weight="bold")
    k = view(ax, 124, 52, s)
    poly(ax, k, wiper_pts(), fc="#f3c1b9", ec=INK, lw=0.8)
    rect(ax, k, 0, 0, WIPER_IN, WIPER_IN, fc="white", ec=INK, lw=0.6)
    for (x, y) in SCR_C + SCR_M:
        circ(ax, k, x, y, 4.5, s, fc="white", ec=INK, lw=0.5)
    o = WIPER_OUT / 2
    dim_h(ax, k, -o, o, -o, -5, f"{WIPER_OUT:.2f}")
    dim_v(ax, k, -WIPER_IN / 2, WIPER_IN / 2, WIPER_IN / 2, -3, f"{WIPER_IN:.1f}")
    dim_h(ax, k, -SCREW_C, SCREW_C, o, 4, f"{2*SCREW_C:.1f}")
    leader(ax, k(o - 1.5, o - 1.5), "3 x 45", (6, 5))
    ax.text(*k(-o, -o - 13), "CM-104 WIPER RING (1/16 silicone)", fontsize=7.2, weight="bold")
    save(fig, pdf, "D-03_CM-102-104_soft_parts")
    doc = ezdxf.new(); msp = doc.modelspace()
    msp.add_lwpolyline(pts + [pts[0]], dxfattribs={"layer": "CUT"})
    for hp in felt_holes():
        msp.add_circle(hp, 2.25, dxfattribs={"layer": "CUT"})
    q = PLATE / 2
    msp.add_lwpolyline([(-q, -q), (q, -q), (q, q), (-q, q), (-q, -q)], dxfattribs={"layer": "FOLD"})
    doc.saveas(os.path.join(OUT_DXF, "CM-102_felt_blank.dxf"))
    doc = ezdxf.new(); msp = doc.modelspace()
    wp = wiper_pts(); msp.add_lwpolyline(wp + [wp[0]], dxfattribs={"layer": "CUT"})
    a = WIPER_IN / 2
    msp.add_lwpolyline([(-a, -a), (a, -a), (a, a), (-a, a), (-a, -a)], dxfattribs={"layer": "CUT"})
    for (x, y) in SCR_C + SCR_M:
        msp.add_circle((x, y), 2.25, dxfattribs={"layer": "CUT"})
    doc.saveas(os.path.join(OUT_DXF, "CM-104_wiper_ring_1.6mm_silicone.dxf"))
    doc = ezdxf.new(); msp = doc.modelspace(); m = MESH / 2
    msp.add_lwpolyline([(-m, -m), (m, -m), (m, m), (-m, m), (-m, -m)], dxfattribs={"layer": "CUT"})
    doc.saveas(os.path.join(OUT_DXF, "CM-103_support_mesh_70sq.dxf"))


# ============================================================================= D-04 piston stack (half) section
def d04(pdf):
    fig, ax = sheet("CM-100 Breathing piston: stack section", "D-04", scale="2:1", qty="1 per build cartridge",
                    process="Assemble upside down on a clean bench (rev2 guide, Part 2)", notes=[
        "Stack, top down: felt skin, mesh, top plate, felt under-flap, wiper ring, clamp bars, 2 x M4 nuts, G10 base.",
        "NO ceramic blanket: the 9.6 mm cavity is the flow distributor. Bare Al (e ~0.1) over still air insulates about as "
        "well as the blanket (U ~5 vs ~6 W/m2K) and sheds no fibres into the gas path.",
        "Corner screws M4 x 20 (rev2: M4 x 18): 4.15 mm engagement, tip stops 2.2 mm under the top face.",
        "Bar-middle screws M4 x 10 (rev2: M4 x 8): 3.7 mm engagement in the 5.0 blind thread.",
        "Gas leaves the cavity sideways through the 6.4 mm gap under the bars into the plenum (22.8 cm2 open).",
        "Re-zero Z: the powder surface sits 1.75 mm higher at home. Lower position_endstop by 1.75 mm.",
        "No piston heater pad on the breathing piston (it would cover the holes). rev2 lists the pad as optional.",
    ], notes_xy=(12.0, 52.0), notes_width=118)
    s = 2.0
    f = view(ax, 22, 168, s)
    zt = 0.0
    e = PLATE / 2
    xmax = BORE / 2 + T_WALL
    centerline(ax, f(0, 14), f(0, -30))
    ax.text(*f(1, 12), "bin axis", fontsize=6, color=HID)
    rect(ax, f, e / 2, zt + T_MESH + T_FELT / 2, e, T_FELT, fc="#f8f9fa", ec=INK, lw=0.6)
    rect(ax, f, MESH / 4, zt + T_MESH / 2, MESH / 2, T_MESH, fc="#868e96", ec=INK, lw=0.3)
    rect(ax, f, e / 2, zt - T_PLATE / 2, e, T_PLATE, fc=FILL, ec=INK, lw=0.7, hatch="////")
    for x in [i * HOLE_PITCH for i in range(5)]:
        rect(ax, f, x, zt - T_PLATE / 2, HOLE_D if x > 0 else HOLE_D / 2, T_PLATE, fc="white", ec=INK, lw=0.3)
    rect(ax, f, e + T_FELT / 2, zt - (T_PLATE + T_FELT - T_MESH) / 2 + T_MESH / 2, T_FELT, T_PLATE + T_FELT + T_MESH,
         fc="#f8f9fa", ec=INK, lw=0.5)
    rect(ax, f, e - FELT_UNDER / 2, zt - T_PLATE - T_FELT / 2, FELT_UNDER, T_FELT, fc="#f8f9fa", ec=INK, lw=0.5)
    z_wt = zt - T_PLATE - T_FELT            # wiper top (= felt flap bottom)
    z_w = z_wt - T_SIL                       # wiper bottom (= bar top)
    x0 = WIPER_IN / 2
    poly(ax, f, [(x0, z_w), (BORE / 2 - 0.2, z_w), (BORE / 2 - 0.2, z_w + 0.4), (BORE / 2 - 0.9, z_wt + 0.6),
                 (e, z_wt), (x0, z_wt)], fc="#f3c1b9", ec=INK, lw=0.5)
    z_b = z_w - T_BAR                        # bar bottom (= nut top)
    rect(ax, f, e - BAR_W / 2, z_b + T_BAR / 2, BAR_W, T_BAR, fc="#ced4da", ec=INK, lw=0.5, hatch="\\\\")
    z_n = z_b - T_NUTS                       # nut bottom (= base top)
    rect(ax, f, SCREW_C, z_n + T_NUTS / 2, 7.0, T_NUTS, fc="#adb5bd", ec=INK, lw=0.5)
    z_base = z_n - T_BASE
    rect(ax, f, e / 2, z_base + T_BASE / 2, e, T_BASE, fc="#343a40", ec=INK, lw=0.5)
    rect(ax, f, SCREW_C, z_base - 2, 7.0, 4.0, fc="#adb5bd", ec=INK, lw=0.4)
    rect(ax, f, SCREW_C, (zt - 2.2 + z_base) / 2, 3.6, (zt - 2.2) - z_base, fc="none", ec=INK, lw=0.4, ls="--")
    rect(ax, f, BORE / 2 + T_WALL / 2, zt - 10, T_WALL, 40, fc="#dee2e6", ec=INK, lw=0.6, hatch="////")
    for x in (3.0, 12.7, 25.4):
        a_, b_ = f(x, zt + 10); c_, d_ = f(x, zt - T_PLATE - 2.5)
        ax.annotate("", (c_, d_), (a_, b_), arrowprops=dict(arrowstyle="-|>", color=COLD, lw=1.1, mutation_scale=9))
    a_, b_ = f(20, z_n + T_NUTS / 2); c_, d_ = f(BORE / 2 - 1.5, z_base - 9)
    ax.annotate("", (c_, d_), (a_, b_), arrowprops=dict(arrowstyle="-|>", color=HOT, lw=1.1, mutation_scale=9,
                                                         connectionstyle="arc3,rad=-0.25"))
    ax.text(*f(30, zt + 8), "powder", fontsize=7, color="#555")
    ax.text(*f(BORE / 2 + 4, z_base - 10), "to plenum", fontsize=6.2, color=HOT)
    xr = xmax + 2
    ys = [zt + T_MESH + T_FELT, zt, zt - T_PLATE, z_wt, z_w, z_b, z_n, z_base]
    for i in range(len(ys) - 1):
        dim_v(ax, f, ys[i + 1], ys[i], xr, 5 + (i % 2) * 13, f"{ys[i]-ys[i+1]:.2f}", fs=5.8)
    names = ["felt + mesh", "top plate", "felt flap", "wiper", "clamp bar", "2 x M4 nuts", "G10 base"]
    for i, nm in enumerate(names):
        ax.text(*f(xr + 17, (ys[i] + ys[i + 1]) / 2), nm, fontsize=5.6, va="center", color=DIM)
    dim_h(ax, f, 0, BORE / 2, zt + 14, 2, f"{BORE/2:.3f} (half bore)")
    dim_h(ax, f, 0, WIPER_OUT / 2, z_base - 20, -5, f"{WIPER_OUT/2:.3f} wiper half-width (0.6 interference)")
    leader(ax, f(e + T_FELT, zt - 3.5), "felt wraps the plate edge\n(1.67 gap to the wall)", (8, 24))
    leader(ax, f(8, z_n + 3), "9.6 mm cavity (rev2 blanket removed): flow distributor + still-air insulation", (-2, -40))
    leader(ax, f(SCREW_C - 3.5, z_base - 3), "M4 x 20 corner screw", (-40, -16))
    ax.text(*f(0, -54), "HALF SECTION THROUGH THE HOLE ROW (scale 2:1)", fontsize=7.5, weight="bold")
    save(fig, pdf, "D-04_CM-100_piston_stack_section")


# ============================================================================= D-05 bottom plate + housing mods
def d05(pdf):
    fig, ax = sheet("CM-111 Bottom-plate outlet + CM-114 housing port", "D-05", scale="1:1",
                    material="Existing rev2 G10 bottom plate (1/4 in); 1.5 mm Al housing back", qty="1 each",
                    process="Step drill / hole saw 3/4 in (19.05); deburr", notes=[
        "Add ONE 19.05 (3/4 in) hole at X -30, Y +30 (bin coordinates, +Y = back of the machine). Other rev2 features unchanged.",
        "Bulkhead McMaster 50785K273 (1/4 NPT F x F, 3/4-16 body). Silicone gasket inside, locknut outside, PTFE tape on threads.",
        "CAD clearances: 32.3 to the guide-rod flange, 30.4 to the column wiper cap, 17.6 to the bore wall, 43 to the junction box.",
        "At full depth the piston screw heads clear the bulkhead hex by 9.6 mm (CAD check, lowest pose).",
        "Seal the piston-wire pass-through with RTV. The column wiper caps stay as built. Target leak < 10 % (step-0 test).",
        "Housing back: 1/2 in (12.7) hole at X -30, 26 mm below the bottom plate, for the 3/8 barb panel bulkhead.",
        "Bond the bin, piston, bulkhead and pump frame to one earth (14 AWG green).",
    ])
    s = 1.0
    f = view(ax, 80, 118, s)
    rect(ax, f, 0, 0, BP_W, BP_D, fc="#adb5bd", ec=INK, lw=0.8, alpha=0.45)
    rect(ax, f, 0, 0, BORE, BORE, fill=False, ec=HID, lw=0.6, ls="--")
    for (x, y) in [(COL_X, 0), (-COL_X, 0)]:
        circ(ax, f, x, y, 9.0, s, fc="white", ec=INK, lw=0.5)
        circ(ax, f, x, y, 24, s, fc="none", ec=HID, lw=0.4, ls="--")
    for (x, y) in [(0, GUIDE_Y), (0, -GUIDE_Y)]:
        circ(ax, f, x, y, 32, s, fc="none", ec=HID, lw=0.4, ls="--")
        circ(ax, f, x, y, 8, s, fc="none", ec=HID, lw=0.4)
    for sx in (-1, 1):
        for sy in (-1, 1):
            circ(ax, f, sx * TIE, sy * TIE, 5.5, s, fc="white", ec=INK, lw=0.5)
    rect(ax, f, JB[0], JB[1], 22, 30, fill=False, ec=HID, lw=0.4, ls="--")
    circ(ax, f, PORT_XY[0], PORT_XY[1], BULK_HOLE, s, fc="white", ec=CUT, lw=1.2)
    circ(ax, f, PORT_XY[0], PORT_XY[1], 25.4 / math.cos(math.pi / 6), s, fc="none", ec=CUT, lw=0.4, ls=":")
    centerline(ax, f(PORT_XY[0] - 15, PORT_XY[1]), f(PORT_XY[0] + 15, PORT_XY[1]))
    centerline(ax, f(PORT_XY[0], PORT_XY[1] - 15), f(PORT_XY[0], PORT_XY[1] + 15))
    centerline(ax, f(-BP_W / 2 - 4, 0), f(BP_W / 2 + 4, 0)); centerline(ax, f(0, -BP_D / 2 - 4), f(0, BP_D / 2 + 4))
    dim_h(ax, f, PORT_XY[0], 0, BP_D / 2, 6, "30")
    dim_v(ax, f, 0, PORT_XY[1], -BP_W / 2, -6, "30")
    dim_h(ax, f, -BP_W / 2, BP_W / 2, -BP_D / 2, -7, f"{BP_W:.0f}")
    dim_v(ax, f, -BP_D / 2, BP_D / 2, BP_W / 2, 7, f"{BP_D:.0f}")
    leader(ax, f(PORT_XY[0] + 7, PORT_XY[1] + 7), "NEW 19.05 (3/4 in) THRU\nfor the 1/4 NPT bulkhead", (12, 30), color=CUT)
    leader(ax, f(JB[0] + 11, JB[1] - 15), "rev2 junction box (underneath)", (6, -22), color=HID)
    leader(ax, f(8, GUIDE_Y + 14), "guide-rod SHF8 (underneath)", (20, 18), color=HID)
    leader(ax, f(COL_X + 5, -5), "column + wiper cap", (24, -18), color=HID)
    ax.text(*f(-BP_W / 2, -BP_D / 2 - 17), "G10 BOTTOM PLATE, VIEWED FROM ABOVE", fontsize=7.5, weight="bold")
    g = view(ax, 218, 165, s)
    rect(ax, g, 0, 0, 60, 46, fc="#dee2e6", ec=INK, lw=0.6)
    circ(ax, g, 0, 0, 12.7, s, fc="white", ec=CUT, lw=1.0)
    centerline(ax, g(-10, 0), g(10, 0)); centerline(ax, g(0, -10), g(0, 10))
    leader(ax, g(4.5, 4.5), "NEW 12.7 (1/2 in)\n3/8 barb bulkhead", (10, 12), color=CUT)
    ax.text(*g(-30, -30), "CM-114 housing back (local view)", fontsize=7, weight="bold")
    save(fig, pdf, "D-05_CM-111_bottom_plate_outlet")


# ============================================================================= D-06 cooling unit layout
def d06(pdf):
    BL, BW = 400.0, 220.0
    fig, ax = sheet("CM-200 Cooling unit layout + CM-201 base", "D-06", scale="1:3",
                    material="Base: 6061 1/8 in (3.175) offcut or 12 mm plywood", qty="1", process="Wazer, or drill 4.5 holes",
                    notes=[
        "Counter-flow cooler: the fan blows -X; the hot gas enters the coil at the LEFT end and leaves at the fan end.",
        "Cold-side order: coil > TS1 (60 C cut-out on the coil outlet) > T2 > HEPA > manifold (P1, V2) > pump.",
        "The HEPA, sensor and pump stay AFTER the coil: their plastics are not rated for hot gas.",
        "Duct = printed ASA U-channel + lid; the coil drops in from above. PETG is too soft near the hot leads.",
        "Pump on rubber or TPU feet. 24 V in through a 5 A fuse. Electronics box away from the duct exhaust.",
        "All holes 4.5 for M4 (coordinates from the base centre, table below the view).",
    ])
    s = 1 / 3
    f = view(ax, 84, 132, s)
    rect(ax, f, 0, 0, BL, BW, fc="#f1f3f5", ec=INK, lw=0.8)
    DX0, DX1, DY = -190.0, 0.0, 50.0
    rect(ax, f, (DX0 + DX1) / 2, DY, DX1 - DX0, 98, fc="#ced4da", ec=INK, lw=0.6)
    L = COIL_PITCH * COIL_TURNS; cx0 = DX0 + (DX1 - DX0 - L) / 2
    for i in range(int(COIL_TURNS)):
        x = cx0 + i * COIL_PITCH
        a, b = f(x, DY - COIL_MEAN_D / 2); c, d = f(x + COIL_PITCH, DY + COIL_MEAN_D / 2)
        ax.plot([a, c], [b, d], c="#c4693b", lw=1.0)
    rect(ax, f, DX1 + 12.5, DY, 25, 92, fc="#343a40", ec=INK, lw=0.5)
    ax.annotate("", f(DX0 - 30, DY), f(DX0 + 5, DY), arrowprops=dict(arrowstyle="-|>", color=HOT, lw=1.2))
    ax.text(*f(DX0 + 10, DY + 60), "warm air out", fontsize=5.8, color=HOT)
    ax.text(*f(DX1 + 30, DY + 52), "fan", fontsize=5.8)
    for (cx, cy, w, h, t, c) in ((20, -65, 60, 40, "HEPA", "#e7f5ff"), (140, -65, 60, 22, "manifold", "#ffe8cc"),
                                 (130, 55, 128, 54, "pump", "#adb5bd"), (-130, -65, 110, 66, "electronics", "#d3f9d8")):
        rect(ax, f, cx, cy, w, h, fc=c, ec=INK, lw=0.5)
        ax.text(*f(cx, cy), t, ha="center", va="center", fontsize=5.8)
    holes = [(sx * (BL / 2 - 12), sy * (BW / 2 - 12)) for sx in (-1, 1) for sy in (-1, 1)]
    holes += [(fx, DY + sy * 49) for fx in (DX0 + 20, DX1 - 20) for sy in (-1, 1)]
    holes += [(105 + 10 + sx * 32, 55 + sy * 22) for sx in (-1, 1) for sy in (-1, 1)]
    holes += [(-130 + sx * 45, -65 + sy * 25) for sx in (-1, 1) for sy in (-1, 1)]
    holes += [(20 + sx * 22, -65) for sx in (-1, 1)] + [(140 + sx * 15, -65) for sx in (-1, 1)]
    for (x, y) in holes:
        circ(ax, f, x, y, 4.5 * 2.2, s, fc="white", ec=INK, lw=0.5)
    dim_h(ax, f, -BL / 2, BL / 2, -BW / 2, -6, f"{BL:.0f}")
    dim_v(ax, f, -BW / 2, BW / 2, BL / 2, 6, f"{BW:.0f}")
    dim_h(ax, f, DX0, DX1, BW / 2, 5, "duct 190")
    ax.text(12, 84, "TOP VIEW.  CM-201 hole table (x, y) mm from base centre, all 4.5:", fontsize=6.6, weight="bold")
    rows = [holes[i:i + 7] for i in range(0, len(holes), 7)]
    for r_i, row in enumerate(rows):
        ax.text(12, 78 - r_i * 4.5, "   ".join(f"({x:.0f}, {y:.0f})" for (x, y) in row), fontsize=5.8)
    save(fig, pdf, "D-06_CM-200_cooling_unit_layout")
    doc = ezdxf.new(); msp = doc.modelspace()
    r = 8; hl, hw = BL / 2, BW / 2
    msp.add_lwpolyline([(-hl + r, -hw), (hl - r, -hw), (hl, -hw + r), (hl, hw - r), (hl - r, hw), (-hl + r, hw),
                        (-hl, hw - r), (-hl, -hw + r), (-hl + r, -hw)], dxfattribs={"layer": "CUT"})
    for (x, y) in holes:
        msp.add_circle((x, y), 2.25, dxfattribs={"layer": "CUT"})
    doc.saveas(os.path.join(OUT_DXF, "CM-201_cooling_unit_base_3.175mm_6061.dxf"))


# ============================================================================= D-07 coil
def d07(pdf):
    fig, ax = sheet("CM-202 Copper cooling coil", "D-07", scale="1:1.5", material="3/8 in OD soft copper ACR (C12200), 10 ft coil",
                    qty="1", process="Hand-wound on a 2 in PVC pipe (60.3 OD)", notes=[
        "Cut 3.0 m. Leave 150 mm straight at each end. Wind 10 turns at 14 mm pitch on the 2 in PVC mandrel.",
        "Wind slowly with the tube pressed to the mandrel; springback opens the coil to ~62 ID / ~72 mean.",
        "Space the turns with a 4.5 mm hardboard strip as you wind. The gaps let the fan air through.",
        "Both leads exit at the TOP (whole number of turns). Bend each lead up with a radius of at least 25 mm.",
        "Hot inlet lead: 3/8 ID silicone slides straight over the 3/8 OD copper. Clamp it.",
        "Leak test: plug one end, pull -50 kPa with the pump; the reading must hold for 2 minutes.",
        "2.26 m of tube in the coil + leads. Gas-side area 0.056 m2, air-side area 0.068 m2.",
    ])
    s = 1 / 1.5
    f = view(ax, 40, 96, s)
    L = COIL_PITCH * COIL_TURNS; r = COIL_MEAN_D / 2; t = COIL_TUBE
    rect(ax, f, L / 2, 0, L + 24, 60.3, fc="#f1f3f5", ec=HID, lw=0.5, ls="--")
    ax.text(*f(L / 2, 0), "2 in PVC mandrel (60.3 OD), removed after winding", ha="center", va="center", fontsize=5.8, color=HID)
    for i in range(int(COIL_TURNS)):
        x = i * COIL_PITCH
        a, b = f(x, r); c, d = f(x + COIL_PITCH / 2, -r)
        ax.plot([a, c], [b, d], c="#c4693b", lw=0.6, ls="--")
        circ(ax, f, x, r, t, s, fc="#e8a77f", ec=INK, lw=0.5)
        circ(ax, f, x + COIL_PITCH / 2, -r, t, s, fc="#e8a77f", ec=INK, lw=0.5)
    circ(ax, f, L, r, t, s, fc="#e8a77f", ec=INK, lw=0.5)
    for xl in (0, L):
        rect(ax, f, xl, r + t / 2 + 40, t, 80, fc="#e8a77f", ec=INK, lw=0.5)
    dim_h(ax, f, 0, L, -r - 6, -6, f"{L:.0f} (10 turns x {COIL_PITCH:.0f})")
    dim_h(ax, f, 0, COIL_PITCH, r + 6, 5, f"{COIL_PITCH:.0f} pitch")
    dim_v(ax, f, -r, r, L + 8, 6, f"{COIL_MEAN_D:.0f} mean dia")
    dim_v(ax, f, r + t / 2, r + t / 2 + 80, L + 8, 6, "80+ lead (cut to fit)")
    leader(ax, f(0, r + 70), "HOT gas in (from the cartridge)", (-20, 14), color=HOT)
    leader(ax, f(L, r + 70), "cooled gas out (to TS1 / T2 / HEPA)", (8, 14), color=COLD)
    ax.text(*f(0, -r - 24), "SIDE VIEW (axis horizontal, as installed)", fontsize=7.5, weight="bold")
    save(fig, pdf, "D-07_CM-202_copper_coil")


# ============================================================================= D-08 wiring
def d08(pdf):
    fig, ax = sheet("Wiring: cooling MCU, pump, fan, sensors", "D-08", notes=[
        "Nano runs Klipper as a second MCU ('cool'), USB to the Pi. Only D3, D5, D6, D11 give hardware PWM on the 328P.",
        "A6 / A7 are Klipper pins PE2 / PE3 (analog only). A0-A3 are PC0-PC3.",
        "Thermistors: 100k NTC 3950 with a 4.7k 1 % pull-up to the Nano 5 V (Klipper default pullup_resistor 4700).",
        "XGZP6847A100KPGN: 5 V, 1.8 mA, 0.5-4.5 V = -100..0 kPa (ratiometric). Short 3 mm silicone tube to its tap.",
        "MOSFET modules (D4184 type) switch the load's NEGATIVE lead: VIN = 24 V supply, OUT = load, TRIG = PWM.",
        "1N5822 flyback diode across the pump terminals (band to +). TS1 KSD301 60 C N.C. in series with pump +.",
        "24 V from the printer PSU through a 5 A fuse. The rev2 E-stop drops both PSUs, so it also stops the pump.",
        "Single ground point: tie 24 V negative to Nano GND at the MOSFET module TRIG- terminal only.",
    ], notes_xy=(12.0, 74.0), notes_width=112)

    def box_(x, y, w, h, t, fc="white", fs=6.4):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.4,rounding_size=1.2", fc=fc, ec=INK, lw=0.9))
        ax.text(x + w / 2, y + h - 2.2, t, ha="center", va="top", fontsize=fs, weight="bold")

    def wire(pts, c, lw=1.0, label=None, lxy=None):
        xs, ys = zip(*pts); ax.plot(xs, ys, c=c, lw=lw, solid_joinstyle="round")
        if label:
            ax.text(*(lxy or pts[0]), label, fontsize=5.4, color=c, va="bottom")

    def term(x, y, t, side="l"):
        ax.add_patch(Circle((x, y), 0.8, fc="white", ec=INK, lw=0.6, zorder=5))
        ax.text(x + (1.6 if side == "l" else -1.6), y, t, fontsize=5.4, va="center", ha="left" if side == "l" else "right")

    RED, BLK, SIG, BLU = "#e03131", "#212529", "#f08c00", "#1c7ed6"
    # Nano
    box_(54, 96, 34, 104, "ARDUINO NANO\nATmega328P\nKlipper MCU 'cool'", fc="#e6fcf5")
    lpins = [("5V", 176), ("GND", 170), ("A0 PC0", 160), ("A1 PC1", 152), ("A2 PC2", 144), ("A3 PC3", 136), ("A6 PE2", 128), ("A7 PE3", 120)]
    rpins = [("D5 PD5", 160), ("D6 PD6", 150), ("D3 PD3", 140), ("D13", 130), ("GND", 120), ("USB > Pi", 108)]
    for t, y in lpins:
        term(54, y, t, "l")
    for t, y in rpins:
        term(88, y, t, "r")
    # sensors
    sens = [("T1 gas-in (3x15 cartridge)", 160), ("T2 gas-out", 152), ("T3 cake centre (test)", 144),
            ("T4 cake wall (test)", 136), ("P1 vacuum XGZP6847A OUT", 128), ("spare / 24 V monitor", 120)]
    for t, y in sens:
        ax.text(10, y + 1.2, t, fontsize=5.6)
        wire([(32, y), (53.2, y)], BLU)
    for i, y in enumerate((160, 152, 144, 136)):
        xr = 36 + i * 3.5
        ax.add_patch(Rectangle((xr - 0.8, y + 2), 1.6, 5, fc="white", ec=INK, lw=0.5))
        wire([(xr, y), (xr, y + 2)], INK, 0.5); wire([(xr, y + 7), (xr, 182)], RED, 0.5)
    ax.text(31, 184, "4.7k pull-ups to 5 V", fontsize=5.4)
    wire([(30, 182), (50, 182), (50, 176), (53.2, 176)], RED, 1.0)
    wire([(10, 108), (46, 108), (46, 170), (53.2, 170)], BLK, 1.0, "sensor GND", (10, 109))
    wire([(10, 104), (50, 104), (50, 182)], RED, 0.8, "sensor 5 V", (10, 100.5))
    # power
    box_(100, 186, 34, 16, "24 V PSU (printer)", fc="#fff4e6")
    term(104, 186, "+", "l"); term(130, 186, "-", "r")
    box_(100, 168, 18, 10, "FUSE 5 A", fs=5.8)
    wire([(104, 185.2), (104, 178)], RED, 1.6)
    # MOSFET 1 (pump)
    box_(98, 126, 40, 34, "MOSFET 1  (pump)", fc="#f8f9fa", fs=6.0)
    for t, y in (("VIN+", 152), ("VIN-", 147)):
        term(98, y, t, "l")
    for t, y in (("TRIG+", 136), ("TRIG-", 131)):
        term(98, y, t, "l")
    for t, y in (("OUT+", 152), ("OUT-", 147)):
        term(138, y, t, "r")
    # MOSFET 2 (fan)
    box_(98, 84, 40, 34, "MOSFET 2  (fan)", fc="#f8f9fa", fs=6.0)
    for t, y in (("VIN+", 110), ("VIN-", 105)):
        term(98, y, t, "l")
    for t, y in (("TRIG+", 94), ("TRIG-", 89)):
        term(98, y, t, "l")
    for t, y in (("OUT+", 110), ("OUT-", 105)):
        term(138, y, t, "r")
    # 24 V distribution
    wire([(109, 168), (109, 164), (94, 164), (94, 152), (97.2, 152)], RED, 1.4)
    wire([(94, 152), (94, 110), (97.2, 110)], RED, 1.4)
    wire([(130, 185.2), (144, 185.2), (144, 166), (92, 166), (92, 147), (97.2, 147)], BLK, 1.4)
    wire([(92, 147), (92, 105), (97.2, 105)], BLK, 1.4)
    # triggers
    wire([(88.8, 160), (91, 160), (91, 136), (97.2, 136)], SIG, 0.9)
    wire([(88.8, 150), (90, 150), (90, 94), (97.2, 94)], SIG, 0.9)
    wire([(97.2, 131), (93, 131), (93, 120), (88.8, 120)], BLK, 0.7)
    wire([(97.2, 89), (93, 89), (93, 120)], BLK, 0.7)
    ax.text(89, 116, "TRIG- to Nano GND", fontsize=5.0)
    # loads (right column)
    box_(186, 178, 30, 16, "TS1 KSD301 60 C N.C.", fc="#ffe3e3", fs=5.8)
    term(186, 184, "in", "l"); term(216, 184, "out", "r")
    box_(170, 134, 40, 28, "PUMP 24 V\nVN-C4 (brushed)", fc="#f1f3f5", fs=6.0)
    term(170, 154, "+", "l"); term(170, 142, "-", "l")
    box_(228, 134, 40, 28, "FAN 92 mm 24 V", fc="#f1f3f5", fs=6.0)
    term(228, 154, "+", "l"); term(228, 142, "-", "l")
    wire([(138.8, 152), (150, 152), (150, 184), (185.2, 184)], RED, 1.3, "OUT+", (140, 153))
    wire([(216.8, 184), (220, 184), (220, 168), (164, 168), (164, 154), (169.2, 154)], RED, 1.3)
    wire([(169.2, 142), (156, 142), (156, 147), (138.8, 147)], BLK, 1.3, "OUT-", (140, 143.5))
    wire([(138.8, 110), (224, 110), (224, 154), (227.2, 154)], RED, 1.1)
    wire([(227.2, 142), (219, 142), (219, 105), (138.8, 105)], BLK, 1.1)
    ax.plot([182, 202], [146, 146], c=INK, lw=0.8)
    ax.add_patch(Polygon([(190, 143), (190, 149), (194, 146)], closed=True, fc="white", ec=INK, lw=0.6))
    ax.plot([194, 194], [143, 149], c=INK, lw=1.0)
    ax.text(192, 139, "1N5822 flyback across pump", fontsize=5.0, ha="center")
    save(fig, pdf, "D-08_wiring")


# ============================================================================= D-09 drill template 1:1
def d09(pdf):
    fig = plt.figure(figsize=(8.5, 11))
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 215.9); ax.set_ylim(0, 279.4); ax.axis("off")
    cx, cy = 107.95, 165
    h = PLATE / 2
    ax.add_patch(Rectangle((cx - h, cy - h), PLATE, PLATE, fill=False, ec=INK, lw=0.6))
    for (x, y) in perf_pts():
        ax.add_patch(Circle((cx + x, cy + y), HOLE_D / 2, fill=False, ec=INK, lw=0.4))
        ax.plot([cx + x - 1, cx + x + 1], [cy + y, cy + y], c=INK, lw=0.3); ax.plot([cx + x, cx + x], [cy + y - 1, cy + y + 1], c=INK, lw=0.3)
    ax.text(cx, cy + h + 6, "CM-101 DRILL TEMPLATE, TOP FACE, PRINT AT 100 % (no scaling)", ha="center", fontsize=9, weight="bold")
    ax.text(cx, cy + h + 2, "Tape to the plate, centre-punch the 81 crosses, drill 3.2 THRU. Screw holes: use the BACK template.", ha="center", fontsize=6.5)
    # back template (mirror)
    cy2 = 52
    ax.add_patch(Rectangle((cx - h, cy2 - h), PLATE, PLATE, fill=False, ec=INK, lw=0.6))
    for (x, y) in SCR_C + SCR_M:
        X = cx - x; Y = cy2 + y
        ax.add_patch(Circle((X, Y), 1.65, fill=False, ec=CUT, lw=0.6))
        ax.plot([X - 2, X + 2], [Y, Y], c=CUT, lw=0.4); ax.plot([X, X], [Y - 2, Y + 2], c=CUT, lw=0.4)
    X = cx - THERM_XY[0]; Y = cy2 + THERM_XY[1]
    ax.add_patch(Circle((X, Y), 1.5, fill=False, ec="#1c7ed6", lw=0.6))
    ax.text(cx, cy2 + h + 3, "BACK FACE (mirrored): 8 x M4 blind (3.3 x 7, tap 5.0)  +  thermistor 3.0 x 4.5 (blue)", ha="center", fontsize=6.8, weight="bold")
    # scale bar
    ax.add_patch(Rectangle((20, 8), 100, 4, fill=False, ec=INK, lw=0.6))
    for i in range(0, 101, 10):
        ax.plot([20 + i, 20 + i], [8, 12 if i % 50 else 14], c=INK, lw=0.5)
    ax.text(20, 15, "scale check: this bar must measure exactly 100 mm", fontsize=6.5)
    pdf.savefig(fig); fig.savefig(os.path.join(OUT_PNG, "D-09_drill_template.png"), dpi=170); plt.close(fig)


def cover(pdf):
    fig, ax = sheet("CM-1 Forced-air cake cooling module: drawing set", "D-00", notes=None)
    rows = [("D-01", "Flow schematic (P&ID)"), ("D-02", "CM-101 perforated piston top plate"),
            ("D-03", "CM-102 felt blank, CM-103 mesh, CM-104 wiper ring"), ("D-04", "CM-100 breathing piston: stack section"),
            ("D-05", "CM-111 bottom plate outlet + CM-114 housing port"), ("D-06", "CM-200 cooling unit layout + base plate"),
            ("D-07", "CM-202 copper coil"), ("D-08", "Wiring"), ("D-09", "CM-101 1:1 drill template (letter, portrait)")]
    ax.text(20, 190, "CM-1 FORCED-AIR CAKE COOLING MODULE", fontsize=16, weight="bold")
    ax.text(20, 181, "for the DIY SLS PoC rev2 build cartridge (95.25 mm bore, 115 mm travel)", fontsize=10)
    for i, (n, t) in enumerate(rows):
        ax.text(24, 165 - i * 9, n, fontsize=9, weight="bold"); ax.text(44, 165 - i * 9, t, fontsize=9)
    ax.text(20, 70, "Files", fontsize=9, weight="bold")
    ax.text(20, 62, "cad/step/*.step  (parts + assemblies)   cad/stl/*.stl (printed parts)   drawings/dxf/*.dxf (cut files)", fontsize=7.5)
    ax.text(20, 55, "Source: cad/params.py + cad/build_cad.py (CadQuery). Change a parameter and rebuild; drawings regenerate from the same file.", fontsize=7.5)
    save(fig, pdf, "D-00_cover")


if __name__ == "__main__":
    path = os.path.join(HERE, "CM-1_cooling_module_drawing_set.pdf")
    with PdfPages(path) as pdf:
        cover(pdf); d01(pdf); d02(pdf); d03(pdf); d04(pdf); d05(pdf); d06(pdf); d07(pdf); d08(pdf); d09(pdf)
    print("wrote", path)
