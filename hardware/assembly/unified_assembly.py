"""Tenth SLS bed core + CM-1 cooling module: ONE assembly.

    python unified_assembly.py            (needs CadQuery; about 1-2 minutes)

writes (next to this file)
    Tenth_bed_CM-1_unified.step       one STEP: every part named and coloured, in the machine frame
    Tenth_bed_CM-1_unified_lowest.step   same, both pistons at the bottom of travel
    preview_iso.png, preview_rear.png, preview_section.png (cut through both bins at y = 30, build piston 60 mm down)
    checks.txt                         interference + clearance report, both piston poses

Where the parts come from (nothing is re-drawn here):
    flat parts (walls, frame strips, FR4 bottoms, piston plates, clamp bars, gaskets)  -> ../bin_prints/cut_parts.py
        the SAME outlines and holes as the cut files, extruded to the stock thickness
    printed Z-drive parts (carriage, motor plate, flanges, wiper caps, switch bracket)  -> ../bin_prints/bin_prints.py
    CM-1 outlet fittings and the CM-200 cooling unit                                   -> ../cooling_CM-1/cad/build_cad.py
    all heights                                                                        -> ../bin_prints/bed_params.py

Machine frame (same as bed_params "M" and the Blender bed model):
    x to the right, y to the back, z = 0 on the top face of the bin frame strips. Deck top z = 7.95.
    build bin bore centre (85, 0), feed bin bore centre (-100, 0).
    The cooling unit sits on the table behind the printer (table = plinth bottom, z = -418).
"""
import math, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "bin_prints")
CM1 = os.path.join(HERE, "..", "cooling_CM-1", "cad")
sys.path[:0] = [BIN, CM1]
sys.argv = sys.argv[:1]

import cadquery as cq
import bed_params as P
import cut_parts as CP
import bin_prints as B
import importlib.util
_spec = importlib.util.spec_from_file_location("cm1_build_cad", os.path.join(CM1, "build_cad.py"))
CM = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(CM)

W = cq.Workplane
LAYOUT = {"build": (85.0, 0.0), "feed": (-100.0, 0.0)}
ZP = P.Z_PLATE_UNDER_M                      # -156.65: bottom-plate underside (the bin_prints "D" frame zero)
DECK_TOP = P.DECK_TOP_M                     # 7.95
HOME_TOP = 7.9                              # top of whatever the powder sits on, at home
FLOOR = -418.0                              # table under the cabinet plinth
CX, CY = 272.5, 267.5                       # cabinet 2020 frame outer half sizes (tenth_media/blender/cabinet.py)
Z0_CAB, Z1_CAB, ZD_CAB = -400.0, 290.0, -12.0
FILTER = dict(screen=0.8, mesh=0.1, felt=1.5)          # build-piston filter stack, mm (screen = 2 layers)
T_FILTER = sum(FILTER.values())
# The filter stack (added 2026-11-24) raises the build piston's top by 2.4 mm. With the bed_params columns (172.2) the
# carriage would then have to home 2.4 mm lower and would hit the motor plate (0.8 mm) at the bottom of the 115 mm
# travel. Fix used here: cut the two BUILD-bin columns 2.4 mm shorter, 169.8 mm (= the guide-rod length).
COL_LEN_BY_KIND = {"build": P.COL_LEN - T_FILTER, "feed": P.COL_LEN}

