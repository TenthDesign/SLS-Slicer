"""Klipper's half of a job: motion.gcode, and the printer.cfg that gives its commands a meaning.

motion.gcode only calls the SLS_ commands below, so it is the same for every
board. Pins, currents and speeds are in printer.cfg.

In printer.cfg the build bed is Klipper's X axis, the roller Y and the feed bed
Z. That way Klipper itself refuses to move anything that isn't homed or is out
of range, and homes each side of the roller to its own sensor.
"""

from __future__ import annotations
import math

from .boards import BOARDS
from .profile import MachineProfile

SOAK_SLICE = 10  # s; a soak is many short waits, so it can be cancelled


def motion_gcode(job, machine: MachineProfile) -> str:
    p, last = machine.process, job.recoats[-1]
    out = [
        f"; {job.name}: motors, roller and heat. Job {job.id}, made by Tenth Slicer",
        f"; {len(job.recoats)} powder layers, {len(job.scans)} scanned. "
        f"Laser {'ON' if job.laser_on else 'OFF (zero power)'}",
        f"SLS_START JOB={job.id} DEPTH={last.build_down:.4f} RISE={last.feed_up:.4f} LASER={int(job.laser_on)}",
    ]
    if p.piston_temp or p.wall_temp or p.lamp_temp:
        out.append(f"SLS_PREHEAT PISTON={p.piston_temp:g} WALLS={p.wall_temp:g} LAMPS={p.lamp_temp:g}")
        out += _wait(p.soak_minutes * 60)
    for r in job.recoats:
        out.append(f"SLS_LAYER N={r.number} BUILD={r.build_down:.4f} FEED={r.feed_up:.4f}")
        if r.scan is not None and machine.laser.handshake:
            out += _wait(p.spread_wait)  # fresh powder warms before the laser starts
            out.append(f"SLS_LASER N={r.scan.number} TIMEOUT={round(r.scan.seconds * 2 + 30)}")
    out += cooldown(p)
    out.append("SLS_FINISH")
    return "\n".join(out) + "\n"


def cooldown(p) -> list[str]:
    """Step every heated target down 1 C at a time, at `cool_rate` C a minute, to `open_temp`.

    A lower target only stops a heater pushing; it can't cool faster than the powder does on its own.
    So this caps the cooling speed, which is what keeps parts from warping. Plain lines, not one
    macro, so the job can still be paused or cancelled at any point.
    """
    targets = {"PISTON": p.piston_temp, "WALLS": p.wall_temp, "LAMPS": p.lamp_temp}
    top = max(targets.values())
    if p.cool_rate <= 0 or top <= p.open_temp:
        return []
    out = [f"; cooldown: {p.cool_rate:g} C a minute down to {p.open_temp:g} C"]
    for k in range(1, math.ceil(top - p.open_temp - 1e-9) + 1):
        now = {g: (max(t - k, p.open_temp) if t > p.open_temp else t) for g, t in targets.items()}
        out.append("SLS_COOL " + " ".join(f"{g}={round(t, 1):g}" for g, t in now.items()))
        out += _wait(60 * min(1.0, top - p.open_temp - (k - 1)) / p.cool_rate)
    return out


def _wait(seconds: float) -> list[str]:
    """G4 waits of at most SOAK_SLICE seconds each, so a long wait can still be cancelled."""
    ms = round(seconds * 1000)
    whole, rest = divmod(ms, SOAK_SLICE * 1000)
    return [f"G4 P{SOAK_SLICE * 1000}"] * whole + ([f"G4 P{rest}"] if rest else [])


