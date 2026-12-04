import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pico_vid  # noqa: E402


class FakeLink:
    def __init__(self, script):
        self.script = list(script)
        self.writes = []
        self.closed = False

    def write_line(self, line):
        self.writes.append(line)

    def read_line(self):
        return self.script.pop(0) if self.script else None

    def close(self):
        self.closed = True


def make_card(script, timeout=0.2):
    return pico_vid.Card(FakeLink(script), timeout=timeout)


STATUS_EMPTY_SLOT = ("pwmvid clk=150MHz net=stock mode=calib wrap=221 ccr=100 "
                     "duty=45.05% adc=812 mv=654 stock=0 flash=none lim=150 "
                     "rst=hz")
STATUS_STORED_SLOT = ("pwmvid clk=150MHz net=stock mode=normal wrap=221 "
                      "ccr=100 duty=45.05% adc=812 mv=654 stock=100 "
                      "flash=valid lim=115 rst=hz")


class StatusAndAdcTest(unittest.TestCase):
    def test_status_parses_firmware_line(self):
        card = make_card([
            STATUS_EMPTY_SLOT,
            "ok",
        ])
        status = card.status()
        self.assertEqual(card.link.writes, ["v"])
        self.assertEqual(status["clk"], 150)
        self.assertEqual(status["mode"], "calib")
        self.assertEqual(status["wrap"], 221)
        self.assertEqual(status["ccr"], 100)
        self.assertAlmostEqual(status["duty"], 45.05)
        self.assertEqual(status["adc"], 812)
        self.assertEqual(status["flash"], "none")
        self.assertEqual(status["net"], "stock")
        self.assertEqual(status["lim"], 150)

    def test_adc_parses(self):
        card = make_card(["adc avg=812 n=12345 mv=654", "ok"])
        self.assertEqual(card.adc(), {"avg": 812, "n": 12345, "mv": 654})


class CommandFrameTest(unittest.TestCase):
    def test_glitch_frame(self):
        card = make_card([
            "glitch done steps=1 post=200 first=-60 last=-60 restore=100 "
            "adc=800 trace=ok rst=hz",
            "ok",
        ])
        summary = card.glitch([(-60, 6)], post=200)
        self.assertEqual(card.link.writes, ["g 200 -60:6"])
        self.assertEqual(summary["restore"], 100)
        self.assertEqual(summary["trace"], "ok")
        self.assertEqual(summary["steps"], 1)

    def test_glitch_two_level_frame(self):
        card = make_card([
            "glitch done steps=2 post=350 first=-200 last=-50 restore=104 "
            "adc=800 trace=ok rst=hz",
            "ok",
        ])
        summary = card.glitch([(-200, 56), (-50, 31)], post=350)
        self.assertEqual(card.link.writes, ["g 350 -200:56 -50:31"])
        self.assertEqual(summary["first"], -200)
        self.assertEqual(summary["last"], -50)

    def test_glitch_echo_has_all_keys(self):
        card = make_card([
            "glitch done steps=1 post=200 first=0 last=0 restore=100 adc=800 "
            "trace=ok rst=hz",
            "ok",
        ])
        summary = card.glitch([(0, 60)])
        for key in pico_vid.GLITCH_ECHO_KEYS:
            self.assertIn(key, summary)

    def test_glitch_missing_echo_field_raises(self):
        card = make_card([
            "glitch done post=200 first=-60 last=-60 restore=100 adc=800 "
            "trace=ok",
            "ok",
        ])
        with self.assertRaises(pico_vid.CardError):
            card.glitch([(-60, 6)])

    def test_glitch_rejects_out_of_range(self):
        card = make_card([])
        with self.assertRaises(ValueError):
            card.glitch([(0, 6)] * 9)
        with self.assertRaises(ValueError):
            card.glitch([(20001, 6)])
        with self.assertRaises(ValueError):
            card.glitch([(0, 6)], post=100001)
        self.assertEqual(card.link.writes, [])

    def test_servo_frame_and_report(self):
        card = make_card([
            "servo follow delta=9",
            "servo step ccr=68 duty=30.63% adc=820",
            "servo step ccr=69 duty=31.08% adc=830",
            "servo done ccr=68 adc=820 target=812 status=CLOSEST_BACK",
            "ok",
        ])
        summary = card.servo(812)
        self.assertEqual(card.link.writes, ["c 812"])
        self.assertEqual(summary["follow_delta"], 9)
        self.assertEqual(summary["done"]["ccr"], 68)
        self.assertEqual(summary["done"]["status"], "CLOSEST_BACK")
        self.assertTrue(summary["best_observed"]["agrees"])

    def test_servo_report_flags_disagreement(self):
        card = make_card([
            "servo follow delta=9",
            "servo step ccr=68 duty=30.63% adc=812",
            "servo step ccr=69 duty=31.08% adc=830",
            "servo done ccr=69 adc=830 target=812 status=OK",
            "ok",
        ])
        summary = card.servo(812)
        self.assertFalse(summary["best_observed"]["agrees"])
        self.assertEqual(summary["best_observed"]["ccr"], 68)

    def test_servo_missing_done_raises(self):
        card = make_card(["servo follow delta=9", "ok"])
        with self.assertRaises(pico_vid.CardError):
            card.servo(812)


