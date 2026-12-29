"""
build_cad.py - parametric CadQuery model of the SLS rev2 forced-air cooling module (CM-1).

Outputs (next to this file):
  step/   one STEP per new part + cartridge, cooling-unit and system assemblies
  stl/    printed parts
  glb/    coloured assemblies for rendering
  checks.txt  clearance / interference checks
Run:  python build_cad.py
"""
import math, os, json
import cadquery as cq
from cadquery import Workplane as W, Vector as V
from params import *

HERE = os.path.dirname(os.path.abspath(__file__))
for d in ("step", "stl", "glb"):
    os.makedirs(os.path.join(HERE, d), exist_ok=True)

C = {  # render colours
    "alu": (0.78, 0.79, 0.81), "alu_dark": (0.55, 0.56, 0.58), "g10": (0.10, 0.11, 0.10), "sil": (0.62, 0.12, 0.08),
    "felt": (0.94, 0.94, 0.92), "mesh": (0.70, 0.71, 0.74), "brass": (0.86, 0.62, 0.30), "steel": (0.60, 0.61, 0.63),
    "chrome": (0.88, 0.88, 0.90), "hose_hot": (0.80, 0.22, 0.12), "hose_cold": (0.82, 0.88, 0.92),
    "copper": (0.85, 0.47, 0.30), "print": (0.16, 0.17, 0.19), "print_acc": (0.95, 0.45, 0.10), "pump": (0.08, 0.08, 0.09),
    "fan": (0.12, 0.12, 0.13), "hepa": (0.92, 0.93, 0.95), "pcb": (0.05, 0.35, 0.20), "blue": (0.15, 0.45, 0.85),
    "cake": (0.93, 0.86, 0.72),
}


def col(name, a=1.0):
    r, g, b = C[name]
    return cq.Color(r, g, b, a)


def box(x, y, z, cx=0, cy=0, z0=0):
    return W("XY").box(x, y, z, centered=(True, True, False)).translate((cx, cy, z0))


def cyl(d, h, cx=0, cy=0, z0=0):
    return W("XY").circle(d / 2).extrude(h).translate((cx, cy, z0))


def hexprism(af, h, cx=0, cy=0, z0=0):
    return W("XY").polygon(6, af / math.cos(math.pi / 6)).extrude(h).translate((cx, cy, z0))


# =====================================================================================
#  CM-1xx  BREATHING PISTON
# =====================================================================================
def perf_points():
    off = PERF_SPAN / 2
    return [(-off + i * HOLE_PITCH, -off + j * HOLE_PITCH) for i in range(HOLE_N) for j in range(HOLE_N)]


SCREW_PTS_CORNER = [(sx * SCREW_C, sy * SCREW_C) for sx in (-1, 1) for sy in (-1, 1)]
SCREW_PTS_MID = [(0, SCREW_C), (0, -SCREW_C), (SCREW_C, 0), (-SCREW_C, 0)]


def cm101_top_plate():
    """6061-T6, 1/4 in.  81 x 3.2 thru holes; 8 x M4 blind tapped from below; thermistor pocket from below."""
    p = W("XY").box(PLATE, PLATE, T_PLATE, centered=(True, True, False))
    p = p.edges("|Z").chamfer(0.8)
    p = p.faces(">Z").edges().chamfer(0.4)
    p = p.faces(">Z").workplane().pushPoints(perf_points()).hole(HOLE_D)
    # blind holes from the underside: M4 tap drill 3.3, 5.0 deep (thread), thermistor 3.0 x 4.5 deep
    p = p.faces("<Z").workplane().pushPoints([(x, -y) for x, y in SCREW_PTS_CORNER + SCREW_PTS_MID]).hole(3.3, 5.0)
    p = p.faces("<Z").workplane().pushPoints([(THERM_XY[0], -THERM_XY[1])]).hole(3.0, 4.5)
    return p


def cm102_felt_installed(zt):
    """PTFE felt as installed: top skin + edge wrap + under-flaps (for the assembly model)."""
    top = box(PLATE, PLATE, T_FELT, z0=zt + T_MESH)
    s = []
    e = PLATE / 2
    zb = zt - T_PLATE - T_FELT
    hgt = T_PLATE + T_FELT + T_MESH
    s.append(box(PLATE, T_FELT, hgt, cy=e + T_FELT / 2, z0=zb))
    s.append(box(PLATE, T_FELT, hgt, cy=-e - T_FELT / 2, z0=zb))
    s.append(box(T_FELT, PLATE, hgt, cx=e + T_FELT / 2, z0=zb))
    s.append(box(T_FELT, PLATE, hgt, cx=-e - T_FELT / 2, z0=zb))
    wflap = PLATE - 2 * FELT_UNDER - 0.0
    for sgn in (-1, 1):
        s.append(box(wflap, FELT_UNDER, T_FELT, cy=sgn * (e - FELT_UNDER / 2), z0=zb))
        s.append(box(FELT_UNDER, wflap, T_FELT, cx=sgn * (e - FELT_UNDER / 2), z0=zb))
    f = top
    for q in s:
        f = f.union(q)
    holes = W("XY").pushPoints(SCREW_PTS_MID).circle(2.25).extrude(T_FELT + 0.2).translate((0, 0, zb - 0.1))
    return f.cut(holes)          # holes only in the under-flaps, never in the filter face


