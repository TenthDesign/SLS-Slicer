# Machine safety: what stops the laser

Dec 31, 2026 · worker F

This is a design and a simulation. None of it has been wired, and nothing here has run on hardware. The code is
`src/xeroform/machine/safety.py`; the tests are `tests/test_machine_safety.py`. The tests prove the rules and the
modelled wiring agree with each other under injected faults. They can't prove the real wires do what the model says.

## The rule

Light needs every layer to say yes, and software can only ever take a yes away.

| Layer | Where | What it is |
|---|---|---|
| Hardware | `HardwareChain`, `LaserGate.emitted` | E-stop, key, remote plug, permit contact, two door switches, a latch only the reset button sets, two force-guided relays on the 12 V laser supply, an AND gate on the PWM wire |
| Firmware | `LaserGate` (scan board), motor board rules | Arm only with chain latched, laser power on and the layer verified; light only while armed, running, bed-ready, after the warning time; heartbeat watchdog |
| Host | `Supervisor` | The rule table the print service checks before every step, with latched faults and plain reasons |

### The chain, as modelled

```
24 V safety -- E-STOP NC -- KEY -- REMOTE PLUG -- PERMIT (motor board) -- DOOR A -- DOOR B --+
   +-----------------------------------------------------------------------------------------+
   +-- RESET (momentary) -- K1 NC feedback -- K2 NC feedback --+
   +-- latch hold contact -------------------------------------+-- latch coil --> K1, K2 coils, sense opto
12 V laser PSU (AC via the e-stop contactor) -- K1 NO -- K2 NO -- laser driver + warning light
Teensy PWM --[AND: sense line, bed-ready wire]-- laser driver TTL input
Octopus bed-ready pin -- LEFT PARK 2nd contact -- RIGHT PARK 2nd contact -- LOWER DOOR -- bed-ready wire (pull-down)
```

**Wiring change (Dec 31, for the stock-Klipper motor board).** The bed-ready wire used to be one motor-board pin, and
the motor firmware promised to hold it low while anything moved. Stock Klipper firmware can't make that promise: it
raises a pin at the clock it is told, whatever its steppers are doing. So the wire now runs from the Octopus pin
through a second, separate contact on each recoater park switch and through the lower-door switch, in series, with a
pull-down at the far end. A roller off its park switch, or an open lower door, cuts bed-ready in the wire itself, no
matter what the Pi or the board does. This needs park switches with two contacts (or a second switch beside each),
contacts rated for logic level (gold) or a 24 V loop through an opto, and the pull-down so a broken wire reads low.
It is not in the BOM yet. The Pi keeps the rest of the old rule: it schedules bed-ready on only after the board has
confirmed every stepper's queue drained (`stepper_get_position` equals every step sent, read after the last step's
clock), never during a homing, and it stops the board if a step is sent while bed-ready is on. The Tenth-firmware
motor board keeps its own rule as before; the simulator models both (`WorldConfig.motion_firmware`).

