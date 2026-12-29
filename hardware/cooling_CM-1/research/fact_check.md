# Fact check: SLS cooling system design report (primary sources)

Checked 2026-11-22. Every URL below was opened or downloaded during this check. Klipper source and docs were read from `master` at commit `c9559fa0` (2026-11-18). The klipper3d.org pages are built from the same `docs/*.md` files, and the anchors cited below were confirmed to exist on klipper3d.org.

Where a value could not be confirmed from a primary source, the item says **UNVERIFIED** and gives a separate "best understanding".

---

## Summary: where the checked facts differ from the working assumptions

| Assumption | Result |
|---|---|
| ATmega328P (Nano) works as a secondary Klipper MCU | **True, with constraints.** Only D3, D5, D6 and D11 can do hardware PWM, because D9/D10 sit on Timer1, which Klipper rejects. Hardware PWM frequency is quantised, with a longest period of 32.6 ms. A6/A7 are named `PE2`/`PE3`. Optional features must be trimmed to fit the 32 KB flash. |
| `adc_temperature` accepts negative values (kPa mapping) | **True.** However, `adc_voltage`/`voltage_offset` belong in the `[temperature_sensor]` section, not in `[adc_temperature]`. `min_temp` cannot be set below -273.15. `min_temp`/`max_temp` on a `temperature_sensor` **do** cause an MCU shutdown ("ADC out of range") after 4 consecutive bad reports (about 1.2 s). |
| Air viscosity 1.85 / 2.17 / 2.45 e-5 Pa s at 25 / 100 / 170 C | **Fine.** Sutherland gives 1.837 / 2.173 / 2.457. The NIST Lemmon-Jacobsen correlation gives 1.845 / 2.190 / 2.485. The largest deviation is 1.4% (at 170 C against NIST). |
| PA12 powder-bed k about 0.1 W/m K | **Confirmed**: 0.091 to 0.106 W/m K from 25 to 170 C at 0.456 g/cc. Other sources give 0.12 +/- 0.04. |
| Bulk density about 450 kg/m3 | **Confirmed**: EOS gives > 430 and 450 kg/m3. No standard tap density was found. |
| cp rising from about 1.7 to about 2.6 kJ/kg K (25 to 170 C) | **Traceable, but not a measurement.** It matches a linear relation built from handbook values (Yuan et al. 2011), not DSC on PA12 powder. EOS lists a single 2.35 J/g K. The room-temperature end may be high (see B8). |

---

## A1. ATmega328P (Arduino Nano) as an additional Klipper MCU

**Verified answer**

- **Supported.** `atmega328p` (and `atmega328`, `atmega168`) is a selectable "Processor model" in Klipper's AVR Kconfig. Klipper allows any number of extra `[mcu <name>]` sections, and their pins are referenced as `<name>:<pin>`. No Klipper doc names the "Arduino Nano" specifically. Support comes from the chip.
- **Flash limit.** 328/328P builds are flagged `HAVE_LIMITED_CODE_SIZE`, which exposes a menuconfig menu called "Optional features (to reduce code size)". Klipper's own CI build config for the atmega328 disables ADC, SPI, I2C, HARD_PWM, buttons, TMC UART, NeoPixel, ST7920, HD44780, HX71x and CS1237.
  - Practical recommendation: keep `WANT_ADC` (and `WANT_HARD_PWM` if needed) and disable everything else.
  - Whether the full default feature set overflows 32 KB: **UNVERIFIED**. It was not compiled here.
- **RAM limit (2 KB).** There is no documented object-count limit. Instead, the MCU reports a `move_count` from the RAM left over after configuration. The host raises `Too few moves available on MCU '<name>'` if this is smaller than the reserved slots, and every PWM or digital output reserves one slot (`request_move_queue_slot`). Keep the Nano's role small, for example a few ADC inputs and a few PWM outputs.
- **ADC: 8 channels, 10-bit.** `ADC_MAX = 1023`. The reference is AVcc (`ADMUX_DEFAULT = 0x40`).

  | Arduino pin | Klipper name |
  |---|---|
  | A0 to A5 | `PC0` to `PC5` |
  | A6 | **`PE2`** |
  | A7 | **`PE3`** |

  - A6 and A7 are analog-only.
  - `PC6` is the RESET pin, not an ADC input.
  - A4/A5 (`PC4`/`PC5`) are also the I2C pins.
  - The aliases `analog6=PE2` and `analog7=PE3` are defined in `[board_pins arduino-standard]`.
  - On the 328P, `PE0` to `PE7` are enumerated for 328PB compatibility, and the ADC table maps `PE2`/`PE3` to ADC6/ADC7.
- **Hardware PWM pins usable on a Nano:**

  | Klipper pin | Arduino pin | Timer output |
  |---|---|---|
  | `PD6` | D6 | Timer0 OC0A |
  | `PD5` | D5 | Timer0 OC0B |
  | `PB3` | D11 | Timer2 OC2A |
  | `PD3` | D3 | Timer2 OC2B |

  - `PB1` (D9) and `PB2` (D10) appear in the table but are rejected with "Can not use timer1 for PWM; timer1 is used for timers".
  - Two pins on the same timer must request the same speed, otherwise the MCU stops with "PWM already programmed at different speed".