def cm103_mesh(zt):
    return box(MESH, MESH, T_MESH, z0=zt)


def wiper_profile():
    o = WIPER_OUT / 2
    c = WIPER_CHAMF
    pts = [(-o + c, -o), (o - c, -o), (o, -o + c), (o, o - c), (o - c, o), (-o + c, o), (-o, o - c), (-o, -o + c)]
    return pts


def cm104_wiper(z0):
    w = W("XY").polyline(wiper_profile()).close().extrude(T_SIL).translate((0, 0, z0))
    w = w.cut(box(WIPER_IN, WIPER_IN, 10, z0=z0 - 5))
    w = w.cut(W("XY").pushPoints(SCREW_PTS_CORNER + SCREW_PTS_MID).circle(2.25).extrude(10).translate((0, 0, z0 - 5)))
    return w


def clamp_bars(z0):
    e = PLATE / 2 - BAR_W / 2
    b = box(PLATE, BAR_W, T_BAR, cy=e, z0=z0).union(box(PLATE, BAR_W, T_BAR, cy=-e, z0=z0))
    b = b.union(box(BAR_W, WINDOW, T_BAR, cx=e, z0=z0)).union(box(BAR_W, WINDOW, T_BAR, cx=-e, z0=z0))
    return b.cut(W("XY").pushPoints(SCREW_PTS_CORNER + SCREW_PTS_MID).circle(2.25).extrude(20).translate((0, 0, z0 - 5)))


def nut_spacers(z0):
    s = None
    for (x, y) in SCREW_PTS_CORNER:
        for k in range(2):
            n = hexprism(7.0, 3.2, x, y, z0 + k * 3.2).cut(cyl(4.0, 7, x, y, z0 - 1))
            s = n if s is None else s.union(n)
    return s


def piston_base(z0):
    b = box(PLATE, PLATE, T_BASE, z0=z0)
    b = b.cut(W("XY").pushPoints(SCREW_PTS_CORNER).circle(2.25).extrude(10).translate((0, 0, z0 - 2)))
    b = b.cut(cyl(8.0, 10, THERM_XY[0], THERM_XY[1] - 6, z0 - 2))          # wire hole
    pts = []
    for sx in (-1, 1):
        for a in range(4):
            ang = math.radians(45 + 90 * a)
            pts.append((sx * COL_X + 12 * math.cos(ang), 12 * math.sin(ang)))
    return b.cut(W("XY").pushPoints(pts).circle(2.75).extrude(10).translate((0, 0, z0 - 2)))


def shf8(cx, cy, z_face, down=True):
    s = -1 if down else 1
    fl = cyl(32, 5, cx, cy, z_face + (s * 5 if down else 0) if down else z_face)
    if down:
        fl = cyl(32, 5, cx, cy, z_face - 5).union(cyl(18, 9, cx, cy, z_face - 14))
    else:
        fl = cyl(32, 5, cx, cy, z_face).union(cyl(18, 9, cx, cy, z_face + 5))
    return fl.cut(cyl(8, 40, cx, cy, z_face - 20))


def screw_heads(pts, z_under, d=7.0, h=4.0):
    s = None
    for (x, y) in pts:
        c = cyl(d, h, x, y, z_under - h)
        s = c if s is None else s.union(c)
    return s


def build_piston(zt):
    """returns dict of named solids for the breathing piston with its top plate face at z = zt"""
    parts = {}
    parts["CM-101 perforated top plate"] = (cm101_top_plate().translate((0, 0, zt - T_PLATE)), "alu")
    parts["CM-103 support mesh 100 mesh SS"] = (cm103_mesh(zt), "mesh")
    parts["CM-102 PTFE felt filter (wrapped)"] = (cm102_felt_installed(zt), "felt")
    z_w = zt - T_PLATE - T_FELT - T_SIL
    parts["CM-104 silicone wiper ring"] = (cm104_wiper(z_w), "sil")
    z_b = z_w - T_BAR
    parts["rev2 clamp bars (reuse)"] = (clamp_bars(z_b), "alu_dark")
    z_n = z_b - T_NUTS
    parts["rev2 M4 nut spacers (reuse)"] = (nut_spacers(z_n), "steel")
    z_base = z_n - T_BASE
    parts["rev2 G10 piston base (reuse)"] = (piston_base(z_base), "g10")
    parts["M4x20 corner screws"] = (screw_heads(SCREW_PTS_CORNER, z_base), "steel")
    fl = shf8(COL_X, 0, z_base).union(shf8(-COL_X, 0, z_base))
    parts["rev2 SHF8 piston flanges"] = (fl, "alu")
    col_top = z_base - 4
    parts["rev2 columns 8 mm"] = (cyl(8, 170.3, COL_X, 0, col_top - 170.3).union(cyl(8, 170.3, -COL_X, 0, col_top - 170.3)),
                                  "chrome")
    therm = cyl(2.0, 3.0, THERM_XY[0], THERM_XY[1], zt - T_PLATE)
    parts["rev2 piston thermistor"] = (therm, "print")
    return parts, z_base, col_top


