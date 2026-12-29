"""Figures from the scenario results (results_v2/*.pkl) + a summary table (results_table.md / .json)."""
import os, pickle, json, glob
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results_v2")
FIG = os.path.join(HERE, "figs"); os.makedirs(FIG, exist_ok=True)
C = {"blue": "#2a78d6", "orange": "#eb6834", "aqua": "#1baf7a", "yellow": "#eda100", "magenta": "#e87ba4",
     "green": "#008300", "violet": "#6250d6", "red": "#e34948"}
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"
plt.rcParams.update({"font.size": 9, "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
                     "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "figure.dpi": 160})
R = {os.path.basename(f)[:-4]: pickle.load(open(f, "rb")) for f in glob.glob(os.path.join(RES, "*.pkl"))}
NAMES = {
    "A_passive": "Passive, heaters off (today)", "B_ramp": "Passive, heaters ramp 20 C/h",
    "C_wallchill": "Wall chill (liquid jacket)", "Q_quality": "Through-cake: QUALITY",
    "B2_balanced": "Through-cake: BALANCED (default)", "F_fast_N2": "Through-cake: FAST (needs N2)",
    "E_aggressive": "Through-cake, uncontrolled (no ramp)",
}


def hrs(x):
    return None if x is None else x / 3600.0


# ----------------------------------------------------------------------------- table
rows = []
for k in ["A_passive", "B_ramp", "C_wallchill", "Q_quality", "B2_balanced", "F_fast_N2", "E_aggressive",
          "B2_klow", "B2_khigh", "B2_pump15", "B2_pump40", "B2_leak30", "B2_channel", "B2_flatpart",
          "A_passive_60", "C_wallchill_60", "B2_balanced_60", "A_passive_TPU", "T_TPU"]:
    d = R[k]; M = d["metrics"]
    rows.append(dict(case=k, name=NAMES.get(k, k), t130=hrs(M["t130"]), t70=hrs(M["t70"]), t50=hrs(M["t50"]),
                     lat_cryst=M["lat_cryst"], lat_warm=M["lat_warm"], vert20=M["vert20"],
                     rate_cryst=M["rate_cryst"], rate_warm=M["rate_warm"],
                     slpm_max=float(d["slpm"].max()), vac_max=float(d["vac_kPa"].max())))
json.dump(rows, open(os.path.join(HERE, "results_table.json"), "w"), indent=1)
with open(os.path.join(HERE, "results_table.md"), "w") as f:
    f.write("| Case | to 130 C (h) | to 70 C (h) | to 50 C (h) | in-plane dT, >130 C | in-plane dT, 70-130 C | dT over 20 mm height | "
            "cool rate >130 C (C/h) | cool rate 70-130 C (C/h) | max flow (L/min) | max vacuum (kPa) |\n|" + "---|" * 11 + "\n")
    for r in rows:
        fmt = lambda v: "-" if v is None else f"{v:.2f}"
        f.write(f"| {r['case']} | {fmt(r['t130'])} | {fmt(r['t70'])} | {fmt(r['t50'])} | {r['lat_cryst']:.0f} | "
                f"{r['lat_warm']:.0f} | {r['vert20']:.0f} | {r['rate_cryst']:.0f} | {r['rate_warm']:.0f} | "
                f"{r['slpm_max']:.1f} | {r['vac_max']:.1f} |\n")

# ----------------------------------------------------------------------------- F1 cooling curves (hottest point)
fig, ax = plt.subplots(figsize=(7.6, 4.3))
series = [("B2_balanced", C["blue"], "-"), ("A_passive", C["orange"], "-"), ("Q_quality", C["aqua"], "-"),
          ("C_wallchill", C["yellow"], "-")]
for k, c, ls in series:
    d = R[k]
    ax.plot(d["t"] / 3600, d["Tmax"], color=c, lw=2, ls=ls)
    t50 = hrs(d["metrics"]["t50"])
    ax.plot([t50], [50], "o", ms=7, mfc="white", mec=c, mew=2, zorder=5)
lab = {"B2_balanced": (2.05, 112, "Balanced (proposed default)\n50 C at 3.5 h"),
       "A_passive": (4.3, 92, "Passive, heaters off\n50 C at 6.3 h"),
       "Q_quality": (4.05, 128, "Quality profile\n50 C at 5.0 h"),
       "C_wallchill": (2.35, 62, "Wall chill (liquid jacket)\n50 C at 4.2 h")}
for k, c, _ in series:
    x, y, t = lab[k]
    ax.text(x, y, t, fontsize=7.6, color=INK, va="center")
    ax.plot([x - 0.08], [y], marker="s", ms=5, color=c)
ax.axhline(50, color=INK2, lw=0.8, ls=":"); ax.text(6.55, 52, "safe to unpack: 50 C", fontsize=7.5, color=INK2, ha="right")
ax.axhspan(130, 172, color="#fde4d2", alpha=0.5, lw=0); ax.text(6.55, 160, "no air above 130 C\n(crystallisation + oxidation)",
                                                              fontsize=7.2, color=INK2, ha="right", va="center")
ax.set_xlim(0, 6.6); ax.set_ylim(25, 172)
ax.set_xlabel("hours after the last layer"); ax.set_ylabel("hottest point in the cake (C)")
ax.set_title("Full 115 mm PA12 cake: time until every point is below 50 C", loc="left", fontsize=10, color=INK)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "sim_cooling_curves.png")); plt.close(fig)