- **Hardware PWM `cycle_time` is quantised.** The output is 8-bit phase-correct PWM with a period of 510 x N / 16 MHz.
  - Timer0 prescaler N = 1, 8, 64, 256 or 1024 gives a period of 31.9 us, 255 us, 2.04 ms, 8.16 ms or **32.64 ms (30.6 Hz, the longest possible)**.
  - Timer2 also offers N = 32 (1.02 ms) and N = 128 (4.08 ms).
  - Any requested `cycle_time` of about 20.4 ms or more maps to 32.64 ms. The default fan `cycle_time` of 0.010 s gives an actual period of 8.16 ms (122.5 Hz).
- **Software PWM** works on any GPIO.
  - The longest `cycle_time` is `MAX_SCHEDULE_TICKS = 2^31-1` ticks, about 134 s at 16 MHz.
  - The docs recommend 10 ms or more for software PWM.
  - With software PWM the shutdown value must be exactly 0.0 or 1.0 (see A4).
- **Heater `pwm_cycle_time`** has an upper limit equal to the sensor report time, which is 0.3 s for ADC sensors.

**Source**

- https://raw.githubusercontent.com/Klipper3d/klipper/master/src/avr/Kconfig
- https://raw.githubusercontent.com/Klipper3d/klipper/master/src/avr/adc.c
- https://raw.githubusercontent.com/Klipper3d/klipper/master/src/avr/gpio.c
- https://raw.githubusercontent.com/Klipper3d/klipper/master/src/avr/hard_pwm.c
- https://raw.githubusercontent.com/Klipper3d/klipper/master/src/Kconfig
- https://raw.githubusercontent.com/Klipper3d/klipper/master/test/configs/atmega328.config
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/mcu.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/heaters.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/config/sample-aliases.cfg
- https://www.klipper3d.org/Config_Reference.html#mcu-my_extra_mcu
- https://www.klipper3d.org/Config_Changes.html (20210814 entry)
- https://www.klipper3d.org/FAQ.html

**Quote/numbers**

- `adc.c` 328 table: `GPIO('C',0..5), GPIO('E', 2), GPIO('E', 3)`
- `hard_pwm.c`: `{ GPIO('D', 6), &OCR0A ...}`, `{ GPIO('D', 5), &OCR0B ...}`, `{ GPIO('B', 3), &OCR2A ...}`, `{ GPIO('D', 3), &OCR2B ...}`
- Config_Changes 20210814: the analog-only pseudo-pins were renamed from PE0/PE1 to PE2/PE3.
- `mcu.py`: `MAX_SCHEDULE_TICKS = (1<<31) - 1`

**Confidence:** High for pins, ADC and PWM behaviour (read from source). Medium for the flash-fit recommendation.

---

## A2. `[printer] kinematics: none`

**Verified answer:** Yes. `none` is a documented kinematics option for "devices that are not typical 3d-printers or for debugging". `max_velocity` and `max_accel` must still be defined, but they are not used. `none.py` has no steppers, and its `home()` and `check_move()` methods do nothing.

**Source**

- https://www.klipper3d.org/Config_Reference.html#none-kinematics
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/kinematics/none.py

**Quote/numbers**

```
[printer]
kinematics: none
max_velocity: 1
max_accel: 1
```

**Confidence:** High.

---

## A3. `[adc_temperature]` custom voltage map, negative values, and min/max behaviour

**Verified answer**

- **Syntax.** Give `temperatureN:`/`voltageN:` pairs. At least two points are required.
  - The parser reads `temperature1`, `temperature2`, ... until the first missing index.
  - Klipper interpolates linearly between points and **extrapolates linearly** beyond the end points.
  - **`adc_voltage` (default 5.0) and `voltage_offset` (default 0) are read from the section that uses the sensor** (the `[temperature_sensor]` or heater section), not from `[adc_temperature]`. This follows from `CustomLinearVoltage.create(config)`, which builds `LinearVoltage(config, ...)` from the using section.
  - Any point where `(V - voltage_offset)/adc_voltage` falls outside 0..1 is ignored with a log warning.
- **Negative "temperatures" are allowed.** `getfloat("temperature%d")` has no minimum, so mapping 0.5 V to -100 and 4.5 V to 0 is fine.
  - Limit: on `[temperature_sensor]`, `min_temp` defaults to -273.15 and also cannot be set lower (`minval=-273.15`). `max_temp` defaults to 99999999.9.
- **`min_temp`/`max_temp` do trigger a shutdown, including on a plain `temperature_sensor`.** `setup_minmax()` converts min/max into an ADC window that is programmed into the MCU.
  - The MCU calls `try_shutdown("ADC out of range")` after `RANGE_CHECK_COUNT = 4` consecutive out-of-range reports. With `REPORT_TIME = 0.3 s`, that is about 1.2 s.
  - The host then explains the shutdown with "Sensor '...' temperature X not in range a:b".
  - This shuts down the whole printer, all MCUs included.
- **Gotchas for a vacuum sensor**
  - With the map above, an input pulled to 0 V extrapolates to -112.5 kPa, and an input shorted to 5 V reads +12.5 kPa. `min_temp: -110` / `max_temp: 10` leave margin for real readings (-100 to 0 kPa plus +/-2 kPa accuracy) and still shut the printer down on those two faults. A floating (open) input is not guaranteed to land outside the window, so a pull-down resistor on the ADC pin is worth adding if you rely on this.
  - `measured_max_temp` starts at 0 and only updates when the value is non-zero, so it never shows a negative maximum. This is cosmetic only.
  - The user interface labels the value in degrees C. This is also cosmetic.
