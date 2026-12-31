"""Command line for the simulated printer. Simulated only: nothing here touches hardware.

    python -m xeroform.machine demo [--laser-on-sim] [--heat] [--fault SPEC] [--seed N] [--keep PATH]
    python -m xeroform.machine simulate JOB.tenthjob [--laser-on-sim] [--fault SPEC] [--seed N] [--printer P.json]

A fault SPEC is ``KIND@SECONDS``, optionally ``KIND:TARGET@SECONDS+DURATION``: a ``safety.FaultKind`` value such as
``door_open@120+1.5`` or ``estop@200``, or a sim fault such as ``heater_runaway:build_piston@400`` or
``recoater_stall:left@150`` (see ``sim.SIM_FAULTS``). Without ``--laser-on-sim`` the laser stays off (the mirrors
still move); with it the laser is armed in the simulation only.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile

from .safety import FAULT_KINDS, FaultInjector, FaultKind, Injection
from .service import ServiceConfig, hms
from .sim import SIM_FAULTS, LinkConfig, Operator, WorldConfig, demo_job, run_print

TITLE = "Tenth Slicer machine simulation (simulated only: nothing here has run on hardware)"


def parse_fault(spec: str) -> tuple[str | FaultKind, str | int | None, float, float | None]:
    """``KIND[:TARGET]@SECONDS[+DURATION]`` -> (kind, target, at_s, duration_s)."""
    try:
        head, when = spec.split("@", 1)
        kind_s, _, target = head.partition(":")
        at, _, dur = when.partition("+")
        at_s, dur_s = float(at), (float(dur) if dur else None)
    except ValueError:
        raise argparse.ArgumentTypeError(f"bad fault {spec!r}: use KIND[:TARGET]@SECONDS[+DURATION]") from None
    kinds = {k.value: k for k in FaultKind}
    if kind_s in kinds:
        kind = kinds[kind_s]
        tgt: str | int | None = target or None
        targets = FAULT_KINDS[kind].targets
        if isinstance(targets[0], int) and tgt is not None and tgt.isdigit():
            tgt = int(tgt)
        if tgt not in targets:
            raise argparse.ArgumentTypeError(f"fault {kind_s} takes a target from {targets}: {kind_s}:TARGET@SECONDS")
        return kind, tgt, at_s, dur_s
    if kind_s in SIM_FAULTS:
        return kind_s, target or None, at_s, dur_s
    known = ", ".join(sorted(kinds) + sorted(SIM_FAULTS))
    raise argparse.ArgumentTypeError(f"unknown fault {kind_s!r}; known: {known}")


def run(path: str, args, machine=None) -> int:
    faults = [parse_fault(f) for f in args.fault or []]
    injector = FaultInjector(
        [Injection(at, kind, tgt, dur) for kind, tgt, at, dur in faults if isinstance(kind, FaultKind)]
    )
    lossy = LinkConfig(drop=0.02, corrupt=0.01) if args.lossy else LinkConfig()
    world = WorldConfig(motion_link=lossy, scan_link=lossy)

    def setup(sim, service):
        for kind, tgt, at, dur in faults:
            if not isinstance(kind, FaultKind):
                sim.fault(kind, at, dur, target=tgt)

    config = ServiceConfig(allow_laser=args.laser_on_sim, preheat_rate=args.preheat_rate)
    sim, svc = run_print(
        path,
        machine,
        config=config,
        seed=args.seed,
        world=world,
        injector=injector,
        operator=Operator(resume_after_s=args.resume_after),
        setup=setup,
        until=args.max_hours * 3600.0,
    )
    print(TITLE)
    if svc.bundle is None:
        print("The job was refused before anything moved:")
        for e in svc.events:
            print("  " + e.message)
        return 2
    b = svc.bundle
    print(f"Job: {b.name!r}, {b.powder_layers} powder layers, {b.laser_layers} scanned; laser in the job: "
          f"{'on' if b.laser_on else 'off'}; laser in this run: {'on (simulated)' if svc.laser_enabled else 'off'}")  # fmt: skip
    if args.verbose:
        for e in svc.events:
            print(f"  {hms(e.t)}  {e.state:10s} layer {e.layer:4d}  {e.message}")
    done = [r for r in svc.layers if r.t_end is not None]
    scans = [r for r in done if r.t_scan_start is not None and r.t_scan_end is not None]
    print(f"Result: {svc.state}" + (f" ({svc.outcome_reason})" if svc.outcome_reason else ""))
    print(f"Simulated time: {hms(sim.t)} ({sim.t:.1f} s); {len(done)} of {b.powder_layers} layers")
    if done:
        per = sum(r.t_end - r.t_start for r in done) / len(done)
        line = f"Layer time: {per:.1f} s on average"
        if scans:
            line += f"; scan {sum(r.t_scan_end - r.t_scan_start for r in scans) / len(scans):.2f} s per scanned layer"
        print(line)
    print(f"Laser light at the powder (simulated): {sim.light_s:.3f} s over {len(sim.scan.lit)} ticks")
    latched = [f"{r.fault.name} at {hms(r.since)}" for r in svc.fault_log]
    print(f"Faults latched: {', '.join(latched) if latched else 'none'}")
    print(f"Short recoats: {len(sim.powder.shorts)}; light with a precondition false: {len(sim.violations)}")
    for t, why in sim.violations[:5]:
        print(f"  {hms(t)} {why}")
    links = sim.link_stats()
    sent = sum(v["writes"] for v in links.values())
    lost = sum(v["dropped"] + v["lost"] for v in links.values())
    damaged = sum(v["corrupted"] for v in links.values())
    print(f"Links: {sent} blocks written, {lost} lost, {damaged} damaged (all recovered by the link)")
    svc.close()
    return 0 if svc.state == "DONE" and not sim.violations else 1  # light with a precondition false is a failure


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xeroform.machine", description=TITLE)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--laser-on-sim", action="store_true", help="arm the laser in the simulation (off by default)")
        p.add_argument("--fault", action="append", metavar="SPEC", help="KIND[:TARGET]@SECONDS[+DURATION]")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--lossy", action="store_true", help="drop 2%% and damage 1%% of USB blocks")
        p.add_argument("--resume-after", type=float, default=5.0, help="simulated operator presses Resume after s")
        p.add_argument("--preheat-rate", type=float, default=2.0, help="C a minute (0: straight to temperature)")
        p.add_argument("--max-hours", type=float, default=24.0)
        p.add_argument("-v", "--verbose", action="store_true", help="print every event")

    sim_p = sub.add_parser("simulate", help="run one .tenthjob in the simulated printer")
    sim_p.add_argument("job")
    sim_p.add_argument("--printer", help="the simulated printer's profile (default: the one inside the job)")
    common(sim_p)
    demo_p = sub.add_parser("demo", help="make a small job, then run it in the simulated printer")
    demo_p.add_argument("--heat", action="store_true", help="heat the pistons to 60 C and walls to 55 C")
    demo_p.add_argument("--keep", metavar="PATH", help="also save the demo job here")
    common(demo_p)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "simulate":
            machine = None
            if args.printer:
                from ..job.profile import MachineProfile

                machine = MachineProfile.load(args.printer)
            return run(args.job, args, machine)
        from .bundle import write_bundle

        heat = {"piston_c": 60.0, "walls_c": 55.0, "cool_rate": 2.0} if args.heat else {}
        job, machine = demo_job(seed=args.seed, **heat)
        with tempfile.TemporaryDirectory() as d:
            path = write_bundle(job, machine, os.path.join(d, "demo.tenthjob"))
            if args.keep:
                write_bundle(job, machine, args.keep, overwrite=True)
            return run(path, args)
    except argparse.ArgumentTypeError as e:
        ap.error(str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