COL = {  # RGB 0-1
    "alu": (0.78, 0.79, 0.81), "alu_dark": (0.55, 0.56, 0.58), "mic6": (0.70, 0.71, 0.73), "fr4": (0.80, 0.78, 0.45),
    "sil": (0.72, 0.16, 0.10), "print": (0.16, 0.17, 0.19), "print_acc": (0.95, 0.45, 0.10), "steel": (0.60, 0.61, 0.63),
    "chrome": (0.88, 0.88, 0.90), "brass": (0.86, 0.62, 0.30), "felt": (0.95, 0.95, 0.93), "mesh": (0.70, 0.71, 0.74),
    "heater": (0.85, 0.55, 0.15), "blanket": (0.93, 0.92, 0.88), "motor": (0.10, 0.10, 0.11), "hose_hot": (0.80, 0.22, 0.12),
    "ref": (0.35, 0.37, 0.40), "copper": (0.85, 0.47, 0.30), "pump": (0.08, 0.08, 0.09), "fan": (0.12, 0.12, 0.13),
    "hepa": (0.92, 0.93, 0.95), "pcb": (0.05, 0.35, 0.20), "hose_cold": (0.82, 0.88, 0.92), "cake": (0.93, 0.86, 0.72),
}


def cbox(sx, sy, sz, x=0, y=0, z=0):               # z = bottom face
    return W("XY").box(sx, sy, sz, centered=(True, True, False)).translate((x, y, z))


def ccyl(d, h, x=0, y=0, z=0):
    return W("XY").circle(d / 2).extrude(h).translate((x, y, z))


def hexnut(af, h, x, y, z, hole):
    return W("XY").polygon(6, af / math.cos(math.pi / 6)).extrude(h).translate((x, y, z)).cut(ccyl(hole, h + 2, x, y, z - 1))


# ---------------------------------------------------------------------------------------------------------------
#  a cut_parts.Part -> solid (same outline, same holes)
# ---------------------------------------------------------------------------------------------------------------
def part_solid(p, t, blind_from_below=True):
    if p.corner_r and abs(p.w - p.h) < 1e-6 and p.corner_r >= p.w / 2 - 1e-6:
        s = W("XY").circle(p.w / 2).extrude(t)
    else:
        s = W("XY").rect(p.w, p.h).extrude(t)
        if p.corner_r:
            s = s.edges("|Z").fillet(p.corner_r)
    for (cx, cy, iw, ih) in p.inner:
        s = s.cut(W("XY").rect(iw, ih).extrude(t + 2).translate((cx, cy, -1)))
    for h in p.holes:
        if h.kind == "slot":
            k = (h.length - h.d) / 2
            sl = W("XY").slot2D(h.length, h.d, 90 if h.along_y else 0).extrude(t + 2).translate((h.x, h.y, -1))
            s = s.cut(sl)
        elif h.kind in ("blind", "blind_tap"):
            z0 = -1 if blind_from_below else t - h.depth
            s = s.cut(ccyl(h.d, h.depth + 1, h.x, h.y, z0))
        else:
            s = s.cut(ccyl(h.d, t + 2, h.x, h.y, -1))
    return s


def place(s, x=0, y=0, z=0, rot=0):
    if rot:
        s = s.rotate((0, 0, 0), (0, 0, 1), rot)
    return s.translate((x, y, z))


PARTS = {p.key: p for p in CP.build_parts()}