class TransferTest(unittest.TestCase):
    def test_transfer_records_each_level(self):
        card = make_card([
            "pwmvid clk=150MHz net=stock mode=calib wrap=221 ccr=100 "
            "duty=45.05% adc=812 mv=654 stock=0 flash=none lim=150 rst=low",
            "ok",
            "duty ccr=60 duty=27.03%", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "duty ccr=80 duty=36.04%", "ok",
            "adc avg=800 n=100 mv=645", "ok",
        ])
        rows = card.transfer([60, 80], hold_s=0)
        self.assertEqual(card.link.writes,
                         ["v", "d 60", "s", "d 80", "s"])
        self.assertEqual(rows, [{"ccr": 60, "avg": 700, "mv": 564},
                               {"ccr": 80, "avg": 800, "mv": 645}])

    def test_transfer_refused_with_reset_released(self):
        card = make_card([
            "pwmvid clk=150MHz net=stock mode=normal wrap=221 ccr=100 "
            "duty=45.05% adc=812 mv=654 stock=100 flash=valid lim=115 rst=hz",
            "ok",
        ])
        with self.assertRaises(pico_vid.CardError) as ctx:
            card.transfer([60], hold_s=0)
        self.assertIn("PEX_RST held low", str(ctx.exception))
        self.assertEqual(card.link.writes, ["v"])


class ErrorPathTest(unittest.TestCase):
    def test_firmware_err_line_raises(self):
        card = make_card(["err ccr-range 2..150"])
        with self.assertRaises(pico_vid.CardError) as ctx:
            card.status()
        self.assertIn("ccr-range", str(ctx.exception))

    def test_client_rejects_out_of_range_ccr(self):
        card = make_card([])
        with self.assertRaises(ValueError):
            card.set_ccr(250)
        self.assertEqual(card.link.writes, [])

    def test_timeout_raises(self):
        card = make_card([], timeout=0.02)
        with self.assertRaises(pico_vid.CardError):
            card.status()