- **Resolution on a Nano.** One LSB is 5 V / 1023 = 4.9 mV, which is about 0.12 kPa at 40 mV/kPa. Klipper sums 8 samples per 0.3 s report.
  - The Nano ADC is referenced to AVcc and the XGZP6847A output is ratiometric (B15). Power the sensor from the same 5 V rail as the Nano.

**Source**

- https://www.klipper3d.org/Config_Reference.html#adc_temperature
- https://www.klipper3d.org/Config_Reference.html#temperature_sensor
- https://www.klipper3d.org/Config_Reference.html#common-thermistors (also covers temperature amplifiers: `adc_voltage`, `voltage_offset`)
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/adc_temperature.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/temperature_sensor.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/src/adccmds.c

**Quote/numbers**

`temperature_sensor.py`:

```
min_temp = config.getfloat('min_temp', KELVIN_TO_CELSIUS, minval=KELVIN_TO_CELSIUS)
max_temp = config.getfloat('max_temp', 99999999.9, above=min_temp)
```

`adc_temperature.py`: `SAMPLE_TIME = 0.001`, `SAMPLE_COUNT = 8`, `REPORT_TIME = 0.300`, `RANGE_CHECK_COUNT = 4`

Example config, built from the verified syntax but not run on hardware:

```
[adc_temperature xgzp6847_vac]
temperature1: -100
voltage1: 0.5
temperature2: 0
voltage2: 4.5

[temperature_sensor chamber_vacuum]
sensor_type: xgzp6847_vac
sensor_pin: nano:PE2        # A6
adc_voltage: 5.0            # goes HERE, not in [adc_temperature]
min_temp: -110
max_temp: 10
```

**Confidence:** High (read from source).

---

## A4. `[fan_generic]` options and `SET_FAN_SPEED`

**Verified answer.** `[fan_generic <name>]` accepts the same options as `[fan]`.

| Option | Default | Notes |
|---|---|---|
| `pin` | (required) | |
| `max_power` | 1.0 | Must be > 0 and <= 1. Requests are scaled by `max_power`. |
| `shutdown_speed` | 0 | Must be 0..1. |
| `cycle_time` | 0.010 s | Must be > 0. |
| `hardware_pwm` | False | |
| `kick_start_time` | 0.100 s | The fan runs at `max_power` for this time when started from 0 or when the request increases by more than 0.5. |
| `off_below` | 0.0 | Requests below this value switch the fan off. |
| `tachometer_pin`, `tachometer_ppr`, `tachometer_poll_interval`, `enable_pin` | | Also available. |

- **Command.** `SET_FAN_SPEED FAN=<config_name> SPEED=<0.0-1.0>` is correct. There is also an alternative form `SET_FAN_SPEED FAN=<name> TEMPLATE=<display_template>`. The command requires exactly one of `SPEED` or `TEMPLATE`.
- **Status.** `printer["fan_generic <name>"].speed` and `.rpm` (`fan_generic` returns `fan.get_status`).
- **Gotcha.** With software PWM, the shutdown value must be exactly 0.0 or 1.0, otherwise Klipper raises "shutdown value must be 0.0 or 1.0 on soft pwm". The fan's shutdown power is `min(max_power, shutdown_speed)`, so `shutdown_speed: 1` combined with `max_power < 1` fails on a software-PWM pin.

**Source**

- https://www.klipper3d.org/Config_Reference.html#fan_generic (options are described in `[fan]`)
- https://www.klipper3d.org/G-Codes.html (`fan_generic` section)
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/fan.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/fan_generic.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/mcu.py

**Quote/numbers**

```
cycle_time = config.getfloat('cycle_time', 0.010, above=0.)
kick_start_time ... 0.1
speed = gcmd.get_float('SPEED', None, 0.)
```

**Confidence:** High.

---

## A5. Macro mechanics

**Verified answer.** Each construct below is confirmed in the docs and source.

- **Reading a sensor:** `printer["temperature_sensor NAME"].temperature`. Also `.measured_min_temp` and `.measured_max_temp`.
- **Reading a heater:** `printer["heater_generic NAME"].temperature`, `.target` and `.power`.
  - The Command_Templates doc example writes `"generic_heater ..."`. That is a typo; the section prefix is `heater_generic`.
- **`[delayed_gcode ID]`:**
  - `UPDATE_DELAYED_GCODE ID=<name> DURATION=<s>`. `DURATION=0` cancels a pending run.
  - `initial_duration` (default 0) starts the timer when Klipper becomes "ready".
  - A delayed_gcode can re-arm itself to form a loop.
- **Setting a heater:** `SET_HEATER_TEMPERATURE HEATER=<name> TARGET=<t>`. Omitting `TARGET` sets it to 0.
  - A non-zero target outside `min_temp..max_temp` raises "Requested temperature (x) out of range (a:b)".
  - `heater_generic` requires `min_temp` and `max_temp` (no defaults).
