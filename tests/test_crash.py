import signal
import subprocess
import sys
from pathlib import Path

import pytest

from agent.crash import crash_point, set_crash_at

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_python(code):
    # A separate process, because a crash point that fires kills whoever calls it.
    return subprocess.run(
        [sys.executable, "-c", code], cwd=PROJECT_ROOT, capture_output=True, text=True
    )


def test_crash_point_kills_the_process_at_the_chosen_place():
    result = run_python(
        "from agent.crash import crash_point, set_crash_at\n"
        "set_crash_at(5, 'after_refund')\n"
        "crash_point('after_refund', 5)\n"
        "print('still alive')\n"
    )
    assert result.returncode == -signal.SIGKILL  # -9
    assert "still alive" not in result.stdout


def test_crash_point_does_nothing_at_every_other_place():
    result = run_python(
        "from agent.crash import POINTS, crash_point, set_crash_at\n"
        "set_crash_at(5, 'after_refund')\n"
        "for step in range(1, 11):\n"
        "    for point in POINTS:\n"
        "        if (step, point) != (5, 'after_refund'):\n"
        "            crash_point(point, step)\n"
        "print('finished')\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "finished\n"


def test_unknown_point_raises():
    # Only unknown points are used here: a known one could kill pytest itself.
    with pytest.raises(ValueError):
        crash_point("after_send", 5)
    with pytest.raises(ValueError):
        set_crash_at(5, "after_send")
