"""Tenth SLS rev2 bed core: every flat part cut from the stock in the order, plus the CM-1 cooling-module flat parts.

    python cut_parts.py      (needs CadQuery for the bin_prints hole lists, plus ezdxf and matplotlib)

writes cut/
    parts/<KEY>_<name>.dxf      one DXF per part, real size, mm
    sheets/<stock>.dxf          each stock sheet with its parts laid out for straight saw cuts (or the Wazer)
    Tenth_shop_pack.pdf         cut layouts, then 1:1 drilling templates (print at 100 %, check the 50 mm bar)
    cut_list.csv                every part: stock, size, qty, holes

This is the single source of truth for the flat parts: ../assembly/unified_assembly.py extrudes these same outlines
and holes, so the CAD and the cut files cannot drift apart. All shared numbers come from bed_params.py and the hole
lists from bin_prints.py (bottom_holes, base_holes) and piston_top_airflow.py (the air ring).

Coordinates: every part is drawn centred on its own origin, seen from ABOVE as it sits in the machine
(+y = machine rear), except where a part says it is seen from below. Bin parts use the bin's own axes, so a hole at
(x, y) on a part is at (x, y) from the bore centre.

DXF layers (the Wazer software, and any CAM, lets you pick layers):
    CUT_OUTLINE        outside edge                         CUT_INNER       inside cut-outs (gasket windows)
    CUT_HOLE_<d>       holes 6 mm and up: Wazer-cut or step-drill
    DRILL_<d>          through holes under 6 mm: drill by hand (a Wazer pierce in 1/4 in plate is unreliable)
    TAP_M<n>_<d>       tap-drill size, then tap.            BLIND_<...>     blind holes, depth in the name
    SLOT_<w>x<l>       slot                                 NO_CUT_*        labels, sheet edge, saw-cut guides
"""
import csv, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.argv = sys.argv[:1]
import bed_params as P

OUT = os.path.join(HERE, "cut")

# ---------------------------------------------------------------------------------------------------------------
#  drill chart: metric size -> nearest common US drill (school shops are often inch-only)
# ---------------------------------------------------------------------------------------------------------------
US_DRILL = {2.5: "#39 (2.53)", 3.0: "1/8 in (3.18)", 3.3: "#30 (3.26)", 4.2: "#19 (4.22)", 4.5: "#16 (4.50)",
            5.5: "7/32 in (5.56)", 6.35: "1/4 in", 7.4: "9/32 in punch (7.14)", 8.0: "5/16 in (7.94)",
            8.2: "21/64 in (8.33)", 9.0: "23/64 in (9.13)", 19.05: "3/4 in step drill or hole saw"}
TAP_FOR = {2.5: "M3", 3.3: "M4", 4.2: "M5"}


class Hole:
    """kind: thru | tap (tap-drill d, then tap through) | blind | blind_tap | slot | punch (soft parts)"""
    def __init__(self, x, y, d, kind="thru", note="", depth=None, length=None, layers="both", along_y=False):
        self.x, self.y, self.d, self.kind, self.note = x, y, d, kind, note
        self.depth, self.length, self.layers, self.along_y = depth, length, layers, along_y

    def half_extent(self):
        """(half size in x, half size in y), part coordinates"""
        if self.kind != "slot":
            return self.d / 2, self.d / 2
        return ((self.d / 2, self.length / 2) if self.along_y else (self.length / 2, self.d / 2))

    def layer(self):
        d = f"{self.d:g}"
        if self.kind == "slot":
            return f"SLOT_{d}x{self.length:g}"
        if self.kind == "tap":
            return f"TAP_{TAP_FOR[self.d]}_{d}"
        if self.kind == "blind_tap":
            return f"BLIND_TAP_{TAP_FOR[self.d]}_{d}_{self.depth:g}DEEP"
        if self.kind == "blind":
            return f"BLIND_{d}_{self.depth:g}DEEP"
        if self.kind == "punch":
            return f"PUNCH_{d}"
        return f"CUT_HOLE_{d}" if self.d >= 6 else f"DRILL_{d}"

    def label(self):
        us = US_DRILL.get(round(self.d, 2), "")
        if self.kind == "tap":
            return f"{TAP_FOR[self.d]} tap: drill {self.d:g} [{us}], tap through"
        if self.kind == "blind_tap":
            return f"{TAP_FOR[self.d]} BLIND: drill {self.d:g} [{us}] {self.depth:g} deep, bottoming tap"
        if self.kind == "blind":
            return f"BLIND {self.d:g} [{us}] {self.depth:g} deep"
        if self.kind == "slot":
            return f"slot {self.d:g} wide x {self.length:g} long"
        if self.kind == "punch":
            return f"punch {self.d:g} [{us}]"
        return f"drill {self.d:g} [{us}]"


class Part:
    def __init__(self, key, name, stock, qty, w, h, holes=(), inner=(), notes="", view="top", corner_r=0.0,
                 edge_marks=(), template=True, group=""):
        self.key, self.name, self.stock, self.qty = key, name, stock, qty
        self.w, self.h = w, h                      # outline, centred on the origin
        self.holes = list(holes)
        self.inner = list(inner)                   # inner cut-out rectangles: (cx, cy, w, h)
        self.notes, self.view, self.corner_r = notes, view, corner_r
        self.edge_marks = edge_marks               # (side 'N'|'S'|'E'|'W', text) printed on the template
        self.template, self.group = template, group


