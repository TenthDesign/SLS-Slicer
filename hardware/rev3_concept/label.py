"""uv run --with pillow python label.py raw.png out.png : puts the numbered dots on a render."""
import json, sys
from PIL import Image, ImageDraw, ImageFont
im = Image.open(sys.argv[1]).convert("RGB"); d = ImageDraw.Draw(im); W, H = im.size
f = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 34, index=1)
for k, (x, y) in json.load(open(sys.argv[1]+".json")).items():
    x, y, r = x*W, y*H, 27; d.ellipse((x-r-4, y-r-4, x+r+4, y+r+4), fill="white"); d.ellipse((x-r, y-r, x+r, y+r), fill=(28, 30, 34)); d.text((x, y+1), k, font=f, fill="white", anchor="mm")
im.save(sys.argv[2])