# ---------------------------------------------------------------------------------------------------------------
#  one bin (local x, y = bore centre; z = machine z)
# ---------------------------------------------------------------------------------------------------------------
def bin_fixed(kind):
    S = P.SPEC[kind]; bx, by = S["bore"]; K = kind[0].upper(); T = P.T_WALL
    out = {}
    # FR4 bottom, two layers; base gasket; walls; frame strips; frame gasket
    z = ZP
    out["FR4 bottom plate, lower layer"] = (place(part_solid(PARTS[f"B{K}L"], P.G10), z=z), "fr4", f"B{K}L")
    out["FR4 bottom plate, upper layer"] = (place(part_solid(PARTS[f"B{K}U"], P.G10), z=z + P.G10), "fr4", f"B{K}U")
    z += P.T_BOTTOM
    out["base gasket (silicone 1/16)"] = (place(part_solid(PARTS[f"S{K}G"], P.T_SIL), z=z), "sil", f"S{K}G")
    z += P.T_SIL
    zw = z
    wx, wy = bx + T, by + T
    out["wall, back"] = (cbox(wx, T, P.WALL_H, -bx / 2 + wx / 2, by / 2 + T / 2, zw), "alu", f"W{K}" if wx == wy else f"W{K}X")
    out["wall, front"] = (cbox(wx, T, P.WALL_H, bx / 2 - wx / 2, -by / 2 - T / 2, zw), "alu", f"W{K}" if wx == wy else f"W{K}X")
    out["wall, right"] = (cbox(T, wy, P.WALL_H, bx / 2 + T / 2, by / 2 - wy / 2, zw), "alu", f"W{K}" if wx == wy else f"W{K}Y")
    out["wall, left"] = (cbox(T, wy, P.WALL_H, -bx / 2 - T / 2, -by / 2 + wy / 2, zw), "alu", f"W{K}" if wx == wy else f"W{K}Y")
    zs = zw + P.WALL_H                                                  # -6.35
    assert abs(zs + P.T_FRAME) < 1e-6, zs
    L, Wd = bx + P.FRAME_OX_ADD, P.FRAME_OY_ADD
    Ls, Ws = by + P.FRAME_OY_ADD, P.FRAME_OX_ADD
    fb, ff, fs = (part_solid(PARTS[f"F{K}{s}"], P.T_FRAME) for s in "BFS")
    out["frame strip, back"] = (place(fb, -bx / 2 + L / 2, by / 2 + Wd / 2, zs), "alu", f"F{K}B")
    out["frame strip, front"] = (place(ff, bx / 2 - L / 2, -by / 2 - Wd / 2, zs, 180), "alu", f"F{K}F")
    out["frame strip, right"] = (place(fs, bx / 2 + Ws / 2, by / 2 - Ls / 2, zs, -90), "alu", f"F{K}S")
    out["frame strip, left"] = (place(fs, -bx / 2 - Ws / 2, -by / 2 + Ls / 2, zs, 90), "alu", f"F{K}S")
    out["frame gasket (silicone 1/16)"] = (place(part_solid(PARTS[f"S{K}F"], P.T_SIL), z=0), "sil", f"S{K}F")
    # tie rods (M5 x 164, threaded into the strip, nut + washer under the plate)
    tx, ty = bx / 2 + P.TIE_ROD_OFF, by / 2 + P.TIE_ROD_OFF
    rods = nuts = None
    for sx in (-1, 1):
        for sy in (-1, 1):
            r = ccyl(5.0, 164.0, sx * tx, sy * ty, -164.0)
            n = hexnut(8.0, 4.0, sx * tx, sy * ty, ZP - 5.0, 5.3).union(ccyl(10, 1.0, sx * tx, sy * ty, ZP - 1.0).cut(
                ccyl(5.3, 3, sx * tx, sy * ty, ZP - 2)))
            rods = r if rods is None else rods.union(r)
            nuts = n if nuts is None else nuts.union(n)
    out["tie rods M5 x 164 (4)"] = (rods, "steel", "")
    out["tie-rod nuts + washers (4)"] = (nuts, "steel", "")
    # Z drive, fixed half (bin_prints placement, D frame -> machine z)
    zmp = P.Z_MP
    for sy in (-1, 1):
        out[f"guide-rod flange SHF8 (print) y{sy:+d}"] = (place(B.flange().mirror("XY"), 0, sy * P.GUIDE_Y, ZP), "print", "")
        out[f"guide rod 8 mm y{sy:+d}"] = (ccyl(8, P.GUIDE_LEN, 0, sy * P.GUIDE_Y, ZP + 2 - P.GUIDE_LEN), "chrome", "")
    out["motor plate (print)"] = (place(B.motor_plate(), z=ZP + zmp), "print", "")
    out["NEMA17 motor (from the donor Prusa)"] = (cbox(42.3, 42.3, 34, 0, 0, ZP + zmp - 34), "motor", "")
    out["TR8 lead screw"] = (ccyl(8, P.SCREW_LEN, 0, 0, ZP + zmp), "steel", "")
    for sx in (-1, 1):
        out[f"column wiper cap (print) x{sx:+d}"] = (place(B.wiper_cap(), sx * S["col"], 0, ZP - 6), "print", "")
    out["home switch bracket (print)"] = (place(B.switch_bracket().mirror("XY"), B.SW[0], B.SW[1], ZP), "print", "")
    return out


