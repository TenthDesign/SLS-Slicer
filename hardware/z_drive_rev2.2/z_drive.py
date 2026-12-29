"""Tenth SLS rev 2.2: Z drive for even layers. Fine screw, anti-backlash nut, optical homing at the bottom.

    uv run --python 3.12 --with cadquery --with trimesh --with matplotlib python z_drive.py

Only the parts that change are here. Everything else is used unchanged from ../bin_prints (rev 2.1, left as it was).
Same frame as bin_prints.py: z = 0 is the UNDERSIDE of the bin bottom plate, +z up, +y = machine REAR.

What changed
  carriage       nut pocket for a TR8x2 anti-backlash nut, bolted from above through oversize holes so the nut can be
                 centred on the screw before it is tightened; flag for the optical sensor; no switch pad
  motor plate    two holes for the sensor bracket (motor, rods and contact tab are the same)
  sensor bracket new, holds a Panasonic PM-L25
"""
import math, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bin_prints"))
sys.dont_write_bytecode = True
import cadquery as cq
import bed_params as P
import bin_prints as B
from bin_prints import box, cyl, M3, M3_HEAD, M3_NUT, ROD, LM8_D, GUIDE_Y, SPEC

# ---------- bought parts, from the makers' drawings ----------
# StepperOnline 17E16S1504AB2-310RS drawing: 42.3 body, 40 long, 22 x 2 boss, 31 mm holes, Tr8x2, 310 mm screw
MOTOR_L = 40.0
LEAD, FULL_STEPS = 2.0, 200
# ZYLtech small-flange anti-backlash nut drawing: flange 22 x 4, body 10.3, body end 15 from the flange face, 4 x M3 on 16
NUT_FLANGE_D, NUT_FLANGE_T, NUT_PCD = 22.0, 4.0, 16.0
NUT_RING_D = 14.0      # spring and ring, scaled from ZYLtech's photo (13.8): MEASURE
NUT_TOTAL_L = 29.0     # flange face to ring end with the spring loose, scaled from the photo: MEASURE, must be <= this
# Panasonic PM-L25 drawing: 13.4 along the beam, 6 thick, 12 from foot to opening, beam 10 from the foot,
# slot 6 wide x 5.5 deep, foot 4 thick and 12 long, 2 x M3 at 8 mm pitch, 6 mm from the beam axis
PM = dict(w=13.4, t=6.0, depth=12.0, beam=10.0, slot_w=6.0, slot_d=5.5, foot_t=4.0, foot_l=12.0, pitch=8.0, hole=6.0)

# ---------- layout ----------
WEB = 5.0                                   # carriage web above the nut flange
NUT_FLOAT = 0.5                             # the nut can shift this far each way before it is tightened
HOME_C = P.C_BOTTOM + 1.0                   # the sensor trips 1 mm above the lowest point of travel
LOW_C = HOME_C + 0.5                        # lowest working position
SENS_Y = -33.0                              # centre of the sensor slot
SENS_FOOT_X = 37.0                          # face the sensor foot sits on; the slot opens towards the screw (-x)
BEAM_X = SENS_FOOT_X - PM["beam"]
BEAM_Z = P.Z_MP_TOP + 12.0
FLAG_Z = BEAM_Z - HOME_C                    # flag tip, relative to the carriage reference
FLAG_T = 2.0
BR_SCREWS = [(29.0, SENS_Y - 14.0), (29.0, SENS_Y + 14.0)]
Z_MP, Z_MP_TOP, TRAVEL_TOP = P.Z_MP, P.Z_MP_TOP, P.C_HOME


