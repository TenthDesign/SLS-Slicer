# Tenth Slicer: every setting in plain words

Dec 28, 2026 · @elisha Halperin

SLS makes parts by keeping nylon powder just below melting, then using a laser to melt one thin slice at a time. Every setting below controls one part of that.

## How one print works

1. The heaters warm the powder until it is almost ready to melt.
2. The roller spreads a thin layer of powder over the bed.
3. The laser draws one slice of every part, and those lines melt together.
4. The bed drops 0.1 mm, and steps 2 and 3 repeat hundreds of times.
5. Everything cools slowly, for hours. Then you dig the parts out of the loose powder.

The loose powder holds the parts up, so SLS needs no supports. That is why parts can be stacked on top of each other.

## Learn these five first

1. **Powder surface temperature.** Too cold and parts curl. Too hot and the whole bed goes solid.
2. **Laser heat.** This is fill power, fill speed and line spacing working together.
3. **Layer thickness.** Thin is smooth and slow. Thick is fast and rough.
4. **Gap between parts.** Too small and neighbours stick together.
5. **Cooling speed.** Too fast and good parts warp after the print is over.

**Laser heat = power ÷ (speed × line spacing).** With the starting numbers that is 8 ÷ (1800 × 0.2) = 0.022 joules on each square millimetre. More power means more heat. More speed or wider spacing means less heat.

## Every setting

The starting numbers are guesses to tune, not proven values for Tenth. Settings marked **new** are in the design preview but not in the installed app yet.

### Layers and fill

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Layer thickness | 0.10 mm | How thick each slice of powder is | Very long prints, and the roller may drag powder | Visible steps, and layers may not fuse |
| Fill line spacing | 0.20 mm | Gap between laser lines. The laser dot is about 0.3 mm, so lines overlap | Too much heat, slow layers | Gaps between lines, weak parts |
| Outlines | 2 | How many times the laser traces each edge | Rough edges | Slower, over-heated edges |
| Fill rotation | 67° | Turns the lines on every layer so no two layers pull the same way | At 0, parts are weaker in one direction and can curl | No real harm. 67 takes a long time to repeat |
| Laser path order | Nearest | The order the lines are drawn in. Nearest wastes the least time | Not a number | Not a number |
| Spot size offset (**new**) | 0.15 mm | Pulls outlines inwards by half the laser dot so parts don’t come out fat | Parts too big, holes too small | Parts too small, thin walls vanish |

### Laser

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Fill power | 8.0 W | Laser strength while filling. Yours gives 10 W at most | Powder doesn’t melt, parts crumble | Smoke, yellowing, swollen parts |
| Fill speed | 1800 mm/s | How fast the dot moves while filling | Too much heat | Too little heat |
| Outline power | 6.0 W | Laser strength on the edges | Fuzzy, weak edges | Loose powder sticks to edges |
| Outline speed | 1500 mm/s | Dot speed on the edges | Over-heated edges | Weak edges, rounded corners |
| Jump speed | 4000 mm/s | How fast the mirrors move with the laser off | Wasted time | Mirrors overshoot, lines start in the wrong place |
| Laser delays (**new**) | Measure it | Tiny waits so the mirrors catch up before the laser switches | Missing starts, stray tails | Burnt dots at line ends |

### Heat

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Powder surface (**new**) | 170 °C | Keeps the top layer just below melting, so the laser adds only the last push | Parts curl and the roller hits them | The bed turns into one hard block |
| Feed powder (**new**) | 140 °C | Pre-warms the powder waiting its turn | Cold powder shocks the part and it curls | Powder clumps and won’t spread |
| Build walls and piston (**new**) | 150 °C | Keeps finished layers warm | Parts warp inside the powder | Powder cakes hard and ages faster |
| Warm-up hold (**new**) | 30 min | Lets the heat even out before layer one | Middle is ready, corners aren’t | Only costs time |