def printer_cfg(machine: MachineProfile) -> str:
    machine.validate()
    b, r = BOARDS[machine.board], machine.recoater
    sections = [
        f"""# Klipper settings for {_line(machine.name)}, made by Tenth Slicer.
# Pins: {b.name}, from Klipper's {b.source}
# Firmware: {b.firmware}
{f"# WARNING: {b.warning}" if b.warning else "#"}
#
# Not run on a real printer yet. Before the first move: check every sensor with
# QUERY_ENDSTOPS and every motor's direction with STEPPER_BUZZ (TUNING.md stage 1).
# If a motor turns the wrong way, set its "invert" in machine.json and export again.

[mcu]
serial: /dev/serial/by-id/CHANGE-ME  # run: ls /dev/serial/by-id/

[printer]
kinematics: cartesian  # X = build bed, Y = roller, Z = feed bed
max_velocity: {max(machine.build.speed, machine.feed.speed, r.sweep_speed, r.return_speed):g}
max_accel: {r.accel:g}
max_z_velocity: {machine.feed.speed:g}
max_z_accel: {machine.feed.accel:g}

[virtual_sdcard]
path: ~/printer_data/gcodes

[pause_resume]
recover_velocity: {min(machine.build.speed, machine.feed.speed):g}  # mm/s; RESUME's move back runs on the beds

[respond]

[idle_timeout]
timeout: 7200  # s with nothing happening before the heaters and motors go off
""",
        _bed("x", "Build bed: down for each layer", machine.build, b, 0),
        _bed("z", "Feed bed: up for each layer", machine.feed, b, 1),
        _roller(r, b),
        _heat(machine, b),
        _switches(machine, b),
        _macros(machine),
    ]
    return "\n".join(s.strip("\n") + "\n" for s in sections)


def _line(text: str) -> str:
    return " ".join(str(text).split())


def _motor(name: str, m, invert: bool, steps: int, microsteps: int, turn: float) -> str:
    return f"""[{name}]
step_pin: {m.step}
dir_pin: {"!" if invert else ""}{m.dir}
enable_pin: {m.enable}
full_steps_per_rotation: {steps}
microsteps: {microsteps}
rotation_distance: {turn:g}
"""


def _driver(name: str, m, current: float) -> str:
    """spreadCycle (no stealthchop_threshold), no made-up steps between the real ones, and no
    lower current at rest: all three let a motor sit away from where it was told to be."""
    return f"""
[tmc2209 {name}]
uart_pin: {m.uart}
interpolate: False
run_current: {current:g}
"""


def _bed(axis: str, title: str, bed, b, i: int) -> str:
    # ^ = pull-up. The sensor pulls the pin low while its slot is clear, so a cut wire reads as home and stops the job.
    return (
        f"# {title}. One full motor step = {bed.full_step:g} mm\n"
        + _motor(f"stepper_{axis}", b.motors[i], bed.invert, bed.steps, bed.microsteps, bed.lead)
        + f"""endstop_pin: ^{b.inputs[i]}
position_endstop: 0
position_min: 0
position_max: {bed.travel:g}
homing_speed: {bed.speed:g}
homing_retract_dist: 1
second_homing_speed: 0.5
"""
        + _driver(f"stepper_{axis}", b.motors[i], bed.current)
    )


def _roller(r, b) -> str:
    out = "# Roller. Each side stops at its own sensor, which squares it\n"
    for k in range(r.motors):
        name = "stepper_y" + ("1" if k else "")
        out += _motor(name, b.motors[2 + k], r.invert[k], r.steps, r.microsteps, r.mm_per_turn)
        out += f"endstop_pin: ^{b.inputs[2 + k]}\n"
        if k == 0:
            out += f"""position_endstop: 0
position_min: 0
position_max: {r.travel:g}
homing_speed: 20
homing_retract_dist: 5
second_homing_speed: 3
"""
        out += _driver(name, b.motors[2 + k], r.current) + "\n"
    return out


def _heat(machine: MachineProfile, b) -> str:
    out, ids, names = [], iter("PQRSTUVW"), []
    for h in machine.heaters:
        if h.sensor is None:
            out.append(
                f"""# {h.name}: no temperature sensor yet, so this output is held off
[output_pin {h.name}]
pin: {b.heaters[h.output]}  # {h.output}
value: 0
shutdown_value: 0
"""
            )
            continue
        names.append(h.name)
        out.append(
            f"""[heater_generic {h.name}]
gcode_id: {next(ids)}
heater_pin: {b.heaters[h.output]}  # {h.output}
sensor_type: {h.sensor_type}
sensor_pin: {b.temps[h.sensor]}  # {h.sensor}
control: watermark  # plain on/off. PID_CALIBRATE replaces it in TUNING.md stage 3
min_temp: 0
max_temp: {h.max_temp:g}

[verify_heater {h.name}]
check_gain_time: 120  # s to warm 2 C, or everything stops
"""
        )
    if machine.chamber_sensor:
        out.append(
            f"""[temperature_sensor chamber]
sensor_type: Generic 3950
sensor_pin: {b.temps[machine.chamber_sensor]}  # {machine.chamber_sensor}
min_temp: 0
max_temp: 150
"""
        )
    # always set: left out, Klipper looks for a heater called "extruder" and won't start
    out.append(f"[controller_fan electronics]\npin: {b.fans[0]}\nheater: {', '.join(names)}\n")
    return "\n".join(out)