def carriage(kind):
    cx, H = SPEC[kind]["col"], B.LM8_L
    c = box(2 * cx, 22, 8, 0, 0, -8).union(box(24, 2 * GUIDE_Y, 8, 0, 0, -8))
    c = c.union(cyl(16, H, 0, 0, -H))                                            # skirt round the nut: stiffens the web
    c = c.union(box(BEAM_X + 2.0 - 10.0, 9.0, 8.0, (10.0 + BEAM_X + 2.0) / 2, SENS_Y, -8))      # flag arm
    c = c.union(box(6.0, FLAG_T, -8.0 - FLAG_Z + 1.0, BEAM_X - 1.0, SENS_Y, FLAG_Z))            # flag blade
    for sy in (-1, 1):
        c = c.union(cyl(12, H, 0, sy * GUIDE_Y, -H))
    for sx in (-1, 1):
        c = c.union(cyl(9, 22, sx * cx, 0, -15)).union(box(14, 11, 12, sx * cx, 11.5, -5))
    for sy in (-1, 1):
        y = sy * GUIDE_Y
        c = c.cut(cyl(LM8_D / 2, H + 2, 0, y, -H - 1)).cut(box(1.2, 14, H + 2, 0, y + sy * 12, -H - 1))
        for zz in (-7, -19):
            c = c.cut(cyl(14, 4, 0, y, zz - 2).cut(cyl(12.2, 4, 0, y, zz - 2)))
    # nut pocket first, then the column sockets (as rev 2.1)
    c = c.cut(cyl(NUT_FLANGE_D / 2 + NUT_FLOAT + 0.2, H, 0, 0, -WEB - H))
    c = c.cut(cyl(5.0, H, 0, 0, -H))                                             # screw passes the web
    for k in range(4):
        a = math.radians(45 + 90 * k)
        c = c.cut(cyl(M3 / 2 + NUT_FLOAT, 12, NUT_PCD / 2 * math.cos(a), NUT_PCD / 2 * math.sin(a), -9))
    for sx in (-1, 1):
        x = sx * cx
        c = c.cut(cyl(ROD / 2, 20, x, 0, -13)).cut(box(1.5, 13, 22, x, 9, -15))
        c = c.cut(cq.Workplane("YZ").circle(M3 / 2).extrude(20).translate((x - 10, 12.5, 1)))
        c = c.cut(cq.Workplane("YZ").circle(M3_HEAD / 2).extrude(5).translate((x + 4.2, 12.5, 1)))
        c = c.cut(cq.Workplane("YZ").polygon(6, M3_NUT).extrude(5).translate((x - 9.2, 12.5, 1)))
    return c


def motor_plate():
    m = B.motor_plate()
    for x, y in BR_SCREWS:                                        # M3 x 16 from below into the bracket's inserts
        m = m.cut(cyl(M3 / 2, 14, x, y, -1)).cut(cyl(M3_HEAD / 2 + 0.2, 4.0, x, y, -0.01))
    return m


def sensor_bracket():
    """local z = 0 on the motor plate's top face, same x and y as the drive"""
    zc = BEAM_Z - Z_MP_TOP
    x0, x1 = 24.5, SENS_FOOT_X + 5.0
    b = None
    for x, y in BR_SCREWS:                                        # two feet, open between them so powder falls through
        f = box(9.0, 10.0, 8.0, x, y, 0)
        b = f if b is None else b.union(f)
        b = b.union(box(x1 - x, 10.0, 8.0, (x + x1) / 2, y, 0))
    b = b.union(box(5.0, 38.0, zc + 6.0, SENS_FOOT_X + 2.5, SENS_Y, 0))     # wall the sensor foot sits on
    for x, y in BR_SCREWS:
        b = b.cut(cyl(B.INSERT / 2, 7.0, x, y, -0.01))
    for sy in (-1, 1):                                            # sensor screws: M3 x 12, nuts behind the wall
        b = b.cut(cq.Workplane("YZ").circle(M3 / 2).extrude(8).translate((SENS_FOOT_X - 1, SENS_Y + sy * PM["pitch"] / 2, zc - PM["hole"])))
        b = b.cut(cq.Workplane("YZ").polygon(6, M3_NUT).extrude(3).translate((SENS_FOOT_X + 2.6, SENS_Y + sy * PM["pitch"] / 2, zc - PM["hole"])))
    return b


# ---------- stand-ins for the bought parts (for the clash check) ----------
def sensor():
    q = PM; x0 = SENS_FOOT_X - q["depth"]
    s = box(q["depth"], q["w"], q["t"], SENS_FOOT_X - q["depth"] / 2, SENS_Y, BEAM_Z - 3.0)
    s = s.cut(box(q["slot_d"] + 1, q["slot_w"], q["t"] + 2, x0 + (q["slot_d"] - 1) / 2, SENS_Y, BEAM_Z - 4.0))
    return s.union(box(q["foot_t"], q["w"], q["foot_l"], SENS_FOOT_X - q["foot_t"] / 2, SENS_Y, BEAM_Z + 3.0 - q["foot_l"]))