- Any element opening drops the latch. Only a deliberate press of the reset button sets it again, and only with both
  relays seen released (their NC feedback contacts are in the reset path, so a welded relay can't be reset).
- The reset acts on release, for a press between 0.05 s and 5 s, so a button taped down does nothing.
- The motor board drives the permit contact. It can open the chain, never close it. On a Klipper shutdown its
  outputs fall to their default, so permit and bed-ready both drop. On stock Klipper, permit and bed-ready have a
  1 s `max_duration`: if the Pi stops refreshing them the board shuts itself down ("Missed scheduling of next digital
  out event"), which the Pi reads as a lost host, not as an e-stop.
- The latch node is the sense line. Both boards read it through their own inputs, and the AND gate takes it straight
  from the node, so a broken board input can't fool the gate.
- The warning light is wired on the laser supply, so it is lit whenever the driver could have power. The scan board
  waits `warn_s` (2 s default, our choice) after it lights before any light.

### Arm and disarm order (`ARM_ORDER`, `DISARM_ORDER`)

1. Host: Supervisor ARM check (roller parked, beds idle, doors, temps, heartbeats, laser_on).
2. Hardware: chain latched by the reset button, relay feedback consistent.
3. Hardware: laser driver powered, warning light lit with it.
4. Scan board: layer loaded, check number verified.
5. Scan board: arm. Enable allowed, power still 0.
6. Scan board: warning light lit for `warn_s`.
7. Motor board: bed-ready wire on (moves done, both park switches, motor at park). On stock Klipper: the Pi raises
   the pin only after the board confirms every queue drained, and the park switches and lower door are in the wire.
8. Host: Supervisor SCAN check.
9. Scan board: layer_start. Light only on MARK segments.

Disarm: power 0 in the same tick, enable low, disarm, bed-ready off (only then may anything move). At the end of a job
or on an abort, permit opens, the chain drops, the relays release, and the host checks the feedback shows them
released within 50 ms, else RELAY_WELDED.

## Hazards, barriers and tests

H = hardware, F = firmware, S = host software. Test names are in `tests/test_machine_safety.py`.

| Hazard | H | F | S | Tests |
|---|---|---|---|---|
| Laser door opened mid-scan | Door switches in series drop the latch; AND gate cuts PWM in the same tick; relays open in ~10 ms | Scan board sees sense low, disarms, must be re-armed | LASER_DOOR_OPEN latched, RESET | `test_every_chain_element_trips_at_once...`, `test_every_single_fault_stops_the_light[door_open]`, `test_door_opened_mid_scan_latches...` |
| One door switch stuck closed | The other switch still opens the chain; door monitor latches the pair | | DOOR_SWITCH_MISMATCH, SERVICE | `test_monitor_*`, `test_hardware_door_monitor_locks_out...`, `test_door_switch_stuck_closed_is_found...` |
| One door switch stuck open | Chain stays open (fails safe) | | LASER_DOOR_OPEN, then DOOR_SWITCH_MISMATCH | `test_every_single_fault_stops_the_light[door_switch_stuck_open]` |
| Both door switches bridged or broken together | **None in the model** | | | Not covered: a double fault or tampering |
| E-stop pressed | NC in the chain, and the contactor cuts AC to every PSU (laser power goes even with both relays welded) | Motors lose power | ESTOP_PRESSED, ABORT | `test_estop_drops_laser_power_even_with_every_relay_welded`, `test_estop_mid_layer_*` |
| Key off or out | Series element | | KEY_OFF, RESET | `test_every_chain_element_trips...[key]`, `test_key_off_latches_only_in_laser_steps` |
| Remote interlock plug out | Series element | | REMOTE_INTERLOCK_OPEN, RESET | `test_every_chain_element_trips...[remote]` |
| Safety 24 V dips or fails | Latch drops; manual reset needed when it returns | | SAFETY_POWER_LOST, RESET | `test_every_chain_element_trips...[power]` |
| Chain re-closes by itself after a trip | Latch needs the reset button | | RESET faults need the chain seen open, then latched | `test_every_chain_element_trips...`, `test_reset_and_resume_are_both_needed_after_a_trip` |
| Reset button stuck or taped down | Reset acts on release, 0.05 to 5 s only | | | `test_reset_acts_on_release_only_for_a_deliberate_press` |
| Software latches the chain | Only the reset button can; permit can only open it | | | `test_software_permit_can_open...`, `test_no_software_sequence_can_latch_the_chain` |
| One relay welded | Second relay opens; NC feedback blocks the reset; AND gate cuts PWM; e-stop contactor | | RELAY_WELDED, SERVICE | `test_welded_relay_blocks_the_reset`, `test_with_two_relays_one_weld...`, `test_welded_relay_locks_the_laser_out...` |
| The only relay welded (current design) | NC feedback blocks the reset; laser power stays on the driver | AND gate and firmware are all that's left | RELAY_WELDED, LASER_POWER_WITHOUT_CHAIN | `test_with_one_relay_a_weld_leaves_laser_power_on...`, `test_one_welded_relay_plus_any_software_output` |
| Relay coil open | No laser power (fails safe) | | RELAY_NOT_CLOSING, SERVICE | `test_open_coil_never_powers_the_laser`, `test_every_single_fault_stops_the_light[relay_coil_open]` |
| Laser power with the chain open (wiring fault) | | | LASER_POWER_WITHOUT_CHAIN, SERVICE | `test_relay_not_closing_and_power_without_chain_latch` |
| A board's sense input stuck | AND gate reads the latch node, not the board input | Scan board disarms if its input reads low | SENSE_LINE_MISMATCH, SERVICE | `test_sense_faults_change_one_board_reading_only`, `test_sense_mismatch_latches...` |
| Scan firmware forces enable and full power | Relays (chain open), AND gate (sense and bed-ready) | | Can't stop a stuck pin; aborts drop permit | `test_no_software_output_gives_light_with_the_chain_open`, `test_every_single_fault_stops_the_light[scan_firmware_stuck_on...]` |
| Scan firmware forced on while the roller moves (door shut) | **AND gate only** (bed-ready low while moving; on stock Klipper the park switches in the wire make it low) | | | `test_weaker_wiring_is_caught_by_the_same_invariants` |
| Print service ignores its rule table | Chain | Scan board arm rule, bed-ready rule on the motor board | | `test_every_single_fault_stops_the_light[host_skips_supervisor...]`, random runs |
| Pi or print service freezes | Permit drops when the motor board shuts down | Scan watchdog (0.25 s): laser off, layer aborted; motor board permit max-duration (0.5 s; 1 s on stock Klipper) | Link faults on restart | `test_every_single_fault_stops_the_light[host_frozen]`, `test_frozen_host_on_klipper_the_board_drops_permit_by_itself` |
| Laser board USB lost | | Watchdog: laser off by itself | SCAN_LINK_LOST, RESUME | `...[scan_link_lost]` |
| Motor board USB lost or shuts down | Permit drops, chain trips | Outputs to defaults (bed-ready off). Stock Klipper: max_duration shutdown within about 1.5 s, read as a lost host | MOTION_LINK_LOST / MOTION_BOARD_SHUTDOWN, ABORT | `...[motion_link_lost]`, `test_lost_motion_link_on_klipper_the_board_shuts_itself_down_by_max_duration` |
| Bed-ready wire drops mid-scan | AND gate | Scan board holds the layer | BED_READY_DROPPED, RESUME | `test_bed_ready_glitch_mid_scan_pauses_then_resumes`, `test_bed_ready_drop_latches_only_during_the_scan` |
| Bed-ready wire shorted high | None (it is the wire) | Scan only starts on the host's layer_start | BED_READY_UNEXPECTED (on while not asked for, or while moving), SERVICE | `test_bed_ready_shorted_high_is_caught_when_the_scan_ends`, `test_bed_ready_on_while_moving_or_unasked...` |
| Motor firmware asserts bed-ready while moving | Tenth firmware: AND gate passes it. Stock Klipper: the park switches in the bed-ready wire cut it while the roller is off park | Scan board needs layer_start; on Klipper the Pi refuses bed-ready until the drain is confirmed | BED_READY_UNEXPECTED | random runs, `...[motion_firmware_bed_ready_on...]`, `test_the_bed_ready_line_is_cut_by_either_park_switch...`, `test_the_port_refuses_bed_ready_before_the_board_confirms...` |
| A roller park switch stuck pressed | | Bed-ready needs both switches AND the motor position | RECOATER_NOT_PARKED uses the same three-way rule | `test_each_broken_precondition...[RECOATER_NOT_PARKED-*]`, random runs |
| Beds still moving | | Tenth firmware: the motor board drops bed-ready while moves are queued. Stock Klipper: **the Pi only** (bed-ready waits for the confirmed drain; a step while bed-ready is on stops the board). No wire covers a moving bed: it is a part-quality hazard, the roller is the collision one | BEDS_MOVING, HOLD | `test_each_broken_precondition...[BEDS_MOVING]`, `test_bed_ready_went_on_only_after_the_board_confirmed...` |
| Lower door opened | (Not in the laser chain.) Stock Klipper: in series in the bed-ready wire | Motor board drops bed-ready and stops moves | LOWER_DOOR_OPEN, RESUME | `test_resume_only_faults_clear_without_a_reset`, `...[lower_door_open]` |
| Bin lever down while hot | Lever switch cuts that wall heater (system design, not modelled here) | Klipper disables that Z | BIN_UNLOCKED, RESUME | `test_each_broken_precondition...[BIN_UNLOCKED]` |
| Temperature out of window | | | TEMP_OUT_OF_WINDOW, HOLD (the next layer waits) | `test_temperature_excursion_holds_the_next_layer` |
| Broken thermistor or heater runaway | KSD301 cutoffs at 180/200 C (system design) | Range check on the motor board | TEMP_SENSOR_BAD / HEATER_FAULT, ABORT | `test_each_broken_precondition...[TEMP_SENSOR_BAD-*]` |
| Light with no warning | Warning light on the laser supply | Waits `warn_s` after it lights; restarts the wait whenever power drops | WARNING_NOT_DONE, HOLD | `test_enable_waits_for_the_warning_light...`, `test_losing_the_chain_disarms...` |
| A laser-off job lights anyway | | Power limit 0 | JOB_LASER_OFF | `test_laser_off_job_never_lights` (software only, by design: it protects the job, not people) |
| Corrupted layer | | CRC checked before arming | LAYER_NOT_LOADED | `test_arm_refuses_without_chain_power_or_verified_layer` |
| Mirrors stop while lasing | | Dwell guard in the scan firmware (`scanmcu.py`, not this module) | | Not here |
| Light continues after the relays open (driver capacitors) | AND gate makes it moot | | | `test_without_the_and_gate_forced_firmware_lights_until_the_relays_open`; the real hold-up time is unknown |

The random tests (`test_random_fault_sequences_never_give_light_with_a_precondition_false`, 60 fixed-seed runs of
30 s, plus 400 more seeds checked by hand) inject doors, e-stops, key, power dips, one hardware fault at a time and one
software or link fault at a time, overlapping. Every tick they check three invariants:

- people: no light unless the laser door is shut, e-stop released, key on, remote plug in, safety power on and the
  chain latched. Held with one hardware fault plus one software fault active.
- machine: no light unless the roller is physically parked, beds still, lower door shut, both boards alive and the
  laser board heard from inside its watchdog. Held with any single fault.
- process: no light outside the SCAN step, unarmed, before the warning time, for a laser-off job, or with a latched
  fault. Held with no software fault active.

## What the AND gate and the second relay buy

Same random schedules, weaker wiring (`test_weaker_wiring_is_caught_by_the_same_invariants`):

| Wiring | What the bench finds |
|---|---|
| 2 relays + AND gate (recommended) | Nothing, in the 30 test runs and 200 more seeds checked by hand |
| 1 relay + AND gate | Nothing, in the same numbers of runs |
| 2 relays, no AND gate | One scan-firmware bug fires the laser at a moving roller (door shut). A just-opened door sees light for the relay release time (5 ticks, 10 ms in the model) |
| 1 relay, no AND gate (closest to the current design) | A welded relay plus a firmware bug lights an open door for as long as it is open |
| Without the hardware door monitor | Nothing extra: series wiring plus the host's own monitor cover a single stuck switch (`test_random_runs_without_the_hardware_door_monitor`) |

## What exists only as a design

Be clear about this: every hardware barrier above is a model of wiring that has not been built. The current design in
`system-design.md` has one door switch on the laser door (a V-153 microswitch), one ordinary relay, the e-stop
contactor, and a light bar driven by software. Not yet in the design or the BOM:

- A second laser door switch, and positive-opening safety switches instead of microswitches (a microswitch can weld or
  stick and has no forced opening).
- A second relay, and force-guided relays with NC feedback contacts (EN 61810-3 / EN 50205 types).
- The reset latch and reset button, wired so the feedback contacts sit in the reset path.
- A key switch and a remote interlock connector (21 CFR 1040.10(f)(3), (f)(4) for a Class IV laser product).
- The AND gate between the Teensy PWM pin and the driver, and a check that the driver reads a low or floating TTL
  input as off (add a pull-down).
- A warning light wired on the laser supply, not on software (the WS2812 bar can stay for status).
- The permit output with a max-duration watchdog. The `MOTION` dictionary's `config_digital_out(oid, value)` has no
  max_duration; on the stock-Klipper motor board permit and bed-ready use Klipper's `config_digital_out`
  `max_duration` (1 s).
- The bed-ready wire through a second contact on each park switch and through the lower-door switch, with a
  pull-down (the wiring change above).
- A beam stop or shutter (21 CFR 1040.10(f)(6)); Stanford's table marks it recommended for Class 4. Not modelled.

Firmware barriers are specs until the Teensy and motor-board firmware are written and checked on an oscilloscope with
the laser unplugged. The host barrier is code that runs only in this simulation so far.

## Proving it on the machine

Laser unplugged, 12 V driver replaced by a lamp or a scope probe. Each must pass every time:

1. Power up: laser power off until the reset button is pressed. Reset does nothing with the door open, the key off,
   the plug out or the e-stop pressed.
2. Open the door slowly: both switches open (check each on its own input), the lamp goes out, the AND gate output
   goes low at once. Close it: nothing comes back until the reset.
3. Hold one switch shut with a wedge and open the door: the lamp goes out, and after closing, the reset is refused.
4. Bridge K1's NO contact (simulated weld): the reset is refused and the host shows RELAY_WELDED.
5. Tape the reset button down: nothing latches.
6. Unplug the Teensy USB mid-scan: power to the PWM pin goes to 0 within the watchdog time.
7. Stop the print service: the motor board drops permit within its max-duration, and the chain trips.
8. Measure the driver's light hold-up after the 12 V is cut, at full PWM, into a power meter (eye protection on).

Repeat 2 to 4 after any change to the door, the relays or their wiring.

## Recoveries

| Recovery | Latched | What clears it |
|---|---|---|
| HOLD | No | The condition clears by itself; the step waits |
| RESUME | Yes | Cause gone, then Resume |
| RESET | Yes | Cause gone, reset button at the machine (the chain must have dropped and latched again), then Resume |
| ABORT | Yes | The job ends; cooldown runs. Reset at the machine before the next job |
| SERVICE | Yes | Repair, then the safety self-test (opening the door so both switches read open together), then `clear_service` |

COOLDOWN, DISARM, PAUSE, DONE and ABORT are never refused: they only take energy away.

## Sources

- 21 CFR 1040.10(f), performance requirements (housing, interlocks, remote interlock, key, emission indicator, beam
  attenuator, manual reset): https://www.law.cornell.edu/cfr/text/21/1040.10
- Stanford EH&S, Class 3B and 4 engineering controls: https://ehs.stanford.edu/manual/laser-safety-manual/class-3b-and-class-4-laser-systems
- SLAC laser safety systems (fail-safe, latched faults, testing): https://www-esh.slac.stanford.edu/eshmanual/references/laserTBDSafetySystems.pdf
- Stop categories, e-stop priority, reset must not restart: https://www.kollmorgen.com/en-us/developer-network/stop-and-emergency-stop-function
- E-stop Category 0 or 1, self-latching: https://www.controldesign.com/articles/2021/standards-and-options-for-e-stops/
- Stop category definitions (ISO 13850): https://www.se.com/ae/en/faqs/FA225420
- ISO 13849 categories, single-fault tolerance: https://en.wikipedia.org/wiki/ISO_13849
- Force-guided relays and feedback: https://www.te.com/en/products/relays-and-contactors/electromechanical-relays/intersection/relays-in-safety-related-control-systems.html
- Safety relays, manual reset, output monitoring: https://cdn.automationdirect.com/static/catalog/images/product-pdf/srl-safety-relays-overview.pdf
- Dual-channel discrepancy monitoring: https://www.rockwellautomation.com/en-us/docs/studio-5000-logix-designer/38-01/contents-ditamap/instruction-set/safety-instructions/dual-channel-input-monitor--dcm-.html
- Hard-wired, dual-channel laser interlock logic: https://lasermet.com/?p=5308
- Formlabs Fuse, a Class 1 product around a Class 4 laser: https://formlabs.com/support/Safety-with-Formlabs-SLS-products/
- Klipper MCU shutdown values and max_duration: https://www.klipper3d.org/MCU_Commands.html
- Klipper host must keep confirming heaters, else MCU shutdown: https://www.klipper3d.org/FAQ.html
- Klipper pins before configuration and maximum_mcu_duration: https://klipper.discourse.group/t/klipper-does-not-shutdown-pin-when-host-is-not-reachable/1496