def bin_moving(kind, depth=0.0):
    """everything that rides on the carriage. depth = mm below home (0 .. TRAVEL)."""
    S = P.SPEC[kind]; pw, pd = S["piston"]; K = kind[0].upper()
    filt = T_FILTER if kind == "build" else 0.0
    top_d = HOME_TOP - ZP - depth                               # stack top, D frame
    col_len = COL_LEN_BY_KIND[kind]
    c = top_d - filt - P.PISTON_STACK - (col_len - 13.0)        # carriage z (D) so the stack lands there
    out = {}
    out["Z carriage (print)"] = (place(B.carriage(kind), z=ZP + c), "print", "")
    col_bot = c + 7 - 20
    zt = ZP + col_bot + col_len                                  # column tops = piston-base underside
    for sx in (-1, 1):
        out[f"piston column 8 mm x {col_len:.1f} x{sx:+d}"] = (ccyl(8, col_len, sx * S["col"], 0, ZP + col_bot), "chrome", "")
        out[f"column flange SHF8 (print) x{sx:+d}"] = (place(B.flange().mirror("XY"), sx * S["col"], 0, zt), "print", "")
    z = zt
    out["piston base (FR4 3 mm)"] = (place(part_solid(PARTS[f"PB{K}"], P.G10), z=z), "fr4", f"PB{K}")
    z += P.T_PISTON_BASE
    sc = 6.35
    corners = [(sx * (pw / 2 - sc), sy * (pd / 2 - sc)) for sx in (-1, 1) for sy in (-1, 1)]
    nuts = None
    for x, y in corners:
        n = hexnut(7.0, P.T_SPACER, x, y, z, 4.0)
        nuts = n if nuts is None else nuts.union(n)
    out["spacer nuts, 2 x M4 per corner"] = (nuts, "steel", "")
    z += P.T_SPACER
    zb = z
    cl, cs = part_solid(PARTS[f"C{K}L"], P.T_CLAMP_BAR), part_solid(PARTS[f"C{K}S"], P.T_CLAMP_BAR)
    bars = place(cl, 0, pd / 2 - sc, z).union(place(cl, 0, -(pd / 2 - sc), z))
    bars = bars.union(place(cs, pw / 2 - sc, 0, z, 90)).union(place(cs, -(pw / 2 - sc), 0, z, 90))
    out["clamp bars (4)"] = (bars, "alu", f"C{K}L, C{K}S")
    z += P.T_CLAMP_BAR
    out["piston wiper (silicone 1/16)"] = (place(part_solid(PARTS[f"S{K}W"], P.T_SIL), z=z), "sil", f"S{K}W")
    z += P.T_SIL
    zt_top = z
    out["piston top (6061 1/4)" + (", air ring" if kind == "build" else "")] = (
        place(part_solid(PARTS[f"PT{K}"], P.T_PISTON_TOP), z=z), "alu", f"PT{K}")
    z += P.T_PISTON_TOP
    # screws: M4 x 18 corners from under the base, M4 x 8 mids from under the bars
    sc_all = None
    for x, y in corners:
        s = ccyl(7, 4, x, y, zt - 4).union(ccyl(4, 18, x, y, zt))
        sc_all = s if sc_all is None else sc_all.union(s)
    for x, y in [(0, pd / 2 - sc), (0, -(pd / 2 - sc)), (pw / 2 - sc, 0), (-(pw / 2 - sc), 0)]:
        sc_all = sc_all.union(ccyl(7, 4, x, y, zb - 4)).union(ccyl(4, 8, x, y, zb))
    out["M4 screws (4 x 18 corner, 4 x 8 middle)"] = (sc_all, "steel", "")
    # heater pad + ceramic blanket under the top, inside the clamp-bar window
    pad = (50.0, 50.0) if kind == "build" else (100.0, 50.0)
    out["silicone heater pad"] = (cbox(pad[0], pad[1], 1.0, 0, 0, zt_top - 1.0), "heater", "")
    blk = (46.0, 46.0) if kind == "build" else (96.0, 46.0)
    out["ceramic blanket, foil-wrapped"] = (cbox(blk[0], blk[1], 5.0, 0, 0, zt_top - 6.5), "blanket",
                                            "XF4" if kind == "build" else "")
    if kind == "build":
        out["CM-1 drainage screen, 2 layers 80 x 80"] = (cbox(80, 80, FILTER["screen"], 0, 0, z), "mesh", "XF3")
        z += FILTER["screen"]
        out["CM-1 400-mesh support 80 x 80"] = (cbox(80, 80, FILTER["mesh"], 0, 0, z), "mesh", "XF2")
        z += FILTER["mesh"]
        out["CM-1 PTFE felt filter 88.9 x 88.9"] = (cbox(88.9, 88.9, FILTER["felt"], 0, 0, z), "felt", "XF1")
        z += FILTER["felt"]
    assert abs(z - (HOME_TOP - depth)) < 1e-6, (kind, z)
    return out, ZP + c


