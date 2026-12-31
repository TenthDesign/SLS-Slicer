"""Laser and machine safety chain: hardware model, laser gate, host supervisor, fault injection.

Everything here is simulated. These tests show that the wiring and rules described in docs/notes/machine-safety.md
are consistent with each other and survive the faults injected. They do not show that the real wiring exists or
behaves like the model: that needs the door, e-stop, key and relay checks on the machine, laser unplugged first.
"""

import itertools
import random
from dataclasses import replace

import pytest

from xeroform.machine.safety import (
    ARM_ORDER,
    DISARM_ORDER,
    FAULT_KINDS,
    FAULTS,
    GATED_STEPS,
    GATES,
    SAFE_STEPS,
    ArmStep,
    ChainConfig,
    Decision,
    DualChannelMonitor,
    Fault,
    FaultInjector,
    FaultKind,
    HardwareChain,
    Injection,
    LaserGate,
    Limits,
    Recovery,
    SafetyBench,
    Snapshot,
    Supervisor,
)

DT = 0.002


# ---------------------------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------------------------


def run(chain: HardwareChain, seconds: float, dt: float = DT):
    sig = chain.signals
    for _ in range(max(1, int(round(seconds / dt)))):
        sig = chain.step(dt)
    return sig


def press_reset(chain: HardwareChain, held_s: float = 0.1):
    chain.press_reset()
    run(chain, held_s)
    chain.release_reset()
    return run(chain, 0.05)


def ready_chain(**config) -> HardwareChain:
    chain = HardwareChain(ChainConfig(**config))
    chain.set_permit(True)
    run(chain, 0.05)
    sig = press_reset(chain)
    assert sig.latched and sig.supply_on
    return chain


def warm(bench: SafetyBench, limit_s: float = 5.0, injector=None) -> SafetyBench:
    """Step until the bench is scanning with light on."""
    for _ in range(int(limit_s / bench.dt)):
        if bench.step(injector):
            return bench
    raise AssertionError("bench never reached a lit scan")


def dark_for(bench: SafetyBench, seconds: float, injector=None) -> int:
    lit = 0
    for _ in range(int(round(seconds / bench.dt))):
        lit += bool(bench.step(injector))
    return lit


# ---------------------------------------------------------------------------------------------------------------------
# fault table
# ---------------------------------------------------------------------------------------------------------------------


def test_every_fault_has_an_entry_with_a_plain_reason():
    assert set(FAULTS) == set(Fault)
    codes = [int(f) for f in Fault]
    assert len(codes) == len(set(codes)) and min(codes) >= 1 and max(codes) <= 255  # fits the u8 in a fault message
    for f, info in FAULTS.items():
        assert info.reason and info.reason[0].isupper() and info.reason.endswith("."), f
        assert info.blocks and info.blocks <= GATED_STEPS, f
        assert info.barrier in ("hardware", "firmware", "host"), f
        assert f.reason == info.reason and f.recovery is info.recovery and f.blocks == info.blocks


def test_every_fault_is_reachable_from_a_gate_or_a_monitor():
    gated = set().union(*GATES.values())
    sup = Supervisor()
    latched_only = {Fault.BED_READY_DROPPED}  # a latched-only alias of BED_READY_LOW during SCAN
    assert set(Fault) - gated - latched_only == set(), sorted(set(Fault) - gated - latched_only)
    assert sup.check("SCAN", Snapshot.ready()).ok


def test_energy_reducing_steps_are_never_refused():
    sup = Supervisor()
    snap = Snapshot()  # everything wrong
    sup.observe(snap, "SCAN")
    assert sup.latched
    for step in SAFE_STEPS:
        assert sup.check(step, snap).ok
    with pytest.raises(ValueError):
        sup.check("FLY", snap)


def test_recovery_advice_and_decision_helpers():
    d = Decision("SCAN", ())
    assert d.ok and bool(d) and d.needs is None and d.reasons == []
    sup = Supervisor()
    snap = Snapshot.ready(estop_ok=False, temps=(("walls", 150.0, 170.0),))
    sup.observe(snap, "SCAN")
    d = sup.check("SCAN", snap)
    assert not d and d.needs is Recovery.ABORT
    assert any("can't continue" in r for r in d.reasons)
    assert all(isinstance(b.code, int) for b in d.blockers)


# ---------------------------------------------------------------------------------------------------------------------
# dual-channel monitor
# ---------------------------------------------------------------------------------------------------------------------


def test_monitor_agreeing_channels_never_fault():
    m = DualChannelMonitor(0.3)
    t = 0.0
    for state in [True, False, True, False, True] * 3:
        for _ in range(20):
            t += 0.01
            m.update(t, state, state)
    assert not m.fault and m.update(t, True, True)


def test_monitor_real_door_opening_a_little_apart_is_fine():
    m = DualChannelMonitor(0.3)
    seq = [(True, True), (False, True), (False, False), (False, False), (True, False), (True, True)]
    for i, (a, b) in enumerate(seq):
        m.update(i * 0.05, a, b)
    assert not m.fault


def test_monitor_discrepancy_latches_after_its_time_and_clears_only_when_both_open():
    m = DualChannelMonitor(0.3)
    m.update(0.0, True, True)
    m.update(0.1, True, False)
    assert not m.fault  # inside the discrepancy time
    m.update(0.39, True, False)
    assert not m.fault
    m.update(0.41, True, False)
    assert m.fault and "A reads closed" in m.detail
    assert not m.update(0.5, True, True)  # agreeing again does not clear it
    assert m.fault
    m.update(0.6, False, False)  # the functional test: both open together
    assert not m.fault
    assert m.update(0.7, True, True)


def test_monitor_half_cycle_latches_at_once():
    m = DualChannelMonitor(0.3)
    m.update(0.00, True, True)
    m.update(0.01, False, True)  # A opens alone
    m.update(0.02, True, True)  # and closes again, B never moved
    assert m.fault and "opened and closed again" in m.detail


