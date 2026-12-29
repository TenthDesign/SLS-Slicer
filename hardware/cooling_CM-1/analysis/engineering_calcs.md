# CM-1 engineering calculations

All numbers are produced by `analysis/engineering_calcs.py`. Inputs are cited in the report; **the powder permeability k is the one unmeasured input** (Kozeny-Carman central estimate 5e-12 m2, range 1.7e-12 to 1.5e-11), so every flow result is given for that range.

## 1. Pump operating points (cake at 60 C, 5 % plenum leak, full speed)

| Cake height | Permeability | Pump | Plenum vacuum (kPa) | Cake flow (std L/min) | Full-cake air change |
|---|---|---|---|---|---|
| 30 mm | low k 1.7e-12 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 17.1 | 13.0 | 1.3 s per bed volume |
| 30 mm | central k 5e-12 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 7.6 | 17.7 | 0.9 s per bed volume |
| 30 mm | high k 1.5e-11 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 3.0 | 20.2 | 0.8 s per bed volume |
| 60 mm | low k 1.7e-12 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 23.0 | 10.5 | 3.1 s per bed volume |
| 60 mm | central k 5e-12 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 11.2 | 15.8 | 2.1 s per bed volume |
| 60 mm | high k 1.5e-11 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 4.6 | 19.4 | 1.7 s per bed volume |
| 115 mm | low k 1.7e-12 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 30.3 | 7.8 | 8.0 s per bed volume |
| 115 mm | low k 1.7e-12 | VN-C4 (Amazon listing claim 40 L/min) | 35.6 | 8.9 | 7.0 s per bed volume |
| 115 mm | low k 1.7e-12 | VN-C1 class 10 W (15 L/min, -80 kPa) | 22.2 | 6.0 | 10.4 s per bed volume |
| 115 mm | central k 5e-12 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 16.4 | 13.3 | 4.7 s per bed volume |
| 115 mm | central k 5e-12 | VN-C4 (Amazon listing claim 40 L/min) | 20.8 | 16.6 | 3.8 s per bed volume |
| 115 mm | central k 5e-12 | VN-C1 class 10 W (15 L/min, -80 kPa) | 11.0 | 9.2 | 6.8 s per bed volume |
| 115 mm | high k 1.5e-11 | VN-C4 24 V (maker rating 26 L/min, -88 kPa) | 7.1 | 17.9 | 3.5 s per bed volume |
| 115 mm | high k 1.5e-11 | VN-C4 (Amazon listing claim 40 L/min) | 9.6 | 24.0 | 2.6 s per bed volume |
| 115 mm | high k 1.5e-11 | VN-C1 class 10 W (15 L/min, -80 kPa) | 4.5 | 11.5 | 5.4 s per bed volume |

## 2. Pressure budget at the nominal point

115 mm cake, k = 5e-12 m2, gas 60 C, VN-C4 at full speed: **13.3 std L/min**, plenum vacuum **16.4 kPa**, pump inlet vacuum 18.0 kPa.

| Element | Pressure drop (Pa) | Share |
|---|---|---|
| powder cake (115 mm) | 16,243 | 90.2 % |
| felt filter | 126 | 0.7 % |
| piston holes | 0 | 0.0 % |
| bulkhead + elbow (1/4 NPT) | 53 | 0.3 % |
| silicone hose in cartridge 3/8 ID | 20 | 0.1 % |
| barbs x2 (3/8) | 94 | 0.5 % |
| hose to cooling unit 3/8 ID | 52 | 0.3 % |
| copper coil 3/8 OD (7.9 ID, 2.4 m, x1.3 Dean) | 215 | 1.2 % |
| vinyl + tee + barbs | 40 | 0.2 % |
| HEPA filter | 1,159 | 6.4 % |

## 3. Thermal front and air needed

