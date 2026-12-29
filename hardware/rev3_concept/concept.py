"""Tenth rev 3 concept: a sized sketch, not build CAD.
~/Applications/Blender.app/Contents/MacOS/Blender -b --factory-startup -P concept.py -- <outside|inside> <out.png>
Machine frame, mm: x = roller travel, -y = front, z = 0 is the powder surface. Bed centre is x = 0, y = 0.
"""
import bpy, bmesh, math, sys, json
from mathutils import Vector
from bpy_extras.object_utils import world_to_camera_view
view, out = sys.argv[sys.argv.index("--")+1:][:2]
bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene; S = 0.001
X0, X1, Y, Z0, Z1 = -225, 195, 267, -400, 290        # 420 wide x 534 deep x 690 tall
DOSE_X, PARK, END = -92, -117, 95                    # powder drop, roller park, roller far end
AABB = {}                                            # name -> box, for the clash check

def mat(n, c, rough=.5, metal=0, alpha=1, emit=0):
    m = bpy.data.materials.new(n); m.use_nodes = True; b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*c, 1); b.inputs["Roughness"].default_value = rough; b.inputs["Metallic"].default_value = metal
    b.inputs["Alpha"].default_value = alpha
    if emit: b.inputs["Emission Color"].default_value = (*c, 1); b.inputs["Emission Strength"].default_value = emit
    return m
BODY = mat("body", (.80, .78, .73), .42); PANEL = mat("panel", (.88, .87, .83), .38); DARK = mat("dark", (.035, .037, .042), .35)
ORANGE = mat("orange", (.95, .22, .03), .4); ALU = mat("alu", (.62, .64, .67), .32, .9); STEEL = mat("steel", (.75, .76, .78), .16, 1)
POWDER = mat("powder", (.93, .93, .90), .95); GLASS = mat("glass", (.6, .8, .9), .05, 0, .22); INS = mat("insul", (.86, .80, .68), .95)
GLOW = mat("glow", (1, .30, .05), .4, 0, 1, 5); BLUE = mat("beam", (.12, .25, 1), .4, 0, .28, 1.2); GREEN = mat("pcb", (.05, .30, .17), .5)
MINT = mat("light", (.35, .95, .70), .4, 0, 1, 3); FR4 = mat("fr4", (.55, .60, .30), .6); PRINT = mat("print", (.18, .19, .21), .6)

def add(n, bm, m, bevel=0, seg=4):
    me = bpy.data.meshes.new(n); bm.to_mesh(me); bm.free(); o = bpy.data.objects.new(n, me); sc.collection.objects.link(o)
    o.data.materials.append(m)
    if bevel:
        b = o.modifiers.new("b", "BEVEL"); b.width = bevel*S; b.segments = seg; b.limit_method = "ANGLE"; b.angle_limit = math.radians(40)
    return o
def box(n, x0, x1, y0, y1, z0, z1, m, bevel=0, solid=False):
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1)
    for v in bm.verts: v.co = Vector(((x0+x1)/2+v.co.x*(x1-x0), (y0+y1)/2+v.co.y*(y1-y0), (z0+z1)/2+v.co.z*(z1-z0)))*S
    if solid: AABB[n] = (x0, x1, y0, y1, z0, z1)
    return add(n, bm, m, bevel)
def cyl(n, r, a, b, m, r2=None):
    a, b = Vector(a)*S, Vector(b)*S; d = b-a; bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=48, radius1=r*S, radius2=(r if r2 is None else r2)*S, depth=d.length)
    bmesh.ops.transform(bm, matrix=d.to_track_quat("Z", "Y").to_matrix().to_4x4(), verts=bm.verts)
    bmesh.ops.translate(bm, vec=(a+b)/2, verts=bm.verts); o = add(n, bm, m)
    for p in o.data.polygons: p.use_smooth = len(p.vertices) == 4
    return o
def loft(n, lo, hi, m):   # lo/hi = (x0,x1,y0,y1,z)
    bm = bmesh.new(); v = []
    for x0, x1, y0, y1, z in (lo, hi): v += [bm.verts.new(Vector(p)*S) for p in ((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z))]
    for f in ((3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)): bm.faces.new([v[i] for i in f])
    return add(n, bm, m)

