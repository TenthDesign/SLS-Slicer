"""The self-test every packaged app runs before it is published."""

import os
import subprocess
import sys


def test_smoke_test_passes(tmp_path):
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    run = subprocess.run(
        [sys.executable, "-m", "xeroform.gui", "--smoke-test"],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    assert run.returncode == 0, run.stdout + run.stderr
