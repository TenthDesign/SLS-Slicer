# Tenth Slicer: project rules

SLS slicer and printer design files. The slicer is a fork of XeroForm (MIT); the Python package and
`xeroform` command keep that name. The printer is not built yet: never claim anything was tested on hardware.

## Commands

    .venv/bin/python -m pytest -q -p no:warnings
    .venv/bin/ruff check src tests tools packaging/xeroform_gui.py
    .venv/bin/ruff format --check src tests tools packaging/xeroform_gui.py

The second worktree has no `.venv` of its own: create one there (`python3.11 -m venv .venv &&
.venv/bin/pip install -e ".[dev,gui]"`). Never point it at the other tree's: tests would import the other tree's code.

## Rules

- PySLM is only touched in `slicing.py`, `hatching.py` and `part.py`.
- `job/` output drives motors and a laser. A change there needs a test, and the laser stays off unless asked for.
- Layer `i` is cut through its middle and reported at its top, `z = i * layer_thickness`.
- Anything a user sees says "Tenth Slicer".

## Two agents, one state folder

`.claude/state/` (not in git) is shared by both worktrees: `PLAN.md` (roadmap), `CONTEXT.md` (findings),
`HANDOFF.md` (the next step). Read `HANDOFF.md` first. Use `/pickup` to start and `/handoff` to stop.

- `claude` works here, `fcc-claude` in `../sls-slicer-fcc` on branch `fcc-work`.
- Commit only in your own worktree. Bring `fcc-work` over with `git merge fcc-work`, after reading its diff.