# =====================================================================================
#  rev2 bin context (simplified, for fit only)
# =====================================================================================
def bin_context(with_port=True):
    parts = {}
    o = BORE / 2 + T_WALL
    walls = box(2 * o, 2 * o, WALL_H, z0=Z_WALL_BOT).cut(box(BORE, BORE, WALL_H + 2, z0=Z_WALL_BOT - 1))
    parts["rev2 walls 1/8 in"] = (walls, "alu")
    fx, fy = BORE / 2 + 15.9, BORE / 2 + 28.6
    frame = box(2 * fx, 2 * fy, T_FRAME, z0=-T_FRAME).cut(box(BORE, BORE, 20, z0=-10))
    frame = frame.cut(W("XY").pushPoints([(sx * TIE, sy * TIE) for sx in (-1, 1) for sy in (-1, 1)]).circle(2.5)
                      .extrude(20).translate((0, 0, -10)))
    parts["rev2 frame strips 1/4 in"] = (frame, "alu")
    parts["rev2 base gasket"] = (box(2 * o, 2 * o, T_SIL, z0=Z_BP_TOP).cut(box(BORE, BORE, 5, z0=Z_BP_TOP - 1)), "sil")
    bp = box(BP_W, BP_D, T_G10, z0=Z_BP_BOT)
    bp = bp.cut(W("XY").pushPoints([(COL_X, 0), (-COL_X, 0)]).circle(4.5).extrude(20).translate((0, 0, Z_BP_BOT - 5)))
    bp = bp.cut(W("XY").pushPoints([(sx * TIE, sy * TIE) for sx in (-1, 1) for sy in (-1, 1)]).circle(2.75)
                .extrude(20).translate((0, 0, Z_BP_BOT - 5)))
    if with_port:
        bp = bp.cut(cyl(BULK_HOLE, 20, PORT_XY[0], PORT_XY[1], Z_BP_BOT - 5))
    parts["rev2 G10 bottom plate (CM-111 adds outlet hole)"] = (bp, "g10")
    tr = None
    for sx in (-1, 1):
        for sy in (-1, 1):
            r = cyl(5, 164, sx * TIE, sy * TIE, -T_FRAME - 164)
            tr = r if tr is None else tr.union(r)
    parts["rev2 M5 tie rods"] = (tr, "steel")
    wc = cyl(24, 6, COL_X, 0, Z_BP_BOT - 6).union(cyl(24, 6, -COL_X, 0, Z_BP_BOT - 6))
    wc = wc.cut(cyl(9, 20, COL_X, 0, Z_BP_BOT - 10)).cut(cyl(9, 20, -COL_X, 0, Z_BP_BOT - 10))
    parts["rev2 column wiper caps"] = (wc, "print")
    g = shf8(0, GUIDE_Y, Z_BP_BOT).union(shf8(0, -GUIDE_Y, Z_BP_BOT))
    parts["rev2 SHF8 guide flanges"] = (g, "alu")
    parts["rev2 guide rods"] = (cyl(8, 169.8, 0, GUIDE_Y, Z_BP_BOT - 6 - 169.8 + 8).union(
        cyl(8, 169.8, 0, -GUIDE_Y, Z_BP_BOT - 6 - 169.8 + 8)), "chrome")
    parts["rev2 wiring junction box"] = (box(22, 30, 16, JB[0], JB[1], Z_BP_BOT - 16), "print")
    return parts


def carriage(col_top):
    ct = col_top - 170.3 + 10
    c = box(2 * COL_X + 22, 26, 8, z0=ct - 8).union(box(26, 2 * GUIDE_Y + 4, 8, z0=ct - 8))
    c = c.union(cyl(23, 24, 0, GUIDE_Y, ct - 24)).union(cyl(23, 24, 0, -GUIDE_Y, ct - 24))
    c = c.union(cyl(18, 22, COL_X, 0, ct - 22)).union(cyl(18, 22, -COL_X, 0, ct - 22))
    return c, ct


def motor_and_plate():
    z_mp_top = Z_BP_BOT - 6 - 169.8 + 8
    mp = box(64, 110, 8, z0=z_mp_top - 8)
    mot = box(42.3, 42.3, 34, z0=z_mp_top - 8 - 34)
    screw = cyl(8, 163, 0, 0, z_mp_top - 8 + 2)
    return mp, mot, screw


