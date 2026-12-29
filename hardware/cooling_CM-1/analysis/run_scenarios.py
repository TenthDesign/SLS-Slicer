"""Runs every cooling strategy through cake_model.py in parallel and pickles the results.
usage: python run_scenarios.py [name ...]"""
import os, sys, pickle, time
from multiprocessing import Pool
import numpy as np
from cake_model import *

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results_v2")
os.makedirs(OUT, exist_ok=True)

FLAT_PART = [(-35e-3, 35e-3, -35e-3, 35e-3, 0.055, 0.060)]      # 70 x 70 x 5 mm plate at mid-height

SCEN = {
    # ---- PA12, full 115 mm cake: today's options
    "A_passive":        (dict(H=0.115), ("passive",), 18),
    "B_ramp":           (dict(H=0.115), ("ramp", 170, 20, 120), 18),
    "C_wallchill":      (dict(H=0.115), ("wallchill", 170, 20, 130, 20), 18),
    # ---- proposed through-cake profiles
    "Q_quality":        (dict(H=0.115), ("staged2", 170, 20, 130, 40, 60), 12),
    "B2_balanced":      (dict(H=0.115), ("staged2", 170, 40, 130, 60, 60), 12),
    "F_fast_N2":        (dict(H=0.115), ("staged2", 170, 0, 170, 60, 60, None, 1.0, 10.0, 0.0), 12),
    "E_aggressive":     (dict(H=0.115), ("aggressive",), 12),
    # ---- robustness of the balanced profile
    "B2_flatpart":      (dict(H=0.115, parts=FLAT_PART), ("staged2", 170, 40, 130, 60, 60), 12),
    "B2_klow":          (dict(H=0.115, perm=1.7e-12), ("staged2", 170, 40, 130, 60, 60), 14),
    "B2_khigh":         (dict(H=0.115, perm=1.5e-11), ("staged2", 170, 40, 130, 60, 60), 12),
    "B2_channel":       (dict(H=0.115, channel_gap_mm=0.10), ("staged2", 170, 40, 130, 60, 60), 14),
    "B2_pump15":        (dict(H=0.115, pump_Q0_lpm=15.0, pump_Pmax_kPa=80.0), ("staged2", 170, 40, 130, 60, 60), 14),
    "B2_pump40":        (dict(H=0.115, pump_Q0_lpm=40.0, pump_Pmax_kPa=85.0), ("staged2", 170, 40, 130, 60, 60), 12),
    "B2_leak30":        (dict(H=0.115, leak_frac=0.30), ("staged2", 170, 40, 130, 60, 60), 14),
    # ---- shorter (60 mm) build
    "A_passive_60":     (dict(H=0.060), ("passive",), 14),
    "C_wallchill_60":   (dict(H=0.060), ("wallchill", 170, 20, 130, 20), 14),
    "B2_balanced_60":   (dict(H=0.060), ("staged2", 170, 40, 130, 60, 60), 10),
    # ---- TPU (bed ~105 C): flow can start right away (no oxidation concern at this temperature)
    "A_passive_TPU":    (dict(H=0.115, T0=105.0, T0_hood=100.0), ("passive",), 16),
    "T_TPU":            (dict(H=0.115, T0=105.0, T0_hood=100.0), ("staged2", 105, 0, 105, 40, 50, None, 1.0, 10.0, 0.0), 10),
}


def make_ctrl(spec):
    kind = spec[0]
    if kind == "passive":
        return ctrl_passive_off()
    if kind == "ramp":
        return ctrl_ramp(*spec[1:])
    if kind == "wallchill":
        return ctrl_wall_chill(*spec[1:])
    if kind == "staged2":
        return ctrl_staged2(*spec[1:])
    if kind == "aggressive":
        return ctrl_aggressive()
    raise ValueError(kind)


def run_one(name):
    kw, cspec, hours = SCEN[name]
    t0 = time.time()
    P = Params(**kw)
    m = CakeModel(P)
    snaps = [i * 1800.0 for i in range(0, int(hours * 2) + 1)]
    out = m.run(make_ctrl(cspec), t_end=hours * 3600, stop_T=50.0 if P.T0 > 110 else 45.0, snap_times=snaps)
    out["params"] = kw
    out["ctrl"] = cspec
    out["wall_s"] = time.time() - t0
    with open(os.path.join(OUT, name + ".pkl"), "wb") as f:
        pickle.dump(out, f)
    d = out["done_t"]
    M = out["metrics"]
    f = lambda v: "  -  " if v is None else f"{v/3600:5.2f}"
    return (f"{name:16s} t130={f(M['t130'])} t70={f(M['t70'])} t50={f(M['t50'])} h | dTxy cryst={M['lat_cryst']:5.1f} "
            f"warm={M['lat_warm']:5.1f} | dT20mm={M['vert20']:5.1f} | rate30 cryst={M['rate_cryst']:5.1f} "
            f"warm={M['rate_warm']:5.1f} C/h | heat={out['energy']['heat_Wh']:5.0f} Wh ({out['wall_s']:.0f} s)")


if __name__ == "__main__":
    names = sys.argv[1:] or list(SCEN)
    with Pool(min(7, len(names))) as pool:
        for line in pool.imap_unordered(run_one, names):
            print(line, flush=True)