# ----------------------------------------------------------------------------- F2 time vs uniformity (all strategies)
fig, axs = plt.subplots(1, 2, figsize=(9.0, 3.9))
pts = ["A_passive", "B_ramp", "C_wallchill", "Q_quality", "B2_balanced", "F_fast_N2", "E_aggressive"]
short = {"A_passive": "Passive", "B_ramp": "Passive ramp", "C_wallchill": "Wall chill", "Q_quality": "Quality",
         "B2_balanced": "Balanced", "F_fast_N2": "Fast (N2)", "E_aggressive": "Uncontrolled flow"}
offs = {"A_passive": (6, 3), "B_ramp": (6, -10), "C_wallchill": (6, -2), "Q_quality": (6, -9), "B2_balanced": (6, -9),
        "F_fast_N2": (-6, 7), "E_aggressive": (6, 3)}
for ax, key, ttl in ((axs[0], "lat_warm", "in-plane temperature difference\nacross a layer, 70-130 C (C)"),
                     (axs[1], "vert20", "temperature difference over\n20 mm of height, above 70 C (C)")):
    for k in pts:
        r = next(x for x in rows if x["case"] == k)
        flow = k[0] in "QBFE" and k != "B_ramp"
        c = C["blue"] if flow else C["orange"]
        ax.plot(r["t50"], r[key], "o", ms=8, mfc=c if flow else "white", mec=c, mew=2)
        ax.annotate(short[k], (r["t50"], r[key]), offs[k], textcoords="offset points", fontsize=7.3, color=INK,
                    ha="left" if offs[k][0] > 0 else "right")
    ax.set_xlabel("hours until the whole cake is below 50 C"); ax.set_ylabel(ttl, fontsize=8)
    ax.set_xlim(1.5, 8.2)
axs[0].set_ylim(0, 130); axs[1].set_ylim(0, 45)
axs[0].plot([], [], "o", mfc=C["blue"], mec=C["blue"], label="air pulled through the cake")
axs[0].plot([], [], "o", mfc="white", mec=C["orange"], mew=2, label="no airflow")
axs[0].legend(frameon=False, fontsize=7.5, loc="center right")
fig.suptitle("Faster AND more uniform: lower-left is better on both charts", x=0.01, ha="left", fontsize=10, color=INK)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "sim_time_vs_uniformity.png")); plt.close(fig)