STOCK = {
    "alu_1-8": dict(t=3.175, w=609.6, h=304.8, title="6061-T6 aluminium sheet 1/8 in (3.175 mm), 12 x 24 in"),
    "alu_1-4": dict(t=6.35, w=304.8, h=304.8, title="6061 aluminium plate 1/4 in (6.35 mm), 12 x 12 in"),
    "g10_A":   dict(t=3.0, w=300.0, h=300.0, title="FR4/G10 sheet A, 300 x 300 x 3 mm"),
    "g10_B":   dict(t=3.0, w=300.0, h=300.0, title="FR4/G10 sheet B, 300 x 300 x 3 mm"),
    "sil_1":   dict(t=1.5, w=300.0, h=300.0, title="Silicone sheet 1.5 mm, 300 x 300 mm, non-adhesive, sheet 1"),
    "sil_2":   dict(t=1.5, w=300.0, h=300.0, title="Silicone sheet 1.5 mm, 300 x 300 mm, non-adhesive, sheet 2"),
    "filter":  dict(t=1.5, w=0, h=0, title="CM-1 filter stack (felt, mesh, screen, blanket): cut with scissors / snips"),
    "cm201":   dict(t=12.0, w=0, h=0, title="CM-201 cooling-unit base: 12 mm plywood (or a 2nd 1/8 in sheet)"),
}
EDGE, GAP = P.NEST_EDGE, P.NEST_GAP


# ---------------------------------------------------------------------------------------------------------------
#  the parts
# ---------------------------------------------------------------------------------------------------------------
def _bin_lists():
    import bin_prints as B                  # CadQuery: builds the printed parts too (about 10 s)
    import piston_top_airflow as A          # plain Python: the air-ring hole list
    return B, A