def nut():
    n = cyl(NUT_FLANGE_D / 2, NUT_FLANGE_T, 0, 0, -WEB - NUT_FLANGE_T)
    n = n.union(cyl(NUT_RING_D / 2, NUT_TOTAL_L, 0, 0, -WEB - NUT_TOTAL_L)).cut(cyl(4.2, 60, 0, 0, -50))
    for k in range(4):
        a = math.radians(45 + 90 * k)
        n = n.union(cyl(3.0, 2.2, 8 * math.cos(a), 8 * math.sin(a), 0).cut(cyl(4.2, 5, 0, 0, -1)))     # button heads on the web
    return n

def fixed(kind):
    S = SPEC[kind]; f = {"bottom_plate": B.bottom_plate(kind), "motor_plate": motor_plate().translate((0, 0, Z_MP))}
    for sy in (-1, 1):
        f[f"guide_flange{sy:+d}"] = B.flange().mirror("XY").translate((0, sy * GUIDE_Y, 0))
        f[f"guide_rod{sy:+d}"] = cyl(4, P.GUIDE_LEN, 0, sy * GUIDE_Y, Z_MP)
    for sx in (-1, 1):
        f[f"wiper_cap{sx:+d}"] = B.wiper_cap().translate((sx * S["col"], 0, -6))
    f["motor"] = box(42.3, 42.3, MOTOR_L, 0, 0, Z_MP - MOTOR_L).union(cyl(11, 2, 0, 0, Z_MP))
    f["screw"] = cyl(4, P.SCREW_LEN, 0, 0, Z_MP)
    f["sensor_bracket"] = sensor_bracket().translate((0, 0, Z_MP_TOP))
    f["sensor"] = sensor()
    return f

def moving(kind, c):
    S = SPEC[kind]; m = {"carriage": carriage(kind).translate((0, 0, c)), "nut": nut().translate((0, 0, c))}
    zt = c - 13 + P.COL_LEN
    for sx in (-1, 1):
        m[f"column{sx:+d}"] = cyl(4, P.COL_LEN, sx * S["col"], 0, c - 13)
        m[f"column_flange{sx:+d}"] = B.flange().mirror("XY").translate((sx * S["col"], 0, zt))
    m["piston_base"] = B.piston_base(kind).translate((0, 0, zt))
    return m

def overlap(a, b):
    v = a.intersect(b).vals()
    return sum(s.Volume() for s in v if hasattr(s, "Volume")) if v else 0.0

def check():
    """every moving part against every fixed part at 12 heights, plus the fixed and moving parts among themselves"""
    bad = 0
    heights = sorted({TRAVEL_TOP, TRAVEL_TOP - 2, TRAVEL_TOP - 20, TRAVEL_TOP - 57, TRAVEL_TOP - 95, TRAVEL_TOP - 105,
                      TRAVEL_TOP - 110, LOW_C + 1, LOW_C, HOME_C, HOME_C - 0.5, P.C_BOTTOM}, reverse=True)
    for kind in ("build", "feed"):
        F = fixed(kind)
        for c in heights:
            M = moving(kind, c)
            for mn, m in M.items():
                for fn, f in F.items():
                    if mn.startswith("column") and "flange" not in mn and fn[:5] in ("botto", "wiper"): continue
                    v = overlap(m, f)
                    if v > 0.05: print(f"CLASH {kind} c={c:.1f}: {mn} x {fn} {v:.2f} mm3"); bad += 1
        names = list(F)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                if a.startswith("guide") and b.startswith("guide") or "bottom_plate" in (a, b) or {a, b} == {"motor", "screw"}: continue
                v = overlap(F[a], F[b])
                if v > 0.05: print(f"CLASH {kind}: {a} x {b} {v:.2f} mm3"); bad += 1
        v = overlap(M["carriage"], M["nut"])
        if v > 0.05: print(f"CLASH {kind}: carriage x nut {v:.2f} mm3"); bad += 1
        # the flag must block the beam at home, and leave it clear at the lowest working height
        beam = cq.Workplane("XZ").rect(0.8, 1.2).extrude(3, both=True).translate((BEAM_X, SENS_Y, BEAM_Z))
        at = lambda c: overlap(carriage(kind).translate((0, 0, c)), beam)
        print(f"{kind}: beam blocked at home-0.6 {at(HOME_C - 0.61):.2f}, clear at home+0.7 {at(HOME_C + 0.7):.2f} (volumes)")
        if at(HOME_C - 0.61) < 1.5 or at(HOME_C + 0.7) > 0: bad += 1
        blade = overlap(carriage(kind).translate((0, 0, P.C_BOTTOM)), sensor().translate((0, 0, 0)))
        if blade > 0: bad += 1
    print("clashes:", bad); return bad

