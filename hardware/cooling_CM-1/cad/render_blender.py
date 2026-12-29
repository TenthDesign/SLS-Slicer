"""Blender 4.2 headless renderer for the cooling-module GLBs.
usage: Blender -b -P render_blender.py -- <job.json>
job.json: {"glb": [...], "out": "x.png", "az": 35, "el": 25, "dist": 1.0, "res": [1800, 1200],
           "section": null | {"axis": "y", "keep": "+", "at": 0.0}, "hide": [name substrings],
           "ghost": [name substrings], "anchors": {"label": [x, y, z] mm or "obj:<substring>"},
           "offset": {glb_index: [dx, dy, dz] mm}, "target": [x,y,z] mm (optional), "samples": 64}
Writes <out> and <out>.anchors.json (pixel coords of each anchor)."""
import bpy, sys, json, math, os
from mathutils import Vector
from bpy_extras.object_utils import world_to_camera_view

job = json.load(open(sys.argv[sys.argv.index("--") + 1]))
bpy.ops.wm.read_factory_settings(use_empty=True)
scn = bpy.context.scene

MM = None
objs_all = []
for gi, path in enumerate(job["glb"]):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    off = job.get("offset", {}).get(str(gi))
    for o in new:
        o["glb_index"] = gi
    objs_all += new
    roots = [o for o in new if o.parent is None]
    for r in roots:
        r.scale = (0.001, 0.001, 0.001)        # CadQuery writes mm; Blender reads them as m
        if off:
            r.location += Vector(off) * 0.001
bpy.context.view_layer.update()

meshes = [o for o in objs_all if o.type == "MESH"]
# detect scale: CadQuery glb is written in metres (mm * 0.001)
S = 0.001


def name_of(o):
    n = o.name
    p = o.parent
    while p is not None and (n.startswith("Mesh") or n.startswith("Object") or n[:1].isdigit()):
        n = p.name
        p = p.parent
    return n


for o in meshes:
    o["pname"] = name_of(o) if o.parent is None else (o.parent.name if not o.parent.name.startswith("cartridge") else o.name)

# ------------------------------------------------------------------ hide / ghost
def match(o, subs):
    s = (o.name + " " + (o.parent.name if o.parent else "")).lower()
    return any(x.lower() in s for x in subs)

for o in meshes:
    if match(o, job.get("hide", [])):
        o.hide_render = True

# ------------------------------------------------------------------ materials
def principled(mat):
    mat.use_nodes = True
    return mat.node_tree.nodes.get("Principled BSDF")

def style(o):
    s = (o.name + " " + (o.parent.name if o.parent else "")).lower()
    for slot in o.material_slots:
        m = slot.material
        if m is None:
            continue
        m = m.copy(); slot.material = m
        b = principled(m)
        if b is None:
            continue
        metal = any(k in s for k in ("plate", "wall", "frame", "alu", "bar", "shf8", "rod", "column", "screw",
                                         "nut", "bulkhead", "elbow", "barb", "coil", "manifold", "muffler", "mesh", "tie"))
        if any(k in s for k in ("g10", "print", "felt", "silicone", "wiper", "gasket", "hose", "tubing", "hepa",
                                 "sensor", "pump", "fan", "nano", "box", "lid", "clip", "clamp", "feet", "plug",
                                 "duct", "cap", "junction", "carriage", "motor", "thermistor")):
            metal = False
        if "base plate 1/8" in s or "top plate" in s or "housing back" in s:
            metal = True
        b.inputs["Metallic"].default_value = 1.0 if metal else 0.0
        rough = 0.32 if metal else 0.55
        if "felt" in s: rough = 0.95
        if "hose" in s or "tubing" in s: rough = 0.25
        if "copper" in s or "brass" in s or "bulkhead" in s or "elbow" in s: rough = 0.22
        b.inputs["Roughness"].default_value = rough
        if match(o, job.get("ghost", [])):
            b.inputs["Alpha"].default_value = 0.16
            m.blend_method = "BLEND" if hasattr(m, "blend_method") else None
            try:
                m.surface_render_method = "BLENDED"
            except Exception:
                pass
        if "tubing" in s and "cold" in s:
            b.inputs["Alpha"].default_value = 0.55
        if "hepa" in s:
            b.inputs["Alpha"].default_value = 0.7
        if "powder" in s:
            b.inputs["Roughness"].default_value = 1.0
            b.inputs["Metallic"].default_value = 0.0

for o in meshes:
    style(o)
    for p in o.data.polygons:
        p.use_smooth = False
    mod = o.modifiers.new("ws", "WEIGHTED_NORMAL") if False else None

# ------------------------------------------------------------------ section cut
sec = job.get("section")
if sec:
    bpy.ops.mesh.primitive_cube_add(size=1)
    cutter = bpy.context.active_object
    cutter.name = "CUTTER"
    big = 2.0
    ax = sec["axis"]; at = sec.get("at", 0.0) * S
    loc = [0, 0, 0]; scale = [big, big, big]
    i = "xyz".index(ax)
    loc[i] = at + (big / 2 if sec.get("keep", "+") == "-" else -big / 2)
    cutter.location = loc; cutter.scale = scale
    cutter.hide_render = True; cutter.hide_viewport = True
    for o in meshes:
        if o.hide_render or match(o, sec.get("skip", [])):
            continue
        m = o.modifiers.new("cut", "BOOLEAN")
        m.object = cutter; m.operation = "DIFFERENCE"; m.solver = "EXACT"
    # cap colour: section faces keep the part colour (good enough for a design report)