def deck():
    d = cbox(430, 300, P.T_DECK, 0, 0, P.T_SIL)
    for kind, (x, y) in LAYOUT.items():
        bx, by = P.SPEC[kind]["bore"]
        d = d.cut(cbox(bx, by, 20, x, y, -5))
        for sy in (-1, 1):
            d = d.cut(ccyl(6.0, 20, x, y + sy * P.DOWEL_Y, -5))
    d = d.cut(cbox(22, 100, 20, 178, 0, -5))                               # overflow slot
    out = {"deck, MIC-6 430 x 300 x 1/4 (not in the bed-core order)": (d, "mic6", "")}
    dw = None
    for kind, (x, y) in LAYOUT.items():
        for sy in (-1, 1):
            s = ccyl(6.0, 20.0, x, y + sy * P.DOWEL_Y, DECK_TOP - 20.0)
            dw = s if dw is None else dw.union(s)
    out["deck dowels 6 x 20 (4)"] = (dw, "steel", "")
    return out


def cabinet_ref():
    ex, ey = CX - 10, CY - 10
    f = None
    for sx in (-1, 1):
        for sy in (-1, 1):
            s = cbox(20, 20, Z1_CAB - Z0_CAB, sx * ex, sy * ey, Z0_CAB)
            f = s if f is None else f.union(s)
    for z in (Z0_CAB, ZD_CAB - 20):
        for sy in (-1, 1):
            f = f.union(cbox(2 * ex - 20, 20, 20, 0, sy * ey, z))
        for sx in (-1, 1):
            f = f.union(cbox(20, 2 * ey - 20, 20, sx * ex, 0, z))
    return {"REFERENCE cabinet 2020 frame (posts + lower and deck rings)": (f, "ref", "")}


# ---------------------------------------------------------------------------------------------------------------
#  CM-1: outlet under the build bin, hose, cooling unit behind the printer
# ---------------------------------------------------------------------------------------------------------------
UNIT_AT = (-95.0, CY + 3.0 + 20.0 + CM.BASE_W2 / 2, FLOOR + CM.T_BASEPLATE)   # unit turned 180 deg: duct + coil face the printer


def unit_point(p):
    x, y, z = p
    return (UNIT_AT[0] - x, UNIT_AT[1] - y, UNIT_AT[2] + z)