- **Waiting:** `TEMPERATURE_WAIT SENSOR="temperature_sensor NAME" MINIMUM=.. MAXIMUM=..` works with negative values.
- **`[save_variables]`:**
  - Requires `filename:`.
  - `SAVE_VARIABLE VARIABLE=<lowercase> VALUE=<python literal>`.
  - Read back with `printer.save_variables.variables.<name>`.
  - Upper-case names are rejected.
  - String values must be quoted, for example `VALUE='"text"'`.
- **Messages:**
  - `RESPOND MSG="..."` (with `TYPE=echo|echo_no_space|command|error` or `PREFIX=`) and `M118 <msg>` require a `[respond]` section.
  - `{action_respond_info("...")}` works without `[respond]`.
- **Macro variables:**
  - `SET_GCODE_VARIABLE MACRO=<macro> VARIABLE=<name> VALUE=<value>`. VALUE is parsed as a Python literal (`ast.literal_eval`) and must be JSON-serialisable.
  - `variable_<name>` names may not contain upper case.
- **Gotchas**
  - A macro is evaluated in full first and its commands are executed afterwards, so state changes made by its own commands are not visible inside the same macro. Read fresh values in a following macro or in a `delayed_gcode`.
  - `params.X` values are always strings and need `|float` or `|int`.
  - `action_*()` calls run at evaluation time, not at execution time.

**Source**

- https://www.klipper3d.org/Command_Templates.html
- https://www.klipper3d.org/G-Codes.html (sections `delayed_gcode`, `gcode_macro`, `heaters`, `respond`, `save_variables`)
- https://www.klipper3d.org/Status_Reference.html (`heater`, `temperature_sensor`)
- https://www.klipper3d.org/Config_Reference.html#gcode_macro
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/gcode_macro.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/save_variables.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/delayed_gcode.py
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/heaters.py

**Quote/numbers**

- `save_variables.py`: `if (varname.lower() != varname): raise gcmd.error("VARIABLE must not contain upper case")`
- `heaters.py` `set_temp`: `if degrees and (degrees < self.min_temp or degrees > self.max_temp)`

**Confidence:** High.

---

## A6. Thermistors, "Generic 3950", and the `pullup_resistor` default

**Verified answer**

- `pullup_resistor` defaults to **4700 ohm**. `inline_resistor` defaults to 0.
- `"Generic 3950"` is a built-in `sensor_type`. It is **not** defined by beta = 3950. It is a three-point Steinhart-Hart fit taken from a Keenovo NTC table: 25 C = 100 kohm, 150 C = 1770 ohm, 250 C = 230 ohm.
- A custom `[thermistor]` takes either three (temperature, resistance) pairs or `temperature1`, `resistance1` and `beta`.

**Source**

- https://www.klipper3d.org/Config_Reference.html#common-thermistors
- https://www.klipper3d.org/Config_Reference.html#thermistor
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/temperature_sensors.cfg
- https://raw.githubusercontent.com/Klipper3d/klipper/master/klippy/extras/thermistor.py

**Quote/numbers**

```
[thermistor Generic 3950]
temperature1: 25
resistance1: 100000
temperature2: 150
resistance2: 1770
temperature3: 250
resistance3: 230
```

`thermistor.py`: `pullup = config.getfloat('pullup_resistor', 4700., above=0.)`

**Confidence:** High.

---

## A7. BTT Octopus V1.1: inputs and output ratings

**Verified answer**

- **Thermistor inputs: 5** (`TB`, `T0`, `T1`, `T2`, `T3`). Each has protected and direct (bypass) inputs.
  - Klipper pins: TB = `PF3`, T0..T3 = `PF4`..`PF7`.
- **Fans: 6 PWM outputs** (FAN0..FAN5 = `PA8`, `PE5`, `PD12`, `PD13`, `PD14`, `PD15`) **plus 2 always-on outputs.**
  - Each fan header's voltage is jumper-selectable between Vin, 12 V and 5 V.
  - The PWM fan outputs have flyback diodes (SS54 in the schematic).
  - Regulator capacities: 12 V rail 4 A, 5 V rail 8 A, 3.3 V rail 1 A.
- **Heaters:** 4 hotend outputs (HE0..HE3 = `PA2`, `PA3`, `PB10`, `PB11`) and 1 bed output (`PA1`).
  - The manual says the bed output handles **up to 300 W**. Use an external MOSFET above that.
- **MCU:** V1.1 boards carry an STM32F446 or an STM32F429. The Klipper config says to check which one is fitted.
- **Schematic part numbers** (repo `Hardware/... SCH.pdf`, sheet "MOSEFT_OUTPUT", dated 18 Sep 2021):

  | Output | MOSFET |
  |---|---|
  | Fans | ES3400 (SOT-23 class) |
  | HE0..HE3 | HY1904C |
  | Bed | IPD036N04L |

  The fuses F1 (motor), F2 (bed) and F3 (`POWER` to `V_FUSED`, which feeds the heaters and the fan Vin) are shown only as fuse-holder symbols (`MCCQ-122-4P`), without ratings.
- **Per-port current ratings for fans and heaters: UNVERIFIED.**
  - Neither the BTT GitHub manual (Octopus "V1.0", rev 01.04) nor the Octopus Pro manual nor the BTT wiki page states amps per fan or heater output.
  - The BIQU "Octopus V1.1 FAQ" is behind a Cloudflare challenge and was not opened.
  - Best understanding: plan on about 1 A continuous per fan port. A related BTT board (Octopus MAX EZ) is reported in third-party listings as 1 A continuous / 1.5 A peak, and the BIQU FAQ is reported (not opened) as "do not exceed 2 A". Plan on about 5 A per HE port. Drive larger blowers through an external MOSFET or SSR.