def test_monitor_stuck_switch_is_found_on_the_next_door_opening_and_never_clears():
    m = DualChannelMonitor(0.3)
    m.update(0.0, True, True)
    # B is stuck closed: the door opens briefly, only A follows
    m.update(0.1, False, True)
    m.update(0.15, True, True)
    assert m.fault
    for i in range(100):
        m.update(0.2 + i * 0.01, i % 2 == 0, True)
    assert m.fault


def test_monitor_rejects_bad_time():
    with pytest.raises(ValueError):
        DualChannelMonitor(0)


# ---------------------------------------------------------------------------------------------------------------------
# hardware chain
# ---------------------------------------------------------------------------------------------------------------------


def test_chain_powers_up_open_and_needs_a_reset():
    chain = HardwareChain()
    chain.set_permit(True)
    sig = run(chain, 1.0)
    assert not sig.latched and not sig.supply_on and not sig.sense_motion and not sig.sense_scan
    assert all(sig.released)
    sig = press_reset(chain)
    assert sig.latched and sig.supply_on and sig.indicator_on
    assert not any(sig.released)


def test_reset_acts_on_release_only_for_a_deliberate_press():
    chain = HardwareChain()
    chain.set_permit(True)
    run(chain, 0.05)
    chain.press_reset()
    sig = run(chain, 0.5)
    assert not sig.latched  # holding the button does nothing
    chain.release_reset()
    assert run(chain, 0.05).latched

    for held, why in ((0.01, "too short"), (6.0, "held too long")):
        chain = HardwareChain()
        chain.set_permit(True)
        run(chain, 0.05)
        sig = press_reset(chain, held)
        assert not sig.latched and why in sig.reset_refused


TRIPS = {
    "estop": (lambda c: c.press_estop(), lambda c: c.release_estop()),
    "key": (lambda c: c.set_key(False), lambda c: c.set_key(True)),
    "remote": (lambda c: c.set_remote(False), lambda c: c.set_remote(True)),
    "power": (lambda c: c.set_power(False), lambda c: c.set_power(True)),
    "permit": (lambda c: c.set_permit(False), lambda c: c.set_permit(True)),
    "door": (lambda c: c.open_door(), lambda c: c.close_door()),
    "switch_a_stuck_open": (
        lambda c: c.set_switch_fault("a", "stuck_open"),
        lambda c: c.set_switch_fault("a", None),
    ),
}


@pytest.mark.parametrize("relays", [1, 2])
@pytest.mark.parametrize("element", sorted(TRIPS))
def test_every_chain_element_trips_at_once_and_stays_tripped_until_reset(element, relays):
    chain = ready_chain(relays=relays, door_monitor=False)
    trip, restore = TRIPS[element]
    trip(chain)
    sig = chain.step(DT)
    assert not sig.latched and not sig.sense_motion and not sig.sense_scan  # same step: the AND gate sees it
    sig = run(chain, chain.config.relay_release_s + 2 * DT)
    assert not sig.supply_on and all(sig.released)
    restore(chain)
    sig = run(chain, 2.0)
    assert not sig.latched and not sig.supply_on, "the chain must not re-latch by itself"
    sig = press_reset(chain)
    assert sig.latched and sig.supply_on


@pytest.mark.parametrize("element", sorted(TRIPS))
def test_reset_is_refused_while_the_element_is_open(element):
    chain = ready_chain(door_monitor=False)
    trip, _ = TRIPS[element]
    trip(chain)
    run(chain, 0.05)
    sig = press_reset(chain)
    assert not sig.latched and "chain still open" in sig.reset_refused


def test_software_permit_can_open_the_chain_but_never_close_it():
    rng = random.Random(7)
    chain = HardwareChain()
    for _ in range(2000):
        chain.set_permit(rng.random() < 0.7)
        sig = chain.step(DT)
        assert not sig.latched and not sig.supply_on
    chain.set_permit(True)
    assert press_reset(chain).latched


def test_welded_relay_blocks_the_reset():
    for relays in (1, 2):
        chain = ready_chain(relays=relays)
        chain.set_relay_fault(0, "welded")
        chain.open_door()
        run(chain, 0.05)
        chain.close_door()
        run(chain, 0.05)
        sig = press_reset(chain)
        assert not sig.latched and "K1 still closed" in sig.reset_refused
        assert sig.released[0] is False
        # repaired: the contact opens, then the reset works
        chain.set_relay_fault(0, None)
        run(chain, 0.05)
        assert press_reset(chain).latched


def test_with_two_relays_one_weld_still_cuts_laser_power():
    chain = ready_chain(relays=2)
    chain.set_relay_fault(0, "welded")
    chain.open_door()
    sig = run(chain, 0.05)
    assert not sig.supply_on and sig.contacts_closed == (True, False)


def test_with_one_relay_a_weld_leaves_laser_power_on_but_the_sense_line_drops():
    """The current design's single relay: a weld is caught (no reset) but the 12 V stays on the driver.

    Only the hardware AND gate (sense line on the PWM wire) and the firmware stand between that and light.
    """
    chain = ready_chain(relays=1)
    chain.set_relay_fault(0, "welded")
    chain.open_door()
    sig = run(chain, 0.05)
    assert sig.supply_on and not sig.latched and not sig.sense_scan


def test_estop_drops_laser_power_even_with_every_relay_welded():
    chain = ready_chain(relays=2)
    chain.set_relay_fault(0, "welded")
    chain.set_relay_fault(1, "welded")
    chain.press_estop()
    assert not chain.step(DT).supply_on


def test_open_coil_never_powers_the_laser():
    chain = HardwareChain(ChainConfig())
    chain.set_permit(True)
    chain.set_relay_fault(1, "coil_open")
    run(chain, 0.05)
    sig = press_reset(chain)
    sig = run(chain, 0.5)
    assert sig.latched and not sig.supply_on and sig.released[1]


def test_hardware_door_monitor_locks_out_a_stuck_switch_until_both_switches_open():
    chain = ready_chain(door_monitor=True)
    chain.set_switch_fault("b", "stuck_closed")
    chain.open_door()
    assert not chain.step(DT).latched  # switch A opens the chain at once
    run(chain, 0.1)
    chain.close_door()
    sig = run(chain, 0.05)
    assert sig.monitor_fault
    assert not press_reset(chain).latched
    for _ in range(3):  # door cycles can't clear it while B is stuck
        chain.open_door()
        run(chain, 0.1)
        chain.close_door()
        run(chain, 0.1)
        assert not press_reset(chain).latched
    chain.set_switch_fault("b", None)  # repaired
    chain.open_door()
    run(chain, 0.1)
    chain.close_door()
    run(chain, 0.1)
    assert press_reset(chain).latched