def cm1():
    out = {}
    bx0, by0 = LAYOUT["build"]
    for name, (s, c) in CM.outlet_port().items():
        if name.startswith(("CM-111", "CM-112")):
            out[name] = (s.translate((bx0, by0, 0)), c, "")
    # hot hose: elbow barb -> through the cabinet back panel -> down to the coil inlet lead
    x, y = CM.PORT_XY
    p0 = (bx0 + x, by0 + y + 22.0, CM.HOSE_Z)
    lead = unit_point((CM.COIL_X0, CM.DUCT_Y, CM.LEAD_TOP))
    pts = [p0, (p0[0], p0[1] + 60, p0[2]), (p0[0] + 5, CY - 30, p0[2] - 10), ((p0[0] + lead[0]) / 2, CY + 3, -215.0),
           (lead[0], lead[1] - 25, lead[2] + 30), (lead[0], lead[1], lead[2] - 2.0)]
    hose = CM.tube(pts, 15.9 / 2)
    out["CM-113 silicone hose 3/8 ID x 5/8 OD, outlet to coil (about 0.4 m)"] = (hose, "hose_hot", "")
    g = W("XZ").circle(14).circle(8).extrude(-3).translate((pts[3][0], CY, pts[3][2]))
    out["back-panel grommet (new 22 mm hole in the cabinet back)"] = (g, "print", "")
    parts, _ = CM.build_cooling_unit()
    for name, (s, c) in parts.items():
        s = s.rotate((0, 0, 0), (0, 0, 1), 180).translate(UNIT_AT)
        out[name] = (s, c, "CM201" if name.startswith("CM-201") else "")
    return out, pts, lead


# ---------------------------------------------------------------------------------------------------------------
def build(depth):
    groups = {}
    for kind, (x, y) in LAYOUT.items():
        fx = {k: (s.translate((x, y, 0)), c, key) for k, (s, c, key) in bin_fixed(kind).items()}
        mv, zc = bin_moving(kind, depth)
        mv = {k: (s.translate((x, y, 0)), c, key) for k, (s, c, key) in mv.items()}
        groups[f"{kind} bin"] = fx
        groups[f"{kind} piston + Z carriage"] = mv
    groups["deck"] = deck()
    cm, hose_pts, lead = cm1()
    groups["CM-1 outlet, hose and CM-200 cooling unit"] = cm
    groups["reference"] = cabinet_ref()
    return groups, hose_pts, lead


def to_assembly(groups, name):
    asm = cq.Assembly(name=name)
    for g, parts in groups.items():
        sub = cq.Assembly(name=g)
        for k, (s, c, key) in parts.items():
            label = f"{key} {k}".strip() if key else k
            sub.add(s, name=label.replace("/", "-"), color=cq.Color(*COL.get(c, CM.C.get(c, (0.5, 0.5, 0.5)))))
        asm.add(sub, name=g)
    return asm


def vol(a, b):
    try:
        bb1, bb2 = a.val().BoundingBox(), b.val().BoundingBox()
        if (bb1.xmax < bb2.xmin or bb2.xmax < bb1.xmin or bb1.ymax < bb2.ymin or bb2.ymax < bb1.ymin
                or bb1.zmax < bb2.zmin or bb2.zmax < bb1.zmin):
            return 0.0
        return a.intersect(b).val().Volume()
    except Exception:
        return 0.0


INTENDED = [  # (substring a, substring b, why) - overlaps that are meant to be there
    ("piston wiper", "wall,", "wiper is 0.6 mm bigger than the bore each side: that is the seal"),
    ("piston wiper", "frame strip", "at home the wiper rides on the frame-strip bore edges (same 0.6 mm seal)"),
    ("piston wiper", "frame gasket", "at home the feed wiper reaches the frame-gasket bore edge (same 0.6 mm seal)"),
    ("tie rods", "frame strip", "tie rods thread into the strips (modelled at 5 mm, tapped 4.2)"),
    ("M4 screws", "piston top", "M4 screws thread into the blind holes (modelled at 4 mm, drilled 3.3)"),
    ("dowels", "deck,", "dowels are pressed into the deck"),
    ("column", "wiper cap", "the column wiper is a slight interference on purpose"),
    ("CM-111", "FR4 bottom", "the bulkhead clamps the plate"),
    ("TR8 lead screw", "Z carriage", "the lead screw runs through the carriage nut"),
    ("TR8 lead screw", "motor plate", "the screw passes through the plate to the motor"),
    ("guide rod", "flange", "guide rods are pressed into their flanges"),
    ("guide rod", "Z carriage", "guide rods run in the carriage LM8UU bosses"),
    ("guide rod", "motor plate", "guide rods are clamped in the motor plate"),
    ("piston column", "Z carriage", "columns are clamped in the carriage"),
    ("piston column", "column flange", "columns are pressed into their flanges"),
    ("CM-113", "CM-112", "hose pushed on the barb"),
    ("CM-113", "CM-202", "hose pushed on the coil lead"),
    ("CM-113", "grommet", "hose passes through the grommet"),
]