class TraceTest(unittest.TestCase):
    def test_trace_header_and_rows(self):
        card = make_card([
            "trace n=7500 first=13500 t0=15000 ns_per=2004 over=0 ring=16384",
            "321 322 323 324 325 326 327 328",
            "329 32A",
            "ok",
        ])
        header, rows = card.trace()
        self.assertEqual(header["n"], 7500)
        self.assertEqual(header["t0"], 15000)
        self.assertEqual(header["first"], 13500)
        self.assertEqual(header["ns_per"], 2004)
        self.assertEqual(rows[0].split()[0], "321")
        self.assertEqual(len(rows), 2)
        samples = [int(tok, 16) for row in rows for tok in row.split()]
        self.assertEqual(samples[:3], [0x321, 0x322, 0x323])

    def test_time_axis_is_relative_to_t0(self):
        header = {"n": 4, "first": 13500, "t0": 15000, "ns_per": 2000}
        self.assertEqual(pico_vid.trace_times(header, 4),
                         [-3000.0, -2998.0, -2996.0, -2994.0])
        self.assertIsNone(pico_vid.trace_times({}, 4))

    def test_summary_reports_depth_and_edge_voltages(self):
        header = {"first": 1500, "t0": 1500, "ns_per": 2000}
        summary = pico_vid.trace_summary(header, [4095, 2048, 1024, 512])
        self.assertEqual(summary["min_mv"], 412.6)
        self.assertEqual(summary["min_at_us"], 6.0)
        self.assertEqual(summary["max_mv"], 3300.0)
        self.assertEqual(summary["max_at_us"], 0.0)
        self.assertEqual(summary["at_mv"]["-300"], 3300.0)
        self.assertEqual(summary["at_mv"]["1000"], 412.6)

    def test_trace_without_capture_raises(self):
        card = make_card(["err no-glitch-capture (run 'g' first)"])
        with self.assertRaises(pico_vid.CardError):
            card.trace()


class PersistGuardTest(unittest.TestCase):
    def test_unstable_idle_does_not_persist(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=100 duty=45.05% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo follow delta=9",
            "servo step ccr=68 duty=30.63% adc=812",
            "servo done ccr=68 adc=812 target=812 status=OK", "ok",
            "rst high-z", "ok",
        ] + [part for v in (800, 830, 805, 835)
             for part in ("adc avg=%d n=100 mv=654" % v, "ok")]
        )
        out = pico_vid.calibrate(card, 812, persist=True, settle=0.01)
        self.assertFalse(out["persisted"])
        self.assertIn("did not settle", out["reason"])
        self.assertNotIn("w", card.link.writes)


class ReleaseFirstTest(unittest.TestCase):
    def test_release_first_orders_release_servo_pulse(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=100 duty=45.05% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "rst high-z", "ok",
            "servo follow delta=4",
            "servo step ccr=68 duty=30.63% adc=820",
            "servo done ccr=68 adc=820 target=812 status=CLOSEST_BACK", "ok",
            "rst pulse 100ms", "ok",
            "adc avg=812 n=100 mv=654", "ok",
            "adc avg=812 n=100 mv=654", "ok",
            "adc avg=812 n=100 mv=654", "ok",
            "adc avg=812 n=100 mv=654", "ok",
        ])
        out = pico_vid.calibrate(card, 812, release_first=True,
                                 boot_settle=0, settle=2.0)
        self.assertEqual(card.link.writes,
                         ["v", "p", "s", "s", "s", "J", "c 812", "r",
                          "s", "s", "s", "s"])
        self.assertEqual(out["servo"]["done"]["ccr"], 68)
        self.assertFalse(out["persisted"])


