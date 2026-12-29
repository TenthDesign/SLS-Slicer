"""
engineering_calcs.py - hand-checkable sizing calculations for the CM-1 cooling module.
Writes engineering_calcs.md, calcs.json and figures in figs/.  Uses the same flow model as the 3D simulation.
"""
import os, json, math
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from cake_model import Params, CakeModel, Line, pump_mdot, mu_air, k_air, P_ATM, R_AIR, CP_AIR, SIGMA

HERE = os.path.dirname(os.path.abspath(__file__))
FIG = os.path.join(HERE, "figs"); os.makedirs(FIG, exist_ok=True)
C1, C2, C3, C4, C5 = "#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"
plt.rcParams.update({"font.size": 9, "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
                     "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "figure.dpi": 160})
OUT = {}
MD = []
A_BORE = 0.09525 ** 2
SLPM = 1.204 / 60000.0           # kg/s per standard L/min (20 C, 1 atm)


def h(t):
    MD.append(t)


# ------------------------------------------------------------------------------------------- 1. cake conductance
h("# CM-1 engineering calculations\n")
h("All numbers are produced by `analysis/engineering_calcs.py`. Inputs are cited in the report; "
  "**the powder permeability k is the one unmeasured input** (Kozeny-Carman central estimate 5e-12 m2, range "
  "1.7e-12 to 1.5e-11), so every flow result is given for that range.\n")

PUMPS = {"VN-C4 24 V (maker rating 26 L/min, -88 kPa)": (26.0, 88.0, C1),
         "VN-C4 (Amazon listing claim 40 L/min)": (40.0, 85.0, C3),
         "VN-C1 class 10 W (15 L/min, -80 kPa)": (15.0, 80.0, C2)}
KS = {"low k 1.7e-12": 1.7e-12, "central k 5e-12": 5e-12, "high k 1.5e-11": 1.5e-11}


def cake_G(H, k, T=60.0):
    P = Params(H=H, perm=k, T0=T, T0_hood=T)
    m = CakeModel(P)
    m.T[:] = T
    m.solve_flow_shape()
    return m.G, m


def op_point(G, pumpQ0, pumpP, T_line=60.0, leak=0.05, s=1.0):
    P = Params(pump_Q0_lpm=pumpQ0, pump_Pmax_kPa=pumpP)
    ln = Line(P)
    Gl = leak * G

    def resid(p):
        m = (G + Gl) * (P_ATM ** 2 - p ** 2)
        d, _ = ln.dp(m, p, T_line)
        pp = p - d
        if pp < 1000:
            return -1.0
        return pump_mdot(pp, s, P) - m
    v_prev, v = 0.0, 20.0
    while v < pumpP * 1e3:
        if resid(P_ATM - v) <= 0:
            from scipy.optimize import brentq
            p = brentq(resid, P_ATM - v, P_ATM - v_prev - 1e-3, xtol=0.5)
            m = G * (P_ATM ** 2 - p ** 2)
            d, segs = ln.dp((G + Gl) * (P_ATM ** 2 - p ** 2), p, T_line)
            return dict(vac_kPa=(P_ATM - p) / 1e3, slpm=m / SLPM, pump_vac_kPa=(P_ATM - p + d) / 1e3, segs=segs)
        v_prev, v = v, v * 1.25 + 20
    return None


h("## 1. Pump operating points (cake at 60 C, 5 % plenum leak, full speed)\n")
h("| Cake height | Permeability | Pump | Plenum vacuum (kPa) | Cake flow (std L/min) | Full-cake air change |")
h("|---|---|---|---|---|---|")
table = []
Gs = {}
for H in (0.030, 0.060, 0.115):
    for kn, k in KS.items():
        G, _ = cake_G(H, k)
        Gs[(H, kn)] = G
        for pn, (q0, pm, _) in PUMPS.items():
            r = op_point(G, q0, pm)
            vol = H * A_BORE * 1000
            turn = vol / r["slpm"] * 60 if r["slpm"] > 0 else float("nan")
            table.append(dict(H_mm=H * 1000, k=kn, pump=pn, **{kk: r[kk] for kk in ("vac_kPa", "slpm", "pump_vac_kPa")}))
            if pn.startswith("VN-C4 24") or H == 0.115:
                h(f"| {H*1000:.0f} mm | {kn} | {pn} | {r['vac_kPa']:.1f} | {r['slpm']:.1f} | {turn:.1f} s per bed volume |")
OUT["operating_points"] = table

# figure: system curves vs pump curves (115 mm)
fig, ax = plt.subplots(figsize=(7.2, 4.4))
vac = np.linspace(0, 70, 200)
for (pn, (q0, pm, c)) in PUMPS.items():
    P = Params(pump_Q0_lpm=q0, pump_Pmax_kPa=pm)
    q_std = [pump_mdot(P_ATM - v * 1e3, 1.0, P) / SLPM for v in vac]
    ax.plot(vac, q_std, color=c, lw=2, label=f"pump: {pn}")
for kn, ls in zip(KS, (":", "-", "--")):
    G = Gs[(0.115, kn)]
    pl = P_ATM - vac * 1e3
    ax.plot(vac, G * (P_ATM ** 2 - pl ** 2) / SLPM, color=INK2, lw=1.4, ls=ls, label=f"115 mm cake, {kn} m2")
for kn in KS:
    r = op_point(Gs[(0.115, kn)], 26.0, 88.0)
    ax.plot(r["vac_kPa"], r["slpm"], "o", ms=8, mfc="white", mec=C1, mew=2, zorder=5)
    ax.annotate(f"{r['slpm']:.1f} L/min @ {r['vac_kPa']:.0f} kPa", (r["vac_kPa"], r["slpm"]), (6, 4),
                textcoords="offset points", fontsize=7.5, color=INK)
ax.set_xlim(0, 70); ax.set_ylim(0, 42)
ax.set_xlabel("vacuum at the plenum (kPa below atmosphere)"); ax.set_ylabel("flow (standard L/min)")
ax.set_title("Pump curves vs cake resistance, full 115 mm cake at 60 C", loc="left", fontsize=10, color=INK)
ax.legend(fontsize=7, frameon=False, loc="upper right")
fig.tight_layout(); fig.savefig(os.path.join(FIG, "calc_pump_operating_points.png")); plt.close(fig)

# ------------------------------------------------------------------------------------------- 2. pressure budget
G, m = cake_G(0.115, 5e-12)
r = op_point(G, 26.0, 88.0)
mdot = r["slpm"] * SLPM
# split the plenum vacuum into felt vs powder using the 1D felt resistance at the open-zone mean flux
P = Params()
A_open = (2 * P.perf_half) ** 2
p_mean = P_ATM - r["vac_kPa"] * 1e3 / 2
rho = p_mean / (R_AIR * 333.15)
v_open = mdot / (rho * A_open)
dp_felt = float(mu_air(60.0)) * v_open * P.felt_t / P.felt_perm
dp_holes = 0.5 * rho * (mdot / (rho * 81 * math.pi * 0.0016 ** 2) / 0.6) ** 2
segs = [("powder cake (115 mm)", r["vac_kPa"] * 1e3 - dp_felt - dp_holes), ("felt filter", dp_felt),
        ("piston holes", dp_holes)] + [(n, d) for n, d in r["segs"]]
OUT["pressure_budget_Pa"] = segs
h("\n## 2. Pressure budget at the nominal point\n")
h(f"115 mm cake, k = 5e-12 m2, gas 60 C, VN-C4 at full speed: **{r['slpm']:.1f} std L/min**, plenum vacuum "
  f"**{r['vac_kPa']:.1f} kPa**, pump inlet vacuum {r['pump_vac_kPa']:.1f} kPa.\n")
h("| Element | Pressure drop (Pa) | Share |")
h("|---|---|---|")
tot = sum(d for _, d in segs)
for n, d in segs:
    h(f"| {n} | {d:,.0f} | {100*d/tot:.1f} % |")
fig, ax = plt.subplots(figsize=(7.2, 3.6))
names = [n.split(" (")[0] for n, _ in segs]
vals = [d / 1000 for _, d in segs]
y = np.arange(len(vals))[::-1]
ax.barh(y, vals, color=[C1] + [C2] * (len(vals) - 1), height=0.62)
for yi, v in zip(y, vals):
    ax.text(v + 0.15, yi, f"{v:.2f} kPa", va="center", fontsize=7.5, color=INK)
ax.set_yticks(y); ax.set_yticklabels(names, fontsize=7.5)
ax.set_xlabel("pressure drop (kPa)"); ax.grid(axis="y", visible=False)
ax.set_title("Where the vacuum goes: the powder is ~95 % of the resistance", loc="left", fontsize=10)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "calc_pressure_budget.png")); plt.close(fig)