def check(groups, tag, log):
    flat = {}
    for g, parts in groups.items():
        for k, (s, c, key) in parts.items():
            flat[f"{g} / {k}"] = s
    names = list(flat)
    bad = 0
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ga, gb = a.split(" / ")[0], b.split(" / ")[0]
            if ga == gb == "CM-1 outlet, hose and CM-200 cooling unit" and not ("CM-113" in a or "CM-113" in b):
                continue                                      # inside the cooling unit: checked by build_cad.py
            if "reference" in (ga, gb) and not ("CM-" in a or "CM-" in b or "hose" in a or "hose" in b):
                continue
            v = vol(flat[a], flat[b])
            if v <= 0.5:
                continue
            why = next((w for p, q, w in INTENDED if (p in a and q in b) or (p in b and q in a)), None)
            if why:
                log.append(f"[{tag}] ok, intended: {a.split(' / ')[1]} x {b.split(' / ')[1]} ({v:.0f} mm3): {why}")
            else:
                bad += 1
                log.append(f"[{tag}] INTERFERENCE {a}  x  {b}: {v:.1f} mm3")
    return bad


def render(groups, path, view="iso", cut_y=None, exclude=(), size=(1800, 1200), zoom=1.25):
    """offscreen VTK render (the same tessellation CadQuery's viewer uses)"""
    from cadquery.vis import toVTKAssy
    from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow, vtkWindowToImageFilter
    from vtkmodules.vtkIOImage import vtkPNGWriter
    import vtkmodules.vtkRenderingOpenGL2  # noqa: F401  (registers the OpenGL backend)
    sub = {}
    for g, parts in groups.items():
        if any(e in g for e in exclude):
            continue
        keep = {}
        for k, (s, c, key) in parts.items():
            if cut_y is not None:
                bb = s.val().BoundingBox()
                if bb.ymax < cut_y:
                    continue
                if bb.ymin < cut_y:
                    try:
                        s = s.intersect(cbox(5000, 5000, 5000, 0, cut_y + 2500, -2500))
                        if not s.vals():
                            continue
                    except Exception:
                        pass
            keep[k] = (s, c, key)
        sub[g] = keep
    asm = to_assembly(sub, "preview")
    r = vtkRenderer(); r.SetBackground(1, 1, 1)
    for a in toVTKAssy(asm, edgecolor=(0.15, 0.15, 0.17, 1.0), linewidth=1, tolerance=0.05, angularTolerance=0.25):
        r.AddActor(a)
    w = vtkRenderWindow(); w.SetOffScreenRendering(1); w.AddRenderer(r); w.SetSize(*size)
    cam = r.GetActiveCamera()
    dirs = {"iso": (0.62, -1.0, 0.55), "front": (0.0, -1.0, 0.0), "rear": (-0.55, 1.0, 0.45)}
    d = dirs[view]
    cam.SetFocalPoint(0, 0, 0); cam.SetPosition(*d); cam.SetViewUp(0, 0, 1)
    if view == "front":
        cam.ParallelProjectionOn()
    r.ResetCamera(); cam.Zoom(zoom); w.Render()
    f = vtkWindowToImageFilter(); f.SetInput(w); f.Update()
    pw = vtkPNGWriter(); pw.SetFileName(path); pw.SetInputConnection(f.GetOutputPort()); pw.Write()


