"""Heat: thermistors, the PID, verify_heater, the MCU's own limits, ramps, the heater group and the autotune.

Everything runs against simulated plants (one lumped mass with a dead time) and simulated sensors with a fixed
random seed. These tests say the control and safety logic hold together on that model; they don't say anything
about Tenth's real heaters, powder or lamps, which haven't been built.
"""

import math
import pathlib

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


from xeroform.job.klipper import cooldown
from xeroform.job.profile import HEATER_GROUPS, Process, builtin_profile
from xeroform.machine.commands import MOTION
from xeroform.machine import thermal as th
from xeroform.machine.thermal import (
    GUESSED_PLANTS,
    PID,
    REPORT_S,
    HeaterChannel,
    HeaterFault,
    HeaterGroup,
    HeaterModel,
    IRSensor,
    McuHeaterGuard,
    RampPlan,
    RelayTuner,
    SensorModel,
    ThermalError,
    ThermalRig,
    Thermistor,
    VerifyHeater,
    autotune_model,
    check_wiring,
)

# Gains the relay autotune gives on the guessed plants (piston at 160 C, walls and lamps at 140 C; tests below
# find them again).
PISTON_GAINS = (13.5, 0.20, 225.0)
WALL_GAINS = (21.0, 0.42, 265.0)
LAMP_GAINS = (9.7, 0.70, 34.0)


def piston_rig(seed=1, noise=0.3, temp=None, names=("p",), plant="piston", **sensor_kw):
    plants = {n: HeaterModel(**GUESSED_PLANTS[plant], temp=temp) for n in names}
    sensors = {n: SensorModel(tau_s=2.0, noise_c=noise, seed=seed + i, **sensor_kw) for i, n in enumerate(names)}
    if temp is not None:
        for s in sensors.values():
            s.temp = temp
    return ThermalRig(plants, sensors)


def run(group, rig, seconds, dt=REPORT_S, plan=None, t0=0.0, on_step=None, stop_on_fault=True):
    """Close the loop for `seconds`. Returns (time, {name: true temps}, {name: duties}) arrays."""
    t, temps = t0, {n: s.read_c() for n, s in rig.sensors.items()}
    times, true, duty = [], {n: [] for n in rig.plants}, {n: [] for n in rig.plants}
    while t < t0 + seconds - 1e-9:
        if plan is not None:
            group.set_targets(plan(t))
        d = group.update(t, temps)
        temps = rig.step(dt, d)
        t += dt
        times.append(t)
        for n, p in rig.plants.items():
            true[n].append(p.temp)
            duty[n].append(d.get(n, 0.0))
        if on_step is not None:
            on_step(t, group, rig)
        if stop_on_fault and group.fault is not None:
            break
    return np.array(times), {n: np.array(v) for n, v in true.items()}, {n: np.array(v) for n, v in duty.items()}


def one_heater(gains=PISTON_GAINS, max_temp=175.0, group="piston", **kw):
    return HeaterGroup([HeaterChannel("p", group, *gains, max_temp=max_temp, **kw)])


# ---------------------------------------------------------------- thermistor


def test_groups_are_the_profiles_groups():
    assert th.HEATER_GROUPS == HEATER_GROUPS


def test_thermistor_reads_100k_at_25c_through_the_4k7_pullup():
    t = Thermistor()
    assert t.resistance(25.0) == pytest.approx(100_000)
    assert t.adc_from_temp(25.0) == round(100_000 / 104_700 * 65535) == 62593
    assert t.temp_from_adc(62593) == pytest.approx(25.0, abs=0.01)
    assert isinstance(t.adc_from_temp(25.0), int) and isinstance(t.temp_from_adc(62593), float)


def test_thermistor_round_trips_temperature_within_a_fraction_of_a_degree():
    t = Thermistor()
    temps = np.linspace(-20, 300, 6401)
    back = t.temp_from_adc(t.adc_from_temp(temps))
    assert np.abs(back - temps).max() < 0.05  # one ADC step is under 0.06 C anywhere in this range


def test_thermistor_round_trips_adc_values_exactly():
    raw = np.arange(500, 65000, 7)
    assert (Thermistor().adc_from_temp(Thermistor().temp_from_adc(raw)) == raw).all()
    t = Thermistor(inline=200.0)  # 200 ohm in series: nothing can read under 200/4900 of full scale
    floor = 200 / 4900 * 65535
    above = raw[raw > floor + 1]
    assert (t.adc_from_temp(t.temp_from_adc(above)) == above).all()
    assert t.temp_from_adc(int(floor) - 5) == math.inf


def test_thermistor_is_monotonic_both_ways():
    rng = np.random.default_rng(7)
    for _ in range(20):
        t = Thermistor(beta=rng.uniform(3000, 4500), r25=rng.uniform(10e3, 500e3), pullup=rng.uniform(1e3, 10e3))
        temps = np.sort(rng.uniform(-30, 320, 500))
        raw = t.adc_from_temp(temps)
        assert (np.diff(raw) <= 0).all()  # hotter reads lower
        back = t.temp_from_adc(np.arange(1, 65535))
        finite = np.isfinite(back)
        assert (np.diff(back[finite]) < 0).all()
        assert finite[: np.argmax(finite)].sum() == 0 and finite[np.argmax(finite) :].all()  # inf only at the hot end


def test_shorted_and_unplugged_thermistors_read_far_outside_any_limit():
    t = Thermistor()
    assert t.temp_from_adc(0) == math.inf
    assert t.temp_from_adc(65535) == -273.15
    assert list(t.temp_from_adc(np.array([0, 65535]))) == [math.inf, -273.15]