def build_parts():
    B, A = _bin_lists()
    parts = []
    M3t, M4t, M5t = P.HW["M3"]["tap"], P.HW["M4"]["tap"], P.HW["M5"]["tap"]
    M4c, M5c = P.HW["M4"]["clear"], P.HW["M5"]["clear"]
    for kind in ("build", "feed"):
        S = P.SPEC[kind]; bx, by = S["bore"]; pw, pd = S["piston"]; K = kind[0].upper()
        OX, OY = P.bin_frame(kind)
        # ---- walls (1/8 in), pinwheel: each wall = inside side + one wall thickness, no holes
        wx, wy = bx + P.T_WALL, by + P.T_WALL
        if wx == wy:
            parts.append(Part(f"W{K}", f"{kind} wall (all 4 the same)", "alu_1-8", 4, wx, P.WALL_H, group=kind,
                              notes="Plain rectangle. All 4 within 0.1 mm of the same height; ends square.", template=False))
        else:
            parts.append(Part(f"W{K}X", f"{kind} wall, front/back", "alu_1-8", 2, wx, P.WALL_H, group=kind,
                              notes="Plain rectangle, ends square.", template=False))
            parts.append(Part(f"W{K}Y", f"{kind} wall, left/right", "alu_1-8", 2, wy, P.WALL_H, group=kind,
                              notes="Plain rectangle, ends square.", template=False))
        # ---- frame strips (1/4 in), pinwheel. Local: u along the strip, v across; v = -width/2 is the BORE edge.
        L, Wd = bx + P.FRAME_OX_ADD, P.FRAME_OY_ADD               # back/front strip
        tie_u, tie_v = (bx + P.TIE_ROD_OFF) - L / 2, P.TIE_ROD_OFF - Wd / 2
        dow_u = bx / 2 - L / 2
        tie = Hole(tie_u, tie_v, M5t, "tap", "tie rod")
        parts.append(Part(f"F{K}B", f"{kind} frame strip, BACK (round dowel hole)", "alu_1-4", 1, L, Wd, group=kind,
                          holes=[tie, Hole(dow_u, 0, 6.35, "thru", "deck dowel, 1/4 in")],
                          edge_marks=(("S", "BORE EDGE"), ("E", "corner end")),
                          notes="Top (deck) face up. The tie-rod hole end runs past the corner."))
        parts.append(Part(f"F{K}F", f"{kind} frame strip, FRONT (dowel slot)", "alu_1-4", 1, L, Wd, group=kind,
                          holes=[tie, Hole(dow_u, 0, 6.35, "slot", "deck dowel slot", length=10.0, along_y=True)],
                          edge_marks=(("S", "BORE EDGE"), ("E", "corner end")),
                          notes="Top (deck) face up. The slot runs ACROSS the strip, toward the back dowel, so hole-spacing "
                                "errors can't bind it: drill two 1/4 in holes 3.65 apart, file between."))
        Ls, Ws = by + P.FRAME_OY_ADD, P.FRAME_OX_ADD               # left/right strip
        parts.append(Part(f"F{K}S", f"{kind} frame strip, LEFT/RIGHT (both the same)", "alu_1-4", 2, Ls, Ws, group=kind,
                          holes=[Hole(Ls / 2 - (P.FRAME_OY_ADD - P.TIE_ROD_OFF), P.TIE_ROD_OFF - Ws / 2, M5t, "tap", "tie rod")],
                          edge_marks=(("S", "BORE EDGE"), ("E", "corner end")),
                          notes="Top (deck) face up."))
        # ---- piston top (1/4 in): seen from BELOW, every hole drilled from the underside
        sc = 6.35
        m4 = [(sx * (pw / 2 - sc), sy * (pd / 2 - sc)) for sx in (-1, 1) for sy in (-1, 1)]
        m4 += [(sx * (pw / 2 - sc), 0) for sx in (-1, 1)] + [(0, sy * (pd / 2 - sc)) for sy in (-1, 1)]
        holes = [Hole(x, y, M4t, "blind_tap", "wiper bars / corners", depth=5.0) for x, y in m4]
        if kind == "build":
            holes += [Hole(x, y, A.HOLE_D, "thru", "air ring") for x, y in A.HOLES]
            therm = (-A.PITCH, A.RING)             # in a skipped ring position by the heater-lead exit
            holes.append(Hole(*therm, 3.0, "blind", "thermistor bead", depth=3.0))
            nm, nt = "build piston top, AIR RING (CM-1)", (f"{len(A.HOLES)} x 3.0 air holes on a {2*A.RING:.2f} square ring, "
                     "3 left out at the rear for the heater leads. Deburr the TOP face dead smooth: the felt sits on it.")
        else:
            holes.append(Hole(-12.7, 28.4, 3.0, "blind", "thermistor bead", depth=3.0))
            nm, nt = "feed piston top", "No air holes: the feed piston never gets airflow."
        parts.append(Part(f"PT{K}", nm, "alu_1-4", 1, pw, pd, holes=holes, view="below", group=kind,
                          edge_marks=(("N", "REAR"),), notes=nt + " Blind holes must NOT break through the top face."))
        # ---- clamp bars (1/8 in)
        cl = pw / 2 - sc
        parts.append(Part(f"C{K}L", f"{kind} clamp bar, long", "alu_1-8", 2, pw, 12.7, group=kind,
                          holes=[Hole(x, 0, M4c, "thru", "M4") for x in (-cl, 0, cl)]))
        parts.append(Part(f"C{K}S", f"{kind} clamp bar, short", "alu_1-8", 2, pd - 25.4, 12.7, group=kind,
                          holes=[Hole(0, 0, M4c, "thru", "M4")]))
        # ---- FR4 bottom plate, two 3 mm layers (holes from bin_prints.bottom_holes)
        bw, bd = S["bottom"]
        both, lower = [], []
        for x, y, dg, _dp, layers, what in B.bottom_holes(kind):
            k = "tap" if "tap" in what else "thru"
            h = Hole(x, y, dg, k, what.replace(", tap M3", "").replace(", tap M5", ""), layers=layers)
            (both if layers == "both" else lower).append(h)
        if kind == "build":                       # CM-1 outlet bulkhead, through both layers
            both.append(Hole(-30.0, 30.0, 19.05, "thru", "CM-1 outlet bulkhead (3/4 in)"))
        parts.append(Part(f"B{K}U", f"{kind} bottom plate, UPPER layer (powder side)", "g10_A" if K == "B" else "g10_B", 1,
                          bw, bd, holes=both, group=kind, edge_marks=(("N", "REAR"),),
                          notes="Only the holes that pass through both layers, so powder can't reach a screw. "
                                "Stack-drill these with the lower layer clamped underneath."))
        parts.append(Part(f"B{K}L", f"{kind} bottom plate, LOWER layer", "g10_A" if K == "B" else "g10_B", 1,
                          bw, bd, holes=both + lower, group=kind, edge_marks=(("N", "REAR"),),
                          notes="Seen from above (the face that glues to the upper layer). "
                                "Drill the both-layer holes as a stack first, then the rest in this layer only."))
        # ---- FR4 piston base, 3 mm (bin_prints.base_holes)
        bh = [Hole(x, y, d, "thru", w) for x, y, d, w in B.base_holes(kind)]
        parts.append(Part(f"PB{K}", f"{kind} piston base", "g10_A", 1, pw, pd, holes=bh, group=kind,
                          edge_marks=(("N", "REAR"),), notes="Wire hole at the rear."))
        # ---- silicone (1/16 in)
        wo = (bx + 1.2, by + 1.2); wi = (pw - 25.4, pd - 25.4)
        wh = [Hole(x, y, M4c, "punch", "M4") for x, y in m4]
        parts.append(Part(f"S{K}W", f"{kind} piston wiper", "sil_1" if K == "B" else "sil_2", 1, *wo, holes=wh,
                          inner=[(0, 0, *wi)], group=kind,
                          notes="0.6 mm bigger than the bore each side: the lip bends up against the walls and seals."))
        parts.append(Part(f"S{K}G", f"{kind} base gasket (walls to bottom plate)", "sil_1" if K == "B" else "sil_2", 1,
                          bx + 6.35, by + 6.35, inner=[(0, 0, bx - 2, by - 2)], group=kind))
        parts.append(Part(f"S{K}F", f"{kind} frame gasket (frame to deck)", "sil_1", 1, 2 * OX, 2 * OY,
                          inner=[(0, 0, bx, by)], holes=[Hole(0, sy * P.DOWEL_Y, 8.0, "punch", "dowel") for sy in (-1, 1)],
                          group=kind))
    parts.append(Part("SWW", "column wiper washer (silicone)", "sil_2", 4, 20, 20, holes=[Hole(0, 0, 7.4, "punch", "column")],
                      group="both", notes="Round, 20 mm. The hole stretches over the 8 mm column and wipes it. BUILD.md uses "
                                          "printed TPU washers for cold tests: these are the hot-run version.",
                      corner_r=10))
    # ---- CM-1 filter stack on the build piston (Tenth stack, revised 2026-11-24)
    parts.append(Part("XF1", "PTFE needle felt (the filter)", "filter", 1, 88.9, 88.9, group="CM-1", template=False,
                      notes="Full plate size. RTV-seal its border to the solid aluminium."))
    parts.append(Part("XF2", "400-mesh 304 stainless (felt support)", "filter", 1, 80, 80, group="CM-1", template=False,
                      notes="Stops 4.5 mm inside the plate edge so the felt covers its edge."))
    parts.append(Part("XF3", "drainage screen, aluminium window screen", "filter", 2, 80, 80, group="CM-1", template=False,
                      notes="Two layers under the mesh. Never fibreglass screen (PVC-coated)."))
    parts.append(Part("XF4", "ceramic blanket under the heater pad", "filter", 1, 46, 46, group="CM-1", template=False,
                      notes="Wrap in aluminium foil tape so it can't shed fibres toward the pump. N95 on, cut outdoors."))
    # ---- CM-201 cooling-unit base (from the CM-1 model)
    import importlib.util
    spec = importlib.util.spec_from_file_location("cm1_build_cad", os.path.join(HERE, "..", "cooling_CM-1", "cad", "build_cad.py"))
    sys.path.insert(0, os.path.join(HERE, "..", "cooling_CM-1", "cad"))
    CM = importlib.util.module_from_spec(spec); spec.loader.exec_module(CM)
    _, cm_holes = CM.cm201_base()
    parts.append(Part("CM201", "CM-201 cooling-unit base", "cm201", 1, CM.BASE_L2, CM.BASE_W2, corner_r=8, group="CM-1",
                      holes=[Hole(x, y, 4.5, "thru", "M4") for x, y in cm_holes],
                      notes="400 x 220: too big for the spare on the 1/8 in sheet. Use 12 mm plywood (M4 wood screws "
                            "or T-nuts) or a second 1/8 in sheet."))
    return parts


