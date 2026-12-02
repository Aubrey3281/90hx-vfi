import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import campaign  # noqa: E402


class GridTest(unittest.TestCase):
    def test_order_is_ascending_and_deduplicated(self):
        plan = campaign.build_grid([12, 6, 12], [100, 50], [120, 80])
        self.assertEqual(len(plan), 8)
        self.assertEqual(plan[0], {"delta": 6, "pw": 50, "delay": 80})
        self.assertEqual(plan[-1], {"delta": 12, "pw": 100, "delay": 120})

    def test_budget_truncates(self):
        plan = campaign.build_grid([6, 12], [50, 100], [80], budget=3)
        self.assertEqual(len(plan), 3)


class FakeCard:
    STATUS = {"mode": "normal", "flash": "valid", "rst": "hz", "stock": 100}

    def __init__(self, status=None):
        self.status_values = dict(self.STATUS if status is None else status)
        self.glitches = []

    def status(self):
        return dict(self.status_values)

    def glitch(self, dip_ccr, pw=50, gap=50, pulses=3, delay=117, post=200):
        self.glitches.append((dip_ccr, pw, gap, pulses, delay, post))
        # Mirrors the firmware's clamping in cmd_glitch.
        return {
            "dip": dip_ccr,
            "pw": max(pw, 5),
            "gap": max(gap, 5),
            "pulses": min(max(pulses, 1), 16),
            "delay": min(max(delay, 0), 5000),
            "post": min(max(post, 0), 100000),
            "adc": 812,
            "steps": 9,
            "trace": "ok",
            "rst": "hz",
        }


class LiveLoopTest(unittest.TestCase):
    def test_rejects_calib_mode_with_actionable_hint(self):
        card = FakeCard({"mode": "calib", "flash": "none", "rst": "hz",
                         "stock": 0})
        plan = campaign.build_grid([6], [50], [80])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, 50, 3, 200, None)
        self.assertIn("calibrate --v0", str(ctx.exception))
        self.assertIn("--persist", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_rejects_missing_stock_slot(self):
        card = FakeCard({"mode": "normal", "flash": "none", "rst": "hz",
                         "stock": 0})
        plan = campaign.build_grid([6], [50], [80])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, 50, 3, 200, None)
        self.assertIn("--persist", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_link_down_retries_once_then_stops(self):
        card = FakeCard()
        plan = campaign.build_grid([6], [50], [80])
        calls = {"n": 0}

        def classifier(bdf=None):
            calls["n"] += 1
            raise campaign.ga102_classify.CardLinkDown("no link")

        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                         delete=False) as fh:
            path = fh.name
        try:
            with self.assertRaises(SystemExit):
                campaign.run_live(card, "0000:99:00.0", plan, 50, 3, 200,
                                  path, classifier=classifier,
                                  link_retry_s=0)
            lines = Path(path).read_text().splitlines()
        finally:
            Path(path).unlink()
        self.assertEqual(calls["n"], 2)          # one retry, no second glitch
        self.assertEqual(len(card.glitches), 1)
        self.assertEqual(len(lines), 1)
        self.assertFalse(json.loads(lines[0])["pci_link"])
        self.assertEqual(json.loads(lines[0])["eff_dip_ccr"], 94)

    def test_rows_log_effective_glitch_values(self):
        card = FakeCard()
        plan = campaign.build_grid([6], [1], [80])
        verdict = {"dsov": 0, "crc_status": 0x4555, "crc_h0": 5,
                   "plm_fusectrl": 0xFFFFFFFF, "goldilocks": False,
                   "failing": ["crc_h0"]}
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                         delete=False) as fh:
            path = fh.name
        try:
            rows = campaign.run_live(card, "0000:99:00.0", plan, 50, 3, 200,
                                     path, classifier=lambda bdf=None: verdict,
                                     link_retry_s=0)
            row = json.loads(Path(path).read_text().splitlines()[0])
        finally:
            Path(path).unlink()
        self.assertEqual(row["pw"], 1)          # request is logged unchanged
        self.assertEqual(row["eff_pw"], 5)      # firmware clamp is logged
        self.assertEqual(row["eff_dip_ccr"], 94)
        self.assertEqual(row["eff_gap"], 50)
        self.assertEqual(row["eff_pulses"], 3)
        self.assertEqual(row["eff_delay"], 80)
        self.assertEqual(row["eff_post"], 200)
        self.assertEqual(row["steps"], 9)
        self.assertEqual(rows[0]["eff_pw"], 5)

    def test_goldilocks_stops_after_one_shot(self):
        card = FakeCard()
        plan = campaign.build_grid([6, 12], [50], [80])
        verdict = {"dsov": 0, "crc_status": 0x4555, "crc_h0": 5,
                   "plm_fusectrl": 0xFFFFFFFF, "goldilocks": True,
                   "failing": []}
        rows = campaign.run_live(card, "0000:99:00.0", plan, 50, 3, 200,
                                 None, classifier=lambda bdf=None: verdict,
                                 link_retry_s=0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(card.glitches), 1)
        self.assertTrue(rows[0]["goldilocks"])


class DryRunTest(unittest.TestCase):
    def test_dips_are_computed_from_stock(self):
        plan = campaign.build_grid([6, 12], [50], [80])
        rows = campaign.plan_rows(plan, stock_ccr=100)
        self.assertEqual([row["dip_ccr"] for row in rows], [94, 88])

    def test_unknown_stock_leaves_dip_null(self):
        plan = campaign.build_grid([6], [50], [80])
        rows = campaign.plan_rows(plan, stock_ccr=None)
        self.assertIsNone(rows[0]["dip_ccr"])

    def test_dry_run_writes_one_jsonl_line_per_attempt(self):
        plan = campaign.build_grid([6, 12], [50, 100], [80], budget=4)
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                         delete=False) as fh:
            path = fh.name
        try:
            rows = campaign.dry_run(plan, stock_ccr=100, log_path=path)
        finally:
            pass
        lines = Path(path).read_text().splitlines()
        Path(path).unlink()
        self.assertEqual(len(rows), 4)
        self.assertEqual(len(lines), 4)
        self.assertEqual(json.loads(lines[0])["dip_ccr"], 94)


if __name__ == "__main__":
    unittest.main()