def main():
    t0 = time.time()
    log = []
    for depth, tag, fname in ((0.0, "home", "Tenth_bed_CM-1_unified.step"),
                              (P.TRAVEL, "lowest", "Tenth_bed_CM-1_unified_lowest.step")):
        groups, hose_pts, lead = build(depth)
        n_bad = check(groups, tag, log)
        log.append(f"[{tag}] unexpected interferences: {n_bad}")
        asm = to_assembly(groups, "Tenth bed core + CM-1")
        asm.export(os.path.join(HERE, fname))
        n = sum(len(p) for p in groups.values())
        log.append(f"[{tag}] wrote {fname}: {n} parts in {len(groups)} groups")
        if tag == "home":
            # clearances that matter
            def bb(g, k): return groups[g][k][0].val().BoundingBox()
            felt = bb("build piston + Z carriage", "CM-1 PTFE felt filter 88.9 x 88.9")
            log.append(f"[home] felt top z = {felt.zmax:.2f}, deck top z = {DECK_TOP:.2f}")
            render(groups, os.path.join(HERE, "preview_iso.png"), "iso", exclude=("reference",), zoom=1.2)
            render(groups, os.path.join(HERE, "preview_rear.png"), "rear", exclude=("reference",), zoom=1.15)
            mid, _, _ = build(60.0)                       # build piston 60 mm down for the section
            mid.pop("CM-1 outlet, hose and CM-200 cooling unit")
            mid["CM-1 outlet"] = {k: v for k, v in cm1()[0].items() if k.startswith(("CM-111", "CM-112", "CM-113"))}
            render(mid, os.path.join(HERE, "preview_section.png"), "front", cut_y=30.0, exclude=("reference",),
                   zoom=1.35)
        else:
            mv = groups["build piston + Z carriage"]
            base = mv["piston base (FR4 3 mm)"][0].val().BoundingBox().zmin
            screws = mv["M4 screws (4 x 18 corner, 4 x 8 middle)"][0].val().BoundingBox().zmin
            port_top = CM.Z_BP_TOP + CM.BULK_HEX_IN
            flg = min(mv[k][0].val().BoundingBox().zmin for k in mv if k.startswith("column flange"))
            plate_top = ZP + P.T_BOTTOM
            log.append(f"[lowest] build piston base underside z = {base:.2f}; screw heads z = {screws:.2f}; "
                       f"outlet bulkhead top z = {port_top:.2f} -> head clearance {screws - port_top:.2f} mm")
            log.append(f"[lowest] column flanges bottom z = {flg:.2f}; bottom plate top z = {plate_top:.2f} "
                       f"-> gap {flg - plate_top:.2f} mm (wiper caps are under the plate)")
            car = mv["Z carriage (print)"][0].val().BoundingBox()
            mp = groups["build bin"]["motor plate (print)"][0].val().BoundingBox()
            log.append(f"[lowest] carriage bottom z = {car.zmin:.2f}; motor plate top z = {mp.zmax:.2f} "
                       f"-> gap {car.zmin - mp.zmax:.2f} mm")
    log.append(f"hose: elbow barb at ({hose_pts[0][0]:.0f}, {hose_pts[0][1]:.0f}, {hose_pts[0][2]:.0f}), "
               f"through the back panel at ({hose_pts[3][0]:.0f}, {CY:.0f}, {hose_pts[3][2]:.0f}), "
               f"coil inlet top at ({lead[0]:.0f}, {lead[1]:.0f}, {lead[2]:.0f})")
    L = 0.0
    for a, b in zip(hose_pts, hose_pts[1:]):
        L += math.dist(a, b)
    log.append(f"hose length along its path about {L/1000:.2f} m: cut {L/1000 + 0.12:.2f} m and trim to fit")
    log.append(f"done in {time.time() - t0:.0f} s")
    open(os.path.join(HERE, "checks.txt"), "w").write("\n".join(log) + "\n")
    print("\n".join(log))


if __name__ == "__main__":
    main()