def test_beta_from_two_datasheet_points():
    real = Thermistor(beta=4267.0, r25=100_000)
    t = Thermistor.from_points(25.0, real.resistance(25.0), 150.0, real.resistance(150.0))
    assert t.beta == pytest.approx(4267.0)
    assert t.temp_from_adc(real.adc_from_temp(200.0)) == pytest.approx(200.0, abs=0.05)
    with pytest.raises(ThermalError):
        Thermistor.from_points(25, 1000, 25, 2000)
    for bad in ({"beta": 0}, {"r25": -1}, {"pullup": math.nan}, {"adc_max": 10}, {"inline": -1}):
        with pytest.raises(ThermalError):
            Thermistor(**bad)


# ---------------------------------------------------------------- MCU limits


def test_adc_window_lets_every_safe_reading_through_and_stops_every_hot_or_cold_one():
    t = Thermistor()
    lo, hi = t.adc_window(0.0, 174.0)
    inside = t.adc_from_temp(np.linspace(0.05, 173.95, 20000))
    assert ((inside >= lo) & (inside <= hi)).all()
    assert (t.adc_from_temp(np.linspace(174.0, 400.0, 5000)) < lo).all()
    assert (t.adc_from_temp(np.linspace(-60.0, 0.0, 5000)) > hi).all()
    assert not lo <= 0 <= hi and not lo <= 65535 <= hi  # shorted or unplugged
    with pytest.raises(ThermalError):
        t.adc_window(100, 50)


def test_mcu_guard_needs_several_bad_readings_in_a_row():
    g = McuHeaterGuard(1000, 60000, range_check_count=4)
    g.set_pwm(0, 30000)
    for clock, raw in enumerate([500, 500, 500, 2000, 500, 500, 500], start=1):  # a glitch resets the count
        g.adc(clock, raw)
    assert g.shutdown is None and g.output == 30000
    g.adc(8, 500)
    assert g.shutdown == th.MCU_ADC and g.output == 0
    g.set_pwm(9, 65535)
    assert g.output == 0  # nothing switches a heater back on after a shutdown


def test_mcu_guard_turns_a_heater_off_when_the_host_goes_quiet():
    g = McuHeaterGuard(0, 65535, max_duration=1000)
    g.set_pwm(0, 20000)
    g.poll(1000)
    assert g.shutdown is None
    g.set_pwm(900, 20000)
    g.poll(1899)
    assert g.shutdown is None
    g.poll(1901)
    assert g.shutdown == th.MCU_PWM and g.output == 0
    idle = McuHeaterGuard(0, 65535, max_duration=1000)
    idle.poll(10**6)  # an output left at 0 never times out
    assert idle.shutdown is None


def test_channel_gives_the_mcu_its_config_fields():
    c = HeaterChannel("build_piston", "piston", *PISTON_GAINS, max_temp=175.0, max_power=0.8)
    a = c.analog_in_config(3)
    assert a == {
        "oid": 3,
        "sample_ticks": round(0.3 * 180_000_000),
        "min_value": Thermistor().adc_window(0.0, 174.0)[0],
        "max_value": Thermistor().adc_window(0.0, 174.0)[1],
        "range_check_count": 4,
    }
    p = c.pwm_config(4)
    assert p == {"oid": 4, "max_duration": 540_000_000, "shutdown_value": 0} and p["max_duration"] < 2**32
    assert c.pwm_value(1.0) == round(0.8 * 65535) and c.pwm_value(-1) == 0 and c.pwm_value(0.5) == 32768
    lamps = HeaterChannel("lamps", "lamps", *LAMP_GAINS, sensor=IRSensor())
    with pytest.raises(ThermalError):
        lamps.analog_in_config(5)
    # the fields are exactly the MOTION dictionary's, so the service can send them as they are
    for name, fields in (("config_analog_in", a), ("config_pwm", p), ("set_pwm", {"oid": 4, "clock": 9, "value": 1})):
        assert MOTION.decode(MOTION.encode(name, **fields)) == [(name, fields)]


def test_mcu_alone_stops_a_stuck_heater_before_the_sensor_passes_max_temp():
    """The host is gone (or wrong); only the MCU's ADC window is left. The switch is stuck on."""
    ch = HeaterChannel("p", "piston", *PISTON_GAINS, max_temp=175.0)
    guard = ch.mcu_guard()
    rig = piston_rig(temp=150.0, noise=0.3)
    rig.plants["p"].stuck_on = True
    clock, t, sensor_max = 0, 0.0, 0.0
    while guard.shutdown is None and t < 600:
        rig.step(REPORT_S, {"p": 0.0})
        t += REPORT_S
        clock += round(REPORT_S * th.MOTION_HZ)
        guard.set_pwm(clock, 0)
        guard.adc(clock, rig.sensors["p"].read_raw())
        sensor_max = max(sensor_max, rig.sensors["p"].temp)
    assert guard.shutdown == th.MCU_ADC
    assert 173.0 < sensor_max < 175.0
    # A switch that is really stuck keeps heating after the MCU gives up: only the heater relay or a thermal
    # fuse stops that. The MCU's job ends at saying so.


def test_mcu_window_never_trips_while_a_good_heater_holds_its_target():
    group, rig = one_heater(), piston_rig(seed=3)
    guards = {"p": group.channels[0].mcu_guard()}

    def watch(t, g, r):
        guards["p"].adc(round(t * th.MOTION_HZ), r.sensors["p"].read_raw())

    run(group, rig, 3600, on_step=watch, plan=lambda t: {"piston": 170.0})
    assert group.fault is None and guards["p"].shutdown is None


# ---------------------------------------------------------------- PID