- There is no separate V1.1 manual on GitHub; the BTT GitHub repo is named "...-OCTOPUS-V1.0". Klipper ships a separate `generic-bigtreetech-octopus-v1.1.cfg`, which warns not to use it on an Octopus **Pro** V1.1.

**Source**

- https://raw.githubusercontent.com/bigtreetech/BIGTREETECH-OCTOPUS-V1.0/master/BIGTREETECH_Octopus_EN_updated_0719.pdf
- https://raw.githubusercontent.com/bigtreetech/BIGTREETECH-OCTOPUS-V1.0/master/Hardware/BIGTREETECH%20Octopus%20-%20SCH.pdf
- https://raw.githubusercontent.com/bigtreetech/BIGTREETECH-OCTOPUS-Pro/master/BTT_Octopus_pro_EN.pdf
- https://global.bttwiki.com/Octopus.html
- https://raw.githubusercontent.com/Klipper3d/klipper/master/config/generic-bigtreetech-octopus-v1.1.cfg
- Not opened (HTTP 403 / Cloudflare): https://support.biqu3d.com/hc/en-us/articles/6386852058777-Octopus-V1-1-Mainboard-FAQs

**Quote/numbers**

- Manual: "Up to 6 PWM fans and 2 always-on fans"
- Regulators: 12 V (4 A), 5 V (8 A), 3.3 V (1 A)
- Temperature inputs: TB, T0, T1, T2, T3
- Bed: up to 300 W

**Confidence:** High for counts, pins and the 300 W bed limit. **Low** for per-port amps (unverified).

---

## B8. PA12 SLS powder properties

**Verified answer**

**Bulk density**
- EOS PA2200 product information (MAG/07.04): **> 0.430 g/cm3** (DIN 53466).
- EOS PA2200 material data sheet (AHO/01.09): **0.45 g/cm3** (EN ISO 60).
- Yuan et al. 2016 report a PA2200 packing fraction of 0.445.
- So 450 kg/m3 is confirmed.

**Tap density: UNVERIFIED**
- No standardised tap-density value was found.
- Yuan et al. 2011 packed PA12 to 0.456, 0.547, 0.560 and 0.566 g/cm3. They describe conductivity as proportional to "tapped density", but these are lab packings, not ASTM tap density.
- Best understanding: a Hausner ratio of about 1.1 to 1.25 gives about 0.50 to 0.56 g/cm3.

**Particle size**

| Powder | d10 | d50 | d90 | Source |
|---|---|---|---|---|
| EOS PA2200 (MAG/07.04, Malvern laser diffraction) | 40 um | **58 um** | 90 um | EOS |
| EOS PA2200 (2009 sheet, ISO 13320) | | 56 um average | | EOS |
| PA2200, volume basis | 46 um | 61 um | 81 um | Zhao, Wudy & Drummer 2018 |
| PA2200 | 36.5 um | 50.9 um | 66.3 um | Ziegelmeier et al. 2013 |
| Sinterit PA12 Smooth (ISO 13320) | | **38 um** mean | | Range 19 to 90 um. No bulk density published. |

**Powder-bed thermal conductivity** (Yuan, Bourell & Diller 2011: transient plane source, in N2, fresh powder, 40 to 170 C)
- At 0.456 g/cc: k = (T - 273)/10000 + 0.0888 W/m K. This gives **0.093 at 40 C and 0.106 at 170 C**, and about 0.091 at 25 C (extrapolated).
- At 0.547 g/cc the intercept is 0.0938. At 0.560 g/cc it is 0.0962.
- "Part cake" (powder previously heated to 170 C, 0.566 g/cc): k = (T - 273)/10000 + 0.0952.
- Bulk laser-sintered PA12: 0.26 W/m K at room temperature.
- Yuan, Bai, Chua et al. 2016 (PA2200): powder **0.12 +/- 0.04 W/m K**, described as a weak function of temperature.
- Sintered parts (EOS, DIN 52616): 0.144 W/m K perpendicular to the layers and 0.127 parallel to the layers.

**Specific heat**
- EOS PA2200 sheet: **2.35 J/g K** (DIN 51005). No temperature is stated.
- Yuan 2011 used a *handbook-derived linear relation* (Mark, *Physical Properties of Polymers Handbook*) rather than a measurement:
  - cp = 1.6952 + (T - 300)(2.4709 - 1.6952)/100 kJ/kg K, for 313 to 400 K.
  - cp = 2.4709 + (T - 400)(3.2786 - 2.4709)/200, for 401 to 443 K.
  - This gives **1.68 at 25 C, 2.47 at 127 C and 2.64 at 170 C**. This is evidently where the assumed 1.7 to 2.6 comes from.
- Yuan 2016 measured cp(T) by modulated DSC and found it linear with temperature, but gives the values only in a figure.
- Best understanding (UNVERIFIED, NETZSCH pages blocked): the NETZSCH polymer database lists PA12 at about 1.17 to 1.26 J/g K, presumably near room temperature. If that holds, the 25 C end of the assumed curve could be high by up to about 30%.
- DSC cp excludes latent heat. Add the crystallisation enthalpy separately in a cooling model.