# =====================================================================================
#  CM-11x outlet port, internal hose, cartridge back port
# =====================================================================================
def outlet_port():
    x, y = PORT_XY
    parts = {}
    inside = hexprism(22, BULK_HEX_IN, x, y, Z_BP_TOP).cut(cyl(7.0, 20, x, y, Z_BP_TOP - 5))
    body = cyl(17.0, T_G10 + 6, x, y, Z_BP_BOT - 6).cut(cyl(7.0, 30, x, y, Z_BP_BOT - 10))
    nut = hexprism(22, 5, x, y, Z_BP_BOT - 5).cut(cyl(17.5, 10, x, y, Z_BP_BOT - 8))
    parts["CM-111 1/4 NPT brass bulkhead + locknut"] = (inside.union(body).union(nut), "brass")
    # street elbow + barb pointing +y (to the back of the cartridge)
    z0 = Z_BP_BOT - 6
    el = cyl(13, 12, x, y, z0 - 12).union(
        W("XZ").circle(6.5).extrude(-16).translate((x, y, HOSE_Z)))
    el = el.union(W("XZ").circle(4.8).extrude(-14).translate((x, y + 16, HOSE_Z)))
    el = el.union(box(13, 13, 13, x, y, HOSE_Z - 6.5))
    parts["CM-112 1/4 NPT x 3/8 barb 90 deg elbow"] = (el, "brass")
    # silicone hose from the elbow barb to the back port (straight run)
    y0, y1 = y + 22, SLEEVE_BACK_Y - 2
    hose = W("XZ").circle(15.9 / 2).circle(9.5 / 2).extrude(-(y1 - y0)).translate((x, y0, HOSE_Z))
    parts["CM-113 silicone hose 3/8 ID x 5/8 OD (hot)"] = (hose, "hose_hot")
    # back port: brass barb bulkhead through the 1.5 mm housing back
    bp = W("XZ").polygon(6, 19 / math.cos(math.pi / 6)).extrude(-5).translate((x, SLEEVE_BACK_Y - 5, HOSE_Z))
    bp = bp.union(W("XZ").circle(6).extrude(-12).translate((x, SLEEVE_BACK_Y - 8, HOSE_Z)))
    bp = bp.union(W("XZ").polygon(6, 19 / math.cos(math.pi / 6)).extrude(-5).translate((x, SLEEVE_BACK_Y + 1.5, HOSE_Z)))
    bp = bp.union(W("XZ").circle(4.8).extrude(-16).translate((x, SLEEVE_BACK_Y + 6.5, HOSE_Z)))
    parts["CM-114 3/8 barb panel bulkhead (housing back)"] = (bp, "brass")
    panel = W("XZ").rect(60, 60).extrude(-1.5).translate((x, SLEEVE_BACK_Y, HOSE_Z)).cut(
        W("XZ").circle(6.5).extrude(-5).translate((x, SLEEVE_BACK_Y - 2, HOSE_Z)))
    parts["rev2 housing back (cut-out, 1.5 mm)"] = (panel, "alu_dark")
    return parts


# =====================================================================================
#  CM-2xx COOLING UNIT (local coordinates: base plate top face at z = 0, centre at origin)
#  Air: the fan at the +x end blows -x through the duct.  Gas: enters the coil at the -x end
#  (where the warm air leaves) and exits at the +x end next to the fan  ->  counter-flow.
# =====================================================================================
BASE_L2, BASE_W2 = 400.0, 220.0
DUCT_X0, DUCT_X1 = -190.0, 0.0
DUCT_Y = 50.0
DUCT_Z0 = 6.0                            # printed feet
AX_Z = DUCT_Z0 + DUCT_WALL + DUCT_IN / 2   # coil axis height
COIL_L = COIL_PITCH * COIL_TURNS
COIL_X0 = DUCT_X0 + (DUCT_X1 - DUCT_X0 - COIL_L) / 2
COIL_X1 = COIL_X0 + COIL_L
LEAD_TOP = AX_Z + DUCT_IN / 2 + DUCT_WALL + 45
HEPA_C = (20.0, -65.0, 28.0)
MAN_C = (140.0, -65.0, 28.0)
PUMP_C = (105.0, 55.0)
EBOX_C = (-130.0, -65.0)
FOOT_X = (DUCT_X0 + 20, DUCT_X1 - 20)


def cm201_base():
    b = box(BASE_L2, BASE_W2, T_BASEPLATE, z0=-T_BASEPLATE)
    b = b.edges("|Z").fillet(8)
    holes = [(sx * (BASE_L2 / 2 - 12), sy * (BASE_W2 / 2 - 12)) for sx in (-1, 1) for sy in (-1, 1)]
    holes += [(fx, DUCT_Y + sy * 49) for fx in FOOT_X for sy in (-1, 1)]                  # duct feet
    holes += [(PUMP_C[0] + 10 + sx * 32, PUMP_C[1] + sy * 22) for sx in (-1, 1) for sy in (-1, 1)]   # pump feet
    holes += [(EBOX_C[0] + sx * 45, EBOX_C[1] + sy * 25) for sx in (-1, 1) for sy in (-1, 1)]       # e-box
    holes += [(HEPA_C[0] + sx * 22, HEPA_C[1]) for sx in (-1, 1)]                          # HEPA clips
    holes += [(MAN_C[0] + sx * 15, MAN_C[1]) for sx in (-1, 1)]                            # manifold clamp
    b = b.cut(W("XY").pushPoints(holes).circle(2.25).extrude(10).translate((0, 0, -8)))
    return b, holes


def coil_solid():
    r = COIL_MEAN_D / 2
    helix = cq.Wire.makeHelix(COIL_PITCH, COIL_L, r)
    plane = cq.Plane(origin=(r, 0, 0), xDir=(1, 0, 0), normal=(0, 1, 0))
    sweep = W(plane).circle(COIL_TUBE / 2).sweep(W().add(helix), isFrenet=True)
    # axis along +x, ends at the top of the coil
    sol = sweep.rotate((0, 0, 0), (0, 1, 0), 90).rotate((0, 0, 0), (1, 0, 0), 180).translate((COIL_X0, DUCT_Y, AX_Z))
    top = AX_Z + r
    lead_in = cyl(COIL_TUBE, LEAD_TOP - top, COIL_X0, DUCT_Y, top)
    lead_out = cyl(COIL_TUBE, LEAD_TOP - top, COIL_X1, DUCT_Y, top)
    return sol, lead_in, lead_out