# ----------------------------------------------------------------------------- F3 temperature fields
cmap = LinearSegmentedColormap.from_list("heat", ["#fbf4ec", "#f9c9a8", "#f29a6c", "#eb6834", "#c4481a", "#8a2c0c", "#4f1503"])
cases = [("A_passive", "Passive, heaters off"), ("C_wallchill", "Wall chill (liquid jacket)"),
         ("B2_balanced", "Through-cake, BALANCED")]
times = [1.5, 2.5, 3.0]
fig, axs = plt.subplots(len(cases), len(times), figsize=(8.6, 7.4), sharex=True, sharey=True)
for i, (k, ttl) in enumerate(cases):
    d = R[k]
    xc = d["xc"] * 1000; zc = d["zc"] * 1000
    xfull = np.concatenate([-xc[::-1], xc])
    for j, th in enumerate(times):
        ax = axs[i, j]
        key = min(d["snaps"].keys(), key=lambda s: abs(s - th * 3600))
        S = d["snaps"][key]
        Sf = np.concatenate([S[::-1], S], axis=0)
        im = ax.pcolormesh(xfull, zc, Sf.T, cmap=cmap, vmin=25, vmax=170, shading="auto", rasterized=True)
        cs = ax.contour(xfull, zc, Sf.T, levels=[50, 70, 100, 130], colors="white", linewidths=0.6)
        ax.clabel(cs, fontsize=6, fmt="%d")
        ax.set_aspect("equal"); ax.grid(False)
        if i == 0:
            ax.set_title(f"t = {th:.1f} h", fontsize=9)
        if j == 0:
            ax.set_ylabel(f"{ttl}\nheight (mm)", fontsize=8)
        ax.text(-44, 108, f"max {Sf.max():.0f} C, min {Sf.min():.0f} C", fontsize=6.5, color=INK,
                bbox=dict(fc="white", ec="none", alpha=0.8, pad=1))
for ax in axs[-1]:
    ax.set_xlabel("across the bore (mm)")
cb = fig.colorbar(im, ax=axs, shrink=0.75, pad=0.02); cb.set_label("temperature (C)")
fig.suptitle("Vertical slice through the cake centre. Walls cool the edges; air flow cools each layer evenly.",
             x=0.01, ha="left", fontsize=9.5)
fig.savefig(os.path.join(FIG, "sim_temperature_fields.png"), bbox_inches="tight"); plt.close(fig)

# ----------------------------------------------------------------------------- F4 balanced profile detail (2 panels, shared x)
d = R["B2_balanced"]; t = d["t"] / 3600
fig, (a1, a2) = plt.subplots(2, 1, figsize=(7.6, 5.6), sharex=True, gridspec_kw=dict(height_ratios=[2.2, 1]))
for key, c, nm in (("Tmax", C["red"], "hottest point"), ("T_core", C["blue"], "centre, mid-height"),
                   ("T_wallprobe", C["aqua"], "15 mm from wall"), ("T_gas_out", C["violet"], "gas leaving the bin (T1)")):
    a1.plot(t, d[key], color=c, lw=1.8, label=nm)
a1.plot(t, d["Tset"], color=INK2, lw=1.1, ls="--", label="lamp set-point (inlet ramp)")
st = d["stage"]
for s_, col, txt in ((1, "#f1f3f5", "Stage 1: no air,\nheaters ramp 40 C/h"), (2, "#e7f5ff", "Stage 2: full air,\ninlet ramps 60 C/h"),
                     (3, "#ebfbee", "Stage 3: heaters off,\nfull air")):
    m = st == s_
    if m.any():
        x0, x1 = t[m][0], t[m][-1]
        for ax in (a1, a2):
            ax.axvspan(x0, x1, color=col, lw=0, zorder=0)
        a1.text((x0 + x1) / 2, 176, txt, ha="center", va="top", fontsize=7, color=INK2)