def test_pid_gains_are_in_klippers_units():
    assert PID(255.0, 0, 0).update(0.0, 169.0, 170.0) == pytest.approx(1.0)
    assert PID(127.5, 0, 0).update(0.0, 169.0, 170.0) == pytest.approx(0.5)
    assert PID(255.0, 0, 0, max_power=0.4).update(0.0, 100.0, 170.0) == 0.4


def test_pid_output_and_integral_always_stay_in_bounds():
    rng = np.random.default_rng(11)
    for _ in range(50):
        pid = PID(*rng.uniform(0, 300, 3), max_power=rng.uniform(0.1, 1.0), integral_band=rng.choice([None, 10.0]))
        t = 0.0
        for _ in range(300):
            t += rng.uniform(0.01, 2.0)
            out = pid.update(t, rng.uniform(-50, 300), rng.choice([0.0, rng.uniform(0, 250)]))
            assert 0.0 <= out <= pid.max_power
            assert 0.0 <= pid.integral <= pid.integral_max + 1e-9


def test_pid_target_zero_is_off_and_clears_the_integral():
    pid = PID(*PISTON_GAINS)
    for k in range(100):
        pid.update(k * 0.3, 160.0, 170.0)
    assert pid.integral > 0
    assert pid.update(30.3, 160.0, 0.0) == 0.0 and pid.integral == 0.0


def test_pid_gives_no_derivative_kick_when_the_target_jumps():
    pid = PID(*PISTON_GAINS)
    for k in range(50):
        pid.update(k * 0.3, 100.0, 100.0)
    out = pid.update(15.0, 100.0, 130.0)
    assert pid.rate == 0.0
    assert out == pytest.approx(min(1.0, (PISTON_GAINS[0] * 30 + PISTON_GAINS[1] * pid.integral) / 255))


def test_pid_integral_doesnt_wind_up_while_the_output_is_pinned():
    pid = PID(*PISTON_GAINS)
    for k in range(12000):  # an hour at full power, stuck at 25 C
        assert pid.update(k * 0.3, 25.0, 170.0) == 1.0
    assert pid.integral == 0.0


def test_pid_never_acts_on_a_broken_reading():
    pid = PID(*PISTON_GAINS)
    pid.update(0.0, 100.0, 170.0)
    for bad in (math.nan, math.inf, -math.inf):
        assert pid.update(0.3, bad, 170.0) == 0.0
    assert math.isfinite(pid.update(0.6, 101.0, 170.0))


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_pid_holds_170c_within_2c_with_noise_and_lag(seed):
    group, rig = one_heater(), piston_rig(seed=seed, noise=0.3)
    times, true, _ = run(group, rig, 2.5 * 3600, plan=lambda t: {"piston": 170.0})
    temp = true["p"]
    assert group.fault is None
    assert temp.max() < 172.0  # a cold step straight to 170: well under the 175 C max_temp
    reached = times[np.argmax(temp >= 169.0)]
    assert reached < 900  # 145 C at ~0.5 C/s and a soft landing
    hold = temp[times > reached + 900]
    assert np.abs(hold - 170.0).max() < 2.0
    assert abs(hold.mean() - 170.0) < 0.3
    assert group.in_window()


def test_klippers_plain_pid_overshoots_a_cold_step_but_not_a_ramp():
    """Why HeaterChannel has integral_band=10 and why Tenth warms through a RampPlan."""
    step, rig = one_heater(integral_band=None, smooth_time=1.0, max_temp=200.0), piston_rig(seed=4)
    _, true, _ = run(step, rig, 3600, plan=lambda t: {"piston": 170.0})
    banded, rig = one_heater(max_temp=200.0), piston_rig(seed=4)
    _, true_banded, _ = run(banded, rig, 3600, plan=lambda t: {"piston": 170.0})
    assert true["p"].max() > true_banded["p"].max() + 1.5
    plan = RampPlan({"piston": 170.0})
    ramped, rig = one_heater(integral_band=None, smooth_time=1.0), piston_rig(seed=4)
    times, true, _ = run(ramped, rig, plan.preheat_s + 3600, plan=plan.warmup_targets)
    assert ramped.fault is None and true["p"].max() < 172.5
    assert np.abs(true["p"][times > plan.preheat_s + 1200] - 170).max() < 2.0


# ---------------------------------------------------------------- autotune


def test_relay_autotune_matches_theory_on_a_plant_with_no_lag():
    """No lag, no sensor delay, no noise: the relay switches exactly at target and target - h."""
    plant = HeaterModel(heat_capacity=350.0, loss=0.4, max_watts=200.0)
    r = autotune_model(plant, 160.0, dt=0.05, hysteresis=5.0, smooth_time=1e-6)
    assert r.amplitude == pytest.approx(2.5, abs=0.05)
    tau, full = plant.tau, plant.steady_temp(1.0)
    heat = tau * math.log((full - 155.0) / (full - 160.0))
    cool = tau * math.log((160.0 - 25.0) / (155.0 - 25.0))
    assert r.tu == pytest.approx(heat + cool, rel=0.01)
    assert r.ku == pytest.approx(4 * 0.5 / (math.pi * r.amplitude))
    assert (r.kp, r.ki, r.kd) == pytest.approx(
        (0.6 * r.ku * 255, 0.6 * r.ku / (r.tu / 2) * 255, 0.6 * r.ku * r.tu / 8 * 255)
    )


