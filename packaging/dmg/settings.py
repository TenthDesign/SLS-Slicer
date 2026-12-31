# dmgbuild settings for the Tenth Slicer disk image.
#
#   dmgbuild -s packaging/dmg/settings.py -D app="dist/Tenth Slicer.app" \
#       -D background=background.tiff -D icon=packaging/xeroform.icns "Tenth Slicer" Tenth-Slicer.dmg
#
# The background is drawn by tools/make_dmg_background.py; the positions here match it.
# `defines` is provided by dmgbuild when it runs this file.
import os.path

app = defines.get("app", "dist/Tenth Slicer.app")  # noqa: F821
name = os.path.basename(app)

format = "UDZO"
files = [app]
symlinks = {"Applications": "/Applications"}
icon = defines.get("icon")  # noqa: F821  (the volume's icon in Finder)
background = defines.get("background", "#eeedf2")  # noqa: F821

window_rect = ((200, 120), (640, 400))
default_view = "icon-view"
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
icon_size = 128
text_size = 13
icon_locations = {name: (160, 190), "Applications": (480, 190)}
