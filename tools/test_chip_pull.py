# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy>=1.26", "pyserial>=3.5"]
# ///
"""sbc/policy_loop.py's ChipPull: a chip that pulls its gravity to its accelerometer too
hard is found out while the robot balances, and the gyro carries gravity in its place. On
18 November and 19 December 2026 the robot rocked on power-ons that left the chip so,
twice until it was lifted. Free, offline, no robot.

    uv run tools/test_chip_pull.py
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sbc"))

import policy_loop as pl  # noqa: E402
import sysid_tests as st  # noqa: E402

RADIUS = 0.04
DT = pl.PERIOD_S
SWING_RAD = math.radians(4.0)
SWING_HZ = 0.5


def motors(at: float, wheel: float) -> dict:
    fb = {j: st.Fb(at, 0.0, 0.0, 0.0) for j in st.LEGS}
    return fb | {j: st.Fb(at, 0.0, wheel, 0.0) for j in st.WHEELS}


class Rocking:
    """The robot rocking on its wheels, speeding up the way it leans as balancing has it,
    and a chip pulling its pitch to what its accelerometer calls down."""

    def __init__(self):
        self.t = self.speed = self.chip = 0.0
        self.carry = pl.ChipPull(RADIUS)

    def step(self, pull: float, balancing=True, believed=True):
        self.t += DT
        turn = 2.0 * math.pi * SWING_HZ
        true = SWING_RAD * math.sin(turn * self.t)
        rate = SWING_RAD * turn * math.cos(turn * self.t)
        # The IMU's own speeding up, the axles' under it and its swing above them.
        faster = pl.GRAVITY_M_S2 * true
        self.speed += faster * DT
        self.chip += (rate + pull * (true - faster / pl.GRAVITY_M_S2 - self.chip)) * DT
        axles = self.speed - pl.IMU_ABOVE_AXLE_M * rate
        fb = motors(self.t, axles / RADIUS - rate) if balancing else None
        said = np.array([math.sin(self.chip), 0.0, -math.cos(self.chip)])
        w = np.array([0.0, rate, 0.0])
        return true, said, self.carry.read(self.t, w, said, believed, fb)

    def go(self, seconds: float, pull: float, **k):
        """The worst each was out by, the chip and what was given, in degrees."""
        seen = [self.step(pull, **k) for _ in range(round(seconds / DT))]
        return [
            math.degrees(max(abs(pl.nose_down(s[n]) - s[0]) for s in seen))
            for n in (1, 2)
        ]


class ChipPull(unittest.TestCase):
    def setUp(self):
        self.robot = Rocking()

    def test_a_good_chip_is_passed_on_untouched(self):
        for _ in range(round(30.0 / DT)):
            _, said, given = self.robot.step(0.05)
            np.testing.assert_array_equal(given, said)
        self.assertFalse(self.robot.carry.hard)

    def test_the_pull_is_measured(self):
        self.robot.go(20.0, 0.9)
        self.assertAlmostEqual(self.robot.carry.pull, 0.9, delta=0.2)

    def test_a_bad_boot_is_found_and_carried(self):
        self.robot.go(8.0, 1.0)
        self.assertTrue(self.robot.carry.hard)
        self.robot.go(4.0, 1.0)
        chip, given = self.robot.go(10.0, 1.0)
        self.assertGreater(chip, 1.0)
        self.assertLess(given, 0.4 * chip)

    def test_the_chip_is_gone_by_again_once_it_eases(self):
        # As it did by itself 61 s after the first power-on of 19 December 2026.
        self.robot.go(15.0, 1.0)
        self.robot.go(25.0, 0.03)
        self.assertFalse(self.robot.carry.hard)
        _, said, given = self.robot.step(0.03)
        np.testing.assert_array_equal(given, said)

    def test_taking_over_is_no_step(self):
        was = None
        for _ in range(round(15.0 / DT)):
            true, _, given = self.robot.step(1.0)
            out = pl.nose_down(given) - true
            if was is not None:
                self.assertLess(abs(math.degrees(out - was)), 0.2)
            was = out
        self.assertTrue(self.robot.carry.hard)

    def test_it_is_not_judged_but_balancing(self):
        # Carried, limp or jumping, the wheels say nothing of how the torso speeds up.
        self.robot.go(20.0, 1.0, balancing=False)
        self.assertFalse(self.robot.carry.hard)
        self.assertEqual(self.robot.carry.xx, 0.0)

    def test_it_is_not_judged_on_reports_not_believed(self):
        self.robot.go(20.0, 1.0, believed=False)
        self.assertFalse(self.robot.carry.hard)

    def test_standing_still_says_nothing(self):
        carry = pl.ChipPull(RADIUS)
        level = np.array([0.0, 0.0, -1.0])
        for k in range(2000):
            carry.read(k * DT, np.zeros(3), level, True, motors(k * DT, 0.0))
        self.assertFalse(carry.hard)
        self.assertEqual(carry.pull, 0.0)

    def test_a_fall_does_not_spoil_the_next_take_over(self):
        self.robot.go(12.0, 1.0)
        carry = self.robot.carry
        self.assertTrue(carry.hard)
        # 15 degrees out, inside what starts it over, and then picked up for 2 s.
        a = math.radians(15.0)
        said = np.array([math.sin(a), 0.0, -math.cos(a)])
        carry.g = (0.0, 0.0, -1.0)
        for k in range(1, 201):
            given = carry.read(
                self.robot.t + k * DT, np.zeros(3), said, True, None, handled=True
            )
        self.assertLess(abs(math.degrees(pl.nose_down(given)) - 15.0), 1.0)

    def across(self, gap: float, silent: bool, told: bool = True) -> float:
        """How far out, in degrees, 0.4 s after `gap` seconds from the top of a swing, of
        a chip found hard: the IMU `silent`, or the loop held up. `told` is whether the
        carry is given when the reports came in."""
        robot = Rocking()
        robot.go(12.5, 1.0)
        carry = robot.carry
        self.assertTrue(carry.hard)
        read, last = carry.read, []

        def seen(now, w, said, believed, fb):
            last[:] = [(now, w, said)]
            return read(now, w, said, believed, fb)

        carry.read = seen
        robot.step(1.0)
        at, w, said = last[0]

        def quiet(now, _w, _said, believed, fb):
            if not silent:
                return said
            heard = (at, at) if told else None
            return read(now, w, said, believed, fb, heard=heard)

        carry.read = quiet
        robot.go(gap, 1.0)
        if not told and not silent:
            carry.at = robot.t
        carry.read = read
        robot.go(0.38, 1.0)
        return robot.go(0.02, 1.0)[1]

    def test_what_was_not_seen_is_taken_from_the_chip(self):
        # In MuJoCo 0.3 s of silence on a chip pulling hard ended in a fall.
        for silent in (True, False):
            with self.subTest(silent=silent):
                ignored = self.across(0.4, silent, told=False)
                self.assertGreater(ignored, 2.0)
                self.assertLess(self.across(0.4, silent), 0.6 * ignored)

    def test_one_far_from_the_chip_starts_over(self):
        self.robot.go(12.0, 1.0)
        a = math.radians(40.0)
        said = np.array([math.sin(a), 0.0, -math.cos(a)])
        t = self.robot.t + DT
        given = self.robot.carry.read(t, np.zeros(3), said, True, None)
        np.testing.assert_allclose(given, said, atol=1e-9)


if __name__ == "__main__":
    unittest.main()