# ------------------------------------------------------------------------------------------- 3. thermal front
h("\n## 3. Thermal front and air needed\n")
rho_c_bed = 450 * (1650 + 6 * (90 - 25))
rho_c_air = 1.204 * CP_AIR
ratio = rho_c_bed / rho_c_air
H = 0.115
vol = H * A_BORE
air_L = ratio * vol * 1000
for sl in (8.0, 13.6):
    u = sl / 60000 / A_BORE
    uf = u / ratio
    h(f"- At {sl:.1f} std L/min the superficial velocity is {u*1000:.1f} mm/s and the cooling front moves "
      f"{uf*1000*60:.2f} mm/min, so it crosses a 115 mm cake in {H/uf/60:.0f} min.")
h(f"- Heat-capacity ratio (powder at 90 C : air) = {ratio:.0f}, so one full cooling sweep needs ~{air_L:.0f} std L of air "
  f"(+20-50 % for walls, piston and the smeared front).")
gas_tau = 1.0 / 1  # placeholder
dp = 58e-6
h(f"- Gas-to-particle equilibrium: particle time constant rho c d^2/(6 k Nu) ~ "
  f"{1010*1700*dp**2/(6*0.03*2):.3f} s, so gas and powder share one temperature (the model's assumption).")
OUT["front"] = dict(ratio=ratio, air_L=air_L)