def _switches(machine: MachineProfile, b) -> str:
    out = []
    for i, (bin_, axis) in enumerate((("build", "x"), ("feed", "z"))):
        off = "".join(
            f"  SET_HEATER_TEMPERATURE HEATER={h.name} TARGET=0\n"
            for h in machine.heaters
            if h.bin == bin_ and h.sensor is not None
        )
        out.append(
            f"""# {bin_} bin lever: pressed (joined to ground) while the bin is up and its pins touch
[gcode_button {bin_}_bin_up]
pin: ^!{b.inputs[4 + i]}
press_gcode:
  RESPOND MSG="{bin_} bin is up"
release_gcode:
  _SLS_STOP MSG="{bin_} bin was let down"
{off}  SET_STEPPER_ENABLE STEPPER=stepper_{axis} ENABLE=0
"""
        )
    out.append(
        f"""# lower door: pressed (joined to ground) while shut
[gcode_button lower_door]
pin: ^!{b.inputs[6]}
press_gcode:
  RESPOND MSG="Lower door shut"
release_gcode:
  _SLS_STOP MSG="Lower door open"
"""
    )
    if machine.laser.handshake:
        out.append(
            f"""# Laser controller, 3.3 V both ways, grounds joined.
# laser_start high = "scan the next layer, and the laser is allowed". It goes low if a door
# opens, a job stops or Klipper fails: the controller must cut the laser at once, remember
# where it was, and carry on from there if laser_start comes back.
[output_pin laser_start]
pin: {b.gpio[0]}
value: 0
shutdown_value: 0

# laser_done: goes high when the layer is finished, low again after laser_start drops
[gcode_button laser_done]
pin: ~{b.gpio[1]}  # ~ = pull-down, so an unplugged controller never reads as done
debounce_delay: 0.005
press_gcode:
  _SLS_LASER_DONE

[delayed_gcode laser_timeout]
gcode:
  _SLS_STOP MSG="The laser controller took too long"
"""
        )
    return "\n".join(out)