@pytest.mark.parametrize("seed", [1, 5])
def test_autotune_finds_gains_that_hold_within_spec(seed):
    plant = HeaterModel(**GUESSED_PLANTS["piston"])
    r = autotune_model(plant, 160.0, SensorModel(tau_s=2.0, noise_c=0.3, seed=seed), max_temp=174.0)
    assert r.kp > 0 and r.ki > 0 and r.kd > 0 and 30 < r.tu < 600
    assert max(p[1] for p in r.peaks) < 174.0  # tuned well under max_temp
    group, rig = one_heater((r.kp, r.ki, r.kd)), piston_rig(seed=seed + 10)
    times, true, _ = run(group, rig, 2.5 * 3600, plan=lambda t: {"piston": 170.0})
    assert group.fault is None and true["p"].max() < 175.0
    reached = times[np.argmax(true["p"] >= 169.0)]
    assert np.abs(true["p"][times > reached + 900] - 170.0).max() < 2.0
    assert r.kp == pytest.approx(PISTON_GAINS[0], rel=0.15)  # the gains used across this file


def test_autotune_too_close_to_max_temp_stops_itself():
    plant = HeaterModel(**GUESSED_PLANTS["piston"])
    with pytest.raises(HeaterFault) as e:
        autotune_model(plant, 171.0, SensorModel(tau_s=2.0), max_temp=174.0)
    assert e.value.kind == th.OVER_TEMP
    with pytest.raises(ThermalError):
        RelayTuner(180.0, max_temp=175.0)
    with pytest.raises(ThermalError):
        RelayTuner(160.0).result()


def test_autotune_gives_up_on_a_heater_that_never_swings():
    plant = HeaterModel(**GUESSED_PLANTS["piston"])
    plant.open_circuit = True
    with pytest.raises(HeaterFault) as e:
        autotune_model(plant, 160.0, timeout_s=1800)
    assert e.value.kind == th.NOT_HEATING


def test_lamp_and_wall_gains_used_here_come_from_the_same_autotune():
    for plant, gains in (("walls", WALL_GAINS), ("lamps", LAMP_GAINS)):
        r = autotune_model(HeaterModel(**GUESSED_PLANTS[plant]), 140.0, SensorModel(tau_s=1.0, seed=2), max_temp=174)
        assert r.kp == pytest.approx(gains[0], rel=0.25)


# ---------------------------------------------------------------- verify_heater on its own


def settle_at(v, temp, target, seconds=10):
    for k in range(seconds):
        v.check(float(k), temp, target, 0.3)
    return float(seconds)


@pytest.mark.parametrize("temp, seconds", [(185.0, 12), (190.0, 24), (194.0, 120)])
def test_verify_heater_matches_klippers_documented_example(temp, seconds):
    """'target 200, hysteresis 5, max_error 120: 185 C for 12 s raises (or 24 s at 190, or 120 s at 194)'."""
    v = VerifyHeater(hysteresis=5, max_error=120)
    t = settle_at(v, 200.0, 200.0)
    for k in range(seconds - 1):
        v.check(t + k, temp, 200.0, 1.0)
    with pytest.raises(HeaterFault) as e:
        v.check(t + seconds - 1, temp, 200.0, 1.0)
    assert e.value.kind == th.OUT_OF_RANGE
    with pytest.raises(HeaterFault):  # latched
        v.check(t + seconds, 200.0, 200.0, 0.3)


def test_verify_heater_lets_a_slow_but_steady_warm_up_through():
    v = VerifyHeater(check_gain_time=20, heating_gain=2)
    for k in range(1000):
        v.check(float(k), 25.0 + 0.15 * k, 170.0, 1.0)  # 2 C every ~13 s, 145 C short at the start
    assert v.fault is None and not v.approaching


def test_verify_heater_trips_when_the_warm_up_stalls():
    v = VerifyHeater(check_gain_time=20, heating_gain=2)
    t = 0.0
    while t < 400:
        temp = min(25.0 + 0.5 * t, 100.0)
        try:
            v.check(t, temp, 170.0, 1.0)
        except HeaterFault as e:
            assert e.kind == th.NOT_HEATING and 150 + 16 <= t <= 150 + 22
            return
        t += 1.0
    pytest.fail("never tripped")


def test_verify_heater_never_trips_inside_its_hysteresis():
    rng = np.random.default_rng(5)
    v = VerifyHeater()
    for k in range(5000):
        v.check(float(k), 170.0 + rng.uniform(-4.9, 4.9), 170.0, rng.uniform(0, 1))
    assert v.fault is None


def test_verify_heater_host_side_limits():
    for temp, kind in ((180.0, th.OVER_TEMP), (-5.0, th.UNDER_TEMP), (math.nan, th.BAD_READING)):
        v = VerifyHeater(min_temp=0.0, max_temp=174.0)
        with pytest.raises(HeaterFault) as e:
            v.check(0.0, temp, 170.0)
        assert e.value.kind == kind


def test_verify_heater_spots_heating_with_the_output_off():
    v = VerifyHeater(check_gain_time=20, heating_gain=2, off_settle_s=10)
    for k in range(200):  # falling with the heater off: fine
        v.check(float(k), 200.0 - 0.1 * k, 170.0, 0.0)
    for k in range(50):  # holding, heater on
        v.check(200.0 + k, 172.0, 170.0, 0.4)
    for k in range(9):  # heat already on its way rises 6 C just after switching off: fine
        v.check(250.0 + k, 172.0 + 0.75 * k, 170.0, 0.0)
    for k in range(60):  # then falls
        v.check(259.0 + k, 178.0 - 0.05 * k, 170.0, 0.0)
    assert v.fault is None
    with pytest.raises(HeaterFault) as e:
        for k in range(100):  # rising again with the output still off
            v.check(319.0 + k, 175.0 + 0.2 * k, 170.0, 0.0)
    assert e.value.kind == th.HEATING_WHILE_OFF and 335 <= v._last_t <= 342  # 10 s settle + 2 C at 0.2 C/s
    off = VerifyHeater(check_off_rise=False)
    for k in range(200):
        off.check(float(k), 30.0 + 0.5 * k, 0.0, 0.0)
    assert off.fault is None