# ------------------------------------------------------------------------------------------- 4. cooler
h("\n## 4. CM-202 coil cooler\n")
D_i, D_o, Lc = 7.9e-3, 9.525e-3, 2.26 + 0.2
A_i, A_o = math.pi * D_i * Lc, math.pi * D_o * Lc


def coil_out(slpm, T_in, h_out, T_air=28.0):
    mdot = slpm * SLPM
    Tm = 0.5 * (T_in + T_air)
    mu, kk = float(mu_air(Tm)), float(k_air(Tm))
    Re = 4 * mdot / (math.pi * D_i * mu)
    Pr = 0.71
    def gn(Re_):
        f = (0.79 * math.log(Re_) - 1.64) ** -2
        return (f / 8) * (Re_ - 1000) * Pr / (1 + 12.7 * (f / 8) ** 0.5 * (Pr ** (2 / 3) - 1))
    Nu_lam = 3.66 * 1.25          # laminar + coil secondary flow (Dean) enhancement ~25 %
    if Re < 2300:
        Nu = Nu_lam
    elif Re < 4000:               # transition: blend linearly to Gnielinski at Re 4000
        w = (Re - 2300) / 1700
        Nu = (1 - w) * Nu_lam + w * gn(4000)
    else:
        Nu = gn(Re)
    h_i = Nu * kk / D_i
    UA = 1.0 / (1.0 / (h_i * A_i) + 1.0 / (h_out * A_o))
    C = mdot * CP_AIR
    eff = 1 - math.exp(-UA / C)
    return T_in - eff * (T_in - T_air), Re, h_i, eff


# fan: 92 mm, ~55 CFM free; through the duct annulus with the coil, assume ~50 % of free flow
q_fan = 55 * 0.000471947 * 0.5
A_ann = 0.092 ** 2 - math.pi * 0.028 ** 2
v_air = q_fan / A_ann
Re_o = v_air * D_o / 1.6e-5
Nu_o = 0.3 + (0.62 * Re_o ** 0.5 * 0.71 ** (1 / 3)) / (1 + (0.4 / 0.71) ** (2 / 3)) ** 0.25 * (1 + (Re_o / 282000) ** 0.625) ** 0.8
h_fan = Nu_o * 0.027 / D_o
h_nat = 9.0 + 4.0            # natural convection (turns shield each other) + radiation from oxidised copper
rows = []
for sl in (5, 10, 15, 20):
    for T_in in (130.0, 170.0):
        tf, Re, hi, ef = coil_out(sl, T_in, h_fan)
        tn, _, _, en = coil_out(sl, T_in, h_nat)
        rows.append((sl, T_in, Re, hi, tf, ef, tn, en))
h("HEPA pressure drop is an ASSUMED 2 kPa at 30 L/min (no datasheet value found for the BF400); measure it in step 0.\n")
h(f"Fan side: 92 mm fan at ~50 % of its 55 CFM free flow through the duct -> {v_air:.1f} m/s across the tubes, "
  f"Churchill-Bernstein h_out = {h_fan:.0f} W/m2K. Fan OFF (natural convection + radiation) h_out ~ {h_nat:.0f} W/m2K.\n")