a1.set_ylim(25, 180); a1.set_ylabel("temperature (C)")
a1.legend(frameon=False, fontsize=7, loc="lower left", ncol=2)
a2.plot(t, d["slpm"], color=C["blue"], lw=1.8)
a2.set_ylabel("air flow\n(std L/min)"); a2.set_xlabel("hours after the last layer"); a2.set_ylim(0, 18)
for x, y in ((t[np.argmax(d["slpm"] > 0)] + 0.35, 6),):
    pass
vmax = d["vac_kPa"].max()
a2.text(t[-1], 3, f"plenum vacuum peaks at {vmax:.0f} kPa", ha="right", fontsize=7.2, color=INK2)
a1.set_title("Balanced profile, 115 mm cake: what each sensor would read", loc="left", fontsize=10)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "sim_balanced_detail.png")); plt.close(fig)

# ----------------------------------------------------------------------------- F5 robustness
cases = [("B2_balanced", "nominal"), ("B2_klow", "powder 3x less permeable"), ("B2_khigh", "powder 3x more permeable"),
         ("B2_pump15", "smaller 15 L/min pump"), ("B2_pump40", "pump at the 40 L/min listing claim"),
         ("B2_leak30", "30 % plenum leak"), ("B2_channel", "0.1 mm gap along the walls"),
         ("B2_flatpart", "large flat part (70 x 70 x 5 mm)")]
fig, ax = plt.subplots(figsize=(7.6, 3.6))
vals = [hrs(R[k]["metrics"]["t50"]) for k, _ in cases]
y = np.arange(len(cases))[::-1]
ax.barh(y, vals, color=[C["blue"]] + [C["aqua"]] * (len(cases) - 1), height=0.62)
for yi, v in zip(y, vals):
    ax.text(v + 0.05, yi, f"{v:.2f} h", va="center", fontsize=7.5)
ax.axvline(hrs(R["A_passive"]["metrics"]["t50"]), color=C["orange"], lw=1.2, ls="--")
ax.text(hrs(R["A_passive"]["metrics"]["t50"]) - 0.05, y[-1] - 0.55, "passive cooling: 6.25 h", color=INK2,
        fontsize=7.5, ha="right")
ax.set_yticks(y); ax.set_yticklabels([n for _, n in cases], fontsize=7.5); ax.grid(axis="y", visible=False)
ax.set_xlim(0, 6.8); ax.set_xlabel("hours until the whole 115 mm cake is below 50 C (balanced profile)")
ax.set_title("The design still works when the uncertain inputs are wrong", loc="left", fontsize=10)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "sim_robustness.png")); plt.close(fig)

# ----------------------------------------------------------------------------- F6 cake height + material
fig, ax = plt.subplots(figsize=(7.6, 3.3))
grp = [("115 mm PA12", "A_passive", "C_wallchill", "B2_balanced"), ("60 mm PA12", "A_passive_60", "C_wallchill_60", "B2_balanced_60"),
       ("115 mm TPU", "A_passive_TPU", None, "T_TPU")]
w = 0.26
for i, (g, a, c_, b) in enumerate(grp):
    for j, (k, col, nm) in enumerate(((a, C["orange"], "passive"), (c_, C["yellow"], "wall chill"), (b, C["blue"], "through-cake"))):
        if k is None:
            continue
        v = hrs(R[k]["metrics"]["t50"])
        ax.bar(i + (j - 1) * w, v, w * 0.9, color=col, label=nm if i == 0 else None)
        ax.text(i + (j - 1) * w, v + 0.08, f"{v:.1f}", ha="center", fontsize=7.5)
ax.set_xticks(range(3)); ax.set_xticklabels([g[0] for g in grp]); ax.grid(axis="x", visible=False)
ax.set_ylabel("hours to 50 C (TPU: 45 C)"); ax.legend(frameon=False, fontsize=7.5, ncol=3, loc="upper right")
ax.set_ylim(0, 7.4)
ax.set_title("Shorter builds and TPU gain too", loc="left", fontsize=10)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "sim_height_material.png")); plt.close(fig)
print("figures:", sorted(os.listdir(FIG)))
