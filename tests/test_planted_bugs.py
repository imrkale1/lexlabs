"""Put a bug in on purpose and check that the right test catches it."""
import os
import subprocess
import sys

import pytest

from lexlabs import ROOT


@pytest.mark.skipif("LEXLABS_BUG" in os.environ, reason="already inside a planted-bug run")
@pytest.mark.parametrize("bug, caught_by", [
    ("delay", "test_tools.py::test_sesame_hold_is_exactly_26_days"),
    ("version", "test_approvals.py::test_old_plan_cannot_be_approved"),
    ("duplicate", "test_approvals.py::test_double_approve_sends_once"),
    ("two_bookings", "test_bookings.py::test_new_booking_waits_until_the_old_one_is_cancelled"),
    ("wrong_number", "test_screen.py::test_every_number_shows_its_own_source_and_plan_version"),
    ("renamed_field", "test_contract.py::test_screen_and_backend_agree")])
def test_bug_is_caught(bug, caught_by):
    def run(env):
        return subprocess.run([sys.executable, "-m", "pytest", "-q", f"tests/{caught_by}"],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert run({k: v for k, v in os.environ.items()}).returncode == 0
    broken = run({**os.environ, "LEXLABS_BUG": bug})
    assert broken.returncode == 1 and f"FAILED tests/{caught_by}" in broken.stdout, broken.stdout