# ------------------------------------------------------------------ framing
vis = [o for o in meshes if not o.hide_render]
mn = Vector((1e9, 1e9, 1e9)); mx = Vector((-1e9, -1e9, -1e9))
for o in vis:
    for c in o.bound_box:
        w = o.matrix_world @ Vector(c)
        mn = Vector(map(min, mn, w)); mx = Vector(map(max, mx, w))
if sec:
    i = "xyz".index(sec["axis"])
    if sec.get("keep", "+") == "+":
        mn[i] = max(mn[i], sec.get("at", 0) * S)
    else:
        mx[i] = min(mx[i], sec.get("at", 0) * S)
center = (mn + mx) / 2
if job.get("target"):
    center = Vector(job["target"]) * S
size = (mx - mn).length

cam_data = bpy.data.cameras.new("cam")
cam_data.lens = job.get("lens", 70)
cam = bpy.data.objects.new("cam", cam_data)
scn.collection.objects.link(cam)
scn.camera = cam
az, el = math.radians(job.get("az", 35)), math.radians(job.get("el", 25))
d = size * job.get("dist", 1.0) * cam_data.lens / 36.0 * 0.62
cam.location = center + Vector((d * math.cos(el) * math.sin(az), -d * math.cos(el) * math.cos(az), d * math.sin(el)))
direction = center - cam.location
cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
cam_data.clip_start = 0.001; cam_data.clip_end = 100

# ------------------------------------------------------------------ lights + world
def area(name, loc, energy, size, color=(1, 1, 1)):
    l = bpy.data.lights.new(name, "AREA"); l.energy = energy; l.size = size; l.color = color
    o = bpy.data.objects.new(name, l); scn.collection.objects.link(o)
    o.location = loc
    o.rotation_euler = (center - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    return o

k = max(size, 0.2)
area("key", center + Vector((-1.2, -1.6, 1.8)) * k, 260 * k * k, 1.4 * k)
area("fill", center + Vector((1.8, -0.6, 0.6)) * k, 90 * k * k, 1.8 * k, (0.92, 0.95, 1.0))
area("rim", center + Vector((0.4, 1.8, 1.2)) * k, 160 * k * k, 1.2 * k)
world = bpy.data.worlds.new("w"); scn.world = world; world.use_nodes = True
bg = world.node_tree.nodes["Background"]; bg.inputs[0].default_value = (0.93, 0.94, 0.95, 1); bg.inputs[1].default_value = 0.35

# ground shadow catcher
if job.get("el", 25) > 0:
    bpy.ops.mesh.primitive_plane_add(size=50, location=(center.x, center.y, mn.z - 0.0005))
    g = bpy.context.active_object
    g.is_shadow_catcher = True

scn.render.engine = "CYCLES"
try:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    prefs.compute_device_type = "METAL"
    prefs.get_devices()
    for dv in prefs.devices:
        dv.use = True
    scn.cycles.device = "GPU"
    print("CYCLES DEVICES", [(dv.name, dv.type, dv.use) for dv in prefs.devices])
except Exception as e:
    print("GPU setup failed", e)
scn.cycles.samples = job.get("samples", 64)
scn.cycles.use_denoising = True
scn.render.film_transparent = True
scn.render.resolution_x, scn.render.resolution_y = job.get("res", [1800, 1200])
scn.view_settings.view_transform = "AgX" if "AgX" in [v.identifier for v in bpy.types.ColorManagedViewSettings.bl_rna.properties["view_transform"].enum_items] else "Filmic"
scn.view_settings.look = "None"
scn.view_settings.exposure = job.get("exposure", -0.3)
scn.render.filepath = job["out"]
if not job.get("anchors_only"):
    bpy.ops.render.render(write_still=True)

# ------------------------------------------------------------------ anchors -> pixels
res = {}
W_, H_ = scn.render.resolution_x, scn.render.resolution_y
for label, a in job.get("anchors", {}).items():
    if isinstance(a, str) and a.startswith("obj:"):
        sub = a[4:].lower()
        cands = [o for o in meshes if sub in (o.name + " " + (o.parent.name if o.parent else "")).lower()]
        if not cands:
            continue
        o = cands[0]
        pts = [o.matrix_world @ Vector(c) for c in o.bound_box]
        c0 = sum(pts, Vector()) / 8
        ext = max((q - c0).length for q in pts)
        to_cam = (cam.location - c0); to_cam.z = 0
        if to_cam.length > 0:
            to_cam.normalize()
        target = c0 + to_cam * ext * 0.6
        if sec:
            i_ = "xyz".index(sec["axis"]); target[i_] = max(target[i_], sec.get("at", 0) * S) if sec.get("keep", "+") == "+" else min(target[i_], sec.get("at", 0) * S)
        mw = o.matrix_world
        best, bd = c0, 1e9
        verts = o.data.vertices
        for vi in range(0, len(verts), max(1, len(verts) // 4000)):
            w = mw @ verts[vi].co
            if sec:
                i_ = "xyz".index(sec["axis"])
                if (sec.get("keep", "+") == "+" and w[i_] < sec.get("at", 0) * S) or (sec.get("keep", "+") == "-" and w[i_] > sec.get("at", 0) * S):
                    continue
            dd = (w - target).length
            if dd < bd:
                best, bd = w, dd
        p = best
    else:
        p = Vector(a) * S
    co = world_to_camera_view(scn, cam, p)
    res[label] = [co.x * W_, (1 - co.y) * H_]
json.dump(res, open(job["out"] + ".anchors.json", "w"))
print("RENDERED", job["out"])