# ---------------------------------------------------------------- faults in the closed loop


def at_temp(gains=PISTON_GAINS, target=170.0, seed=2, minutes=20, **kw):
    """A heater that has been holding `target` for a while (started there)."""
    group, rig = one_heater(gains, **kw), piston_rig(seed=seed, temp=target)
    group.set_targets({"piston": target})
    times, _, _ = run(group, rig, minutes * 60)
    assert group.fault is None
    return group, rig, times[-1]


def test_open_heater_from_cold_trips_not_heating():
    group, rig = one_heater(), piston_rig()
    rig.plants["p"].open_circuit = True
    times, _, _ = run(group, rig, 900, plan=lambda t: {"piston": 170.0})
    assert group.fault is not None and group.fault.kind == th.NOT_HEATING
    assert times[-1] < 200  # 120 s check_gain_time, then the error count
    assert group.update(times[-1] + 0.3, {"p": 25.0}) == {"p": 0.0}


def test_heater_that_fails_while_hot_trips_out_of_range():
    group, rig, t = at_temp()
    rig.plants["p"].open_circuit = True
    times, true, _ = run(group, rig, 1800, t0=t)
    assert group.fault is not None and group.fault.kind == th.OUT_OF_RANGE
    assert times[-1] - t < 180 and true["p"][-1] > 150


def test_heater_stuck_on_while_hot_trips_before_max_temp():
    group, rig, t = at_temp()
    rig.plants["p"].stuck_on = True
    sensed = []
    _, true, _ = run(group, rig, 1800, t0=t, on_step=lambda t, g, r: sensed.append(r.sensors["p"].temp))
    assert group.fault is not None and group.fault.kind == th.OVER_TEMP
    assert max(sensed) < 175.0  # max_temp is a limit on what the sensor reads, as in Klipper
    assert true["p"].max() < 176.0  # the plate itself runs ~1 C ahead of its sensor here


@pytest.mark.parametrize("target", [120.0, 0.0])
def test_heater_stuck_on_well_under_its_limit_trips_heating_while_off(target):
    group, rig, t = at_temp(target=target, minutes=5) if target else (one_heater(), piston_rig(), 0.0)
    rig.plants["p"].stuck_on = True
    times, true, _ = run(group, rig, 1800, t0=t, plan=lambda _: {"piston": target})
    assert group.fault is not None and group.fault.kind == th.HEATING_WHILE_OFF
    assert true["p"].max() < max(target, 25.0) + 30.0


def test_thermistor_that_falls_off_trips_before_the_heater_overheats():
    group, rig, t = at_temp()
    rig.sensors["p"].attached = False
    times, true, _ = run(group, rig, 1800, t0=t)
    assert group.fault is not None and group.fault.kind == th.OUT_OF_RANGE
    assert times[-1] - t < 30 and true["p"].max() < 175.0


def test_unplugged_or_shorted_thermistor_trips_at_once_on_host_and_mcu():
    for attr, kind in (("wire_open", th.UNDER_TEMP), ("shorted", th.OVER_TEMP)):
        group, rig, t = at_temp(minutes=2)
        guard = group.channels[0].mcu_guard()
        setattr(rig.sensors["p"], attr, True)
        times, _, _ = run(group, rig, 10, t0=t)
        assert group.fault.kind == kind and times[-1] - t < 1.0
        for k in range(4):
            guard.adc(k, rig.sensors["p"].read_raw())
        assert guard.shutdown == th.MCU_ADC


def test_swapped_sensor_wires_between_two_heaters_trip_before_anything_overheats():
    chans = [
        HeaterChannel("build_piston", "piston", *PISTON_GAINS),
        HeaterChannel("build_walls", "walls", *WALL_GAINS),
    ]
    group = HeaterGroup(chans)
    rig = ThermalRig(
        {
            "build_piston": HeaterModel(**GUESSED_PLANTS["piston"]),
            "build_walls": HeaterModel(**GUESSED_PLANTS["walls"]),
        },
        {n: SensorModel(tau_s=2.0, noise_c=0.3, seed=i) for i, n in enumerate(("build_piston", "build_walls"))},
        wiring={"build_piston": "build_walls", "build_walls": "build_piston"},
    )
    plan = RampPlan({"piston": 170.0, "walls": 150.0})
    _, true, _ = run(group, rig, 4 * 3600, plan=plan.warmup_targets)
    assert group.fault is not None, "swapped wiring went unnoticed"
    assert group.fault.kind in (th.HEATING_WHILE_OFF, th.NOT_HEATING, th.OUT_OF_RANGE)
    assert max(v.max() for v in true.values()) < 175.0


def pulse_test(rig, seconds=180.0, dt=1.0):
    """Each heater alone at full power from cold; how much each channel's sensor rose."""
    rises = {}
    for h in rig.plants:
        for p in rig.plants.values():
            p.temp = p.ambient
            p._queue.clear()
            p._arriving = 0.0
        for s in rig.sensors.values():
            s.temp = s.ambient
        start = {n: s.read_c() for n, s in rig.sensors.items()}
        for _ in range(int(seconds / dt)):
            end = rig.step(dt, {h: 1.0})
        rises[h] = {n: end[n] - start[n] for n in rig.sensors}
    return rises