h("| Gas flow (std L/min) | Gas in (C) | Re inside | Gas out, fan ON (C) | Gas out, fan OFF (C) |")
h("|---|---|---|---|---|")
for sl, T_in, Re, hi, tf, ef, tn, en in rows:
    h(f"| {sl} | {T_in:.0f} | {Re:,.0f} | {tf:.1f} | {tn:.1f} |")
OUT["cooler"] = rows
fig, ax = plt.subplots(figsize=(7.2, 3.8))
sls = np.linspace(2, 20, 60)
for (label, hout, c, ls) in (("fan ON", h_fan, C1, "-"), ("fan OFF (fault case)", h_nat, C2, "--")):
    ax.plot(sls, [coil_out(s, 130.0, hout)[0] for s in sls], color=c, lw=2, ls=ls, label=f"gas in 130 C, {label}")
    ax.plot(sls, [coil_out(s, 170.0, hout)[0] for s in sls], color=c, lw=1.2, ls=ls, alpha=0.55,
            label=f"gas in 170 C, {label}")
ax.axhline(45, color=INK2, lw=1, ls=":"); ax.text(19.8, 46, "HEPA / pump limit used in this design: 45 C", fontsize=7.5, color=INK2, ha="right")
ax.axhline(60, color="#e34948", lw=1, ls=":"); ax.text(19.8, 61, "TS1 hardware cut-out: 60 C", fontsize=7.5, color="#e34948", ha="right")
ax.set_xlabel("gas flow (standard L/min)"); ax.set_ylabel("gas temperature leaving the coil (C)")
ax.set_ylim(25, 75); ax.legend(fontsize=7, frameon=False, loc="upper left", bbox_to_anchor=(0.0, 1.0), ncol=2)
ax.set_title("CM-202 coil keeps the HEPA and pump cool, even with the fan off", loc="left", fontsize=10)
fig.tight_layout(); fig.savefig(os.path.join(FIG, "calc_cooler.png")); plt.close(fig)

# ------------------------------------------------------------------------------------------- 5. piston insulation
h("\n## 5. Removing the ceramic blanket from the piston\n")
T_h, T_c = 160.0, 90.0
Tm = (T_h + T_c) / 2 + 273.15
gap = 9.6e-3
U_cond = float(k_air(Tm - 273.15)) / gap
eps_al, eps_g10 = 0.09, 0.90
eps_eff = 1 / (1 / eps_al + 1 / eps_g10 - 1)
U_rad = 4 * SIGMA * eps_eff * Tm ** 3
U_gap = U_cond + U_rad
k_blank = 0.06
U_bl = k_blank / 9.5e-3
h(f"- Still air, heated from above (stable, no convection): conduction {U_cond:.1f} W/m2K + radiation from bare "
  f"6061 (e ~0.09) to G10 (e ~0.9) {U_rad:.1f} W/m2K = **{U_gap:.1f} W/m2K**.")
h(f"- Ceramic blanket 9.5 mm at k ~0.06 W/mK: **{U_bl:.1f} W/m2K**. The air gap insulates as well or better, "
  f"so removing the blanket costs nothing thermally and removes a fibre source from the gas path.")
h(f"- Over the 88.9 mm plate at 70 K difference this is {U_gap*0.0889**2*70:.1f} W vs {U_bl*0.0889**2*70:.1f} W.")
OUT["piston_U"] = dict(air_gap=U_gap, blanket=U_bl)

# ------------------------------------------------------------------------------------------- 6. felt over holes
h("\n## 6. Felt and mesh over the 3.2 mm holes\n")
dp_max = 40e3
F_hole = dp_max * math.pi * 0.0016 ** 2
h(f"- Worst case pressure across the filter layer is the full plenum vacuum if the cake were impermeable "
  f"({dp_max/1e3:.0f} kPa): {F_hole:.2f} N per 3.2 mm hole. The 120-mesh SS cloth (opening ~0.12 mm) carries it as a "
  f"membrane; the felt only spans the 0.12 mm mesh openings, so felt stress is negligible.")
h(f"- In normal running the felt sees only its own ~{dp_felt:.0f} Pa (section 2).")

# ------------------------------------------------------------------------------------------- 7. leaks and bypass
h("\n## 7. Leaks and wall bypass\n")
r0 = op_point(cake_G(0.115, 5e-12)[0], 26.0, 88.0)
dp_c = r0["vac_kPa"] * 1e3
mu = float(mu_air(60.0))
m_cake = r0["slpm"] * SLPM
per = 4 * 0.09525
L = 0.115
w_eq = (12 * mu * L * (m_cake / 1.0) / (per * dp_c)) ** (1 / 3)
h(f"- A free slot down the full wall height carries as much air as the whole cake at w = {w_eq*1e3:.2f} mm "
  f"(laminar slot flow, cake flow {r0['slpm']:.1f} L/min at {dp_c/1e3:.1f} kPa). This is why the felt wraps the plate "
  f"edge and the wiper is an interference fit: there is no free slot at the piston.")
