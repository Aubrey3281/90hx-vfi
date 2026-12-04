import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import campaign  # noqa: E402


class GridTest(unittest.TestCase):
    def test_order_is_dips_then_starts_then_holds(self):
        plan = campaign.build_grid([12, 6, 12], [0, -60], [300, 200])
        self.assertEqual(len(plan), 8)
        self.assertEqual(plan[0], {"dip_ccr": 6, "start_us": -60,
                                   "hold_us": 200})
        self.assertEqual(plan[-1], {"dip_ccr": 12, "start_us": 0,
                                    "hold_us": 300})

    def test_budget_truncates(self):
        plan = campaign.build_grid([6, 12], [50, 100], [80], budget=3)
        self.assertEqual(len(plan), 3)


class PlanValidationTest(unittest.TestCase):
    def test_dip_at_stock_is_refused(self):
        plan = campaign.build_grid([100], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.validate_plan(plan, 100)
        self.assertIn("at or above stock", str(ctx.exception))

    def test_dip_within_two_of_stock_is_refused(self):
        plan = campaign.build_grid([99], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.validate_plan(plan, 100)
        self.assertIn("less than 2 CCR below", str(ctx.exception))

    def test_two_below_stock_is_accepted(self):
        plan = campaign.build_grid([98], [-60], [200])
        campaign.validate_plan(plan, 100)


class FakeCard:
    STATUS = {"mode": "normal", "flash": "valid", "rst": "hz", "stock": 100,
              "ccr": 100, "net": "stock"}

    def __init__(self, status=None):
        self.status_values = dict(self.STATUS if status is None else status)
        self.glitches = []

    def status(self):
        return dict(self.status_values)

    def glitch(self, steps, post=200):
        self.glitches.append((steps, post))
        return {
            "steps": len(steps),
            "post": post,
            "first": steps[0][0],
            "last": steps[-1][0],
            "restore": 100,
            "adc": 812,
            "trace": "ok",
            "rst": "hz",
        }


class LiveLoopTest(unittest.TestCase):
    def test_rejects_calib_mode_with_actionable_hint(self):
        card = FakeCard({"mode": "calib", "flash": "none", "rst": "hz",
                         "stock": 0, "ccr": 100})
        plan = campaign.build_grid([6], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, None)
        self.assertIn("calibrate --v0", str(ctx.exception))
        self.assertIn("--persist", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_rejects_missing_stock_slot(self):
        card = FakeCard({"mode": "normal", "flash": "none", "rst": "hz",
                         "stock": 0, "ccr": 100})
        plan = campaign.build_grid([6], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, None)
        self.assertIn("--persist", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_rejects_ccr_away_from_stock(self):
        card = FakeCard({"mode": "normal", "flash": "valid", "rst": "hz",
                         "stock": 100, "ccr": 67})
        plan = campaign.build_grid([6], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, None)
        self.assertIn("is not the stock CCR", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_rejects_dip_at_or_above_stock(self):
        card = FakeCard()
        plan = campaign.build_grid([100], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, None)
        self.assertIn("at or above stock", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_rejects_direct_network_single_step(self):
        card = FakeCard({"mode": "normal", "flash": "valid", "rst": "hz",
                         "stock": 100, "ccr": 100, "net": "direct"})
        plan = campaign.build_grid([6], [-60], [200])
        with self.assertRaises(SystemExit) as ctx:
            campaign.run_live(card, "0000:99:00.0", plan, None)
        self.assertIn("direct network", str(ctx.exception))
        self.assertEqual(card.glitches, [])

    def test_link_down_retries_once_then_stops(self):
        card = FakeCard()
        plan = campaign.build_grid([6], [-60], [200])
        calls = {"n": 0}

        def classifier(bdf=None):
            calls["n"] += 1
            raise campaign.ga102_classify.CardLinkDown("no link")

        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                         delete=False) as fh:
            path = fh.name
        try:
            with self.assertRaises(SystemExit):
                campaign.run_live(card, "0000:99:00.0", plan, path,
                                  classifier=classifier, link_retry_s=0)
            lines = Path(path).read_text().splitlines()
        finally:
            Path(path).unlink()
        self.assertEqual(calls["n"], 2)          # one retry, no second glitch
        self.assertEqual(len(card.glitches), 1)
        self.assertEqual(len(lines), 1)
        row = json.loads(lines[0])
        self.assertFalse(row["pci_link"])
        self.assertEqual(row["dip_ccr"], 6)
        self.assertEqual(row["start_us"], -60)
        self.assertEqual(row["hold_us"], 200)
        self.assertEqual(row["eff_restore"], 100)

    def test_rows_log_effective_glitch_values(self):
        card = FakeCard()
        plan = campaign.build_grid([6], [-60], [200])
        verdict = {"dsov": 0, "crc_status": 0x4555, "crc_h0": 5,
                   "plm_fusectrl": 0xFFFFFFFF, "goldilocks": False,
                   "failing": ["crc_h0"]}
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                         delete=False) as fh:
            path = fh.name
        try:
            rows = campaign.run_live(card, "0000:99:00.0", plan, path,
                                     classifier=lambda bdf=None: verdict,
                                     link_retry_s=0)
            row = json.loads(Path(path).read_text().splitlines()[0])
        finally:
            Path(path).unlink()
        self.assertEqual(card.glitches, [([(-60, 6)], 200)])
        self.assertEqual(row["dip_ccr"], 6)
        self.assertEqual(row["eff_steps"], 1)
        self.assertEqual(row["eff_post"], 200)
        self.assertEqual(row["eff_first"], -60)
        self.assertEqual(row["eff_last"], -60)
        self.assertEqual(row["eff_restore"], 100)
        self.assertEqual(rows[0]["eff_steps"], 1)

    def test_goldilocks_stops_after_one_shot(self):
        card = FakeCard()
        plan = campaign.build_grid([6, 12], [-60], [200])
        verdict = {"dsov": 0, "crc_status": 0x4555, "crc_h0": 5,
                   "plm_fusectrl": 0xFFFFFFFF, "goldilocks": True,
                   "failing": []}
        rows = campaign.run_live(card, "0000:99:00.0", plan, None,
                                 classifier=lambda bdf=None: verdict,
                                 link_retry_s=0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(card.glitches), 1)
        self.assertTrue(rows[0]["goldilocks"])


class DryRunTest(unittest.TestCase):
    def test_plan_rows_carry_the_attempt_grid(self):
        plan = campaign.build_grid([6, 12], [-60], [200])
        rows = campaign.plan_rows(plan)
        self.assertEqual([row["dip_ccr"] for row in rows], [6, 12])

    def test_dry_run_writes_one_jsonl_line_per_attempt(self):
        plan = campaign.build_grid([6, 12], [-60, 0], [200], budget=4)
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                         delete=False) as fh:
            path = fh.name
        try:
            rows = campaign.dry_run(plan, path)
            lines = Path(path).read_text().splitlines()
        finally:
            Path(path).unlink()
        self.assertEqual(len(rows), 4)
        self.assertEqual(len(lines), 4)
        self.assertEqual(json.loads(lines[0]),
                         {"attempt": 1, "dip_ccr": 6, "start_us": -60,
                          "hold_us": 200})


if __name__ == "__main__":
    unittest.main()