def test_wiring_check_finds_swapped_and_dead_channels():
    names = ("build_piston", "feed_piston", "build_walls")

    def rig(wiring=None):
        return ThermalRig(
            {n: HeaterModel(**GUESSED_PLANTS["piston"]) for n in names},
            {n: SensorModel(tau_s=2.0, noise_c=0.2, seed=i) for i, n in enumerate(names)},
            wiring,
        )

    check_wiring(pulse_test(rig()))
    with pytest.raises(HeaterFault) as e:
        check_wiring(pulse_test(rig({"build_piston": "feed_piston", "feed_piston": "build_piston"})))
    assert e.value.kind == th.WIRING and "build_piston and feed_piston look swapped" in str(e.value)
    dead = rig()
    dead.plants["build_walls"].open_circuit = True
    with pytest.raises(HeaterFault, match="build_walls raised its own sensor only"):
        check_wiring(pulse_test(dead))


def test_stale_readings_and_outside_shutdowns_turn_everything_off():
    group = one_heater()
    group.set_targets({"piston": 100.0})
    assert group.update(0.0, {"p": 50.0})["p"] > 0
    group.update(1.0, {})
    assert group.fault is None
    assert group.update(2.5, {}) == {"p": 0.0} and group.fault.kind == th.STALE
    group.reset()
    assert group.fault is None and group.update(3.0, {"p": 50.0})["p"] > 0
    group.shutdown("door opened")
    assert group.fault.kind == th.SHUTDOWN and group.update(3.3, {"p": 50.0}) == {"p": 0.0}
    assert not group.in_window() and group.status()["fault"]["kind"] == th.SHUTDOWN


# ---------------------------------------------------------------- the group


def tenth_group(lamp_ir=None, **kw):
    lamp_ir = lamp_ir or IRSensor(emissivity=0.9, setting=1.0)
    chans = [
        HeaterChannel("build_piston", "piston", *PISTON_GAINS, watts=200),
        HeaterChannel("feed_piston", "piston", *PISTON_GAINS, watts=200),
        HeaterChannel("build_walls", "walls", *WALL_GAINS, watts=100),
        HeaterChannel("feed_walls", "walls", *WALL_GAINS, watts=100),
        HeaterChannel("lamps", "lamps", *LAMP_GAINS, sensor=lamp_ir, watts=500, max_power=0.6),
    ]
    kinds = {"build_piston": "piston", "feed_piston": "piston", "build_walls": "walls", "feed_walls": "walls"}
    kinds["lamps"] = "lamps"
    plants = {n: HeaterModel(**GUESSED_PLANTS[k]) for n, k in kinds.items()}
    sensors = {n: SensorModel(tau_s=2.0, noise_c=0.3, seed=i) for i, n in enumerate(kinds)}
    sensors["lamps"] = SensorModel(tau_s=0.5, noise_c=0.4, seed=9, ir=lamp_ir)
    return HeaterGroup(chans, **kw), ThermalRig(plants, sensors)


class IRReadings(ThermalRig):
    """The lamp channel gets the surface temperature worked back from the IR sensor's reading."""

    def __init__(self, rig, ir):
        super().__init__(rig.plants, rig.sensors, rig.wiring)
        self.ir = ir

    def step(self, dt, duties):
        out = super().step(dt, duties)
        out["lamps"] = float(self.ir.surface(out["lamps"]))
        return out


def test_group_reports_in_window_only_once_every_heated_group_has_settled():
    ir = IRSensor(emissivity=0.9, setting=1.0)
    group, rig = tenth_group(ir)
    rig = IRReadings(rig, ir)
    plan = RampPlan({"piston": 165.0, "walls": 150.0, "lamps": 160.0}, soak_s=30 * 60)
    seen = []

    def watch(t, g, r):
        seen.append((t, g.in_window(plan.targets), g.in_window(), dict(g.targets) == plan.targets))
        assert all(g.duties[c.name] <= c.max_power + 1e-12 for c in g.channels)

    times, true, duty = run(group, rig, plan.warmup_s, plan=plan.warmup_targets, on_step=watch)
    assert group.fault is None
    final = next(t for t, *_, at_final in seen if at_final)  # the last preheat step
    assert final == pytest.approx(plan.preheat_s - 150, abs=1)
    assert any(on_step for t, _, on_step, _ in seen if t < final)  # settled on a preheat step...
    first = next(t for t, ok, *_ in seen if ok)
    assert first >= final + group.settle_s  # ...but not in the job's window until the real targets settle
    assert group.in_window() and group.status()["in_window"]
    assert duty["lamps"].max() <= 0.6 + 1e-12
    soak = times > plan.preheat_s + 15 * 60
    assert abs(true["lamps"][soak] - 160).max() < 2.0  # the real surface, not the IR's raw reading
    assert abs(true["build_piston"][soak] - 165).max() < 2.0
    # a fresh layer of cold powder: the surface drops, the laser must wait, then it's ready again
    rig.plants["lamps"].temp -= 8.0
    t0, back = times[-1], []
    run(group, rig, 900, t0=t0, plan=plan.warmup_targets, on_step=lambda t, g, r: back.append((t, g.in_window())))
    assert not back[10][1] and back[-1][1] and group.fault is None


def test_power_budget_scales_heaters_down_together():
    group, rig = tenth_group(max_total_watts=450.0)
    group.set_targets({"piston": 165.0, "walls": 150.0})
    watts = {c.name: c.watts for c in group.channels}

    def watch(t, g, r):
        assert sum(g.duties[n] * watts[n] for n in watts) <= 450.0 + 1e-6

    run(group, rig, 600, on_step=watch)
    assert group.fault is None


def test_set_targets_refuses_what_the_printer_cant_do():
    group = HeaterGroup([HeaterChannel("p", "piston", *PISTON_GAINS, max_temp=175.0)])
    for bad in ({"bed": 100}, {"piston": -1}, {"piston": 171}, {"walls": 100}, {"piston": math.nan}):
        with pytest.raises(ThermalError):
            group.set_targets(bad)
    group.set_targets({"piston": 170, "walls": 0})
    assert group.targets["piston"] == 170.0
    with pytest.raises(ThermalError):
        HeaterGroup([HeaterChannel("p", "piston", 1, 1, 1), HeaterChannel("p", "walls", 1, 1, 1)])
    with pytest.raises(ThermalError):
        HeaterChannel("p", "chamber", 1, 1, 1)