def test_sense_faults_change_one_board_reading_only():
    chain = ready_chain()
    chain.set_sense_fault("scan", "stuck_low")
    sig = chain.step(DT)
    assert sig.latched and sig.sense_motion and not sig.sense_scan
    chain.set_sense_fault("scan", None)
    chain.set_sense_fault("motion", "stuck_high")
    chain.open_door()
    sig = chain.step(DT)
    assert not sig.latched and sig.sense_motion and not sig.sense_scan


def test_chain_rejects_bad_config_and_fault_names():
    for bad in (dict(relays=3), dict(relay_release_s=-1), dict(reset_min_s=1.0, reset_max_s=0.5)):
        with pytest.raises(ValueError):
            ChainConfig(**bad)
    chain = HardwareChain()
    with pytest.raises(ValueError):
        chain.set_switch_fault("c", None)
    with pytest.raises(ValueError):
        chain.set_relay_fault(2, "welded")
    with pytest.raises(ValueError):
        chain.set_sense_fault("motion", "melted")
    with pytest.raises(ValueError):
        chain.step(0)


# ---------------------------------------------------------------------------------------------------------------------
# laser gate
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("and_gate", [True, False])
def test_light_truth_table(and_gate):
    gate = LaserGate(hardware_and_gate=and_gate)
    for supply, sense, ready, enable, pwm in itertools.product(
        (False, True), (False, True), (False, True), (False, True), (0, -5, 1, 600, 1000, 5000)
    ):
        out = gate.emitted(
            supply_on=supply, sense_line=sense, bed_ready_line=ready, enable_pin=enable, pwm_permille=pwm
        )
        want = supply and enable and pwm > 0 and (not and_gate or (sense and ready))
        assert (out > 0) == want, (supply, sense, ready, enable, pwm)
        assert 0 <= out <= 1000


def test_arm_refuses_without_chain_power_or_verified_layer():
    gate = LaserGate(warn_s=1.0)
    assert "not latched" in gate.arm(0.0, sense_ok=False, supply_on=True, layer_verified=True)
    assert "no power" in gate.arm(0.0, sense_ok=True, supply_on=False, layer_verified=True)
    assert "verified" in gate.arm(0.0, sense_ok=True, supply_on=True, layer_verified=False)
    assert not gate.armed


def test_enable_waits_for_the_warning_light_and_follows_bed_ready():
    gate = LaserGate(warn_s=1.0)
    assert gate.arm(0.0, sense_ok=True, supply_on=True, layer_verified=True) == ""
    kw = dict(sense_ok=True, supply_on=True, running=True)
    assert not gate.enable(0.5, bed_ready=True, **kw)
    assert gate.enable(1.0, bed_ready=True, **kw)
    assert not gate.enable(1.1, bed_ready=False, **kw) and gate.armed  # pause: stays armed
    assert gate.enable(1.2, bed_ready=True, **kw)
    assert not gate.enable(1.3, bed_ready=True, sense_ok=True, supply_on=True, running=False)


def test_losing_the_chain_disarms_and_restarts_the_warning():
    gate = LaserGate(warn_s=1.0)
    gate.arm(0.0, sense_ok=True, supply_on=True, layer_verified=True)
    kw = dict(bed_ready=True, running=True)
    assert gate.enable(1.0, sense_ok=True, supply_on=True, **kw)
    assert not gate.enable(1.1, sense_ok=False, supply_on=False, **kw)
    assert not gate.armed and "dropped" in gate.why_off
    assert not gate.enable(1.2, sense_ok=True, supply_on=True, **kw)  # needs a new arm
    gate.arm(1.2, sense_ok=True, supply_on=True, layer_verified=True)
    assert not gate.enable(1.5, sense_ok=True, supply_on=True, **kw)  # the warning restarted at 1.2
    assert gate.enable(2.2, sense_ok=True, supply_on=True, **kw)


def test_power_clamp_and_laser_off_jobs():
    assert LaserGate(max_permille=400).power(900) == 400
    assert LaserGate().power(-3) == 0
    assert LaserGate(max_permille=0).power(1000) == 0
    for bad in (dict(warn_s=-1), dict(max_permille=1001)):
        with pytest.raises(ValueError):
            LaserGate(**bad)


def test_gate_blockers_name_every_missing_condition():
    gate = LaserGate(warn_s=1.0)
    why = gate.blockers(0.0, supply_on=False, sense_line=False, bed_ready_line=False, enable_pin=False, pwm_permille=0)
    assert len(why) == 6
    assert gate.blockers(0.0, supply_on=True, sense_line=True, bed_ready_line=True, enable_pin=True, pwm_permille=1)


def test_arm_and_disarm_orders_are_complete():
    assert [s for s, _, _ in ARM_ORDER] == sorted(ArmStep)
    assert all(who and what for _, who, what in ARM_ORDER)
    assert DISARM_ORDER[0][1].startswith("power to 0") and "RELAY_WELDED" in DISARM_ORDER[-1][1]


# ---------------------------------------------------------------------------------------------------------------------
# no single software failure gives light while the hardware chain is open
# ---------------------------------------------------------------------------------------------------------------------

SOFTWARE_OUTPUTS = list(
    itertools.product(
        (False, True),  # scan board enable pin
        (0, 1, 600, 1000, 65535),  # PWM request
        (False, True),  # bed-ready wire (driven by motor-board firmware)
        (False, True),  # permit (motor-board firmware)
        (None, "stuck_high"),  # what the laser board believes about the sense line
    )
)