def _macros(machine: MachineProfile) -> str:
    p, r, laser = machine.process, machine.recoater, machine.laser.handshake
    heated = [h for h in machine.heaters if h.sensor is not None]
    drop = "  SET_PIN PIN=laser_start VALUE=0\n  UPDATE_DELAYED_GCODE ID=laser_timeout DURATION=0\n" if laser else ""
    sets = "".join(
        f"  SET_HEATER_TEMPERATURE HEATER={h.name} TARGET={{params.{h.group.upper()}|default(0)|float}}\n"
        for h in heated
    )
    cool_sets = sets or '  RESPOND MSG="No heaters to step down"\n'
    waits = "".join(
        f"  {{% if params.{h.group.upper()}|default(0)|float > 0 %}}\n"
        f'  TEMPERATURE_WAIT SENSOR="heater_generic {h.name}" MINIMUM={{params.{h.group.upper()}|float - 2}}\n'
        "  {% endif %}\n"
        for h in heated
    )
    out = f"""
# ---------- commands used by motion.gcode ----------

[gcode_macro _SLS]
description: Numbers to measure on your printer (TUNING.md stage 1)
variable_build_level: {p.build_level:g}  # mm above the sensor where the build piston is level with the deck
variable_feed_start: {p.feed_start:g}  # mm above the sensor where the feed piston sits when its bin is filled
variable_slack: {p.slack:g}  # mm to overshoot, so the nut is pushed the right way before layer 1
variable_waiting: 0  # the layer the laser is on, 0 = none
variable_timeout: 0
gcode:
  RESPOND MSG="Settings only"

[homing_override]
axes: xyz
gcode:
  _SLS_CHECK_SHUT
  G28 Y0  # roller out of the way first
  G28 X0
  G28 Z0

[gcode_macro _SLS_CHECK_SHUT]
gcode:
  {{% for name in ["build_bin_up", "feed_bin_up", "lower_door"] %}}
    {{% if printer["gcode_button " ~ name].state != "PRESSED" %}}
      {{action_raise_error("Not ready: " ~ name ~ " is open. Lever both bins up and shut the lower door.")}}
    {{% endif %}}
  {{% endfor %}}

[gcode_macro _SLS_STOP]
description: Laser off and hold the job
gcode:
{drop}  RESPOND TYPE=error MSG="{{params.MSG|default('Stopped')}}"
  {{% if printer.virtual_sdcard.is_active %}}
  PAUSE
  {{% endif %}}

[gcode_macro SLS_START]
description: Home, check the job fits, and get both beds ready
gcode:
  {{% set s = printer["gcode_macro _SLS"] %}}
  {{% if params.DEPTH|float > s.build_level + 0.0001 %}}
    {{action_raise_error("The build is deeper than the build bin")}}
  {{% endif %}}
  {{% if s.feed_start + params.RISE|float > {machine.feed.travel:g} + 0.0001 %}}
    {{action_raise_error("The build needs more powder than the feed bin holds")}}
  {{% endif %}}
{drop}  CLEAR_PAUSE  # a pause left over from an earlier job would make every PAUSE below do nothing
  SET_GCODE_VARIABLE MACRO=_SLS VARIABLE=waiting VALUE=0
  RESPOND MSG="Job {{params.JOB}}. Laser {{'ON' if params.LASER|int else 'off'}}"
  G28
  G90
  _SLS_SLOW
  # take up the slack: finish each move the way that bed moves while printing
  G1 X{{s.build_level + s.slack}} F{machine.build.speed * 60:g}
  G1 X{{s.build_level}}
  G1 Z{{s.feed_start - s.slack}} F{machine.feed.speed * 60:g}
  G1 Z{{s.feed_start}}
  M400
  RESPOND MSG="Fill the feed bin level with the deck, shut the doors, then resume"
  PAUSE

[gcode_macro _SLS_SLOW]
gcode:
  SET_VELOCITY_LIMIT ACCEL={min(machine.build.accel, machine.feed.accel, r.accel):g}

[gcode_macro SLS_PREHEAT]
description: Heat to PISTON, WALLS and LAMPS in C, and wait
gcode:
  _SLS_CHECK_SHUT
{sets}{waits}
[gcode_macro SLS_LAYER]
description: Spread one layer. BUILD and FEED are totals since the start, in mm
gcode:
  {{% set s = printer["gcode_macro _SLS"] %}}
  {{% set x = s.build_level - params.BUILD|float %}}
  {{% set z = s.feed_start + params.FEED|float %}}
  {{% set at = printer.toolhead.position %}}
  {{% if x > at.x + 0.0001 or z < at.z - 0.0001 %}}
    {{action_raise_error("Layer out of order: a bed would move backwards")}}
  {{% endif %}}
  _SLS_CHECK_SHUT
  G90
  _SLS_SLOW
  G1 X{{x}} F{machine.build.speed * 60:g}  # build bed: only ever down
  G1 Z{{z}} F{machine.feed.speed * 60:g}  # feed bed: only ever up
  SET_VELOCITY_LIMIT ACCEL={r.accel:g}
  G1 Y{r.travel:g} F{r.sweep_speed * 60:g}
  G1 Y0 F{r.return_speed * 60:g}
  M400

[gcode_macro SLS_COOL]
description: Laser off for good, and set lower heat targets for PISTON, WALLS and LAMPS in C, without waiting
gcode:
{drop}{cool_sets}
[gcode_macro SLS_FINISH]
description: Heaters off. Let the powder cool below {p.open_temp:g} C before digging out
gcode:
{drop}  TURN_OFF_HEATERS
  RESPOND MSG="Done. Leave everything shut until the powder is below {p.open_temp:g} C"

[gcode_macro UNLOAD_BUILD]
description: Sink the powder 14 mm and switch that bin off, ready to lever down
gcode:
  _SLS_UNLOAD AXIS=X PARK=0 BIN=build

[gcode_macro UNLOAD_FEED]
description: Sink the powder 14 mm and switch that bin off, ready to lever down
gcode:
  _SLS_UNLOAD AXIS=Z PARK={r.travel:g} BIN=feed

[gcode_macro _SLS_UNLOAD]
gcode:
  {{% if printer.print_stats.state in ["printing", "paused"] %}}
    {{action_raise_error("A job is running or paused")}}
  {{% endif %}}
  {{% set axis = params.AXIS %}}
  {{% set at = printer.toolhead.position[axis|lower] %}}
  G90
  _SLS_SLOW
  G1 Y{{params.PARK}} F{r.sweep_speed * 60:g}
  G1 {{axis}}{{[at - 14, 0]|max}} F{min(machine.build.speed, machine.feed.speed) * 60:g}
  M400
{_unload_heat(heated)}  SET_STEPPER_ENABLE STEPPER=stepper_{{axis|lower}} ENABLE=0
  RESPOND MSG="{{params.BIN}} bin can come down"

[gcode_macro CANCEL_PRINT]
rename_existing: CANCEL_PRINT_BASE
gcode:
{drop}  SET_GCODE_VARIABLE MACRO=_SLS VARIABLE=waiting VALUE=0
  TURN_OFF_HEATERS
  CANCEL_PRINT_BASE
"""
    if laser:
        out += """
[gcode_macro SLS_LASER]
description: Hand layer N to the laser controller. The job waits here until it answers
gcode:
  _SLS_CHECK_SHUT
  {% if printer.pause_resume.is_paused or not printer.virtual_sdcard.is_active %}
    {action_raise_error("SLS_LASER only runs inside a running job")}
  {% endif %}
  {% if printer["gcode_button laser_done"].state == "PRESSED" %}
    {action_raise_error("The laser controller still says done from the last layer")}
  {% endif %}
  M400
  SET_GCODE_VARIABLE MACRO=_SLS VARIABLE=waiting VALUE={params.N|int}
  SET_GCODE_VARIABLE MACRO=_SLS VARIABLE=timeout VALUE={params.TIMEOUT|int}
  UPDATE_DELAYED_GCODE ID=laser_timeout DURATION={params.TIMEOUT|int}
  PAUSE
  SET_PIN PIN=laser_start VALUE=1

[gcode_macro _SLS_LASER_DONE]
gcode:
  {% set waiting = printer["gcode_macro _SLS"].waiting|int %}
  SET_PIN PIN=laser_start VALUE=0
  UPDATE_DELAYED_GCODE ID=laser_timeout DURATION=0
  SET_GCODE_VARIABLE MACRO=_SLS VARIABLE=waiting VALUE=0
  {% if waiting > 0 %}
    RESUME
  {% endif %}

[gcode_macro RESUME]
description: Carry on. If the laser was stopped part way through a layer, it finishes that layer first
rename_existing: RESUME_BASE
gcode:
  _SLS_CHECK_SHUT
  {% set s = printer["gcode_macro _SLS"] %}
  {% if s.waiting|int > 0 %}
    UPDATE_DELAYED_GCODE ID=laser_timeout DURATION={s.timeout}
    SET_PIN PIN=laser_start VALUE=1
  {% else %}
    RESUME_BASE
  {% endif %}
"""
    else:
        out += """
[gcode_macro RESUME]
rename_existing: RESUME_BASE
gcode:
  _SLS_CHECK_SHUT
  RESUME_BASE
"""
    return out


def _unload_heat(heated) -> str:
    out = ""
    for bin_ in ("build", "feed"):
        mine = "".join(f"  SET_HEATER_TEMPERATURE HEATER={h.name} TARGET=0\n" for h in heated if h.bin == bin_)
        if mine:
            out += f'  {{% if params.BIN == "{bin_}" %}}\n{mine}  {{% endif %}}\n'
    return out