def test_group_from_profile_follows_the_profile_heaters():
    m = builtin_profile()
    gains = {h.name: PISTON_GAINS for h in m.heaters}
    group = HeaterGroup.from_profile(m, gains)
    assert [c.name for c in group.channels] == ["build_piston", "feed_piston", "build_walls", "feed_walls"]
    assert {c.group for c in group.channels} == {"piston", "walls"}
    with_lamps = HeaterGroup.from_profile(m, gains, lamp_sensor=IRSensor())
    assert isinstance(with_lamps.channels[-1].sensor, IRSensor) and with_lamps.channels[-1].group == "lamps"
    with pytest.raises(ThermalError, match="autotune"):
        HeaterGroup.from_profile(m, {"build_piston": PISTON_GAINS})
    m.heaters[0].sensor_type = "PT1000"
    with pytest.raises(ThermalError, match="PT1000"):
        HeaterGroup.from_profile(m, gains)


# ---------------------------------------------------------------- ramps


def klipper_cooldown_timeline(p):
    """[(start s, end s, {group: target})] from job/klipper.py's SLS_COOL and G4 lines."""
    steps, t = [], 0.0
    for line in cooldown(p):
        if line.startswith("SLS_COOL"):
            vals = dict(kv.split("=") for kv in line.split()[1:])
            steps.append(
                [t, t, {"piston": float(vals["PISTON"]), "walls": float(vals["WALLS"]), "lamps": float(vals["LAMPS"])}]
            )
        elif line.startswith("G4 P"):
            t += int(line[4:]) / 1000
            steps[-1][1] = t
    return steps


@pytest.mark.parametrize(
    "temps, rate, open_temp",
    [
        ((170, 150, 160), 0.5, 50),
        ((150.5, 0, 0), 2.0, 50),
        ((0, 120.3, 0), 1.7, 45),
        ((165, 140, 90), 1.0, 100),  # the lamps start under open_temp and stay
        ((40, 30, 0), 0.5, 50),  # nothing to cool
        ((170, 150, 160), 0.0, 50),  # straight off
    ],
)
def test_cooldown_targets_match_klippers_cooldown_exactly(temps, rate, open_temp):
    p = Process(piston_temp=temps[0], wall_temp=temps[1], lamp_temp=temps[2], cool_rate=rate, open_temp=open_temp)
    plan = RampPlan.from_process(p)
    steps = klipper_cooldown_timeline(p)
    assert plan.cooldown_steps == len(steps)
    if not steps:
        assert plan.cooldown_s == 0 and plan.cooldown_done(0.0)
        return
    assert plan.cooldown_s == pytest.approx(steps[-1][1], abs=0.001 * len(steps))
    for start, end, want in steps:
        got = plan.cooldown_targets((start + end) / 2)
        assert got == pytest.approx(want, abs=0.051)  # klipper.py prints one decimal
    assert plan.cooldown_targets(plan.cooldown_s + 100) == pytest.approx(steps[-1][2], abs=0.051)


def test_cooldown_target_never_falls_faster_than_cool_rate():
    rng = np.random.default_rng(3)
    for smooth in (False, True):
        for _ in range(30):
            rate = rng.uniform(0.1, 5.0)
            temps = {g: rng.choice([0.0, rng.uniform(20, 200)]) for g in HEATER_GROUPS}
            plan = RampPlan(temps, cool_rate=rate, open_temp=rng.uniform(30, 80), smooth_cooldown=smooth)
            ts = np.sort(rng.uniform(-10, plan.cooldown_s + 100, 300))
            vals = [plan.cooldown_targets(t) for t in ts]
            for g in HEATER_GROUPS:
                v = np.array([x[g] for x in vals])
                assert (np.diff(v) <= 1e-9).all() and (v <= temps[g] + 1e-9).all()
                assert (v >= min(temps[g], plan.open_temp) - 1e-9).all()
                for i in rng.integers(0, len(ts), 40):
                    for j in rng.integers(i, len(ts), 5):
                        allowed = rate * (ts[j] - ts[i]) / 60 + (0 if smooth else 1)  # klipper steps 1 C at once
                        assert v[i] - v[j] <= allowed + 1e-9


@pytest.mark.parametrize("smooth", [False, True])
def test_heaters_follow_the_cooldown_without_faults_or_cooling_too_fast(smooth):
    plan = RampPlan({"piston": 170.0}, cool_rate=1.0, open_temp=110.0, smooth_cooldown=smooth)
    group, rig, t = at_temp(minutes=10)
    times, true, _ = run(group, rig, plan.cooldown_s, t0=t, plan=lambda s: plan.cooldown_targets(s - t))
    assert group.fault is None
    temp, w = true["p"], int(600 / REPORT_S)  # 10 minute windows
    want = np.array([plan.cooldown_targets(s - t)["piston"] for s in times])
    err = np.abs(temp - want)[times > t + 120].max()
    assert err < 1.5
    # the plan never cools faster than cool_rate (+ Klipper's 1 C steps); the plate can only add its own
    # tracking error, which here is under 1.5 C either way
    drops = temp[:-w] - temp[w:]
    assert drops.max() <= 10 * plan.cool_rate + (0 if smooth else 1) + 2 * err
    assert (temp[0] - temp[-1]) / ((times[-1] - times[0]) / 60) == pytest.approx(plan.cool_rate, rel=0.05)