**Crystallisation on cooling**
- Yuan 2016 (PA2200, DSC at 10 C/min, in air):
  - Onset **155.7 C**, peak **150.9 C**, **delta Hc = 50.0 J/g**.
  - Melting: onset 180.9 C, peak 187.7 C, delta Hm = 107.2 J/g.
- Zhao, Wudy & Drummer 2018 (PA2200, in N2), onset T_ic by cooling rate:

  | Cooling rate (K/min) | 20 | 5 | 2 | 1 | 0.5 | 0.2 |
  |---|---|---|---|---|---|---|
  | Onset T_ic (C) | 156.4 | 161.8 | 164.9 | 167.4 | 168.0 | 170.0 |

  - Their table entry for 10 K/min (169.5 C) is out of sequence and is probably a typo.
  - They note the build chamber at 172 C and part removal at 150 C, and that the material crystallises in that range.
- EOS (2004 sheet): Tm 184 C, delta Hm about 115 J/g, Tc 138 C (DSC rate not given).

**Source**

- https://www.amf.uzh.ch/dam/jcr:59a8b14a-c212-4693-8443-d5e543aeabe2/Material-Data-PA2200-ENGLISH.pdf (EOS product information, MAG/07.04)
- https://epfl.ch/schools/sti/ateliers/wp-content/uploads/2019/07/sls_PA2200_EOS-1.pdf (EOS MDS, AHO/01.09)
- https://www.eos.info/polymer-solutions/polymer-materials/data-sheets/mds-pa-2200 (current EOS page: Tm 176 C, part density 0.93 g/cm3. No powder data visible.)
- https://utw10945.utweb.utexas.edu/Manuscripts/2011/2011-32-Yuan.pdf (Yuan, Bourell, Diller, "Thermal Conductivity Measurements of Polyamide 12", SFF Symposium 2011, pp. 427-437)
- https://pmc.ncbi.nlm.nih.gov/articles/PMC6432175/ (Yuan S., Bai J., Chua C.K., Wei J., Zhou K., *Polymers* 2016, 8(10):370, doi:10.3390/polym8100370)
- https://pmc.ncbi.nlm.nih.gov/articles/PMC6415035/ (Zhao M., Wudy K., Drummer D., *Polymers* 2018, 10(2):168, doi:10.3390/polym10020168)
- https://utw10945.utweb.utexas.edu/Manuscripts/2013/2013-28-Ziegelmeier.pdf (Ziegelmeier et al., SFF 2013)
- https://sinterit.com/wp-content/uploads/2024/03/EN_PA12_Smooth_LISAX_2024.pdf
- https://sinterit.com/wp-content/uploads/2022/02/Sinterit-Powders_Specification-PA12-Smooth-1.pdf

**Quote/numbers:** see the numbers above. Each one was read directly from the opened PDFs or HTML tables.

**Confidence:**
- High: bulk density, particle sizes, k(T), Tc/delta Hc.
- Medium: cp (handbook-based relation, single EOS value, unverified room-temperature measurement).
- Low: tap density.

---

## B9. Gas permeability of a packed fine-powder bed, and the Kozeny-Carman form

**Verified answer**

**Measured value (closest analogue found)**
- Soda-lime glass microspheres, d_mean = 42 um (sigma 7 um), porosity 0.36 +/- 0.02.
- Darcy permeability measured with water flow: **k = (1.21 +/- 0.07) x 10^-12 m^2**.
- Kozeny-Carman predicted 1.12 x 10^-12 m^2, and a simulation gave 9.5 x 10^-13 m^2. This was reproduced here: KC gives 1.116e-12.
- No measured Darcy permeability for a PA12 (or similar polymer) powder bed was found: **UNVERIFIED for PA12**.

**Kozeny-Carman form** (as used in that paper)
- k = d^2 eps^3 / [180 (1 - eps)^2]
- For a polydisperse, non-spherical powder, use the Sauter mean d32 and multiply by phi_s^2, where phi_s is the sphericity. Ziegelmeier 2013 gives phi_s = 0.89 for PA2200.
- At higher velocities use Ergun: dP/L = 150 mu U (1 - eps)^2/(eps^3 d^2) + 1.75 rho U^2 (1 - eps)/(eps^3 d).

**Estimate for a PA12 bed** (computed here, not measured)
- Use eps = 1 - 0.445 = 0.555 (packing fraction 0.445 from B8).

  | d | k (m^2) |
  |---|---|
  | 40 um | 7.7e-12 |
  | 50 um | 1.2e-11 |
  | 58 um | 1.6e-11 |

  Applying phi_s^2 = 0.79 multiplies these by 0.79.
- **Expect k of about 0.6 to 1.5 x 10^-11 m^2** for loose PA12. A tapped bed (eps about 0.45 to 0.50) falls to about 0.35 to 0.7 x 10^-11.
- Worked example: air at 170 C flowing at 1 mm/s through 100 mm of bed with k = 1e-11 gives dP of about 250 Pa.
- Slip flow is negligible.
  - Air's mean free path is 67 nm at 25 C and 1 atm, 99 nm at 170 C, and 0.47 um at 170 C and 21 kPa absolute.
  - Pores are about 10 to 20 um, so Kn < 0.05 even under strong vacuum.

