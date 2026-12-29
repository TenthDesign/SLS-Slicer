#!/usr/bin/env python3
"""cool_logger.py - log the cooling module to CSV through Moonraker (run on the Pi during every test).
usage:  python3 cool_logger.py run_B_2026-12-01.csv   [--host http://localhost:7125] [--every 10]
Columns: unix time, stage, pump, T1 gas-in, T2 gas-out, P1 vacuum kPa, cake probes T3/T4, piston T0, lamp/wall targets.
Stop with Ctrl-C."""
import sys, time, json, csv, argparse, urllib.request, urllib.parse

ap = argparse.ArgumentParser()
ap.add_argument("out")
ap.add_argument("--host", default="http://localhost:7125")
ap.add_argument("--every", type=float, default=10.0)
ap.add_argument("--piston", default="temperature_sensor build_piston", help="rev2 piston thermistor object")
ap.add_argument("--lamps", default="heater_generic hood_lamps")
ap.add_argument("--walls", default="heater_generic build_walls")
a = ap.parse_args()

objs = {
    "gcode_macro _COOL": ["stage", "pump", "t"],
    "temperature_sensor cool_gas_in": ["temperature"],
    "temperature_sensor cool_gas_out": ["temperature"],
    "temperature_sensor cool_vacuum": ["temperature"],
    "temperature_sensor cake_probe_centre": ["temperature"],
    "temperature_sensor cake_probe_wall": ["temperature"],
    a.piston: ["temperature"],
    a.lamps: ["temperature", "target"],
    a.walls: ["temperature", "target"],
}
q = "&".join(urllib.parse.quote(k) + "=" + ",".join(v) for k, v in objs.items())
url = f"{a.host}/printer/objects/query?{q}"
cols = ["unix", "stage", "pump", "t_stage_s", "T1_gas_in", "T2_gas_out", "P1_kPa", "T3_centre", "T4_wall", "T0_piston",
        "lamp_T", "lamp_target", "wall_T", "wall_target"]
with open(a.out, "w", newline="") as fh:
    w = csv.writer(fh); w.writerow(cols)
    while True:
        try:
            st = json.load(urllib.request.urlopen(url, timeout=5))["result"]["status"]
            g = lambda o, k: st.get(o, {}).get(k)
            row = [round(time.time(), 1), g("gcode_macro _COOL", "stage"), g("gcode_macro _COOL", "pump"),
                   g("gcode_macro _COOL", "t"), g("temperature_sensor cool_gas_in", "temperature"),
                   g("temperature_sensor cool_gas_out", "temperature"), g("temperature_sensor cool_vacuum", "temperature"),
                   g("temperature_sensor cake_probe_centre", "temperature"), g("temperature_sensor cake_probe_wall", "temperature"),
                   g(a.piston, "temperature"), g(a.lamps, "temperature"), g(a.lamps, "target"),
                   g(a.walls, "temperature"), g(a.walls, "target")]
            w.writerow(row); fh.flush()
            print(" ".join(str(x) for x in row))
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("query failed:", e)
        time.sleep(a.every)