def numbers():
    step = LEAD / FULL_STEPS
    print(f"one full step = {step:.3f} mm; 0.10 mm layer = {0.10/step:.0f} steps, 0.12 mm feed = {0.12/step:.0f} steps")
    usable = TRAVEL_TOP - LOW_C
    b, f = SPEC["build"]["bore"], SPEC["feed"]["bore"]
    ratio = (f[0] * f[1]) / (b[0] * b[1])
    print(f"usable travel {usable:.2f} mm")
    print(f"feed 0.12 per 0.10 layer = {ratio*1.2:.2f}x the layer volume (feed area {ratio:.3f}x build)")
    n = usable / 0.12
    print(f"a full feed bin gives {n:.0f} layers = {n*0.10:.1f} mm at 0.12; {usable/0.11*0.1:.1f} mm at 0.11; {usable:.1f} mm at 0.10 ({ratio:.2f}x)")
    print(f"screw tip {-(Z_MP + P.SCREW_LEN):.1f} mm under the bottom plate; nut to motor boss at the bottom "
          f"{P.C_BOTTOM - WEB - NUT_TOTAL_L - (Z_MP + 2):.1f} mm; carriage to motor plate {P.C_BOTTOM - B.LM8_L - Z_MP_TOP:.1f} mm")
    tan_l = LEAD / (math.pi * 7.0)
    for mu in (0.10, 0.15, 0.20): print(f"  friction {mu}: slides down by itself when unpowered? {tan_l > mu/math.cos(math.radians(15))} (8 mm lead: {4*tan_l > mu/math.cos(math.radians(15))})")

PARTS = {"build_carriage_r22": (lambda: carriage("build"), 1), "feed_carriage_r22": (lambda: carriage("feed"), 1),
         "motor_plate_r22": (motor_plate, 2), "sensor_bracket_r22": (sensor_bracket, 2)}

def preview():
    import trimesh, numpy as np, matplotlib; matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    col = dict(carriage="#f59a6b", nut="#d9b23c", sensor="#4b4f8f", sensor_bracket="#86c5a4", motor="#555", screw="#999",
               motor_plate="#c9c4dc")
    fig = plt.figure(figsize=(15, 8))
    for i, (c, t) in enumerate(((TRAVEL_TOP, "top of travel"), (HOME_C, "home, at the bottom"))):
        ax = fig.add_subplot(1, 2, i + 1, projection="3d"); parts = {**fixed("build"), **moving("build", c)}
        for n, s in parts.items():
            if n in ("bottom_plate", "piston_base") or n.startswith("column_f"): continue
            v, f = s.val().tessellate(0.15) if len(s.vals()) == 1 else cq.Compound.makeCompound(s.vals()).tessellate(0.15)
            v = np.array([p.toTuple() for p in v]); tri = v[np.array(f)]
            nn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]); nn /= np.linalg.norm(nn, axis=1)[:, None] + 1e-9
            sh = 0.6 + 0.4 * np.abs(nn @ np.array([.4, -.5, .77]))
            rgb = np.array(matplotlib.colors.to_rgb(col.get(n, "#dddddd")))
            ax.add_collection3d(Poly3DCollection(tri, facecolors=np.clip(sh[:, None] * rgb, 0, 1), edgecolor="none"))
        ax.set_box_aspect((1, 1.3, 1.5)); ax.set_xlim(-60, 60); ax.set_ylim(-70, 86); ax.set_zlim(-210, -30); ax.view_init(16, -38); ax.set_axis_off(); ax.set_title(t)
    fig.tight_layout(); fig.savefig(os.path.join(HERE, "z_drive_rev2.2.png"), dpi=110)

if __name__ == "__main__":
    os.makedirs(os.path.join(HERE, "stl"), exist_ok=True)
    numbers()
    for n, (fn, q) in PARTS.items():
        s = fn(); bb = s.val().BoundingBox()
        assert len(s.solids().vals()) == 1 and s.val().isValid(), n
        cq.exporters.export(s, os.path.join(HERE, "stl", f"{n}_x{q}.stl"), tolerance=0.02, angularTolerance=0.1)
        print(f"{n:24s} x{q} {bb.xlen:.1f} x {bb.ylen:.1f} x {bb.zlen:.1f} mm")
    bad = check()
    a = cq.Assembly()
    for n, s in {**fixed("build"), **moving("build", HOME_C)}.items(): a.add(s, name=n)
    a.save(os.path.join(HERE, "build_z_drive_rev2.2_home.step"))
    preview(); sys.exit(bool(bad))