- At 8.0 std L/min the superficial velocity is 14.7 mm/s and the cooling front moves 1.16 mm/min, so it crosses a 115 mm cake in 99 min.
- At 13.6 std L/min the superficial velocity is 25.0 mm/s and the cooling front moves 1.98 mm/min, so it crosses a 115 mm cake in 58 min.
- Heat-capacity ratio (powder at 90 C : air) = 757, so one full cooling sweep needs ~790 std L of air (+20-50 % for walls, piston and the smeared front).
- Gas-to-particle equilibrium: particle time constant rho c d^2/(6 k Nu) ~ 0.016 s, so gas and powder share one temperature (the model's assumption).

## 4. CM-202 coil cooler

HEPA pressure drop is an ASSUMED 2 kPa at 30 L/min (no datasheet value found for the BF400); measure it in step 0.

Fan side: 92 mm fan at ~50 % of its 55 CFM free flow through the duct -> 2.2 m/s across the tubes, Churchill-Bernstein h_out = 52 W/m2K. Fan OFF (natural convection + radiation) h_out ~ 13 W/m2K.

| Gas flow (std L/min) | Gas in (C) | Re inside | Gas out, fan ON (C) | Gas out, fan OFF (C) |
|---|---|---|---|---|
| 5 | 130 | 776 | 28.0 | 28.7 |
| 5 | 170 | 746 | 28.0 | 28.9 |
| 10 | 130 | 1,553 | 29.8 | 36.6 |
| 10 | 170 | 1,491 | 30.1 | 39.3 |
| 15 | 130 | 2,329 | 34.3 | 47.1 |
| 15 | 170 | 2,237 | 36.6 | 54.3 |
| 20 | 130 | 3,105 | 31.9 | 48.4 |
| 20 | 170 | 2,982 | 33.8 | 56.9 |

## 5. Removing the ceramic blanket from the piston

- Still air, heated from above (stable, no convection): conduction 3.4 W/m2K + radiation from bare 6061 (e ~0.09) to G10 (e ~0.9) 1.3 W/m2K = **4.7 W/m2K**.
- Ceramic blanket 9.5 mm at k ~0.06 W/mK: **6.3 W/m2K**. The air gap insulates as well or better, so removing the blanket costs nothing thermally and removes a fibre source from the gas path.
- Over the 88.9 mm plate at 70 K difference this is 2.6 W vs 3.5 W.

## 6. Felt and mesh over the 3.2 mm holes

- Worst case pressure across the filter layer is the full plenum vacuum if the cake were impermeable (40 kPa): 0.32 N per 3.2 mm hole. The 120-mesh SS cloth (opening ~0.12 mm) carries it as a membrane; the felt only spans the 0.12 mm mesh openings, so felt stress is negligible.
- In normal running the felt sees only its own ~126 Pa (section 2).

## 7. Leaks and wall bypass

- A free slot down the full wall height carries as much air as the whole cake at w = 0.11 mm (laminar slot flow, cake flow 13.3 L/min at 16.4 kPa). This is why the felt wraps the plate edge and the wiper is an interference fit: there is no free slot at the piston.
- Plenum leaks (column wipers, wire pass-through, bulkhead) only load the pump. With a 30 % leak the simulated 115 mm cool-down slows by only ~6 min (simulation case B2_leak30). Target < 10 % in the step-0 seal test.

## 8. Piston moves with the pump off (venting)

- one 0.1 mm layer: 0.9 cm3 of plenum air displaced in 2 s. If it had to escape UP through the powder the superficial velocity would be 0.05 mm/s (PA12 starts to fluidise near ~1 mm/s).
- UNLOAD BUILD 14 mm drop: 127.0 cm3 of plenum air displaced in 10 s. If it had to escape UP through the powder the superficial velocity would be 1.40 mm/s (PA12 starts to fluidise near ~1 mm/s).
- Layer moves (0.9 cm3) are harmless. For the big UNLOAD drop, the firmware runs the pump at 15 % during the move so plenum air is pulled out through the line and never pushed up through the cake, and the move is slowed to >= 30 s (0.47 mm/s). V2 (bleed needle valve) is normally closed; it is a manual vacuum limiter and leak-test valve.

## 9. Natural draught with the pump off

- Hot-column buoyancy is only 0.43 Pa, driving ~0.38 mL/min through the cake: negligible heat transport, so no valve is needed to stop flow during printing.

## 10. Electrical

- Pump ~42 W -> 1.75 A at 24 V; fan 0.14 A; total 1.89 A on a 5 A fuse (a brushed pump's start-up surge of 2-3x running current lasts milliseconds and is covered by a standard 5 A blade fuse; the firmware soft-starts the pump anyway).
- D4184 MOSFET (Rds(on) ~12 mOhm at 4.5 V gate from the 5 V Nano): 37 mW at full current, no heatsink.
- The cool-down happens after the laser and motors are idle, so the 24 V PSU budget is not shared with motion.

## 11. Combustible dust check

- PA12 lower explosive limit ~15 g/m3 (Kuracina 2021). The whole gas path (hose + coil + filter housing) is ~355 cm3, so 5.3 mg of DISPERSED powder would reach the LEL inside it.
- The design rule is therefore zero powder past the felt, with the HEPA as the witness: it is weighed before and after every run, and any gain above 0.1 g stops testing. The pump motor sits outside the gas path, the gas never exceeds ~170 C (dust-cloud ignition ~450 C), and everything metal is bonded to earth.