class CalibrationModeTest(unittest.TestCase):
    def test_prepare_frame(self):
        card = make_card(["calib prepared ccr=100 duty=45.05% rst=low", "ok"])
        card.prepare()
        self.assertEqual(card.link.writes, ["p"])

    def test_erase_frame(self):
        card = make_card([
            "stock erased; calib prepared ccr=100 duty=45.05% rst=low", "ok"])
        card.erase_stock()
        self.assertEqual(card.link.writes, ["e"])

    def test_record_v0_requires_passive(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "adc avg=812 n=100 mv=654", "ok",
            "adc avg=816 n=100 mv=657", "ok",
        ])
        value = pico_vid.record_v0(card, samples=2, max_spread=4)
        self.assertEqual(value["samples"], [812, 816])
        self.assertEqual(value["target"], 814)
        self.assertEqual(card.link.writes, ["v", "s", "s"])

    def test_record_v0_rejects_normal_mode(self):
        card = make_card([STATUS_STORED_SLOT, "ok"])
        with self.assertRaises(pico_vid.CardError):
            pico_vid.record_v0(card, samples=1)

    def test_record_v0_rejects_held_reset(self):
        card = make_card([
            STATUS_EMPTY_SLOT.replace("rst=hz", "rst=low"), "ok"])
        with self.assertRaises(pico_vid.CardError):
            pico_vid.record_v0(card, samples=1)

    def test_calibrate_refuses_when_stock_slot_stored(self):
        card = make_card([STATUS_STORED_SLOT, "ok"])
        with self.assertRaises(pico_vid.CardError) as ctx:
            pico_vid.calibrate(card, 812, persist=True, settle=0)
        self.assertIn("erase-stock", str(ctx.exception))
        self.assertEqual(card.link.writes, ["v"])

    def test_calibrate_rejects_v0_out_of_band(self):
        card = make_card([STATUS_EMPTY_SLOT, "ok"])
        with self.assertRaises(pico_vid.CardError) as ctx:
            pico_vid.calibrate(card, 200, persist=False, settle=0)
        self.assertIn("400..1400", str(ctx.exception))
        self.assertEqual(card.link.writes, ["v"])

    def test_calibrate_aborts_on_not_following(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=100 duty=45.05% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo status=NOT_FOLLOWING ccr=100 adc=700 target=812",
            "err not-following",
        ])
        with self.assertRaises(pico_vid.CardError) as ctx:
            pico_vid.calibrate(card, 812, persist=True, settle=0)
        self.assertIn("not-following", str(ctx.exception))
        self.assertEqual(card.link.writes,
                         ["v", "p", "s", "s", "s", "c 812"])

    def test_calibrate_aborts_on_ccr_limit(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=100 duty=45.05% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo done ccr=150 adc=800 target=812 status=CCR_LIMIT", "ok",
        ])
        with self.assertRaises(pico_vid.CardError) as ctx:
            pico_vid.calibrate(card, 812, persist=True, settle=0)
        self.assertIn("CCR_LIMIT", str(ctx.exception))
        self.assertNotIn("J", card.link.writes)
        self.assertNotIn("w", card.link.writes)

    def test_calibrate_prepares_then_servos(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=100 duty=45.05% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo follow delta=9",
            "servo step ccr=68 duty=30.63% adc=812",
            "servo done ccr=68 adc=812 target=812 status=OK", "ok",
            "rst high-z", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
        ])
        out = pico_vid.calibrate(card, 812, persist=False, settle=2.0)
        self.assertEqual(card.link.writes, ["v", "p", "s", "s", "s", "c 812",
                                            "J", "s", "s", "s", "s"])
        self.assertEqual(out["idle"]["avg"], 813)
        self.assertFalse(out["persisted"])

    def test_calibrate_persists_when_idle_matches(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=100 duty=45.05% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo follow delta=9",
            "servo step ccr=68 duty=30.63% adc=812",
            "servo done ccr=68 adc=812 target=812 status=OK", "ok",
            "rst high-z", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "stock ccr=68 net=stock saved rst=hz", "ok",
        ])
        out = pico_vid.calibrate(card, 812, persist=True, settle=2.0)
        self.assertTrue(out["persisted"])
        self.assertEqual(card.link.writes[-1], "w")


class RstTestGuardTest(unittest.TestCase):
    def test_rst_test_refused_in_calib(self):
        card = make_card([STATUS_EMPTY_SLOT, "ok"])
        with mock.patch.object(pico_vid, "open_card", return_value=card), \
                mock.patch.object(pico_vid, "bound_driver", return_value=None):
            rc = pico_vid.main(["rst-test"])
        self.assertEqual(rc, 1)
        self.assertEqual(card.link.writes, ["v"])


if __name__ == "__main__":
    unittest.main()