d_hole_10 = None
h(f"- Plenum leaks (column wipers, wire pass-through, bulkhead) only load the pump. With a 30 % leak the simulated "
  f"115 mm cool-down slows by only ~6 min (simulation case B2_leak30). Target < 10 % in the step-0 seal test.")
OUT["bypass_slot_mm"] = w_eq * 1e3

# ------------------------------------------------------------------------------------------- 8. piston moves / venting
h("\n## 8. Piston moves with the pump off (venting)\n")
dV_layer = A_BORE * 0.1e-3
dV_unload = A_BORE * 14e-3
for nm, dV, t in (("one 0.1 mm layer", dV_layer, 2.0), ("UNLOAD BUILD 14 mm drop", dV_unload, 10.0)):
    u = dV / t / A_BORE
    h(f"- {nm}: {dV*1e6:.1f} cm3 of plenum air displaced in {t:.0f} s. If it had to escape UP through the powder the "
      f"superficial velocity would be {u*1000:.2f} mm/s (PA12 starts to fluidise near ~1 mm/s).")
h("- Layer moves (0.9 cm3) are harmless. For the big UNLOAD drop, the firmware runs the pump at 15 % during the "
  "move so plenum air is pulled out through the line and never pushed up through the cake, and the move is slowed "
  "to >= 30 s (0.47 mm/s). V2 (bleed needle valve) is normally closed; it is a manual vacuum limiter and leak-test valve.")
OUT["vent"] = dict(dV_unload_cm3=dV_unload * 1e6)

# ------------------------------------------------------------------------------------------- 9. stack effect
h("\n## 9. Natural draught with the pump off\n")
dp_stack = 9.81 * 0.115 * (1.18 - 0.80)
q = Gs[(0.115, "central k 5e-12")] * (P_ATM ** 2 - (P_ATM - dp_stack) ** 2) / SLPM * 1000
h(f"- Hot-column buoyancy is only {dp_stack:.2f} Pa, driving ~{q:.2f} mL/min through the cake: negligible heat "
  "transport, so no valve is needed to stop flow during printing.")

# ------------------------------------------------------------------------------------------- 10. electrical
h("\n## 10. Electrical\n")
I_pump, I_fan = 42 / 24, 0.14
P_mos = (I_pump ** 2) * 0.012
h(f"- Pump ~42 W -> {I_pump:.2f} A at 24 V; fan {I_fan:.2f} A; total {I_pump+I_fan:.2f} A on a 5 A fuse "
  f"(a brushed pump's start-up surge of 2-3x running current lasts milliseconds and is covered by a standard 5 A blade fuse; "
  f"the firmware soft-starts the pump anyway).")
h(f"- D4184 MOSFET (Rds(on) ~12 mOhm at 4.5 V gate from the 5 V Nano): {P_mos*1000:.0f} mW at full current, no heatsink.")
h("- The cool-down happens after the laser and motors are idle, so the 24 V PSU budget is not shared with motion.")

# ------------------------------------------------------------------------------------------- 11. dust
h("\n## 11. Combustible dust check\n")
V_line = math.pi * (0.0095 / 2) ** 2 * 2.5 + math.pi * 0.0079 ** 2 / 4 * 2.4 + 60e-6
m_lel = 15.0 * V_line
h(f"- PA12 lower explosive limit ~15 g/m3 (Kuracina 2021). The whole gas path (hose + coil + filter housing) is "
  f"~{V_line*1e6:.0f} cm3, so {m_lel*1000:.1f} mg of DISPERSED powder would reach the LEL inside it.")
h("- The design rule is therefore zero powder past the felt, with the HEPA as the witness: it is weighed before and "
  "after every run, and any gain above 0.1 g stops testing. The pump motor sits outside the gas path, the gas never "
  "exceeds ~170 C (dust-cloud ignition ~450 C), and everything metal is bonded to earth.")

open(os.path.join(HERE, "engineering_calcs.md"), "w").write("\n".join(MD) + "\n")
json.dump(OUT, open(os.path.join(HERE, "calcs.json"), "w"), indent=1, default=float)
print("\n".join(MD))