# ---------------------------------------------------------------------------------------------------------------
#  layouts: rows of parts across each sheet (every row is one straight rip cut, then cross cuts)
# ---------------------------------------------------------------------------------------------------------------
NEST = {
    "alu_1-8": [["WB", "WB", "WB", "WB", "WFX"],
                ["WFX", "WFY", "WFY", ("bars", [["CFL", "CBL"], ["CFL", "CBL"], ["CFS", "CFS", "CBS"], ["CBS"]])]],
    "alu_1-4": [["PTF", "PTB"], ["FFB", "FBB"], ["FFF", "FBF"], ["FFS", "FBS"], ["FFS", "FBS"]],
    "g10_A":   [["BBU", "BBL"], ["PBF", "PBB"]],
    "g10_B":   [["BFU"], ["BFL"]],
    "sil_1":   [["SFF", "SBW"], [("rot", "SBF"), "SBG"]],
    "sil_2":   [["SFW"], ["SFG", ("washers", [["SWW", "SWW"], ["SWW", "SWW"]])]],
}


def nest(parts):
    """returns {stock: [(part, x0, y0, rot)]} with x0, y0 the lower-left corner on the sheet, plus rip-cut lines"""
    by = {p.key: p for p in parts}
    out, cuts = {}, {}

    def dims(item):
        if isinstance(item, tuple) and item[0] == "rot":
            p = by[item[1]]; return p.h, p.w, p, 90
        p = by[item]; return p.w, p.h, p, 0

    for stock, rows in NEST.items():
        placed, rips = [], []
        y = EDGE
        for row in rows:
            x = EDGE; rh = 0.0
            blocks = []
            for item in row:
                if isinstance(item, tuple) and item[0] in ("bars", "washers"):
                    blocks.append((x, item[1])); continue
                w, h, p, rot = dims(item)
                placed.append((p, x, y, rot)); x += w + GAP; rh = max(rh, h)
            for bx0, sub in blocks:                       # a sub-block of short rows inside the main row
                yy = y
                for srow in sub:
                    xx = bx0; sh = 0
                    for k in srow:
                        p = by[k]; placed.append((p, xx, yy, 0)); xx += p.w + GAP; sh = max(sh, p.h)
                    yy += sh + GAP
                rh = max(rh, yy - GAP - y)
            y += rh
            rips.append(y + GAP / 2)
            y += GAP
        sw, sh = STOCK[stock]["w"], STOCK[stock]["h"]
        for p, x0, y0, rot in placed:
            w, h = (p.h, p.w) if rot else (p.w, p.h)
            assert x0 + w <= sw - EDGE + 1e-6 and y0 + h <= sh - EDGE + 1e-6, f"{p.key} falls off {stock}"
        out[stock] = placed; cuts[stock] = rips[:-1]
    # every sheet part must be placed exactly qty times
    for p in parts:
        if p.stock in NEST:
            n = sum(1 for q, *_ in out[p.stock] if q.key == p.key)
            assert n == p.qty, f"{p.key}: nested {n}, need {p.qty}"
    return out, cuts


# ---------------------------------------------------------------------------------------------------------------
#  geometry helpers shared by DXF, PDF and the CAD
# ---------------------------------------------------------------------------------------------------------------
def placed_holes(p, x0=0.0, y0=0.0, rot=0, mirror=False):
    """hole centres for a part placed with its lower-left corner at (x0, y0); rot 0 or 90"""
    out = []
    for h in p.holes:
        x, y = (-h.x if mirror else h.x), h.y
        if rot:
            x, y = -y, x
            cx, cy = x0 + p.h / 2, y0 + p.w / 2
        else:
            cx, cy = x0 + p.w / 2, y0 + p.h / 2
        out.append((h, cx + x, cy + y))
    return out


def slot_points(h, cx, cy, rot=0):
    a = (1, 0) if (not rot) != h.along_y else (0, 1)
    half = (h.length - h.d) / 2
    return (cx - a[0] * half, cy - a[1] * half), (cx + a[0] * half, cy + a[1] * half)


# ---------------------------------------------------------------------------------------------------------------
#  DXF
# ---------------------------------------------------------------------------------------------------------------
def _dxf_part(msp, p, x0, y0, rot=0, label=True):
    import ezdxf
    w, h = (p.h, p.w) if rot else (p.w, p.h)
    if p.corner_r and abs(p.w - p.h) < 1e-6 and p.corner_r >= p.w / 2 - 1e-6:
        msp.add_circle((x0 + w / 2, y0 + h / 2), p.w / 2, dxfattribs={"layer": "CUT_OUTLINE"})
    elif p.corner_r:
        r = p.corner_r
        pts = [(x0 + r, y0, 0), (x0 + w - r, y0, 0.4142), (x0 + w, y0 + r, 0), (x0 + w, y0 + h - r, 0.4142),
               (x0 + w - r, y0 + h, 0), (x0 + r, y0 + h, 0.4142), (x0, y0 + h - r, 0), (x0, y0 + r, 0.4142)]
        msp.add_lwpolyline(pts, format="xyb", close=True, dxfattribs={"layer": "CUT_OUTLINE"})
    else:
        msp.add_lwpolyline([(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)], close=True,
                           dxfattribs={"layer": "CUT_OUTLINE"})
    for (cx, cy, iw, ih) in p.inner:
        if rot:
            cx, cy, iw, ih = -cy, cx, ih, iw
        ox, oy = x0 + w / 2 + cx, y0 + h / 2 + cy
        msp.add_lwpolyline([(ox - iw / 2, oy - ih / 2), (ox + iw / 2, oy - ih / 2), (ox + iw / 2, oy + ih / 2),
                            (ox - iw / 2, oy + ih / 2)], close=True, dxfattribs={"layer": "CUT_INNER"})
    for hl, cx, cy in placed_holes(p, x0, y0, rot):
        if hl.kind == "slot":
            (ax, ay), (bx_, by_) = slot_points(hl, cx, cy, rot)
            r = hl.d / 2
            if ((not rot) != hl.along_y):
                pts = [(ax, ay - r, 0), (bx_, by_ - r, 1), (bx_, by_ + r, 0), (ax, ay + r, 1)]
            else:
                pts = [(ax + r, ay, 0), (bx_ + r, by_, 1), (bx_ - r, by_, 0), (ax - r, ay, 1)]
            msp.add_lwpolyline(pts, format="xyb", close=True, dxfattribs={"layer": hl.layer()})
        else:
            msp.add_circle((cx, cy), hl.d / 2, dxfattribs={"layer": hl.layer()})
    if label:
        t = msp.add_text(p.key, dxfattribs={"layer": "NO_CUT_LABELS", "height": min(6.0, h / 3)})
        t.set_placement((x0 + 3, y0 + 3))