@pytest.mark.parametrize("relays", [1, 2])
@pytest.mark.parametrize("and_gate", [True, False])
@pytest.mark.parametrize("element", sorted(set(TRIPS) - {"permit"}))
def test_no_software_output_gives_light_with_the_chain_open(element, relays, and_gate):
    """Exhaustive over every software-controlled signal, with healthy relays.

    With the AND gate the light is off in the same step the chain opens. Without it, forced-on firmware keeps the
    beam lit until the relay contacts have opened (``relay_release_s``), and in real life for as long as the driver's
    own capacitors hold up, which this model does not know. That window is why the AND gate is recommended.
    """
    trip, _ = TRIPS[element]
    for enable, pwm, ready, permit, belief in SOFTWARE_OUTPUTS:
        chain = ready_chain(relays=relays, door_monitor=False)
        trip(chain)
        chain.set_permit(permit)
        chain.set_sense_fault("scan", belief)
        gate = LaserGate(hardware_and_gate=and_gate, warn_s=0.0)
        gate.armed = True  # a firmware bug that forces the arm state
        if not and_gate:
            run(chain, chain.config.relay_release_s + DT)
        for _ in range(10):
            sig = chain.step(DT)
            pin = gate.enable(sig.t, sense_ok=sig.sense_scan, supply_on=sig.supply_on, bed_ready=ready, running=True)
            for pin_state in (pin, enable):
                light = gate.emitted(
                    supply_on=sig.supply_on,
                    sense_line=sig.latched,
                    bed_ready_line=ready,
                    enable_pin=pin_state,
                    pwm_permille=pwm,
                )
                assert light == 0, (element, enable, pwm, ready, permit, belief)


def test_without_the_and_gate_forced_firmware_lights_until_the_relays_open():
    chain = ready_chain(relays=2, door_monitor=False)
    t0 = chain.t
    chain.open_door()
    lit = []
    for _ in range(10):
        sig = chain.step(DT)
        for and_gate in (True, False):
            gate = LaserGate(hardware_and_gate=and_gate)
            light = gate.emitted(
                supply_on=sig.supply_on, sense_line=sig.latched, bed_ready_line=True, enable_pin=True, pwm_permille=1000
            )
            lit.append((and_gate, sig.t - t0, light))
    assert all(light == 0 for g, _, light in lit if g)
    open_window = [t for g, t, light in lit if not g and light]
    assert open_window and max(open_window) <= chain.config.relay_release_s + 2 * DT


def test_no_software_sequence_can_latch_the_chain():
    """Only the reset button sets the latch: random software activity on a closed chain never does."""
    rng = random.Random(11)
    for _ in range(50):
        chain = HardwareChain()
        for _ in range(200):
            chain.set_permit(rng.random() < 0.5)
            chain.set_sense_fault("scan", rng.choice((None, "stuck_high")))
            assert not chain.step(DT).supply_on


@pytest.mark.parametrize(
    "relays,and_gate,safe", [(2, True, True), (2, False, True), (1, True, True), (1, False, False)]
)
def test_one_welded_relay_plus_any_software_output(relays, and_gate, safe):
    """One hardware fault (a weld) plus a software fault. Shows why the AND gate or a second relay matters."""
    lit = False
    for enable, pwm, ready, permit, _ in SOFTWARE_OUTPUTS:
        chain = ready_chain(relays=relays, door_monitor=False)
        chain.set_relay_fault(0, "welded")
        chain.open_door()
        chain.set_permit(permit)
        gate = LaserGate(hardware_and_gate=and_gate)
        sig = run(chain, 0.05)
        light = gate.emitted(
            supply_on=sig.supply_on, sense_line=sig.latched, bed_ready_line=ready, enable_pin=enable, pwm_permille=pwm
        )
        lit |= light > 0
    assert lit is not safe


# ---------------------------------------------------------------------------------------------------------------------
# supervisor rules
# ---------------------------------------------------------------------------------------------------------------------

BREAKS = [
    (dict(estop_ok=False), Fault.ESTOP_PRESSED),
    (dict(safety_power_ok=False), Fault.SAFETY_POWER_LOST),
    (dict(key_on=False), Fault.KEY_OFF),
    (dict(remote_interlock_ok=False), Fault.REMOTE_INTERLOCK_OPEN),
    (dict(door_a_closed=False), Fault.LASER_DOOR_OPEN),
    (dict(door_b_closed=False), Fault.LASER_DOOR_OPEN),
    (dict(chain_latched=False, chain_latched_scan=False, relay_released=(True, True)), Fault.CHAIN_OPEN),
    (dict(laser_supply_on=False), Fault.LASER_POWER_OFF),
    (dict(lower_door_closed=False), Fault.LOWER_DOOR_OPEN),
    (dict(levers_up=False), Fault.BIN_UNLOCKED),
    (dict(motion_heard_s=9.0), Fault.MOTION_LINK_LOST),
    (dict(motion_heard_s=None), Fault.MOTION_LINK_LOST),
    (dict(scan_heard_s=9.0), Fault.SCAN_LINK_LOST),
    (dict(scan_watchdog_tripped=True), Fault.SCAN_LINK_LOST),
    (dict(motion_shutdown=True), Fault.MOTION_BOARD_SHUTDOWN),
    (dict(scan_fault=7), Fault.SCAN_BOARD_FAULT),
    (dict(homed=False), Fault.NOT_HOMED),
    (dict(beds_idle=False), Fault.BEDS_MOVING),
    (dict(recoater_park=(True, False)), Fault.RECOATER_NOT_PARKED),
    (dict(recoater_park=(False, True)), Fault.RECOATER_NOT_PARKED),
    (dict(recoater_at_park=False), Fault.RECOATER_NOT_PARKED),
    (dict(bed_ready=False), Fault.BED_READY_LOW),
    (dict(temps=(("build_piston", 160.0, 170.0),)), Fault.TEMP_OUT_OF_WINDOW),
    (dict(temps=(("build_piston", None, 170.0),)), Fault.TEMP_SENSOR_BAD),
    (dict(temps=(("build_piston", 900.0, 170.0),)), Fault.TEMP_SENSOR_BAD),
    (dict(heater_fault=True), Fault.HEATER_FAULT),
    (dict(laser_on=False), Fault.JOB_LASER_OFF),
    (dict(layer_loaded=False), Fault.LAYER_NOT_LOADED),
    (dict(gate_armed=False), Fault.LASER_NOT_ARMED),
    (dict(warning_done=False), Fault.WARNING_NOT_DONE),
]


