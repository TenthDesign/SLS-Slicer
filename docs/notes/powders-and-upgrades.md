# Tenth: powders and upgrades

Tenth as designed can realistically run dark PA12, its filled versions, TPU and other soft elastomers, and probably polypropylene and PCL. Two things set the limit: the 450 nm blue laser needs dark powder, and the hot zone tops out around 180 °C (the wall thermal cutoffs). None of this has been printed on Tenth yet.

## Powders

Temperatures are typical rounded values for the powder bed. Check each supplier’s datasheet before heating anything.

| Powder | Bed temperature | What it’s good for | On Tenth |
| --- | --- | --- | --- |
| PA12, black | about 170 °C | General strong parts, the easiest start | **Yes, start here** |
| PA12 filled with glass, mineral or carbon | about 170 °C | Stiffness. Harder on the roller and seals | Yes, after plain PA12 |
| TPU, dark | about 80 to 120 °C | Flexible parts | Yes. It spreads worse than PA12 |
| TPE / PEBA, dark | about 100 to 150 °C | Springy parts | Likely, needs tuning |
| Polypropylene, dark | about 120 to 140 °C | Chemical resistance, living hinges | Likely, warps more easily |
| PCL, dark | about 45 to 55 °C | Low-temperature testing and teaching | Likely, parts soften in hot water |
| PA11, black | about 185 °C | Tougher than PA12 | Borderline: surface close to the limits, and prefers nitrogen. Prove PA12 first |
| PA6 | about 200 °C or more | Heat-resistant engineering parts | No, too hot and takes on moisture |
| PBT | about 200 °C | Electrical parts | No, too hot |
| PPS, PEKK, PEEK | about 270 to 340 °C | Aerospace and medical | No, a different class of machine |
| White or natural powders | any | Dyeable parts | No: they absorb very little blue light |

Blending in a little carbon black can make a pale powder absorb blue light. A [2026 review](https://www.mdpi.com/2073-4360/18/5/622) reports 0.4% cutting a TPU powder’s reflectivity from about 80% to 14%, and warns that too much weakens the bond between grains. Mixing powders raises dust hazards, so buy ready-made black powder first.

## Changes for a faster machine

| Change | What it does | Effort |
| --- | --- | --- |
| Second set of powder cartridges | Start the next print while the last one cools outside the machine. The design already uses cartridges | Low to medium |
| Thicker layers, 0.15 mm instead of 0.1 mm | A third fewer layers. Rougher surfaces, and the laser settings need retuning | Low |
| Air cooling through the powder | Shortens the wait after a print. Untested, and hot powder in air needs care | Medium |
| Automatic preheat and cooldown profiles | No waiting by hand, and repeatable results | Low |
| Tuned scan paths | Less laser-off travel on each layer | Medium |
| Stronger laser | Faster scanning. Needs a new safety review | Medium |

## Changes for more materials

| Change | What it opens up | Effort |
| --- | --- | --- |
| Surface temperature sensor controlling the lamps | More even heat, which every new powder depends on | Medium |
| Separate cartridge for each material | Switching powders without mixing them | Low to medium |
| Nitrogen feed and a sealed chamber | PA11, less yellowing and more reusable powder. Adds a suffocation hazard in a small room | Medium to high |
| Hot zone rated above 200 °C | PA11 with margin. Means new cutoffs, seals, insulation and heaters | High |
| CO2 laser | White and natural powders. Needs a new window, lenses and mirrors, since glass blocks it | High, close to a new optics design |

## What I’d do first

1. Get black PA12 printing well. Every other powder is tuned from there.
2. Add the second cartridge set, the cheapest real gain in throughput.
3. Try TPU next, to show the platform does more than one material.
4. Leave higher temperatures and a CO2 laser for a later version that others can help design.

Effort ratings are my judgement. Nylon figures and the laser choice follow your [system design](https://claude.ai/artifact/16DYGYrkCVUZT1s86LcX6S).