marks = []
def mark(k, x, y, z): marks.append((k, Vector((x, y, z))*S))

if view == "outside":
    box("body", X0, X1, -Y, Y, Z0+22, Z1, BODY, 26); box("plinth", X0+14, X1-14, -Y+14, Y-14, Z0, Z0+24, DARK, 4)
    f = -Y
    box("door", X0+16, X1-16, f-7, f+2, 2, Z1-20, PANEL, 7); box("doorgrip", X0+90, X1-90, f-12, f-6, 8, 18, ORANGE, 3)
    box("bar", X0+22, X1-22, f-2, f+2, -13, -7, MINT, 1)
    box("ctrl", X0+16, -78, f-7, f+2, Z0+40, -22, DARK, 7)
    box("screen", X0+30, -92, f-9, f-6, -118, -42, mat("scr", (.05, .10, .12), .1), 3)
    box("scr_bar", X0+42, X0+100, f-10, f-8.8, -92, -86, MINT, .5); box("scr_t", X0+42, X0+82, f-10, f-8.8, -70, -62, PANEL, .5)
    cyl("estop_r", 20, ((X0-62)/2+0, f-9, -170), ((X0-62)/2, f-6, -170), mat("yel", (.95, .72, .05), .4)); cyl("estop", 15, ((X0-62)/2, f-26, -170), ((X0-62)/2, f-8, -170), mat("red", (.75, .02, .02), .35))
    cyl("pwr", 9, ((X0-62)/2, f-10, -225), ((X0-62)/2, f-6, -225), STEEL)
    box("bin", -72, 72, f-7, f+2, Z0+40, -22, PANEL, 7); box("bing", -44, 44, f-13, f-6, -70, -52, ORANGE, 5)
    box("ovf", 78, X1-16, f-7, f+2, Z0+40, -22, PANEL, 7); box("ovg", 100, X1-38, f-13, f-6, -70, -52, ORANGE, 5)
    box("lid", -205, -95, -110, 110, Z1-2, Z1+12, DARK, 7); box("lidg", -172, -128, -118, -106, Z1+3, Z1+10, ORANGE, 3)
    for k, p in ((1, (-150, -60, Z1+12)), (2, (-15, f-8, 150)), (3, (-143, f-9, -290)), (4, (0, f-8, -190)), (5, (128, f-8, -190)), (6, (178, f, -10))): mark(k, *p)
    camloc, tgt, lens = (-0.95, -1.95, 0.62), (-0.015, -.03, -0.075), 76