def test_the_default_four_hour_cooldown_runs_to_the_end_without_a_false_fault():
    """process.json defaults: 0.5 C a minute from 170 to 50 C. The off-rise check must not mistake it for a fault."""
    plan = RampPlan({"piston": 170.0})
    assert plan.cooldown_s == pytest.approx(4 * 3600)
    group, rig, t = at_temp(minutes=5)
    times, true, _ = run(group, rig, plan.cooldown_s, dt=0.6, t0=t, plan=lambda s: plan.cooldown_targets(s - t))
    assert group.fault is None and times[-1] == pytest.approx(t + plan.cooldown_s, abs=1)
    assert true["p"][-1] == pytest.approx(50.0, abs=1.5)
    want = np.array([plan.cooldown_targets(s - t)["piston"] for s in times])
    assert np.abs(true["p"] - want)[times > t + 120].max() < 1.5


def test_preheat_climbs_in_steps_and_stops_at_each_target():
    plan = RampPlan({"piston": 170.0, "walls": 152.0, "lamps": 0.0}, preheat_rate=2.0, preheat_step=5.0, soak_s=600)
    assert plan.preheat_steps == 29 and plan.preheat_s == 29 * 150
    ts = np.arange(0, plan.warmup_s + 300, 7.0)
    vals = [plan.warmup_targets(t) for t in ts]
    assert vals[0] == {"piston": 30.0, "walls": 30.0, "lamps": 0.0}  # first step at once
    for g, top in (("piston", 170.0), ("walls", 152.0)):
        v = np.array([x[g] for x in vals])
        assert (np.diff(v) >= 0).all() and (np.diff(v) <= 5.0 + 1e-9).all() and v.max() == top
    assert all(x["lamps"] == 0.0 for x in vals)
    assert plan.warmup_targets(plan.preheat_s) == {"piston": 170.0, "walls": 152.0, "lamps": 0.0}
    assert [plan.warmup_phase(t) for t in (0, plan.preheat_s, plan.warmup_s)] == ["preheat", "soak", "ready"]
    now = RampPlan({"piston": 170.0}, preheat_rate=0)
    assert now.preheat_s == 0 and now.warmup_targets(0)["piston"] == 170.0


def test_ramp_plan_reads_process_json_and_profile_process_the_same_way():
    p = Process(piston_temp=168, wall_temp=150, lamp_temp=160, soak_minutes=30, cool_rate=0.7, open_temp=55)
    from_obj = RampPlan.from_process(p)
    from_json = RampPlan.from_process(
        {"temps": {"piston": 168, "walls": 150, "lamps": 160}, "soak_minutes": 30, "cool_rate": 0.7, "open_temp": 55}
    )
    assert from_obj == from_json and from_obj.soak_s == 1800 and from_obj.open_temp == 55
    assert RampPlan.from_process(p, preheat_rate=1.0).preheat_rate == 1.0
    for bad in (
        {"targets": {"bed": 1}},
        {"targets": {"piston": -1}},
        {"targets": {}, "cool_rate": -1},
        {"targets": {}, "preheat_step": 0},
        {"targets": {"piston": math.inf}},
    ):
        with pytest.raises(ThermalError):
            RampPlan(**bad)


# ---------------------------------------------------------------- IR sensor


def test_ir_sensor_round_trips_and_reads_low_on_a_greyer_surface():
    rng = np.random.default_rng(8)
    for _ in range(200):
        ir = IRSensor(emissivity=rng.uniform(0.5, 1.0), setting=rng.uniform(0.5, 1.0))
        surface, reflected = rng.uniform(30, 250), rng.uniform(15, 80)
        assert ir.surface(ir.reading(surface, reflected), reflected) == pytest.approx(surface, abs=1e-6)
    ir = IRSensor(emissivity=0.9, setting=1.0)
    assert ir.reading(160.0) < 160.0 - 5.0  # the error the lamp loop would make without calibration
    assert IRSensor(emissivity=1.0, setting=1.0).reading(160.0) == pytest.approx(160.0)


def test_ir_sensor_calibrates_its_emissivity_from_one_reference_reading():
    truth = IRSensor(emissivity=0.87, setting=1.0)
    cal = IRSensor(setting=1.0).calibrated(165.0, truth.reading(165.0, 40.0), 40.0)
    assert cal.emissivity == pytest.approx(0.87)
    with pytest.raises(ThermalError):
        IRSensor().calibrated(25.0, 25.0, 25.0)
    with pytest.raises(ThermalError):
        IRSensor().calibrated(165.0, 30.0)  # gives an emissivity far too low
    with pytest.raises(ThermalError):
        IRSensor(emissivity=1.5)


def test_lamps_hold_the_true_surface_only_with_a_calibrated_emissivity():
    true_ir = IRSensor(emissivity=0.85, setting=1.0)

    def surface_error(assumed):
        lamp = HeaterChannel("lamps", "lamps", *LAMP_GAINS, sensor=assumed)
        group = HeaterGroup([lamp])
        rig = ThermalRig(
            {"lamps": HeaterModel(**GUESSED_PLANTS["lamps"])},
            {"lamps": SensorModel(tau_s=0.5, noise_c=0.3, seed=4, ir=true_ir)},
        )
        rig = IRReadings(rig, assumed)
        times, true, _ = run(group, rig, 3600, plan=lambda t: {"lamps": 150.0})
        assert group.fault is None
        return true["lamps"][times > 1800].mean() - 150.0

    assert abs(surface_error(true_ir.calibrated(150.0, true_ir.reading(150.0)))) < 0.5
    assert surface_error(IRSensor(emissivity=1.0, setting=1.0)) > 5.0  # uncalibrated: the powder runs hot