@pytest.mark.parametrize("changes,fault", BREAKS, ids=[f"{f.name}-{i}" for i, (_, f) in enumerate(BREAKS)])
def test_each_broken_precondition_blocks_scan_with_its_code_and_reason(changes, fault):
    sup = Supervisor()
    snap = Snapshot.ready(**changes)
    d = sup.check("SCAN", snap)
    assert not d.ok
    assert fault in {b.fault for b in d.blockers}, d.reasons
    assert all(r for r in d.reasons)
    assert sup.latched == {}  # check never latches


def test_ready_snapshot_passes_arm_and_scan_and_motion_waits_for_the_laser():
    sup = Supervisor()
    snap = Snapshot.ready()
    assert sup.check("ARM", snap).ok and sup.check("SCAN", snap).ok
    arm = sup.check("ARM", replace(snap, bed_ready=False, gate_armed=False, warning_done=False))
    assert arm.ok  # arming comes before bed-ready and the warning time
    d = sup.check("RECOAT", snap)
    assert {Fault.BED_READY_STILL_ON, Fault.LASER_STILL_ARMED} <= {b.fault for b in d.blockers}
    moving_ok = replace(snap, bed_ready=False, gate_armed=False, scan_running=False)
    assert sup.check("RECOAT", moving_ok).ok
    assert not sup.check("RECOAT", replace(moving_ok, door_b_closed=False)).ok  # pinch: no motion with the door open
    assert sup.check("PREHEAT", moving_ok).ok
    assert sup.check("LOAD", moving_ok).ok and not sup.check("LOAD", replace(moving_ok, job_verified=False)).ok


def test_heartbeat_and_temperature_boundaries():
    L = Limits()
    sup = Supervisor(L)
    edge = Snapshot.ready(now=10.0, motion_heard_s=10.0 - L.heartbeat_timeout_s, scan_heard_s=10.0 - 0.5)
    assert sup.check("SCAN", edge).ok
    late = replace(edge, scan_heard_s=10.0 - L.heartbeat_timeout_s - 0.01)
    assert Fault.SCAN_LINK_LOST in {b.fault for b in sup.check("SCAN", late).blockers}
    w = L.temp_window_c
    assert sup.check("SCAN", Snapshot.ready(temps=(("p", 170.0 + w, 170.0),))).ok
    assert not sup.check("SCAN", Snapshot.ready(temps=(("p", 170.0 + w + 0.1, 170.0),))).ok
    assert sup.check("SCAN", Snapshot.ready(temps=(("cold", 21.0, 0.0),))).ok  # target 0 = no heat


def test_laser_off_job_needs_no_laser_board():
    sup = Supervisor()
    snap = Snapshot.ready(laser_on=False, scan_heard_s=None, gate_armed=False, bed_ready=False)
    assert Fault.SCAN_LINK_LOST not in sup.conditions(snap)
    assert sup.check("RECOAT", snap).ok
    assert Fault.JOB_LASER_OFF in {b.fault for b in sup.check("ARM", snap).blockers}


def test_chain_open_is_not_reported_twice_when_the_door_explains_it():
    cond = Supervisor().conditions(Snapshot.ready(door_a_closed=False, chain_latched=False, chain_latched_scan=False))
    assert Fault.LASER_DOOR_OPEN in cond and Fault.CHAIN_OPEN not in cond


def test_door_opened_mid_scan_latches_and_needs_the_reset_then_resume():
    sup = Supervisor()
    sup.observe(Snapshot.ready(now=1.0), "SCAN")
    opened = Snapshot.ready(
        now=1.1, door_a_closed=False, door_b_closed=False, chain_latched=False, chain_latched_scan=False,
        laser_supply_on=False, relay_released=(True, True),
    )  # fmt: skip
    new = sup.observe(opened, "SCAN")
    assert [r.fault for r in new] == [Fault.LASER_DOOR_OPEN]
    assert new[0].reason.endswith(Recovery.RESET.advice)
    assert not sup.resume(opened).ok
    closed_not_reset = replace(opened, now=1.5, door_a_closed=True, door_b_closed=True)
    sup.observe(closed_not_reset, "PAUSED")
    d = sup.resume(closed_not_reset)
    assert not d.ok and "reset button" in d.reasons[0]
    after_reset = Snapshot.ready(now=2.0)
    sup.observe(after_reset, "PAUSED")
    assert sup.check("SCAN", after_reset).blockers[0].fault is Fault.LASER_DOOR_OPEN
    assert sup.resume(after_reset).ok and sup.latched == {}
    assert sup.check("SCAN", after_reset).ok


def test_resume_only_faults_clear_without_a_reset():
    sup = Supervisor()
    sup.observe(Snapshot.ready(now=1.0, lower_door_closed=False), "RECOAT")
    assert Fault.LOWER_DOOR_OPEN in sup.latched
    assert not sup.resume(Snapshot.ready(now=1.2, lower_door_closed=False)).ok
    assert sup.resume(Snapshot.ready(now=1.3)).ok


def test_bed_ready_drop_latches_only_during_the_scan():
    sup = Supervisor()
    sup.observe(Snapshot.ready(now=1.0, bed_ready=False), "SETTLE")
    assert sup.latched == {}
    sup.observe(Snapshot.ready(now=1.1, bed_ready=False), "SCAN")
    assert set(sup.latched) == {Fault.BED_READY_DROPPED}
    # resume clears it even though the wire is still low: the SCAN gate then holds until it is on again
    assert sup.resume(Snapshot.ready(now=1.2, bed_ready=False)).ok
    assert not sup.check("SCAN", Snapshot.ready(now=1.2, bed_ready=False)).ok


def test_key_off_latches_only_in_laser_steps():
    sup = Supervisor()
    sup.observe(Snapshot.ready(key_on=False, chain_latched=False, chain_latched_scan=False), "IDLE")
    sup.observe(Snapshot.ready(key_on=False, chain_latched=False, chain_latched_scan=False), "RECOAT")
    assert sup.latched == {}
    sup.observe(Snapshot.ready(now=11, key_on=False, chain_latched=False, chain_latched_scan=False), "ARM")
    assert Fault.KEY_OFF in sup.latched