def write_dxf(parts, layout, cuts):
    import ezdxf
    os.makedirs(os.path.join(OUT, "parts"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "sheets"), exist_ok=True)
    for p in parts:
        doc = ezdxf.new("R2010", setup=True); doc.units = ezdxf.units.MM
        _dxf_part(doc.modelspace(), p, -p.w / 2, -p.h / 2, label=False)
        safe = "".join(c if c.isalnum() else "_" for c in p.name)[:60]
        doc.saveas(os.path.join(OUT, "parts", f"{p.key}_{safe}.dxf"))
    for stock, placed in layout.items():
        doc = ezdxf.new("R2010", setup=True); doc.units = ezdxf.units.MM; msp = doc.modelspace()
        sw, sh = STOCK[stock]["w"], STOCK[stock]["h"]
        msp.add_lwpolyline([(0, 0), (sw, 0), (sw, sh), (0, sh)], close=True, dxfattribs={"layer": "NO_CUT_SHEET_EDGE"})
        for y in cuts[stock]:
            msp.add_line((0, y), (sw, y), dxfattribs={"layer": "NO_CUT_SAW_GUIDE"})
        for p, x0, y0, rot in placed:
            _dxf_part(msp, p, x0, y0, rot)
        doc.saveas(os.path.join(OUT, "sheets", f"{stock}.dxf"))


# ---------------------------------------------------------------------------------------------------------------
#  PDF: cut layouts (scaled) + 1:1 templates
# ---------------------------------------------------------------------------------------------------------------
PAGE_W, PAGE_H = 215.9, 279.4          # US Letter, mm
MARGIN = 12.0
ORANGE, INK, GREY = "#e8590c", "#1a1a1e", "#8a8d93"
KIND_COLOUR = {"thru": "#1f6feb", "tap": "#d6336c", "blind_tap": "#ae3ec9", "blind": "#7048e8", "slot": "#1f6feb",
               "punch": "#2f9e44"}


def _page(fig_w=PAGE_W, fig_h=PAGE_H):
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=(fig_w / 25.4, fig_h / 25.4))
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, fig_w); ax.set_ylim(0, fig_h); ax.set_aspect("equal"); ax.axis("off")
    return fig, ax


def _scale_bar(ax, x, y):
    ax.plot([x, x + 50], [y, y], color=INK, lw=1.2)
    for k in range(6):
        ax.plot([x + 10 * k] * 2, [y, y + (2.5 if k % 5 else 4)], color=INK, lw=0.8)
    ax.text(x + 52, y, "50 mm: measure this. Print at 100 % / Actual size", fontsize=6.5, va="center", color=INK)
    ax.plot([x, x + 25.4], [y - 6, y - 6], color=INK, lw=1.2)
    ax.text(x + 27, y - 6, "1 in", fontsize=6.5, va="center", color=INK)


def _draw_part(ax, p, ox, oy, mirror=False, crosshair=True, fs=5.0, tile=None):
    """draw part p with its centre at (ox, oy), mm, 1:1. tile = (x0, y0, x1, y1) clip window in page mm"""
    from matplotlib.patches import Rectangle, Circle, FancyBboxPatch
    import matplotlib.patches as mp
    w, h = p.w, p.h
    if p.corner_r and abs(w - h) < 1e-6 and p.corner_r >= w / 2 - 1e-6:
        out = Circle((ox, oy), w / 2, fill=False, ec=INK, lw=0.9)
    elif p.corner_r:
        out = FancyBboxPatch((ox - w / 2 + p.corner_r, oy - h / 2 + p.corner_r), w - 2 * p.corner_r, h - 2 * p.corner_r,
                             boxstyle=f"round,pad={p.corner_r}", fill=False, ec=INK, lw=0.9)
    else:
        out = Rectangle((ox - w / 2, oy - h / 2), w, h, fill=False, ec=INK, lw=0.9)
    arts = [out]
    for (cx, cy, iw, ih) in p.inner:
        arts.append(Rectangle((ox + cx - iw / 2, oy + cy - ih / 2), iw, ih, fill=False, ec=INK, lw=0.8, ls="--"))
    for hl in p.holes:
        x = ox + (-hl.x if mirror else hl.x); y = oy + hl.y
        c = KIND_COLOUR[hl.kind]
        if hl.kind == "slot":
            hx, hy = hl.half_extent()
            arts.append(mp.FancyBboxPatch((x - hx + hl.d / 2, y - hy + hl.d / 2), 2 * hx - hl.d + 0.002,
                                          2 * hy - hl.d + 0.002, boxstyle=f"round,pad={hl.d/2}", fill=False, ec=c, lw=0.8))
            k = (hl.length - hl.d) / 2
            for xx, yy in (((x, y - k), (x, y + k)) if hl.along_y else ((x - k, y), (x + k, y))):
                ax.plot([xx - 2, xx + 2], [yy, yy], color=c, lw=0.4); ax.plot([xx, xx], [yy - 2, yy + 2], color=c, lw=0.4)
        else:
            arts.append(Circle((x, y), hl.d / 2, fill=False, ec=c, lw=0.8, ls=":" if "blind" in hl.kind else "-"))
            if crosshair:
                r = max(hl.d / 2 + 1.2, 2.2)
                ax.plot([x - r, x + r], [y, y], color=c, lw=0.35); ax.plot([x, x], [y - r, y + r], color=c, lw=0.35)
    for a in arts:
        ax.add_patch(a)
        if tile:
            a.set_clip_box(None)
    return arts