def cm203_duct_channel():
    """printed ASA U-channel: floor + two side walls + feet.  The coil drops in from above."""
    o = DUCT_IN + 2 * DUCT_WALL
    L = DUCT_X1 - DUCT_X0
    d = W("YZ").rect(o, o).extrude(L).translate((DUCT_X0, DUCT_Y, AX_Z))
    d = d.cut(W("YZ").rect(DUCT_IN, DUCT_IN + 2 * DUCT_WALL + 2).extrude(L + 2).translate((DUCT_X0 - 1, DUCT_Y, AX_Z + DUCT_WALL + 1)))
    for fx in FOOT_X:
        f = box(20, o + 12, DUCT_Z0, fx, DUCT_Y, 0)
        f = f.cut(W("XY").pushPoints([(fx, DUCT_Y + 49), (fx, DUCT_Y - 49)]).circle(2.25).extrude(20).translate((0, 0, -5)))
        d = d.union(f)
    # lid screw bosses
    for xs in (DUCT_X0 + 8, DUCT_X1 - 8):
        for sy in (-1, 1):
            d = d.cut(cyl(2.5, 10, xs, DUCT_Y + sy * (DUCT_IN / 2 + DUCT_WALL / 2), AX_Z + DUCT_IN / 2 - 9))
    return d


def cm203b_duct_lid():
    o = DUCT_IN + 2 * DUCT_WALL
    L = DUCT_X1 - DUCT_X0
    z0 = AX_Z + DUCT_IN / 2
    lid = box(L, o, DUCT_WALL, (DUCT_X0 + DUCT_X1) / 2, DUCT_Y, z0)
    for xl in (COIL_X0, COIL_X1):          # U-notches for the coil leads, open to the back edge
        lid = lid.cut(cyl(COIL_TUBE + 1.5, 10, xl, DUCT_Y, z0 - 2))
        lid = lid.cut(box(COIL_TUBE + 1.5, o / 2 + 2, 10, xl, DUCT_Y + o / 4 + 1, z0 - 2))
    for xs in (DUCT_X0 + 8, DUCT_X1 - 8):
        for sy in (-1, 1):
            lid = lid.cut(cyl(3.4, 10, xs, DUCT_Y + sy * (DUCT_IN / 2 + DUCT_WALL / 2), z0 - 2))
    return lid


def cm204_core_plug():
    L = COIL_L + 10
    x0 = COIL_X0 - 5
    p = W("YZ").circle(CORE_D / 2).extrude(L).translate((x0, DUCT_Y, AX_Z))
    rr = (COIL_MEAN_D - COIL_TUBE) / 2 - 0.4
    w = rr - CORE_D / 2 + 2
    for a in range(4):
        rib = W("YZ").rect(3, w).extrude(L).translate((x0, DUCT_Y, AX_Z + CORE_D / 2 - 2 + w / 2))
        rib = rib.rotate((0, DUCT_Y, AX_Z), (1, DUCT_Y, AX_Z), 45 + 90 * a)
        p = p.union(rib)
    return p


def cm205_fan():
    f = W("YZ").rect(FAN, FAN).extrude(25).translate((DUCT_X1, DUCT_Y, AX_Z))
    f = f.cut(W("YZ").circle(44).extrude(27).translate((DUCT_X1 - 1, DUCT_Y, AX_Z)))
    f = f.union(W("YZ").circle(19).extrude(25).translate((DUCT_X1, DUCT_Y, AX_Z)))
    for a in range(7):
        bl = W("YZ").rect(4, 40).extrude(20).translate((DUCT_X1 + 2.5, DUCT_Y, AX_Z + 22))
        f = f.union(bl.rotate((0, DUCT_Y, AX_Z), (1, DUCT_Y, AX_Z), a * 360 / 7))
    f = f.union(W("YZ").circle(44).circle(42).extrude(2).translate((DUCT_X1 + 25, DUCT_Y, AX_Z)))
    return f


def hepa(cx, cy, cz, L=60, D=40):
    body = W("YZ").circle(D / 2).extrude(L).translate((cx - L / 2, cy, cz))
    c1 = W("YZ").circle(D / 2 - 5).workplane(offset=-12).circle(5).loft().translate((cx - L / 2, cy, cz))
    c2 = W("YZ").circle(5).workplane(offset=12).circle(D / 2 - 5).loft().translate((cx + L / 2, cy, cz))
    b1 = W("YZ").circle(4.8).extrude(16).translate((cx - L / 2 - 28, cy, cz))
    b2 = W("YZ").circle(4.8).extrude(16).translate((cx + L / 2 + 12, cy, cz))
    return body.union(c1).union(c2).union(b1).union(b2)


def hepa_clips(cx, cy, cz, D=40):
    c = None
    for sx in (-1, 1):
        k = box(10, D + 12, cz, cx + sx * 22, cy, 0).cut(W("YZ").circle(D / 2).extrude(12).translate((cx + sx * 22 - 6, cy, cz)))
        c = k if c is None else c.union(k)
    return c


