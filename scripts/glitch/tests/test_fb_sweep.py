"""Plan construction and argument parsing of the MSVDD FB sweep."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fb_sweep  # noqa: E402


class PlanTest(unittest.TestCase):
    def test_static_is_one_injection_per_pre(self):
        plan = fb_sweep.build_plan('static', [1000, 3000], [500])
        self.assertEqual([shot['pre'] for shot in plan], [1000, 3000])
        self.assertTrue(all(shot['post'] == 0 for shot in plan))
        self.assertTrue(all(shot['stage'] == 'static' for shot in plan))

    def test_sweep_is_pre_by_post(self):
        plan = fb_sweep.build_plan('sweep', [1000, 2000], [100, 500])
        self.assertEqual([(shot['pre'], shot['post']) for shot in plan],
                         [(1000, 100), (1000, 500),
                          (2000, 100), (2000, 500)])

    def test_unknown_plan_is_rejected(self):
        with self.assertRaises(SystemExit):
            fb_sweep.build_plan('nope', [1000], [100])


class ParseUsListTest(unittest.TestCase):
    def test_values_are_parsed_and_trimmed(self):
        self.assertEqual(fb_sweep.parse_us_list(' 0, 2000 ,500'),
                         [0, 2000, 500])

    def test_empty_list_is_rejected(self):
        with self.assertRaises(SystemExit):
            fb_sweep.parse_us_list('')

    def test_out_of_range_is_rejected(self):
        with self.assertRaises(SystemExit):
            fb_sweep.parse_us_list('30000001')


if __name__ == "__main__":
    unittest.main()