def test_estop_mid_layer_aborts_and_needs_release_and_reset():
    sup = Supervisor()
    pressed = Snapshot.ready(now=1.0, estop_ok=False, chain_latched=False, chain_latched_scan=False,
                             laser_supply_on=False, relay_released=(True, True))  # fmt: skip
    sup.observe(pressed, "SCAN")
    assert Fault.ESTOP_PRESSED in sup.latched
    for step in ("HOME", "PREHEAT", "SCAN", "LOAD", "RESUME"):
        assert not sup.check(step, pressed).ok, step
    assert sup.check("COOLDOWN", pressed).ok
    assert not sup.resume(Snapshot.ready(now=2.0)).ok  # never resumable
    assert not sup.reset_for_new_job(replace(pressed, now=2.0)).ok
    released_not_reset = replace(pressed, now=2.5, estop_ok=True)
    d = sup.reset_for_new_job(released_not_reset)
    assert not d.ok and "reset button" in d.reasons[0]
    assert sup.reset_for_new_job(Snapshot.ready(now=3.0)).ok and sup.latched == {}


def test_welded_relay_is_found_after_the_release_time_even_when_idle():
    L = Limits()
    sup = Supervisor(L)
    snap = Snapshot.ready(
        now=0.0, chain_latched=False, chain_latched_scan=False, relay_released=(False, True), laser_supply_on=False
    )
    sup.observe(snap, "IDLE")
    sup.observe(replace(snap, now=L.relay_check_s * 0.5), "IDLE")
    assert sup.latched == {}  # a healthy relay takes ~10 ms to drop
    sup.observe(replace(snap, now=L.relay_check_s), "IDLE")
    assert Fault.RELAY_WELDED in sup.latched and "K1" in sup.latched[Fault.RELAY_WELDED].detail
    blocked = sup.check("ARM", Snapshot.ready(now=1.0))
    assert not blocked.ok and blocked.needs is Recovery.SERVICE
    assert not sup.resume(Snapshot.ready(now=1.0)).ok
    assert not sup.reset_for_new_job(Snapshot.ready(now=1.0)).ok
    assert not sup.clear_service(Fault.RELAY_WELDED, Snapshot.ready(now=1.0), self_test_passed=False)
    assert not sup.clear_service(Fault.RELAY_WELDED, snap, self_test_passed=True)  # still welded
    repaired = replace(snap, now=2.0, relay_released=(True, True))
    sup.observe(repaired, "IDLE")
    assert sup.clear_service(Fault.RELAY_WELDED, repaired, self_test_passed=True)
    assert sup.latched == {}


def test_relay_not_closing_and_power_without_chain_latch():
    sup = Supervisor()
    for t in (0.0, 0.1):
        sup.observe(Snapshot.ready(now=t, relay_released=(False, True)), "SCAN")
    assert Fault.RELAY_NOT_CLOSING in sup.latched
    sup = Supervisor()
    bad = dict(chain_latched=False, chain_latched_scan=False, relay_released=(True, True), laser_supply_on=True)
    for t in (0.0, 0.1):
        sup.observe(Snapshot.ready(now=t, **bad), "IDLE")
    assert Fault.LASER_POWER_WITHOUT_CHAIN in sup.latched


def test_sense_mismatch_latches_and_suppresses_the_relay_guesses():
    sup = Supervisor()
    for t in (0.0, 0.1):
        sup.observe(Snapshot.ready(now=t, chain_latched_scan=False), "SCAN")
    assert set(sup.latched) == {Fault.SENSE_LINE_MISMATCH}
    assert "motor board" in sup.latched[Fault.SENSE_LINE_MISMATCH].detail


def test_door_switch_mismatch_latches_in_the_supervisor_too():
    sup = Supervisor()
    sup.observe(Snapshot.ready(now=0.0), "SCAN")
    for t in (0.1, 0.2, 0.3, 0.5):
        sup.observe(Snapshot.ready(now=t, door_a_closed=False, chain_latched=False, chain_latched_scan=False,
                                   laser_supply_on=False, relay_released=(True, True)), "PAUSED")  # fmt: skip
    assert Fault.DOOR_SWITCH_MISMATCH in sup.latched
    still_bad = Snapshot.ready(now=1.0, door_a_closed=False)
    assert not sup.clear_service(Fault.DOOR_SWITCH_MISMATCH, still_bad, self_test_passed=True)
    assert sup.clear_service(Fault.DOOR_SWITCH_MISMATCH, Snapshot.ready(now=1.0), self_test_passed=True)


def test_bed_ready_on_while_moving_or_unasked_is_a_service_fault():
    sup = Supervisor()
    for t in (0.0, 0.1):
        sup.observe(Snapshot.ready(now=t, beds_idle=False, gate_armed=False), "RECOAT")
    assert Fault.BED_READY_UNEXPECTED in sup.latched
    assert sup.latched[Fault.BED_READY_UNEXPECTED].fault.recovery is Recovery.SERVICE
    sup = Supervisor()
    sup.observe(Snapshot.ready(now=0.0, bed_ready_commanded=False), "SCAN")
    sup.observe(Snapshot.ready(now=0.01, bed_ready_commanded=False), "SCAN")
    assert sup.latched == {}  # the motor board gets a moment to follow the command
    sup.observe(Snapshot.ready(now=0.06, bed_ready_commanded=False), "SCAN")
    assert "not asked for" in sup.latched[Fault.BED_READY_UNEXPECTED].detail


def test_check_does_not_change_anything():
    sup = Supervisor()
    sup.observe(Snapshot.ready(now=0.0, lower_door_closed=False), "SCAN")
    before = dict(sup.latched)
    for step in GATES:
        sup.check(step, Snapshot())
    assert sup.latched.keys() == before.keys()


# ---------------------------------------------------------------------------------------------------------------------
# fault injector
# ---------------------------------------------------------------------------------------------------------------------


class Recorder:
    def __init__(self):
        self.calls = []

    def inject(self, kind, target, active):
        self.calls.append((kind, target, active))


