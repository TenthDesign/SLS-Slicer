# stage, time, name, what you do, passes when, saved
T=[
("Safety","5 min","Safety switches","Open the laser door and press the red button while the app watches. Unplug the laser board's cable.","Each one turns the laser off.","The date each test passed"),
("Mechanics","10 min","Home the beds","With the bins empty, the app homes each bed downwards ten times. After each, raise it and check the piston against a straightedge with feeler gauges.","The same feeler blade fits every time.","The home position and motor step"),
("Mechanics","10 min","Bed travel","Each bed moves 20 mm. Measure the move with calipers.","20 mm reads within 0.05 mm.","A screw length correction"),
("Mechanics","20 min","Roller level","The roller parks over each bed. Slide a feeler gauge under both ends and shim the arm slots until they match.","Both ends differ by less than 0.05 mm.","The roller gap"),
("Powder","20 min","Spreading","Spread cold layers. Change the feed amount and roller speed until the bed is smooth and full.","Ten layers in a row with no bare patch or streak.","Feed amount and roller speed"),
("Heat","1 h","Heaters","Klipper tunes each heater by itself, one at a time.","Each holds its target within 2 °C.","The heater control numbers"),
("Heat","30 min","Surface sensor","Compare the infrared reading with a second thermometer in the powder at several temperatures.","They agree within 2 °C after correction.","The sensor correction"),
("Laser","20 min","Laser focus","Burn short lines on card at different heights and pick the thinnest.","The line is about 0.3 mm wide.","The focus height"),
("Laser","30 min","Size and shape","Burn a 90 mm square and a grid of dots on card, then type in what you measure.","The square is within 0.1 mm and the sides are straight.","The mirror correction map"),
("Laser","20 min","Laser delays","Burn corner and line-end patterns and pick the cleanest one.","No burnt dots, gaps or tails.","The mirror delays"),
("Powder","1 h","Surface temperature","Spread warm layers with no laser. Raise the heat until the powder starts to cake, then back off.","Thirty layers stay loose and flat.","The powder surface temperature"),
("Material","2 h","Laser heat squares","Print small squares, each with a different power and speed. Bend them when cool.","One is solid, sharp and not yellow.","Fill power and speed"),
("Material","3 h","Strength bars","Print bars lying flat and standing up, then break them.","The standing bar doesn't snap along its layers.","Layer thickness and outline settings"),
("Size","3 h","Shrink fix","Print a 50 mm cross with a height post. Measure it when fully cool.","All three sizes are within 0.2 mm.","Sideways and height shrink fixes"),
("Size","3 h","Smallest gap","Print the gap test and brush out each slot.","The smallest clean slot, plus 1 mm, becomes your gap.","The gap between parts")]
TUNE=[dict(stage=a,time=b,n=c,**{'do':d,'pass':e,'save':f}) for a,b,c,d,e,f in T]
