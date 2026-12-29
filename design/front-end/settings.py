# (name, starting value, unit, basic, in app now, what it does, if too low, if too high)
G={}
G["Layers and fill"]=[
("Layer thickness","0.10","mm",1,1,"How thick each slice of powder is.","Very long prints, and the roller may drag the powder.","Visible steps, and layers may not fuse together."),
("Fill line spacing","0.20","mm",1,1,"The gap between laser lines when it colours in a part. Your laser spot is about 0.3 mm, so the lines overlap.","Too much heat and slow layers.","Gaps between lines, so weak parts."),
("Outlines","2","",0,1,"How many times the laser traces the edge of a part. The app counts these as one outer and one inner line.","Rough edges.","Slower layers and over-heated edges."),
("Fill rotation","67","°",0,1,"Turns the fill lines on every layer so no two layers pull the same way.","At 0, parts are weaker in one direction and can curl.","67 is a common choice because the pattern takes long to repeat."),
("Laser path order","Nearest","",0,1,"The order the lines are drawn in. Nearest wastes the least time moving with the laser off.","",""),
("Spot size offset","0.15","mm",0,0,"Pulls the outline inwards by half the laser spot, so parts don't come out fat.","Parts too big and holes too small.","Parts too small and thin walls vanish."),
]
G["Laser"]=[
("Fill power","8.0","W",1,1,"How strong the laser is while filling. Your laser gives 10 W at most.","Powder doesn't melt, so parts crumble.","Smoke, yellowing and swollen parts."),
("Fill speed","1800","mm/s",1,1,"How fast the dot moves while filling. Slower means more heat.","Too much heat.","Too little heat."),
("Outline power","6.0","W",0,1,"Laser strength on the edges.","Fuzzy, weak edges.","Loose powder sticks to the edges."),
("Outline speed","1500","mm/s",0,1,"Dot speed on the edges.","Over-heated edges.","Weak edges and rounded corners."),
("Jump speed","4000","mm/s",0,1,"How fast the mirrors move while the laser is off.","Wasted time.","The mirrors overshoot and lines start in the wrong place."),
("Laser delays","Measure","µs",0,0,"Tiny waits that let the mirrors catch up before the laser turns on or off.","Missing starts and stray tails on lines.","Burnt dots at the ends of lines."),
]
G["Heat"]=[
("Powder surface","170","°C",1,0,"Keeps the top layer just below melting, so the laser only adds the last push. This is the most important number in SLS.","Parts curl up and the roller hits them.","The whole bed turns into one hard block."),
("Feed powder","140","°C",0,0,"Pre-warms the powder waiting in the feed bin.","Cold powder shocks the part and it curls.","Powder clumps and won't spread."),
("Build walls and piston","150","°C",0,0,"Keeps finished layers warm so they don't shrink early.","Parts warp inside the cake.","The cake gets hard and used powder ages faster."),
("Warm-up hold","30","min",0,0,"Waits for the heat to even out before the first layer.","The middle is ready but the corners aren't.","Only costs time."),
]
G["Powder and roller"]=[
("Feed amount","176","%",1,0,"How much powder is pushed up for each layer, compared with what the layer needs. Your design uses 176%.","Bare patches at the far side.","Wasted powder and a full overflow drawer."),
("Extra powder over melted areas","20","%",0,0,"Melted areas sink a little, so the next layer needs more powder there.","Dips and bare spots over big parts.","More overflow."),
("Roller speed","60","mm/s",0,0,"How fast the roller crosses the bed.","Slow layers that lose heat.","Streaks, and parts can be dragged."),
("Wait after spreading","3","s",0,0,"Lets the fresh powder warm up before the laser starts.","Curling, because the powder is still cold.","Only costs time."),
("Empty layers before","30","layers",1,0,"Plain warm powder under the parts, like a mattress.","The first layers curl.","Only costs time and powder."),
("Empty layers after","20","layers",0,0,"A warm blanket on top, so the last parts cool slowly.","The top parts warp.","Only costs time and powder."),
]
G["Shrinkage"]=[
("Shrink fix, sideways","3.0","%",1,0,"Plastic shrinks as it cools, so the app prints parts slightly bigger.","Parts come out small.","Parts come out big."),
("Shrink fix, height","3.0","%",0,0,"The same fix for height, which often shrinks by a different amount.","Parts come out short.","Parts come out tall."),
]
G["Packing"]=[
("Gap between parts","3.0","mm",1,1,"Loose powder kept between parts and from the walls. Start at 3 mm, or 5 mm for thick, chunky parts. Don't go under 1 mm until a gap test proves it.","Heat spreads across the gap and parts fuse together.","Fewer parts per print."),
("Tip parts over","On","",1,1,"Lets the packer lay parts on any side to fit more in. Turn it off when a part must be strong in one direction.","",""),
("Turn parts","On","",0,1,"Lets the quick layout spin parts flat on the bed by 90 degrees.","",""),
("Model scale","1.0","×",0,1,"Makes a model bigger or smaller. Use 25.4 if it was drawn in inches.","",""),
]
G["Cooldown"]=[
("Cooling speed","0.5","°C/min",1,0,"How slowly the bed cools after the last layer.","Only costs time.","Parts warp inside the cake."),
("Safe to open at","50","°C",0,0,"The app keeps saying \"wait\" until the cake is this cool.","Only costs time.","Warped parts and burnt fingers."),
]