def _legend(ax, p, x, y, width):
    """hole legend under a part: one line per distinct hole kind/size"""
    seen = {}
    for h in p.holes:
        seen.setdefault((h.kind, h.d, h.depth, h.length), [h, 0])[1] += 1
    yy = y
    for (_k, _d, _dp, _l), (h, n) in sorted(seen.items(), key=lambda t: -t[0][1]):
        ax.plot([x, x + 3], [yy, yy], color=KIND_COLOUR[h.kind], lw=2)
        ax.text(x + 4.5, yy, f"{n} x  {h.label()}   ({h.note})", fontsize=5.6, va="center", color=INK)
        yy -= 3.6
    return yy


def _wrap(s, n):
    import textwrap
    return textwrap.fill(s, n)


def template_pages(parts, pdf):
    """1:1 templates, shelf-packed onto Letter pages; parts too big for a page are drawn on their own landscape page
    (CM-201 is too big even for that: it gets a scaled drawing + the DXF)"""
    import matplotlib.pyplot as plt
    items = [p for p in parts if p.template and p.stock != "cm201"]
    usable_w = PAGE_W - 2 * MARGIN
    open_pages = []                       # first fit: each page is shelves [x, y_top, row_h] + its items
    for p in items:
        n_leg = len({(h.kind, h.d, h.depth, h.length) for h in p.holes})
        n_note = math.ceil(len(p.notes) / max(max(p.w, 70) / 1.25, 1)) if p.notes else 0
        bw, bh = max(p.w, 70), p.h + 16 + 3.6 * n_leg + 2.4 * n_note + 2
        placed = False
        for pg in open_pages:
            x, y_top, row_h = pg["shelf"]
            if x + bw <= MARGIN + usable_w and y_top - bh >= MARGIN + 16:
                pg["items"].append((p, x, y_top, bw, bh)); pg["shelf"] = [x + bw + 8, y_top, max(row_h, bh)]
                placed = True; break
            ny = y_top - row_h - 6                     # open a new shelf on this page
            if ny - bh >= MARGIN + 16 and bw <= usable_w:
                pg["items"].append((p, MARGIN, ny, bw, bh)); pg["shelf"] = [MARGIN + bw + 8, ny, bh]
                placed = True; break
        if not placed:
            y0 = PAGE_H - MARGIN - 14
            open_pages.append({"items": [(p, MARGIN, y0, bw, bh)], "shelf": [MARGIN + bw + 8, y0, bh]})
    pages = [pg["items"] for pg in open_pages]
    for i, page in enumerate(pages):
        fig, ax = _page()
        ax.text(MARGIN, PAGE_H - MARGIN, f"Tenth bed core: 1:1 drilling templates ({i + 1}/{len(pages)})", fontsize=10,
                weight="bold", color=INK, va="top")
        ax.text(MARGIN, PAGE_H - MARGIN - 5.5, "Cut out on the outline, tape to the part, centre-punch every crosshair "
                "through the paper, then drill. Dotted circle = blind hole. Colour = operation (see legend under each part).",
                fontsize=6.2, color=GREY, va="top")
        _scale_bar(ax, MARGIN, MARGIN + 6)
        for p, x, y_top, bw, bh in page:
            ax.text(x, y_top, f"{p.key}  {p.name}", fontsize=6.8, weight="bold", color=INK, va="top")
            view = "SEEN FROM BELOW (tape on the underside)" if p.view == "below" else "seen from above"
            ax.text(x, y_top - 3.6, f"{p.qty} off   {STOCK[p.stock]['title'].split(',')[0]}   {p.w:g} x {p.h:g}   {view}",
                    fontsize=5.4, color=GREY, va="top")
            cx, cy = x + p.w / 2, y_top - 8.5 - p.h / 2
            _draw_part(ax, p, cx, cy, mirror=(p.view == "below"))
            for side, txt in p.edge_marks:
                if side == "N":
                    ax.text(cx, cy + p.h / 2 + 0.8, txt, fontsize=5, color=ORANGE, ha="center", va="bottom", weight="bold")
                elif side == "S":
                    ax.text(cx, cy - p.h / 2 - 0.8, txt, fontsize=5, color=ORANGE, ha="center", va="top", weight="bold")
                elif side == "E":
                    ax.text(cx + p.w / 2 - 1, cy, txt, fontsize=4.5, color=ORANGE, ha="right", va="center", rotation=90)
            yy = _legend(ax, p, x, cy - p.h / 2 - 5.5, bw)
            if p.notes:
                ax.text(x, yy, _wrap(p.notes, int(max(bw, 70) / 1.25)), fontsize=5.0, color=GREY, va="top")
        pdf.savefig(fig); plt.close(fig)