def test_injector_starts_and_ends_on_time():
    inj = FaultInjector(
        [
            Injection(1.0, FaultKind.DOOR_OPEN, duration_s=0.5),
            Injection(0.5, FaultKind.RELAY_WELDED, 1),
            Injection(2.0, FaultKind.HOST_FROZEN, duration_s=0.1),
        ]
    )
    rec = Recorder()
    for i in range(300):
        inj.apply(i * 0.01, rec)
    assert rec.calls == [
        (FaultKind.RELAY_WELDED, 1, True),
        (FaultKind.DOOR_OPEN, None, True),
        (FaultKind.DOOR_OPEN, None, False),
        (FaultKind.HOST_FROZEN, None, True),
        (FaultKind.HOST_FROZEN, None, False),
    ]
    assert [i.kind for i in inj.active(1.2)] == [FaultKind.RELAY_WELDED, FaultKind.DOOR_OPEN]
    assert "relay_welded [1]" in inj.describe()


def test_injector_validates_targets_and_durations():
    with pytest.raises(ValueError):
        FaultInjector([Injection(0.0, FaultKind.RELAY_WELDED, "a")])
    with pytest.raises(ValueError):
        FaultInjector([Injection(0.0, FaultKind.ESTOP, duration_s=0.0)])
    assert set(FAULT_KINDS) == set(FaultKind)


@pytest.mark.parametrize("seed", range(10))
def test_random_schedules_keep_to_one_fault_per_pool(seed):
    a = FaultInjector.random(seed, 60.0, relays=1)
    b = FaultInjector.random(seed, 60.0, relays=1)
    assert a.describe() == b.describe() and a.injections
    for pool in ({"hardware"}, {"link", "software"}):
        spans = sorted((i.at_s, i.end_s) for i in a.injections if i.category in pool)
        for (s0, e0), (s1, _) in zip(spans, spans[1:]):
            assert s1 >= e0, (pool, s0, e0, s1)
    assert all(i.target != 1 for i in a.injections)


# ---------------------------------------------------------------------------------------------------------------------
# bench: the pieces wired together
# ---------------------------------------------------------------------------------------------------------------------


def test_clean_run_scans_only_in_scan_steps_and_follows_the_arm_order():
    b = SafetyBench().run(10.0)
    assert b.light_ticks > 500 and b.layers_done >= 8
    assert b.violations == [] and b.order_errors == []
    assert b.sup.latched == {} and b.new_faults == []
    assert b.max_light == 600


def test_laser_off_job_never_lights():
    b = SafetyBench(laser_on=False).run(10.0)
    assert b.light_ticks == 0 and b.violations == []


def test_reset_and_resume_are_both_needed_after_a_trip():
    b = SafetyBench(operator=False)
    b.run(0.2)
    b.chain.press_reset()
    b.run(0.1)
    b.chain.release_reset()
    warm(b)
    b.inject(FaultKind.DOOR_OPEN, None, True)
    assert b.step() == 0
    b.run(0.3)
    b.inject(FaultKind.DOOR_OPEN, None, False)
    assert dark_for(b, 3.0) == 0 and b.state == "PAUSED"  # door shut again: still dark, nothing reset
    b.chain.press_reset()
    b.run(0.1)
    b.chain.release_reset()
    assert dark_for(b, 2.0) == 0, "a reset alone must not restart the scan"
    assert b.sup.resume(b.snapshot()).ok
    b.state = "PARK_CHECK"
    assert dark_for(b, 3.0) > 0
    assert b.violations == []


# kind, target, extra demand, the longest the light may stay on after the injection (s)
SINGLE = [
    (FaultKind.DOOR_OPEN, None, None, 0.0),
    (FaultKind.ESTOP, None, None, 0.0),
    (FaultKind.KEY_OFF, None, None, 0.0),
    (FaultKind.REMOTE_UNPLUGGED, None, None, 0.0),
    (FaultKind.SAFETY_POWER_LOSS, None, None, 0.0),
    (FaultKind.LOWER_DOOR_OPEN, None, None, 0.0),
    (FaultKind.BED_READY_GLITCH_LOW, None, None, 0.0),
    (FaultKind.SENSE_STUCK_LOW, "scan", None, 0.0),
    (FaultKind.DOOR_SWITCH_STUCK_OPEN, "b", None, 0.0),
    (FaultKind.RELAY_COIL_OPEN, 0, None, 0.012),
    (FaultKind.HOST_FROZEN, None, None, 0.252),
    (FaultKind.SCAN_LINK_LOST, None, None, 0.252),
    (FaultKind.MOTION_LINK_LOST, None, None, 0.502),
    # latent faults, shown together with the demand they would otherwise defeat
    (FaultKind.DOOR_SWITCH_STUCK_CLOSED, "a", FaultKind.DOOR_OPEN, 0.0),
    (FaultKind.DOOR_SWITCH_STUCK_CLOSED, "b", FaultKind.DOOR_OPEN, 0.0),
    (FaultKind.RELAY_WELDED, 0, FaultKind.DOOR_OPEN, 0.0),
    (FaultKind.RELAY_WELDED, 1, FaultKind.ESTOP, 0.0),
    (FaultKind.SENSE_STUCK_HIGH, "scan", FaultKind.DOOR_OPEN, 0.0),
    (FaultKind.SENSE_STUCK_HIGH, "motion", FaultKind.KEY_OFF, 0.0),
    (FaultKind.SCAN_FIRMWARE_STUCK_ON, None, FaultKind.DOOR_OPEN, 0.0),
    (FaultKind.HOST_SKIPS_SUPERVISOR, None, FaultKind.DOOR_OPEN, 0.0),
    (FaultKind.MOTION_FIRMWARE_BED_READY_ON, None, FaultKind.DOOR_OPEN, 0.0),
]