else:
    # frame posts
    for x in (X0+6, X1-26):
        for y in (Y-26,): box(f"post{x}{y}", x, x+20, y, y+20, Z0+20, Z1-6, ALU, 1)
    box("floor", X0, X1, -40, Y, Z0+18, Z0+24, DARK); box("back", X0, X1, Y-4, Y, Z0+20, Z1, BODY)
    # deck with bed opening, dose slot is above it
    for a, b in ((-210, -48), (48, 60), (76, 180)): box(f"deck{a}", a, b, 0, 150, -6.35, 0, ALU, 0, True)
    box("deckback", -210, 180, 48, 150, -6.35, 0, ALU)
    # build cartridge (walls, bottom, piston, drive)
    for a, b in ((-50.8, -47.6), (47.6, 50.8)): box(f"wall{a}", a, b, 0, 50, -150, -7, ALU, 0, True); 
    box("wallb", -50.8, 50.8, 47.6, 50.8, -150, -7, ALU)
    for a, b in ((-63, -51), (51, 63)): box(f"ins{a}", a, b, 0, 62, -146, -16, INS)
    box("bot", -64, 64, 0, 64, -156, -150, FR4, 0, True); pz = -62
    box("cake", -47.4, 47.4, 0, 47.4, pz, -.1, POWDER); box("piston", -44.5, 44.5, 0, 44.5, pz-7, pz-.2, ALU); box("pbase", -44, 44, 0, 44, pz-26, pz-22, FR4)
    for i, (a, b, z) in enumerate(((-30, -4, -46), (2, 30, -40), (-18, 14, -20))): box(f"part{i}", a, b, -.6, 26, z, z+13, mat(f"p{i}", (.45, .47, .50), .7), 3)
    for x in (-25, 25): cyl(f"col{x}", 4, (x, 6, pz-26), (x, 6, pz-172), STEEL)
    cyl("screw", 4, (0, 6, -345), (0, 6, -160), STEEL); box("car", -42, 42, 0, 34, -240, -222, PRINT, 2); cyl("nut", 7, (0, 6, -262), (0, 6, -240), mat("brass", (.7, .5, .15), .3, 1))
    box("mplate", -64, 64, 0, 64, -322, -314, PRINT, 1, True); box("motor", -21, 21, 0, 27, -364, -322, DARK, 2, True)
    # overflow drawer
    for a in (74, 168): box(f"ov{a}", a, a+3, 0, 90, -120, -20, PRINT)
    box("ovb", 74, 171, 0, 90, -123, -120, PRINT, 0, True); box("ovp", 78, 167, 0, 86, -119, -96, POWDER)
    # roller on its carriage, just finishing the hopper side
    rx = -66; cyl("roller", 8, (rx, -10, 8), (rx, 118, 8), STEEL); box("arm", rx-37, rx+37, 156, 162, -4, 40, ALU, 2)
    cyl("rail", 4, (-165, 172, 14), (145, 172, 14), STEEL)
    box("pile", rx+8, rx+20, 0, 47, 0, 5, POWDER, 2)
    # hood, lamps, window
    for n, a, b in (("hl", -140, -138.5), ("hr", 118.5, 120)): box(n, a, b, 0, 90, 24 if n == "hl" else 14, 42, ALU)
    box("htop1", -84, -50, 0, 90, 42, 54, INS, 0, True); box("htop0", -140, -100, 0, 90, 42, 54, INS, 0, True); box("htop2", 50, 120, 0, 90, 42, 54, INS, 0, True); box("htopb", -50, 50, 50, 90, 42, 54, INS)
    box("win", -50, 50, 0, 50, 50, 54, GLASS, 0, True)
    for x in (-66, 68): cyl(f"lamp{x}", 5, (x, 0, 34), (x, 39, 34), GLOW)
    cyl("lampb", 5, (-39, 68, 34), (39, 68, 34), GLOW)
    # hopper, slide and dose chute (outside the hot hood)
    loft("hop", (DOSE_X-7, DOSE_X+7, 0, 48, 74), (-205, -108, 0, 100, 215), GLASS); box("hopt", -205, -108, 0, 100, 215, Z1-4, GLASS, 0, True)
    loft("hopp", (DOSE_X-5, DOSE_X+5, .3, 46, 75), (-203, -110, .3, 98, 214), POWDER); box("hoppt", -203, -110, .3, 98, 214, 252, POWDER)
    box("slide", -150, -78, 0, 52, 66, 70, ORANGE, .5, True); box("slideb", -118, -78, 0, 54, 70, 74, PRINT); box("chute", DOSE_X-6, DOSE_X+6, 0, 50, 27, 66, PRINT)
    box("lid", -212, -101, 0, 106, Z1-4, Z1+10, DARK, 3)
    # optics, turned to run front to back so the hopper fits beside it
    box("oplate", -98, 100, 0, 200, 179, 185, ALU, 0, True); box("galvo", -25, 25, 6, 56, 196, 262, DARK, 3, True); cyl("tube", 14, (0, 60, 222), (0, 112, 222), STEEL)
    box("laser", -22, 22, 116, 196, 196, 250, DARK, 3, True); loft("beam", (-46, 46, 0, 46, 1), (-3, 3, 0, 4, 205), BLUE)
    # sensors: camera and thermal camera look down past the optics plate
    # view camera looks through the glass; the thermal camera needs its own small window, in a hood corner between lamps
    box("cam", 43, 67, 6, 30, 150, 160, GREEN, 1, True); cyl("camlens", 5, (55, 18, 143), (55, 18, 150), DARK)
    box("thermal", 54, 78, 56, 80, 58, 70, mat("red2", (.75, .10, .08), .5), 1, True)
    # electronics in one box, left
    box("ebox", X0+10, -80, 60, 230, -380, -150, PRINT, 4, True); box("board", X0+22, -92, 56, 60, -300, -180, GREEN, 1)
    for i in range(5): box(f"chip{i}", X0+30+i*20, X0+42+i*20, 52, 56, -230, -215, DARK)
    box("filter", 78, 178, 120, 250, -380, -200, BODY, 4, True)
    for k, p in ((1, (-155, 0, 235)), (2, (-164, 0, 68)), (3, (rx-22, -10, -14)), (4, (57, 0, -128)), (5, (104, 0, 48)), (6, (84, 6, 155)), (11, (98, 60, 82)), (7, (48, 6, 240)), (8, (46, 0, -343)), (9, (122, 0, -105)), (10, (-150, 56, -260))): mark(k, *p)
    camloc, tgt, lens = (-0.30, -2.0, 0.30), (-0.015, .05, -0.055), 84
    # clash check on the main boxes, plus the roller carriage over its whole travel
    n = list(AABB); hit = lambda a, b: all(a[i] < b[i+1]-.01 and b[i] < a[i+1]-.01 for i in (0, 2, 4))
    bad = [(a, b) for i, a in enumerate(n) for b in n[i+1:] if hit(AABB[a], AABB[b])]
    sweep = (PARK-8, END+8, 0, 118, 0.05, 16); bad += [("roller sweep", a) for a in n if hit(sweep, AABB[a])]
    arm = (PARK-37, END+37); print("CLASHES", bad, "| arm travel", arm, "inside frame", X0+26, X1-26, "| travel", END-PARK, "mm")
    import itertools
    lo, hi = (14, 48), (97, 100); h = 141; A0, A1 = 14*96, 97*200; print("hopper litres (full width)", round((h/3*(A0+A1+math.sqrt(A0*A1)) + 97*200*(Z1-4-215))/1e6, 2))