def manifold(cx, cy, cz):
    """brass run: tee (thermistor plug, up) + cross (gauge up, vacuum-sensor tap front, bleed needle valve back)"""
    m = W("YZ").circle(7).extrude(60).translate((cx - 30, cy, cz))
    m = m.union(box(16, 16, 16, cx - 15, cy, cz - 8)).union(box(16, 16, 16, cx + 15, cy, cz - 8))
    m = m.union(cyl(12, 22, cx - 15, cy, cz)).union(hexprism(14, 6, cx - 15, cy, cz + 22))
    m = m.union(cyl(12, 26, cx + 15, cy, cz))
    m = m.union(W("XZ").circle(26).extrude(14).translate((cx + 15, cy + 7, cz + 52)))      # 2 in gauge
    m = m.union(W("XZ").circle(6).extrude(-26).translate((cx + 15, cy + 8, cz)))            # needle valve body
    m = m.union(W("XZ").circle(9).extrude(-6).translate((cx + 15, cy + 34, cz)))            # knob
    m = m.union(W("XZ").circle(3.2).extrude(16).translate((cx + 15, cy - 8, cz)))           # sensor tap barb
    m = m.union(W("YZ").circle(4.8).extrude(16).translate((cx - 46, cy, cz)))
    m = m.union(W("YZ").circle(4.8).extrude(16).translate((cx + 30, cy, cz)))
    sensor = box(18, 4, 14, cx + 15, cy - 36, 4)
    clamp = box(42, 22, cz - 7, cx, cy, 0)
    return m, sensor, clamp


def pump(cx, cy):
    body = box(70, 50, 52, cx, cy, 8)
    motor = W("YZ").circle(19).extrude(58).translate((cx + 35, cy, 8 + 26))
    heads = box(40, 54, 18, cx - 10, cy, 60)
    feet = box(80, 60, 8, cx + 10, cy, 0)
    ports = W("XZ").circle(4.8).extrude(14).translate((cx - 20, cy - 25, 70)).union(
        W("XZ").circle(4.8).extrude(14).translate((cx + 0, cy - 25, 70)))
    muff = W("XZ").circle(6.5).extrude(22).translate((cx + 0, cy - 39, 70))
    return body.union(motor).union(heads), feet, ports, muff


def ebox(cx, cy):
    b = box(110, 66, 42, cx, cy, 0).cut(box(106, 62, 42, cx, cy, 2))
    lid = box(110, 66, 2.5, cx, cy, 42)
    pcb = box(43, 18, 1.6, cx - 20, cy + 10, 8).union(box(34, 20, 1.6, cx + 25, cy + 12, 8)).union(
        box(34, 20, 1.6, cx + 25, cy - 14, 8))
    return b, lid, pcb


def tube(pts, r, kind="spline"):
    path = W("XY").spline([V(*p) for p in pts], includeCurrent=False) if kind == "spline" else W("XY").polyline(pts)
    p0 = V(*pts[0]); p1 = V(*pts[1])
    n = (p1 - p0).normalized()
    xd = n.cross(V(0, 0, 1)) if abs(n.z) < 0.9 else V(1, 0, 0)
    plane = cq.Plane(origin=p0, xDir=xd, normal=n)
    return W(plane).circle(r).sweep(path, transition="round")


def build_cooling_unit():
    parts = {}
    base, _ = cm201_base()
    parts["CM-201 base plate 1/8 in 6061"] = (base, "alu")
    coil, lead_in, lead_out = coil_solid()
    parts["CM-202 copper coil 3/8 OD (2.5 m)"] = (coil.union(lead_in).union(lead_out), "copper")
    parts["CM-203 cooler duct channel (print, ASA)"] = (cm203_duct_channel(), "print")
    parts["CM-203B cooler duct lid (print, ASA)"] = (cm203b_duct_lid(), "print")
    parts["CM-204 core plug (print, ASA)"] = (cm204_core_plug(), "print_acc")
    parts["CM-205 92 mm 24 V fan"] = (cm205_fan(), "fan")
    parts["CM-206 inline HEPA filter"] = (hepa(*HEPA_C), "hepa")
    parts["CM-206B HEPA clips (print)"] = (hepa_clips(*HEPA_C), "print")
    m, sensor, clamp = manifold(*MAN_C)
    parts["CM-207 sensor manifold (brass)"] = (m, "brass")
    parts["CM-207B manifold clamp (print)"] = (clamp, "print")
    parts["CM-208 XGZP6847A vacuum sensor"] = (sensor, "pcb")
    pb, feet, ports, muff = pump(*PUMP_C)
    parts["CM-209 24 V diaphragm vacuum pump"] = (pb.union(ports), "pump")
    parts["CM-210 pump anti-vibration feet"] = (feet, "print")
    parts["CM-211 sintered bronze muffler"] = (muff, "brass")
    b, lid, pcbs = ebox(*EBOX_C)
    parts["CM-212 electronics box (print)"] = (b, "print")
    parts["CM-213 electronics box lid (print)"] = (lid, "print_acc")
    parts["CM-214 Nano + MOSFET boards"] = (pcbs, "pcb")
    hx, hy, hz = HEPA_C
    t1 = tube([(COIL_X1, DUCT_Y, LEAD_TOP - 2), (COIL_X1, DUCT_Y, LEAD_TOP + 25), (-20, 0, 120), (-60, hy, 55),
               (hx - 50, hy, hz), (hx - 33, hy, hz)], 6.5)
    t2 = tube([(hx + 40, hy, hz), (MAN_C[0] - 60, hy, hz + 0.01), (MAN_C[0] - 38, hy, hz)], 6.5)
    t3 = tube([(MAN_C[0] + 38, hy, hz), (MAN_C[0] + 58, hy + 20, hz + 10), (160, -30, 100), (PUMP_C[0] - 20, -25, 100), (PUMP_C[0] - 20, -8, 72),
               (PUMP_C[0] - 20, 18, 70)], 6.5)
    parts["CM-215 vinyl tubing 3/8 ID (cold side)"] = (t1.union(t2).union(t3), "hose_cold")
    return parts, (COIL_X0, COIL_X1, LEAD_TOP)