**Source**

- https://arxiv.org/pdf/1202.3818 (Xiao, Stone, Attinger, "Source-like solution for radial imbibition into a homogeneous semi-infinite porous medium", 2012. The published journal version was not opened.)
- https://utw10945.utweb.utexas.edu/Manuscripts/2013/2013-28-Ziegelmeier.pdf (sphericity)

**Quote/numbers:** k = (1.21 +/- 0.07) x 10^-12 m^2; KC 1.12 x 10^-12 m^2; d = 42 um; eps = 0.36.

**Confidence:**
- High for the glass-bead measurement and the KC form.
- Medium for the PA12 estimate. Measure it: a simple Darcy rig on the actual powder is cheap and recommended.

---

## B10. PTFE needle felt filter media

**Verified answer**

- W. L. Gore PTFE felt filter bag (style 8328, and LOW DRAG 8378), ePTFE membrane on PTFE needlefelt:
  - **830 g/m2** (24.5 oz/yd2)
  - **1.07 mm** thick (8328 sheet)
  - **260 C continuous, 274 C maximum surge**
  - Woven PTFE scrim
  - Under 2% shrinkage at 260 C over 2 h
- **Air permeability: UNVERIFIED.** The Gore sheets do not list it, and no plain-felt manufacturer datasheet with permeability could be opened.
- Best understanding:
  - Plain PTFE needlefelt is about 15 to 35 cfm/ft2 at 0.5 in w.c. A patent snippet (not opened) cites "at least 30 cfm/ft2" as the preferred felt.
  - ePTFE-membrane laminates are about 3 to 8 cfm/ft2.
  - Conversion: 1 cfm/ft2 at 0.5 in w.c. (124.5 Pa) = 0.508 cm/s = 3.05 L/dm2/min at 124.5 Pa, which is about 4.9 L/dm2/min at 200 Pa assuming linear (Darcy) behaviour.

**Source**

- https://kr.gore.com/system/files/2019-08/GORE_Filter_Bag_Datasheet_8328_PTFE_Felt_830_0719.pdf
- https://www.gore.com/sites/default/files/resources/pdf/2025-07/gore-low-drag-filter-bag-8378-ptfe-felt-datasheet-us.pdf

**Quote/numbers:** 830 g/m2; 1.07 mm (0.042 in); 260 C (500 F) continuous; 274 C (525 F) surge.

**Confidence:** High for weight, thickness and temperatures. **Low** for air permeability. Ask the supplier for the Frazier value (ASTM D737) of the exact felt.

---

## B11. Ceramic fibre blanket: health classification and AES/bio-soluble wool

**Verified answer**

- **IARC (Monograph Vol. 81, 2002):** refractory ceramic fibres (RCF) are **Group 2B**, possibly carcinogenic to humans. The animal evidence is "sufficient" and the human evidence "inadequate".
  - Insulation glass wool, continuous glass filament, rock wool and slag wool are Group 3.
  - The same evaluation found **inadequate evidence in experimental animals** for "newly developed, less biopersistent fibres including the alkaline earth silicate (X-607) wool". X-607 is the AES family that Superwool belongs to.
- **AES / "bio-soluble" / low-biopersistence wool** is an alkaline-earth silicate fibre, mainly SiO2 with CaO/MgO. It dissolves in lung fluid fast enough to qualify for exoneration.
- **Morgan Superwool Plus blanket:**
  - **Classification temperature 1200 C, continuous use 1050 C**, melting point 1325 C.
  - Composition: SiO2 62-68%, CaO 26-32%, MgO 3-7%.
  - Densities: 96, 128 and 160 kg/m3.
  - Thermal conductivity about 0.05 W/m K at 200 C (96 kg/m3, ASTM C201).
  - Morgan states that Superwool is not classified as carcinogenic by IARC or nationally, and that it meets **Note Q of EU Regulation EC 1272/2008 (CLP)**, so it is exonerated from hazard classification and labelling in Europe.
- **EU classification of RCF:** Carc. 1B (CLP Annex VI, index 650-017-00-8), and an SVHC since 2011. Status: **UNVERIFIED** here (ECHA documents returned HTTP 403). It is cited from search-result text only.

**Source**

- https://inchem.org/documents/iarc/vol81/81.html (IARC Summaries & Evaluations, Vol. 81)
- https://morganthermalceramics.com/media/5855/3-superwool-plus-blanket.pdf (datasheet code BL.01, 18 Apr 2025)

**Quote/numbers:** IARC "Refractory ceramic fibres (Group 2B)". Superwool Plus: 1200 C classification, 1050 C continuous use.

**Confidence:** High for the IARC grouping and Superwool data. Medium for the EU Carc. 1B status.

---

## B12. Emissivity of bare 6061 aluminium and of G10/FR4

**Verified answer.** These are generic values from the Optris (IR thermometer manufacturer) table. That table is compiled from Bramson's *Infrared Radiation* handbook, Wolfe & Zissis' *The Infrared Handbook*, and others. They are LWIR normal emissivities, not alloy-specific, total hemispherical values.

