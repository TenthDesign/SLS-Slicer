"""Composites each raw render on a studio-gradient panel and adds callout labels (same style as the rev2 assembly
figures: white rounded labels, orange leaders, orange anchor dots).  usage: python label_renders.py"""
import os, json, glob
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw")
OUT = HERE
ORANGE = (232, 89, 12)
FONT = None
for f in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf"):
    if os.path.exists(f):
        FONT = f
        break


def font(sz):
    return ImageFont.truetype(FONT, sz) if FONT else ImageFont.load_default()


def gradient(w, h):
    g = Image.new("RGB", (w, h))
    px = g.load()
    for y in range(h):
        t = y / max(1, h - 1)
        # dark grey at the top fading to near white at 60 % height
        k = min(1.0, t / 0.6)
        c = tuple(int(a + (b - a) * k) for a, b in zip((62, 66, 74), (232, 234, 237)))
        for x in range(w):
            px[x, y] = c
    return g


def label_image(name, title=None, margin=None, fs=30, spacing=72, drop=()):
    p = os.path.join(RAW, name + ".png")
    if not os.path.exists(p):
        return None
    im = Image.open(p).convert("RGBA")
    anchors = json.load(open(p + ".anchors.json")) if os.path.exists(p + ".anchors.json") else {}
    anchors = {k: v for k, v in anchors.items() if k not in drop}
    W, H = im.size
    f = font(fs)
    tmp = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    wl = max([tmp.textlength(k, font=f) for k, v in anchors.items() if v[0] < W / 2] + [0])
    wr = max([tmp.textlength(k, font=f) for k, v in anchors.items() if v[0] >= W / 2] + [0])
    ml, mr = int(wl + 90), int(wr + 90)
    margin = ml
    canvas = Image.new("RGB", (W + ml + mr, H), (244, 245, 247))
    canvas.paste(gradient(W, H), (margin, 0))
    canvas.paste(im, (margin, 0), im)
    d = ImageDraw.Draw(canvas)
    left = sorted([(v[1], k, v) for k, v in anchors.items() if v[0] < W / 2 and 0 <= v[1] <= H], key=lambda x: x[0])
    right = sorted([(v[1], k, v) for k, v in anchors.items() if v[0] >= W / 2 and 0 <= v[1] <= H], key=lambda x: x[0])

    def place(items, side):
        ys = []
        lo = 50
        for (y, k, v) in items:
            yy = max(y, lo)
            ys.append(yy)
            lo = yy + spacing
        # if we ran off the bottom, push everything up
        over = (ys[-1] + 40 - H) if ys else 0
        if over > 0:
            ys = [max(40, y - over) for y in ys]
        for (y, k, v), yy in zip(items, ys):
            ax, ay = v[0] + margin, v[1]
            tw = d.textlength(k, font=f)
            pad = 14
            bh = fs + 2 * pad - 6
            if side == "L":
                bx1 = margin - 30; bx0 = bx1 - tw - 2 * pad
                lx = bx1
            else:
                bx0 = margin + W + 30; bx1 = bx0 + tw + 2 * pad
                lx = bx0
            if bx0 < 6:
                bx0, bx1 = 6, 6 + tw + 2 * pad
            by0, by1 = yy - bh / 2, yy + bh / 2
            d.line([(lx, yy), (ax, ay)], fill=ORANGE, width=3)
            d.rounded_rectangle([bx0, by0, bx1, by1], radius=10, fill="white", outline=(205, 205, 210), width=2)
            d.text((bx0 + pad, yy), k, fill=(20, 20, 24), font=f, anchor="lm")
            d.ellipse([ax - 11, ay - 11, ax + 11, ay + 11], fill="white")
            d.ellipse([ax - 8, ay - 8, ax + 8, ay + 8], fill=ORANGE)
    place(left, "L"); place(right, "R")
    if title:
        d.text((24, H - 24), title, fill=(70, 72, 78), font=font(26), anchor="ls")
    canvas.save(os.path.join(OUT, name + "_labeled.png"))
    return canvas.size


if __name__ == "__main__":
    for n, t in (("piston_exploded", "CM-100 breathing piston, exploded (new parts CM-101 to CM-104; rev2 parts reused)"),
                 ("piston_assembled", "CM-100 breathing piston, assembled"),
                 ("cartridge_section", "Build cartridge, section through the bore (piston at mid-print)"),
                 ("cartridge_under", "Under the bottom plate: outlet bulkhead, elbow and hot hose to the housing port"),
                 ("cooling_unit", "CM-200 cooling unit (duct lid hidden to show the counter-flow coil)")):
        print(n, label_image(n, t))
