"""Shared parameters for the SLS rev2 cooling module CAD and drawings.  All mm.
Bin coordinates match the rev2 Powder Bin Assembly Guide: origin on the bore axis, z = 0 at the top face of the
bin frame, +y = back of the machine, +x = right (towards the overflow slot)."""

# ---------------- rev2 build bin (existing, for fit checks) ----------------
BORE = 95.25            # square bore
T_WALL = 3.175          # 1/8 in 6061 walls
T_FRAME = 6.35          # 1/4 in frame strips
T_SIL = 1.6             # 1/16 in silicone gaskets
T_G10 = 6.35            # 1/4 in G10 bottom plate
WALL_H = 142.7
Z_WALL_BOT = -T_FRAME - WALL_H            # -149.05
Z_BP_TOP = Z_WALL_BOT - T_SIL             # -150.65  top (inside) face of the bottom plate
Z_BP_BOT = Z_BP_TOP - T_G10               # -157.0
BP_W, BP_D = 125.0, 127.0                 # bottom plate x, y
HOME = 7.9                                # piston top at home (level with the deck)
TRAVEL = 115.0
COL_X = 25.0                              # piston columns at (+-25, 0)
GUIDE_Y = 42.0                            # guide rods at (0, +-42)
TIE = BORE / 2 + 8                        # tie rods at (+-55.6, +-55.6)
JB = (-45.0, -28.0)                       # wiring junction box centre under the bottom plate (22 x 30 x 16)

# ---------------- piston (rev2 stack, unchanged parts) ----------------
PLATE = 88.9            # piston top plate / base plate square
T_PLATE = 6.35          # 1/4 in 6061
T_BAR = 3.175           # clamp bars 1/8 in
BAR_W = 12.7
T_NUTS = 6.4            # 2 x M4 nuts as spacers
T_BASE = 3.175          # G10 1/8 in base plate
SCREW_C = PLATE / 2 - 6.35                # 38.1  M4 corner / bar-middle screw line
WINDOW = PLATE - 2 * BAR_W                # 63.5  opening inside the clamp bars

# ---------------- NEW: breathing piston (CM-1xx) ----------------
HOLE_D = 3.2            # perforation (1/8 in drill)
HOLE_PITCH = 6.35       # 1/4 in grid
HOLE_N = 9              # 9 x 9 = 81 holes
PERF_SPAN = (HOLE_N - 1) * HOLE_PITCH     # 50.8 centre-to-centre
THERM_XY = (-12.7, 29.0)                  # piston thermistor (3.0 blind, from below), clear of holes and bars
T_FELT = 1.5            # PTFE needle felt (nominal; 1.2-2.0 acceptable)
T_MESH = 0.25           # 100 mesh 304 SS support
MESH = 70.0             # support mesh square
FELT_UNDER = 10.0       # felt flap length folded under the plate
WIPER_OUT = BORE + 2 * 0.6                # 96.45  silicone wiper, 0.6 mm interference per side
WIPER_IN = WINDOW                         # 63.5 window
WIPER_CHAMF = 3.0       # corner chamfer to clear the JB Weld fillets

# ---------------- NEW: bottom plate outlet + hose (CM-11x) ----------------
PORT_XY = (-30.0, 30.0)                   # outlet bulkhead in the bottom plate (clear of columns, rods, carriage, J-box)
BULK_HOLE = 19.0        # panel hole for the 1/4 NPT brass bulkhead (CONFIRM against the purchased part)
BULK_HEX_IN = 6.0       # height of bulkhead flange/hex inside the plenum
SLEEVE_BACK_Y = 70.0    # inside face of the cartridge housing back wall (approx.)
HOSE_Z = Z_BP_BOT - 26.0

# ---------------- NEW: cooling unit (CM-2xx), local coordinates ----------------
BASE_L, BASE_W, T_BASEPLATE = 300.0, 170.0, 3.175
COIL_TUBE = 9.525       # 3/8 in OD soft copper
COIL_ID_TUBE = 7.9
COIL_MEAN_D = 72.0      # wound on a 2 in PVC pipe (60.3 OD) -> springback to ~62 ID
COIL_PITCH = 14.0
COIL_TURNS = 10.0
DUCT_IN = 92.0          # square duct inside (matches a 92 mm fan)
DUCT_WALL = 3.0
DUCT_L = 190.0
CORE_D = 56.0           # core plug forces fan air through the turns
FAN = 92.0