# stage
box("ground", -3000, 3000, -3000, 3000, Z0-2, Z0, mat("ground", (.72, .72, .70), .8))
w = bpy.data.worlds.new("w"); sc.world = w; w.use_nodes = True; w.node_tree.nodes["Background"].inputs[0].default_value = (.93, .94, .96, 1); w.node_tree.nodes["Background"].inputs[1].default_value = .32
for loc, sz, e in (((-1.3, -1.6, 1.7), 1.2, 38), ((1.6, -1.0, 1.0), 1.0, 14), ((0, -.6, 2.2), 1.5, 14)):
    L = bpy.data.lights.new("a", "AREA"); L.size = sz; L.energy = e; o = bpy.data.objects.new("a", L); sc.collection.objects.link(o); o.location = loc
    o.rotation_euler = (Vector((0, 0, -.05))-Vector(loc)).to_track_quat("-Z", "Y").to_euler()
c = bpy.data.cameras.new("c"); co = bpy.data.objects.new("c", c); sc.collection.objects.link(co); sc.camera = co; c.lens = lens; co.location = camloc
co.rotation_euler = (Vector(tgt)-Vector(camloc)).to_track_quat("-Z", "Y").to_euler()
sc.render.engine = "CYCLES"; sc.cycles.samples = 96; sc.cycles.use_denoising = True; sc.cycles.transparent_max_bounces = 16
sc.render.resolution_x, sc.render.resolution_y = 1500, 1600; sc.view_settings.view_transform = "Standard"; sc.view_settings.exposure = .1
try:
    p = bpy.context.preferences.addons["cycles"].preferences; p.compute_device_type = "METAL"; p.get_devices()
    for d in p.devices: d.use = True
    sc.cycles.device = "GPU"
except Exception as e: print("CPU", e)
bpy.context.view_layer.update()
json.dump({k: [world_to_camera_view(sc, co, v).x, 1-world_to_camera_view(sc, co, v).y] for k, v in marks}, open(out+".json", "w"))
sc.render.filepath = out; bpy.ops.render.render(write_still=True)