### Powder and roller

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Feed amount (**new**) | 176% | Powder pushed up per layer, compared with what the layer needs | Bare patches at the far side | Wasted powder, full overflow drawer |
| Extra powder over melted areas (**new**) | 20% | Melted areas sink, so they need more powder next layer | Dips over big parts | More overflow |
| Roller speed (**new**) | 60 mm/s | How fast the roller crosses the bed | Slow layers that lose heat | Streaks, dragged parts |
| Wait after spreading (**new**) | 3 s | Lets fresh powder warm before the laser starts | Curling | Only costs time |
| Empty layers before (**new**) | 30 | Warm powder under the parts, like a mattress | First layers curl | Costs time and powder |
| Empty layers after (**new**) | 20 | A warm blanket on top | Top parts warp | Costs time and powder |

### Shrinkage

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Shrink fix, sideways (**new**) | 3.0% | Prints parts slightly bigger, because plastic shrinks as it cools | Parts come out small | Parts come out big |
| Shrink fix, height (**new**) | 3.0% | The same fix for height, which often shrinks differently | Parts come out short | Parts come out tall |

### Packing

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Gap between parts | 3.0 mm | Loose powder kept between parts and from the walls. Use 5 mm for thick parts | Neighbours fuse together | Fewer parts per print |
| Tip parts over | On | Lets the packer lay parts on any side. Turn it off if strength in one direction matters | Not a number | Not a number |
| Turn parts | On | Lets the quick layout spin parts by 90° | Not a number | Not a number |
| Model scale | 1.0× | Makes a model bigger or smaller. Use 25.4 if it was drawn in inches | Too small | Too big |

### Cooldown

| Setting | Start at | What it does | Too low | Too high |
| --- | --- | --- | --- | --- |
| Cooling speed (**new**) | 0.5 °C/min | How slowly the bed cools after the last layer | Only costs time | Parts warp in the powder |
| Safe to open at (**new**) | 50 °C | The app says “wait” until the powder is this cool | Only costs time | Warped parts, burnt fingers |

## What each button does

These are all in the installed app today.

| Button | What it does |
| --- | --- |
| Add models | Brings in a 3D file. If it holds several loose pieces, the app finds each one |
| Tick boxes | Choose which pieces **Pack ticked** may move |
| Pack all | Tries many layouts for about 20 seconds and keeps the lowest one |
| Pack ticked | Packs only the ticked pieces, around the ones that stay put |
| Arrange | Packs every part again |
| Slice | Cuts the build into layers and draws the laser lines for each one |
| Layer slider | Moves up and down through the layers so you can check them |
| Export laser paths | Saves the laser lines as a .cli file, a common format for laser printers |
| Export preview | Saves a web page of the layers that you can open anywhere |
| Save project | Keeps your parts, layout and settings together |
| Undo and Redo | Step back or forward through your changes |

## How to tune it

Change one setting at a time, and write down what happened.

1. **Find the surface temperature.** Spread layers with no laser. Go up slowly until the powder starts to cake, then come back down a few degrees.
2. **Find the laser heat.** Print small squares at different powers. Pick the one that is strong but not swollen or yellow.
3. **Find the shrink fix.** Print a 50 mm bar and measure it when cold. If it measures 48.5 mm, it shrank 3%.
4. **Find the smallest gap.** Print the gap test and see which slots brush out clean.

## Where the starting numbers come from

- **Laser heat, surface temperature, 30 empty layers and cooling speed** start close to [one maker’s first PA12 test](https://hackaday.io/project/184506/log/205108-first-real-test-search-for-pa12-print-profile-parameters). That test used 0.022 J/mm², a 171 °C surface and 0.5 to 1 °C per minute of cooling. Its parts were still weak between layers at 0.15 mm layers.
- **Gap between parts** follows the [Formlabs design guide](https://formlabs.com/white-papers/fuse-series-sls-design-guide/): 5 mm in general, 3 mm for its white nylon, and never under 1 mm.
- **Feed amount** comes from Tenth’s own design: 176%.
- **Everything else** is a reasoned guess until Tenth prints.

One thing to check before buying powder: your laser is blue (450 nm), and white nylon probably absorbs very little blue light. Expect to need grey or black powder. This has not been tested.
