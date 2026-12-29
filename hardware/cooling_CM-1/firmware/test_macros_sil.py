"""Software-in-the-loop check of cooling.cfg: renders the real macros with Klipper's Jinja2 delimiters and feeds them
sensor values from the 3D simulation (balanced profile, 115 mm cake). Also injects faults to test the interlocks."""
import re, ast, pickle, sys, os
import jinja2, numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
cfg = open(os.path.join(HERE, "cooling.cfg")).read()

def section(name):
    m = re.search(r"^\[" + re.escape(name) + r"\]\n(.*?)(?=^\[|\Z)", cfg, re.S | re.M)
    body = m.group(1)
    vars_, gl, ing = {}, [], False
    for ln in body.split("\n"):
        if ln.startswith("variable_"):
            k, v = ln.split(":", 1); vars_[k[9:]] = ast.literal_eval(v.strip())
        elif ln.startswith("gcode:"):
            ing = True
        elif ing and (ln.startswith("    ") or ln.strip() == ""):
            gl.append(ln[4:])
        elif ing and ln.startswith("#"):
            continue
    return vars_, "\n".join(gl)

env = jinja2.Environment("{%", "%}", "{", "}")
class Err(Exception): pass
def raise_err(m): raise Err(m)
COOL, _ = section("gcode_macro _COOL")
_, G_COOLDOWN = section("gcode_macro COOLDOWN")
_, G_TICK = section("delayed_gcode _COOL_TICK")
T_COOLDOWN, T_TICK = env.from_string(G_COOLDOWN), env.from_string(G_TICK)

def run(sens, params, fault=None, label=""):
    st = dict(COOL); log = []; fans = {}; heat = {}; tick_due = [None]
    def execute(text, now):
        for ln in text.split("\n"):
            ln = ln.strip()
            if not ln or ln.startswith("#"): continue
            w = ln.split()
            kv = dict(x.split("=", 1) for x in w[1:] if "=" in x)
            if w[0] == "SET_GCODE_VARIABLE": st[kv["VARIABLE"]] = ast.literal_eval(kv["VALUE"])
            elif w[0] == "SET_FAN_SPEED": fans[kv["FAN"]] = float(kv["SPEED"])
            elif w[0] == "SET_HEATER_TEMPERATURE": heat[kv["HEATER"]] = float(kv["TARGET"])
            elif w[0] == "UPDATE_DELAYED_GCODE": tick_due[0] = now + float(kv["DURATION"]) if float(kv["DURATION"]) > 0 else None
            elif w[0] == "RESPOND": log.append((now, ln[8:]))
            else: raise Err("unknown command " + w[0])
    def printer(now):
        T1, T2, P1, Tp = sens(now)
        return {"gcode_macro _COOL": st, "temperature_sensor cool_gas_in": {"temperature": T1},
                "temperature_sensor cool_gas_out": {"temperature": T2}, "temperature_sensor cool_vacuum": {"temperature": P1},
                st["piston"]: {"temperature": Tp}}
    execute(T_COOLDOWN.render(params=params, printer=printer(0), action_raise_error=raise_err), 0)
    now = 0; trace = []
    while tick_due[0] is not None and now < 12 * 3600:
        now = tick_due[0]; tick_due[0] = None
        out = T_TICK.render(printer=printer(now), action_raise_error=raise_err)
        execute(out, now)
        trace.append((now, st["stage"], fans.get("cool_pump", 0), heat.get(st["lamps"], None)))
    return log, trace

d = pickle.load(open(os.path.join(HERE, "..", "analysis", "results_v2", "B2_balanced.pkl"), "rb"))
t = d["t"]
def sens_sim(now, fault=None):
    i = min(len(t) - 1, int(np.searchsorted(t, now)))
    flow = d["slpm"][i] > 0
    T1 = d["T_gas_out"][i]
    T2 = 28.0 + (6.0 if flow else 0.0)
    P1 = -d["vac_kPa"][i]
    Tp = d["T_pist"][i]
    return T1, T2, P1, Tp

print("=== nominal BALANCED run driven by the simulation ===")
log, trace = run(sens_sim, {"PROFILE": "BALANCED", "START": "170"})
for ti, m in log: print(f"  {ti/3600:5.2f} h  {m[:150]}")
stages = [(tr[0], tr[1]) for i, tr in enumerate(trace) if i == 0 or tr[1] != trace[i-1][1]]
print("  stage changes:", [(round(a/3600, 2), b) for a, b in stages])

print("=== fault: cooler fan dead at 2.0 h (T2 climbs 1 C/min) ===")
def sens_f1(now):
    T1, T2, P1, Tp = sens_sim(now)
    if now > 2 * 3600: T2 = 34 + (now - 7200) / 60.0
    return T1, T2, P1, Tp
log, _ = run(sens_f1, {"PROFILE": "BALANCED"})
for ti, m in log[-3:]: print(f"  {ti/3600:5.2f} h  {m[:150]}")

print("=== fault: channel opens at 2.6 h (vacuum halves) ===")
def sens_f2(now):
    T1, T2, P1, Tp = sens_sim(now)
    if now > 2.6 * 3600: P1 = P1 * 0.45
    return T1, T2, P1, Tp
log, _ = run(sens_f2, {"PROFILE": "BALANCED"})
for ti, m in log[-3:]: print(f"  {ti/3600:5.2f} h  {m[:150]}")

print("=== fault: HEPA blinds at 1.5 h (vacuum -80 kPa) ===")
def sens_f3(now):
    T1, T2, P1, Tp = sens_sim(now)
    if now > 1.5 * 3600: P1 = -80.0
    return T1, T2, P1, Tp
log, _ = run(sens_f3, {"PROFILE": "BALANCED"})
for ti, m in log[-3:]: print(f"  {ti/3600:5.2f} h  {m[:150]}")

print("=== QUALITY and TPU profiles parse and run ===")
for pr, st0 in (("QUALITY", "170"), ("TPU", "105")):
    log, trace = run(sens_sim, {"PROFILE": pr, "START": st0})
    print(f"  {pr}: {len(trace)} ticks, first msg: {log[0][1][:110]}")
try:
    run(sens_sim, {"PROFILE": "NOPE"})
except Err as e:
    print("  bad profile correctly rejected:", e)