def layout_pages(parts, layout, cuts, pdf):
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    for stock, placed in layout.items():
        sw, sh = STOCK[stock]["w"], STOCK[stock]["h"]
        fig, ax = _page(PAGE_H, PAGE_W)                      # landscape
        s = min((PAGE_H - 2 * MARGIN) / sw, (PAGE_W - 2 * MARGIN - 40) / sh)
        ox, oy = MARGIN, PAGE_W - MARGIN - 16 - sh * s
        ax.text(MARGIN, PAGE_W - MARGIN, f"Cut layout: {STOCK[stock]['title']}", fontsize=11, weight="bold", color=INK, va="top")
        ax.text(MARGIN, PAGE_W - MARGIN - 6, f"Scale 1:{1/s:.2f} (not for measuring). {EDGE:g} mm clear of the sheet edge, "
                f"{GAP:g} mm between parts. Saw cuts in orange, numbered in order: rip first, then cross-cut each strip.",
                fontsize=7, color=GREY, va="top")
        ax.add_patch(Rectangle((ox, oy), sw * s, sh * s, fc="#f1f3f5", ec=INK, lw=0.8))
        for k, y in enumerate(cuts[stock], 1):
            ax.plot([ox, ox + sw * s], [oy + y * s] * 2, color=ORANGE, lw=1.0, ls="--", zorder=5)
            ax.text(ox + sw * s - 1.5, oy + y * s + 0.6, f"rip {k}: {y:.1f} mm from the bottom edge", fontsize=6.5,
                    color=ORANGE, va="bottom", ha="right", zorder=6,
                    bbox=dict(fc="white", ec="none", pad=0.6))
        used = 0.0
        for p, x0, y0, rot in placed:
            w, h = (p.h, p.w) if rot else (p.w, p.h)
            used += p.w * p.h - sum(iw * ih for _, _, iw, ih in p.inner)
            ax.add_patch(Rectangle((ox + x0 * s, oy + y0 * s), w * s, h * s, fc="white", ec=INK, lw=0.6))
            for hl, cx, cy in placed_holes(p, x0, y0, rot):
                ax.add_patch(plt.Circle((ox + cx * s, oy + cy * s), max(hl.d / 2 * s, 0.35), fill=False,
                                        ec=KIND_COLOUR[hl.kind], lw=0.4))
            for (cx, cy, iw, ih) in p.inner:
                if rot:
                    cx, cy, iw, ih = -cy, cx, ih, iw
                ax.add_patch(Rectangle((ox + (x0 + w / 2 + cx - iw / 2) * s, oy + (y0 + h / 2 + cy - ih / 2) * s), iw * s, ih * s,
                                       fill=False, ec=INK, lw=0.4, ls="--"))
            fsz = 6 if min(w, h) > 20 else 4.5
            ax.text(ox + (x0 + w / 2) * s, oy + (y0 + h / 2) * s, f"{p.key}\n{w:g} x {h:g}", fontsize=fsz,
                    ha="center", va="center", color=INK)
        lines = [f"Material used: {100 * used / (sw * sh):.0f} % of the sheet. Grey = spare.", ""]
        for p in parts:
            if p.stock == stock:
                lines.append(f"{p.key:5s} {p.qty} x {p.name}  ({p.w:g} x {p.h:g})")
        right = PAGE_H - MARGIN - (ox + sw * s)
        if right > 95:                                     # beside the sheet
            tx, ty = ox + sw * s + 6, oy + sh * s
            lines = [l if len(l) < 58 else l[:56] + ".." for l in lines]
        else:                                              # under it
            tx, ty = MARGIN, oy - 5
        ax.text(tx, ty, "\n".join(lines), fontsize=6, color=INK, va="top", family="monospace")
        pdf.savefig(fig); plt.close(fig)


def soft_pages(parts, pdf):
    """CM-1 filter stack squares at 1:1 and CM-201 scaled with a hole table"""
    import matplotlib.pyplot as plt
    fig, ax = _page()
    ax.text(MARGIN, PAGE_H - MARGIN, "CM-1 filter stack: 1:1 cutting guides", fontsize=10, weight="bold", color=INK, va="top")
    ax.text(MARGIN, PAGE_H - MARGIN - 5.5, "Lay the material on the square and cut. Felt: sharp knife on a board. Mesh and screen: "
            "tin snips, gloves on, file the burr. Blanket: outdoors, N95.", fontsize=6.2, color=GREY, va="top")
    y = PAGE_H - MARGIN - 14
    for key in ("XF1", "XF2", "XF4"):
        p = next(q for q in parts if q.key == key)
        _draw_part(ax, p, MARGIN + p.w / 2, y - p.h / 2)
        ax.text(MARGIN + p.w + 5, y - 2, f"{p.key}  {p.name}\n{p.qty} off, {p.w:g} x {p.h:g}\n" +
                ("XF3 drainage screen uses this same 80 x 80 square, 2 off\n" if key == "XF2" else "") + _wrap(p.notes, 60),
                fontsize=6.2, color=INK, va="top")
        y -= p.h + 8
    _scale_bar(ax, MARGIN, MARGIN + 6)
    pdf.savefig(fig); plt.close(fig)
    # CM-201
    p = next(q for q in parts if q.key == "CM201")
    fig, ax = _page(PAGE_H, PAGE_W)
    s = 0.55
    cx, cy = MARGIN + p.w * s / 2, PAGE_W - MARGIN - 20 - p.h * s / 2
    ax.text(MARGIN, PAGE_W - MARGIN, "CM-201 cooling-unit base (scaled 0.55: use the DXF or the hole table)", fontsize=10,
            weight="bold", color=INK, va="top")
    ax.text(MARGIN, PAGE_W - MARGIN - 5.5, _wrap(p.notes, 170), fontsize=6.5, color=GREY, va="top")
    from matplotlib.patches import FancyBboxPatch
    ax.add_patch(FancyBboxPatch((cx - p.w * s / 2 + 8 * s, cy - p.h * s / 2 + 8 * s), (p.w - 16) * s, (p.h - 16) * s,
                                boxstyle=f"round,pad={8*s}", fill=False, ec=INK, lw=0.8))
    rows = []
    for i, h in enumerate(sorted(p.holes, key=lambda h: (h.x, h.y)), 1):
        ax.add_patch(plt.Circle((cx + h.x * s, cy + h.y * s), h.d / 2 * s * 1.4, fill=False, ec=KIND_COLOUR["thru"], lw=0.6))
        ax.text(cx + h.x * s + 2, cy + h.y * s + 1.5, str(i), fontsize=4.5, color=GREY)
        rows.append(f"{i:2d}  x {h.x + p.w/2:6.1f}  y {h.y + p.h/2:6.1f}")
    ax.text(cx + p.w * s / 2 + 8, PAGE_W - MARGIN - 20, "Holes 4.5 mm (M4), measured from the\nlower-left corner:\n\n" +
            "\n".join(rows), fontsize=5.8, family="monospace", color=INK, va="top")
    pdf.savefig(fig); plt.close(fig)