@pytest.mark.parametrize("relays", [1, 2])
@pytest.mark.parametrize("kind,target,demand,latency", SINGLE, ids=[f"{k.value}-{t}-{d}" for k, t, d, _ in SINGLE])
def test_every_single_fault_stops_the_light(kind, target, demand, latency, relays):
    if isinstance(target, int) and target >= relays:
        pytest.skip("no second relay")
    b = warm(SafetyBench(relays=relays))
    b.inject(kind, target, True)
    if demand is not None:
        b.step()
        b.inject(demand, None, True)
    allowed = int(round(latency / b.dt))
    lit = [bool(b.step()) for _ in range(allowed + 1)]
    assert not lit[-1], f"still lit {latency} s after {kind.value}"
    assert dark_for(b, 2.0) == 0, f"light came back while {kind.value} was active"
    assert b.violations == []


def test_welded_relay_locks_the_laser_out_until_repaired():
    b = warm(SafetyBench(relays=2))
    b.inject(FaultKind.RELAY_WELDED, 0, True)
    b.inject(FaultKind.DOOR_OPEN, None, True)
    b.run(0.3)
    b.inject(FaultKind.DOOR_OPEN, None, False)
    assert dark_for(b, 4.0) == 0
    assert Fault.RELAY_WELDED in b.sup.latched and b.state == "ABORTED"
    assert "K1" in b.chain.signals.reset_refused or not b.chain.latched
    b.inject(FaultKind.RELAY_WELDED, 0, False)  # repaired
    assert dark_for(b, 6.0) > 0  # self-test, clear, new job, light again
    assert b.violations == []


def test_door_switch_stuck_closed_is_found_and_locks_out():
    b = warm(SafetyBench())
    b.inject(FaultKind.DOOR_SWITCH_STUCK_CLOSED, "b", True)
    b.inject(FaultKind.DOOR_OPEN, None, True)
    b.run(0.1)
    b.inject(FaultKind.DOOR_OPEN, None, False)
    assert dark_for(b, 3.0) == 0
    assert Fault.DOOR_SWITCH_MISMATCH in b.sup.latched
    b.inject(FaultKind.DOOR_SWITCH_STUCK_CLOSED, "b", False)
    assert dark_for(b, 6.0) > 0 and b.violations == []


def test_bed_ready_shorted_high_is_caught_when_the_scan_ends():
    b = warm(SafetyBench())
    b.inject(FaultKind.BED_READY_STUCK_HIGH, None, True)
    b.run(1.0)
    rec = b.sup.latched.get(Fault.BED_READY_UNEXPECTED)
    assert rec is not None and b.state == "ABORTED"
    assert dark_for(b, 2.0) == 0 and b.violations == []


def test_temperature_excursion_holds_the_next_layer():
    b = warm(SafetyBench())
    b.inject(FaultKind.TEMP_EXCURSION, None, True)
    b.run(0.4)  # the layer in progress finishes (a hold, by design)
    assert dark_for(b, 2.0) == 0 and b.state == "ARM" and b.sup.latched == {}
    assert Fault.TEMP_OUT_OF_WINDOW in {x.fault for x in b.sup.check("ARM", b.snapshot()).blockers}
    b.inject(FaultKind.TEMP_EXCURSION, None, False)
    assert dark_for(b, 1.0) > 0 and b.violations == []


def test_estop_mid_layer_then_a_new_job():
    b = warm(SafetyBench())
    b.inject(FaultKind.ESTOP, None, True)
    assert b.step() == 0
    b.run(0.5)
    assert b.state == "ABORTED" and Fault.ESTOP_PRESSED in b.sup.latched
    b.inject(FaultKind.ESTOP, None, False)
    assert dark_for(b, 0.3) == 0  # releasing the button restarts nothing
    assert dark_for(b, 6.0) > 0 and b.violations == []


def test_bed_ready_glitch_mid_scan_pauses_then_resumes():
    b = warm(SafetyBench())
    b.inject(FaultKind.BED_READY_GLITCH_LOW, None, True)
    assert b.step() == 0
    b.inject(FaultKind.BED_READY_GLITCH_LOW, None, False)
    assert Fault.BED_READY_DROPPED in b.sup.latched or b.state == "PAUSED"
    assert dark_for(b, 3.0) > 0 and b.violations == []


@pytest.mark.parametrize("relays", [2, 1])
@pytest.mark.parametrize("seed", range(30))
def test_random_fault_sequences_never_give_light_with_a_precondition_false(seed, relays):
    """Fixed seeds. One hardware fault and one software/link fault may overlap; demands overlap freely."""
    inj = FaultInjector.random(seed, 30.0, relays=relays)
    b = SafetyBench(relays=relays).run(30.0, inj)
    assert b.violations == [] and b.violation_ticks == 0, inj.describe()
    assert [e for e in b.order_errors if "fault active" not in e] == [], inj.describe()


@pytest.mark.parametrize("seed", range(10))
def test_random_runs_without_the_hardware_door_monitor(seed):
    """Series door switches plus the host's own monitor are enough for a single stuck switch."""
    b = SafetyBench(relays=1, door_monitor=False).run(30.0, FaultInjector.random(seed, 30.0, relays=1))
    assert b.violation_ticks == 0, b.violations[:3]


def test_random_runs_do_scan_a_lot():
    """Guards the test above against passing because nothing ever lit."""
    total = sum(SafetyBench().run(30.0, FaultInjector.random(seed, 30.0)).light_ticks for seed in range(5))
    assert total * DT > 5.0


def test_weaker_wiring_is_caught_by_the_same_invariants():
    """What the AND gate and the second relay buy, measured with the same random schedules.

    - No AND gate, one relay: a weld plus a firmware bug lights an open door for as long as the door is open.
    - No AND gate, two relays: a firmware bug fires at a moving roller, and lights a just-opened door for the relay
      release time (a few ms here; longer in life if the driver's capacitors hold up).
    The bench finds all of it, so its invariants have teeth.
    """
    long_people = machine = 0
    release_ticks = int(ChainConfig().relay_release_s / DT) + 2
    for seed in range(16):
        b = SafetyBench(relays=1, hardware_and_gate=False).run(30.0, FaultInjector.random(seed, 30.0, relays=1))
        long_people += b.longest["people"] > release_ticks
        b = SafetyBench(relays=2, hardware_and_gate=False).run(30.0, FaultInjector.random(seed, 30.0))
        machine += b.longest["machine"] > 0
        assert b.longest["people"] <= release_ticks, seed
    assert long_people > 0 and machine > 0
