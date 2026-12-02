import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pico_vid import choose_closest, servo_report  # noqa: E402


class ChooseClosestTest(unittest.TestCase):
    def test_current_wins_when_closer(self):
        self.assertEqual(choose_closest(800, 820, 812), 820)

    def test_previous_wins_when_closer(self):
        self.assertEqual(choose_closest(810, 820, 812), 810)

    def test_tie_keeps_current(self):
        self.assertEqual(choose_closest(812, 812, 812), 812)


class ServoReportTest(unittest.TestCase):
    def test_agrees_with_reported_final(self):
        summary = {
            "follow_delta": 9,
            "steps": [{"ccr": 68, "adc": 810}, {"ccr": 69, "adc": 825}],
            "done": {"ccr": 68, "adc": 810, "target": 812,
                     "status": "CLOSEST_BACK"},
        }
        report = servo_report(summary)
        self.assertTrue(report["best_observed"]["agrees"])
        self.assertEqual(report["best_observed"]["ccr"], 68)

    def test_flags_a_closer_step_that_firmware_skipped(self):
        summary = {
            "follow_delta": 9,
            "steps": [{"ccr": 68, "adc": 810}, {"ccr": 69, "adc": 830}],
            "done": {"ccr": 69, "adc": 830, "target": 812,
                     "status": "OK"},
        }
        report = servo_report(summary)
        self.assertFalse(report["best_observed"]["agrees"])
        self.assertEqual(report["best_observed"]["ccr"], 68)


if __name__ == "__main__":
    unittest.main()