def cover_page(parts, layout, pdf):
    import matplotlib.pyplot as plt
    fig, ax = _page()
    ax.text(MARGIN, PAGE_H - MARGIN, "Tenth SLS: bed-core + CM-1 shop pack", fontsize=15, weight="bold", color=INK, va="top")
    ax.text(MARGIN, PAGE_H - MARGIN - 8, "Generated by bin_prints/cut_parts.py from bed_params.py. Full steps: cut/FABRICATION.md",
            fontsize=7, color=GREY, va="top")
    txt = [
        "WHAT IS IN HERE",
        "  1. Cut layouts, one page per sheet (scaled, for planning the saw cuts)",
        "  2. 1:1 drilling templates (print at 100 %, measure the 50 mm bar before you trust a page)",
        "  3. CM-1 filter stack guides and the CM-201 base",
        "",
        "BEFORE YOU CUT",
        "  - Measure each sheet's thickness in 4 places; check it lies flat on the glass.",
        "  - Mark every part out in marker on the sheet first, using the layout page. Cut ONE wall and check it",
        "    before cutting the rest: about a quarter of the 1/8 in sheet is spare, no more.",
        "  - Safety glasses always. Clamp the work, never hold it. FR4 dust: wet cut or vacuum at the blade,",
        "    P100/N95, gloves, long sleeves. Never put FR4/G10 in a laser cutter.",
        "  - Rods: cut the BUILD-bin columns 169.8 mm, not 172.2 (the filter stack takes 2.4 mm).",
        "    Feed columns stay 172.2. Guide rods 169.8. FABRICATION.md section 6.",
        "",
        "HOLE COLOURS ON THE TEMPLATES",
        "  blue = drill through     pink = tap drill, then tap     purple = blind (depth given), dotted circle",
        "  green = punch (silicone)",
        "",
        "DRILL SIZES (metric -> nearest US)",
    ]
    for d, us in US_DRILL.items():
        t = TAP_FOR.get(d)
        txt.append(f"  {d:>5g} mm  {us}" + (f"   = {t} tap drill" if t else ""))
    txt += ["", "PART COUNT"]
    for st, info in STOCK.items():
        n = sum(p.qty for p in parts if p.stock == st)
        txt.append(f"  {n:3d}  {info['title']}")
    ax.text(MARGIN, PAGE_H - MARGIN - 16, "\n".join(txt), fontsize=7.2, color=INK, va="top", family="monospace")
    _scale_bar(ax, MARGIN, MARGIN + 6)
    pdf.savefig(fig); plt.close(fig)


def write_pdf(parts, layout, cuts):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.backends.backend_pdf import PdfPages
    with PdfPages(os.path.join(OUT, "Tenth_shop_pack.pdf")) as pdf:
        cover_page(parts, layout, pdf)
        layout_pages(parts, layout, cuts, pdf)
        template_pages(parts, pdf)
        soft_pages(parts, pdf)


def write_csv(parts):
    with open(os.path.join(OUT, "cut_list.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "part", "group", "stock", "thickness_mm", "qty", "w_mm", "h_mm", "holes", "notes"])
        for p in parts:
            holes = "; ".join(f"{h.label()} @({h.x:.2f},{h.y:.2f})" for h in p.holes)
            w.writerow([p.key, p.name, p.group, STOCK[p.stock]["title"], STOCK[p.stock]["t"], p.qty, round(p.w, 3),
                        round(p.h, 3), holes, p.notes])


# ---------------------------------------------------------------------------------------------------------------
#  checks: hole edge distances and overlaps
# ---------------------------------------------------------------------------------------------------------------
def check(parts):
    problems, report = [], []
    for p in parts:
        min_edge, min_web = 1e9, 1e9
        for i, a in enumerate(p.holes):
            ra = a.d / 2 + ((a.length - a.d) / 2 if a.kind == "slot" else 0)
            hx, hy = a.half_extent()
            if p.corner_r and p.corner_r >= p.w / 2 - 1e-6:
                e = p.w / 2 - (math.hypot(a.x, a.y) + ra)
            else:
                e = min(p.w / 2 - abs(a.x) - hx, p.h / 2 - abs(a.y) - hy)
            for (cx, cy, iw, ih) in p.inner:                # distance to inner cut-outs
                dx, dy = abs(a.x - cx) - iw / 2, abs(a.y - cy) - ih / 2
                if dx < 0 and dy < 0:
                    problems.append(f"{p.key}: hole at ({a.x},{a.y}) inside a cut-out")
                e = min(e, max(dx, dy) - ra)
            min_edge = min(min_edge, e)
            for b in p.holes[i + 1:]:
                rb = b.d / 2 + ((b.length - b.d) / 2 if b.kind == "slot" else 0)
                web = math.hypot(a.x - b.x, a.y - b.y) - ra - rb
                min_web = min(min_web, web)
        t = STOCK[p.stock]["t"]
        if p.holes:
            report.append(f"{p.key:6s} min hole-to-edge {min_edge:6.2f} mm, min web between holes "
                          f"{(min_web if min_web < 1e8 else float('nan')):6.2f} mm")
            if min_edge < 1.5:
                problems.append(f"{p.key}: a hole is only {min_edge:.2f} mm from an edge")
            if min_web < 1.2:
                problems.append(f"{p.key}: two holes only {min_web:.2f} mm apart")
    return problems, report


def main():
    parts = build_parts()
    layout, cuts = nest(parts)
    problems, report = check(parts)
    os.makedirs(OUT, exist_ok=True)
    write_dxf(parts, layout, cuts)
    write_pdf(parts, layout, cuts)
    write_csv(parts)
    with open(os.path.join(OUT, "checks.txt"), "w") as f:
        f.write("\n".join(report + ["", "PROBLEMS:"] + (problems or ["none"])) + "\n")
    print("\n".join(report))
    print("problems:", problems or "none")
    for st, pl in layout.items():
        print(f"{st:8s} {len(pl)} pieces")
    print(f"{sum(p.qty for p in parts)} pieces in all, {len(parts)} different parts")


if __name__ == "__main__":
    main()