# =====================================================================================
#  checks
# =====================================================================================
def interference(a, b):
    try:
        v = a.intersect(b).val().Volume()
    except Exception:
        v = 0.0
    return v


def main():
    log = []
    # ---------------- cartridge assembly at two poses
    results = {}
    for pose, zt in (("mid", -60.0), ("lowest", HOME - TRAVEL - T_FELT - T_MESH)):
        pist, z_base, col_top = build_piston(zt)
        ctx = bin_context()
        port = outlet_port()
        carr, ct = carriage(col_top)
        mp, mot, screw = motor_and_plate()
        allp = {}
        allp.update(ctx); allp.update(pist); allp.update(port)
        allp["rev2 Z carriage (simplified)"] = (carr, "print")
        allp["rev2 motor plate (simplified)"] = (mp, "print")
        allp["rev2 Prusa Z motor (simplified)"] = (mot, "pump")
        z_cake0 = zt + T_MESH + T_FELT
        allp["powder cake (visual only)"] = (box(BORE - 0.2, BORE - 0.2, HOME + 0.05 - z_cake0, z0=z_cake0), "cake")
        results[pose] = (allp, zt)
        # interference checks for the new parts against everything else
        new = [k for k in allp if k.startswith("CM-")]
        for k in new:
            for j, (s, _) in allp.items():
                if j == k or j.startswith("CM-") or j.startswith("powder"):
                    continue
                if "bottom plate" in j and ("bulkhead" in k):
                    continue
                if "housing back" in j and "panel bulkhead" in k:
                    continue
                v = interference(allp[k][0], s)
                if v > 0.5 and k.startswith("CM-104") and "walls" in j:
                    log.append(f"[{pose}] intended: CM-104 wiper overlaps walls {v:.0f} mm3 (0.6 mm interference seal)")
                elif v > 0.5:
                    log.append(f"[{pose}] INTERFERENCE {k} x {j}: {v:.1f} mm3")
        # clearances: lowest piston underside to bulkhead top
        if pose == "lowest":
            log.append(f"[lowest] piston base underside z = {z_base:.2f} mm; screw heads z = {z_base - 4:.2f};"
                       f" bulkhead top z = {Z_BP_TOP + BULK_HEX_IN:.2f};"
                       f" clearance under screw heads = {z_base - 4 - (Z_BP_TOP + BULK_HEX_IN):.2f} mm")
            fl_bot = z_base - 14
            log.append(f"[lowest] SHF8 flange bottoms z = {fl_bot:.2f}; wiper caps/bottom plate top {Z_BP_TOP:.2f};"
                       f" gap = {fl_bot - Z_BP_TOP:.2f} mm")
    # distances in plan
    import itertools
    px, py = PORT_XY
    def d(a, b): return math.hypot(a[0] - b[0], a[1] - b[1])
    log.append(f"port to guide SHF8 (0,42): {d(PORT_XY, (0, GUIDE_Y)):.1f} mm (need > 16 + 12.7 = 28.7)")
    log.append(f"port to column wiper cap (-25,0): {d(PORT_XY, (-COL_X, 0)):.1f} mm (need > 12 + 12.7 = 24.7)")
    log.append(f"port to bore wall: {BORE/2 - max(abs(px), abs(py)):.1f} mm (need > 12.7 hex + 2.2 fillet = 14.9)")
    log.append(f"port to junction box edge: {abs(py - (JB[1] + 15)):.1f} mm in y")
    log.append(f"felt-wrapped plate width {PLATE + 2*T_FELT:.2f} in bore {BORE} -> side gap {(BORE - PLATE - 2*T_FELT)/2:.2f} mm")
    log.append(f"perforated zone {PERF_SPAN + HOLE_D:.1f} mm square vs clamp-bar window {WINDOW} mm")
    log.append(f"open area of perforated zone: {81*math.pi*(HOLE_D/2)**2:.0f} mm2 = "
               f"{100*81*math.pi*(HOLE_D/2)**2/(PERF_SPAN+HOLE_PITCH)**2:.1f} % of the zone")
    log.append(f"stack below top plate: felt {T_FELT} + wiper {T_SIL} + bar {T_BAR} = {T_FELT+T_SIL+T_BAR:.2f} -> "
               f"M4x10 thread engagement {10 - (T_FELT+T_SIL+T_BAR):.2f} mm (blind hole 5.0)")
    stack = T_BASE + T_NUTS + T_BAR + T_SIL + T_FELT
    log.append(f"corner stack {stack:.2f} -> M4x20 engagement {20 - stack:.2f} mm; tip stops {T_PLATE - (20 - stack):.2f} mm under top face")

    # ---------------- export cartridge (mid pose)
    allp, zt = results["mid"]
    asm = cq.Assembly(name="cartridge_cooling_mods")
    for k, (s, c) in allp.items():
        asm.add(s, name=k.replace("/", "-"), color=col(c))
    asm.save(os.path.join(HERE, "step", "CM-100_cartridge_assembly_with_cooling_mods.step"))
    asm.save(os.path.join(HERE, "glb", "cartridge.glb"))
    # piston only (exploded) for renders
    pist, _, _ = build_piston(0.0)
    exp = cq.Assembly(name="breathing_piston_exploded")
    offs = {"CM-102": 42, "CM-103": 26, "CM-101": 0, "CM-104": -22, "rev2 clamp": -38, "rev2 M4 nut": -54,
            "rev2 G10": -70, "M4x20": -86, "rev2 SHF8": -100, "rev2 columns": -100, "rev2 piston therm": 0}
    for k, (s, c) in pist.items():
        o = next((v for kk, v in offs.items() if k.startswith(kk)), 0)
        if k.startswith("rev2 columns"):
            s = cyl(8, 60, COL_X, 0, -38).union(cyl(8, 60, -COL_X, 0, -38))
        exp.add(s.translate((0, 0, o)), name=k, color=col(c))
    exp.save(os.path.join(HERE, "glb", "piston_exploded.glb"))
    pa = cq.Assembly(name="breathing_piston")
    for k, (s, c) in pist.items():
        if k.startswith("rev2 columns"):
            s = cyl(8, 60, COL_X, 0, -96).union(cyl(8, 60, -COL_X, 0, -96))
        pa.add(s, name=k, color=col(c))
    pa.save(os.path.join(HERE, "step", "CM-100_breathing_piston_assembly.step"))
    pa.save(os.path.join(HERE, "glb", "piston.glb"))
    # single parts
    cq.exporters.export(cm101_top_plate(), os.path.join(HERE, "step", "CM-101_perforated_piston_top_plate.step"))
    cq.exporters.export(cm104_wiper(0), os.path.join(HERE, "step", "CM-104_silicone_wiper_ring.step"))
    cq.exporters.export(cm103_mesh(0), os.path.join(HERE, "step", "CM-103_support_mesh.step"))

    # ---------------- cooling unit
    cu, (cx0, cx1, z_top) = build_cooling_unit()
    for k in cu:
        for j in cu:
            if j <= k:
                continue
            pair = {k.split(" ")[0], j.split(" ")[0]}
            ok_pairs = [{"CM-202", "CM-204"}, {"CM-202", "CM-203"}, {"CM-202", "CM-203B"}, {"CM-203", "CM-203B"},
                        {"CM-206", "CM-206B"}, {"CM-207", "CM-207B"}, {"CM-207", "CM-208"}, {"CM-209", "CM-210"},
                        {"CM-209", "CM-211"}, {"CM-212", "CM-213"}, {"CM-212", "CM-214"}, {"CM-203", "CM-205"},
                        {"CM-202", "CM-215"}, {"CM-206", "CM-215"}, {"CM-207", "CM-215"}, {"CM-209", "CM-215"}]
            if pair in ok_pairs or "CM-201" in pair:
                continue
            v = interference(cu[k][0], cu[j][0])
            if v > 0.5:
                log.append(f"[cooling unit] INTERFERENCE {k} x {j}: {v:.1f} mm3")
    cua = cq.Assembly(name="cooling_unit")
    for k, (s, c) in cu.items():
        cua.add(s, name=k, color=col(c))
    cua.save(os.path.join(HERE, "step", "CM-200_cooling_unit_assembly.step"))
    cua.save(os.path.join(HERE, "glb", "cooling_unit.glb"))
    for k in [k for k in cu if "(print" in k]:
        nm = k.split(" (")[0].replace(" ", "_").replace("/", "-")
        cq.exporters.export(cu[k][0], os.path.join(HERE, "stl", nm + ".stl"))
    cq.exporters.export(cu["CM-201 base plate 1/8 in 6061"][0], os.path.join(HERE, "step", "CM-201_base_plate.step"))
    cq.exporters.export(cu["CM-202 copper coil 3/8 OD (2.5 m)"][0], os.path.join(HERE, "step", "CM-202_copper_coil.step"))

    with open(os.path.join(HERE, "checks.txt"), "w") as f:
        f.write("\n".join(log) + "\n")
    print("\n".join(log))
    meta = dict(coil_x0=cx0, coil_x1=cx1, coil_lead_top=z_top, AX_Z=AX_Z)
    json.dump(meta, open(os.path.join(HERE, "glb", "meta.json"), "w"))


if __name__ == "__main__":
    main()