| Material and condition | Temperature | Emissivity |
|---|---|---|
| Aluminium, as received (plate or sheet) | 100 C | **0.09** |
| Aluminium, rough surface | 20 to 50 C | 0.06 to 0.07 |
| Aluminium, polished | 50 to 100 C | 0.04 to 0.06 |
| Aluminium, roughened | 27 C | 0.18 |
| Aluminium, strongly oxidised | 50 to 500 C | 0.2 to 0.3 |
| Glass-fibre laminate (printed circuit board), the closest entry to G10/FR4 | 70 C | **0.91** |

- For mill-finish or lightly oxidised 6061, use **about 0.05 to 0.10**. Use 0.2 to 0.3 only for a heavily oxidised surface.
- No 6061-specific or G10-specific measured value from a peer-reviewed or NASA source was found: **UNVERIFIED** at that level.

**Source**

- https://optris.com/us/technology/emissivity-table/

**Quote/numbers:** Aluminum, as received, plate, 100 C: 0.09. Plastic glass fibre laminate (printed circuit board), 70 C: 0.91.

**Confidence:** Medium. Radiation is minor for bare aluminium. For a reliable value, measure with a contact probe next to emissivity tape.

---

## B13. Dynamic viscosity of air

**Verified answer:** the assumed values are fine.

| T | Sutherland (beta = 1.458e-6, S = 110.4 K) | NIST Lemmon-Jacobsen 2004, 1 atm | Assumed value |
|---|---|---|---|
| 25 C | 1.837e-5 Pa s | 1.845e-5 | 1.85e-5 |
| 100 C | 2.173e-5 | 2.190e-5 | 2.17e-5 |
| 170 C | 2.457e-5 | 2.485e-5 | 2.45e-5 |

- The Sutherland form is mu = 1.458e-6 T^1.5/(T + 110.4), which is equivalent to mu0 = 1.716e-5 Pa s at 273.15 K.
- The NIST values come from implementing Eq. (1)-(3) with the Table I-III coefficients for air: M = 28.9586, sigma = 0.360 nm, eps/k = 103.3 K. The residual term at 1 atm is about 0.01 uPa s.
- All assumed values are within 1.4% of NIST.
- Caution: the NASA Glenn "Beginner's Guide" page gives mu0 = 3.62e-7 lb s/ft2 at 518.7 R. That is about 3% low, giving 1.780e-5 at 25 C. Do not use it.

**Source**

- https://trc.nist.gov/refprop/FAQ/NAO.PDF (Lemmon & Jacobsen, *Int. J. Thermophys.* 25(1), 2004)
- https://ntrs.nasa.gov/api/citations/19770009539/downloads/19770009539.pdf (U.S. Standard Atmosphere 1976. The scanned OCR text only confirms S = 110.4 K, via the appended errata note. The beta value is the standard USSA constant and was not readable from the OCR.)
- https://www.grc.nasa.gov/www/BGH/viscosity.html (shows the inconsistent mu0)

**Quote/numbers:** see the table.

**Confidence:** High.

---

## B14. Formlabs Fuse 1 cooldown / HP Jet Fusion fast cooling

Skipped as instructed; you already have these.

---

## B15. CFSensor XGZP6847A, -100 to 0 kPa with 0.5-4.5 V output at 5 V

**Verified answer**

- **Part number: `XGZP6847A100KPGN`** (5 V). The 3.3 V version is `XGZP6847A100KPGN33`, with 0.2-2.7 V output.
  - Order code: series, then `A` (analog), `100`, `KP` (kPa), `GN` ("Negative ~0"), then an optional `33` for 3.3 V.
- **Transfer function:**
  - 0.5 V = -100 kPa and 4.5 V = 0 kPa, so P = (Vout - 4.5)/0.04 kPa (K = 0.04 V/kPa at 5 V).
  - The output is **ratiometric** to the supply.
- **Supply:** 4.75 / 5.0 / 5.25 V. More than 6.5 V or 5 mA may destroy the IC.
- **Current consumption:** 1.8 mA typical.
- **Total accuracy:** **+/-2% FSS** for ranges 10 kPa < P <= 200 kPa, which covers this part. That is +/-2 kPa (+/-2.5% FSS applies to ranges at or below 10 kPa or above 200 kPa).
- **Long-term stability:** +/-0.5% FSS (1000 h at 25 C).
- **Response time (T90):** 5 ms typical.
- **Temperatures:** compensated 0 to 60 C; operating -30 to 105 C; storage -40 to 125 C.
- **Pressure limits** (for ranges between 5 and 200 kPa): overpressure 2.5x FSS, burst 3x FSS.
- **Media:** non-corrosive gas or air only.
- **Mounting note:** keep the sensor below 60 C (outside its compensated range otherwise) and away from light. The datasheet notes that the output changes under light.

**Source**

- https://cfsensor.com/wp-content/uploads/2026/09/XGZP6847A-Pressure-Sensor-V2.8.pdf (datasheet V2.8, 2026-09-04, linked from https://cfsensor.com/product/xgzp6847a/)
- The older V2.7 link (https://cfsensor.com/wp-content/uploads/2022/11/XGZP6847A-Pressure-Sensor-V2.7.pdf) now redirects to the homepage.

**Quote/numbers:**
- Pressure range table: "-100 ~0 ... XGZP6847A100KPGN / XGZP6847A100KPGN33"
- Current 1.8 mA; T90 5 ms; total accuracy +/-2% FSS
- 5 V conversion formula: Pressure = (output - 4.5)/K

**Confidence:** High.
