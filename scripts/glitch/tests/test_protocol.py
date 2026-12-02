import sys
import unittest
from pathlib import Path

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


STATUS_EMPTY_SLOT = ("pwmvid clk=150MHz mode=calib wrap=221 ccr=67 "
                     "duty=30.18% adc=812 mv=654 stock=0 flash=none rst=hz")


class StatusAndAdcTest(unittest.TestCase):
    def test_status_parses_firmware_line(self):
        card = make_card([
            "pwmvid clk=150MHz mode=calib wrap=221 ccr=67 duty=30.18% "
            "adc=812 mv=654 stock=0 flash=none",
            "ok",
        ])
        status = card.status()
        self.assertEqual(card.link.writes, ["v"])
        self.assertEqual(status["clk"], 150)
        self.assertEqual(status["mode"], "calib")
        self.assertEqual(status["wrap"], 221)
        self.assertEqual(status["ccr"], 67)
        self.assertAlmostEqual(status["duty"], 30.18)
        self.assertEqual(status["adc"], 812)
        self.assertEqual(status["flash"], "none")

    def test_adc_parses(self):
        card = make_card(["adc avg=812 n=12345 mv=654", "ok"])
        self.assertEqual(card.adc(), {"avg": 812, "n": 12345, "mv": 654})


class CommandFrameTest(unittest.TestCase):
    def test_glitch_frame(self):
        card = make_card([
            "glitch done dip=60 pw=50 gap=50 pulses=3 delay=117 post=200 "
            "adc=800 steps=9 trace=ok",
            "ok",
        ])
        summary = card.glitch(60, pw=50, gap=50, pulses=3, delay=117, post=200)
        self.assertEqual(card.link.writes, ["g 60 50 50 3 117 200"])
        self.assertEqual(summary["adc"], 800)
        self.assertEqual(summary["trace"], "ok")

    def test_glitch_returns_echoed_effective_values(self):
        card = make_card([
            "glitch done dip=60 pw=5 gap=5 pulses=16 delay=5000 post=100000 "
            "adc=800 steps=36 trace=ok rst=hz",
            "ok",
        ])
        summary = card.glitch(60, pw=1, gap=1, pulses=99, delay=9999,
                              post=200000)
        self.assertEqual(card.link.writes, ["g 60 1 1 99 9999 200000"])
        self.assertEqual(summary["pw"], 5)
        self.assertEqual(summary["gap"], 5)
        self.assertEqual(summary["pulses"], 16)
        self.assertEqual(summary["delay"], 5000)
        self.assertEqual(summary["post"], 100000)
        self.assertEqual(summary["steps"], 36)

    def test_glitch_missing_echo_field_raises(self):
        card = make_card(["glitch done dip=60 adc=800 trace=ok", "ok"])
        with self.assertRaises(pico_vid.CardError):
            card.glitch(60)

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


class RuntTest(unittest.TestCase):
    def test_runt_frame_and_echo(self):
        card = make_card([
            "runt done a=100 b=200 c=300 n=1 ameas=107 bmeas=207 cmeas=307 "
            "rst=hz",
            "ok",
        ])
        summary = card.runt(100, 200, 300)
        self.assertEqual(card.link.writes, ["z 100 200 300 1"])
        self.assertEqual(summary["a"], 100)
        self.assertEqual(summary["n"], 1)
        self.assertEqual(summary["ameas"], 107)
        self.assertEqual(summary["rst"], "hz")

    def test_runt_passes_n_and_echoes_clamped_values(self):
        card = make_card([
            "runt done a=0 b=100000000 c=100000000 n=16 ameas=0 "
            "bmeas=100000007 cmeas=100000007 rst=hz",
            "ok",
        ])
        summary = card.runt(-5, 200000000, 200000000, 99)
        self.assertEqual(card.link.writes, ["z -5 200000000 200000000 99"])
        self.assertEqual(summary["a"], 0)
        self.assertEqual(summary["b"], 100000000)
        self.assertEqual(summary["n"], 16)

    def test_runt_missing_echo_field_raises(self):
        card = make_card([
            "runt done a=100 b=200 c=300 n=1 ameas=107 bmeas=207 rst=hz",
            "ok",
        ])
        with self.assertRaises(pico_vid.CardError) as ctx:
            card.runt(100, 200, 300)
        self.assertIn("cmeas", str(ctx.exception))

    def test_runt_calib_reports_held_reset(self):
        card = make_card([
            "runt done a=100 b=200 c=300 n=2 ameas=107 bmeas=0 cmeas=307 "
            "rst=held",
            "ok",
        ])
        summary = card.runt(100, 200, 300, 2)
        self.assertEqual(card.link.writes, ["z 100 200 300 2"])
        self.assertEqual(summary["rst"], "held")
        self.assertEqual(summary["bmeas"], 0)


class ErrorPathTest(unittest.TestCase):
    def test_firmware_err_line_raises(self):
        card = make_card(["err ccr-range 2..219"])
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

    def test_trace_without_capture_raises(self):
        card = make_card(["err no-glitch-capture (run 'g' first)"])
        with self.assertRaises(pico_vid.CardError):
            card.trace()


class PersistGuardTest(unittest.TestCase):
    def test_unstable_idle_does_not_persist(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=67 duty=30.18% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo follow delta=9",
            "servo step ccr=67 duty=30.18% adc=812",
            "servo done ccr=67 adc=812 target=812 status=OK", "ok",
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
            "calib prepared ccr=67 duty=30.18% rst=low", "ok",
            "rst high-z", "ok",
            "adc avg=700 n=100 mv=564", "ok",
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
                         ["v", "p", "J", "s", "c 812", "r", "s", "s", "s", "s"])
        self.assertEqual(out["servo"]["done"]["ccr"], 68)
        self.assertFalse(out["persisted"])


class CalibrationModeTest(unittest.TestCase):
    STATUS_CALIB_HZ = STATUS_EMPTY_SLOT

    def test_prepare_frame(self):
        card = make_card(["calib prepared ccr=67 duty=30.18% rst=low", "ok"])
        card.prepare()
        self.assertEqual(card.link.writes, ["p"])

    def test_erase_frame(self):
        card = make_card([
            "stock erased; calib prepared ccr=67 duty=30.18% rst=low", "ok"])
        card.erase_stock()
        self.assertEqual(card.link.writes, ["e"])

    def test_record_v0_requires_passive(self):
        card = make_card([
            self.STATUS_CALIB_HZ, "ok",
            "adc avg=812 n=100 mv=654", "ok",
            "adc avg=816 n=100 mv=657", "ok",
        ])
        value = pico_vid.record_v0(card, samples=2, max_spread=4)
        self.assertEqual(value["samples"], [812, 816])
        self.assertEqual(value["target"], 814)
        self.assertEqual(card.link.writes, ["v", "s", "s"])

    def test_record_v0_rejects_normal_mode(self):
        card = make_card([
            "pwmvid clk=150MHz mode=normal wrap=221 ccr=100 duty=45.05% "
            "adc=812 mv=654 stock=100 flash=valid rst=hz", "ok",
        ])
        with self.assertRaises(pico_vid.CardError):
            pico_vid.record_v0(card, samples=1)

    def test_record_v0_rejects_held_reset(self):
        card = make_card([
            self.STATUS_CALIB_HZ.replace("rst=hz", "rst=low"), "ok"])
        with self.assertRaises(pico_vid.CardError):
            pico_vid.record_v0(card, samples=1)

    def test_calibrate_refuses_when_stock_slot_stored(self):
        card = make_card([
            "pwmvid clk=150MHz mode=normal wrap=221 ccr=100 duty=45.05% "
            "adc=812 mv=654 stock=100 flash=valid rst=hz", "ok",
        ])
        with self.assertRaises(pico_vid.CardError) as ctx:
            pico_vid.calibrate(card, 812, persist=True, settle=0)
        self.assertIn("erase-stock", str(ctx.exception))
        self.assertEqual(card.link.writes, ["v"])

    def test_calibrate_refuses_when_30pct_does_not_drop(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=67 duty=30.18% rst=low", "ok",
            "adc avg=812 n=100 mv=654", "ok",
        ])
        with self.assertRaises(pico_vid.CardError) as ctx:
            pico_vid.calibrate(card, 812, persist=True, settle=0,
                               prepare_timeout=0)
        self.assertIn("did not drop", str(ctx.exception))
        self.assertEqual(card.link.writes, ["v", "p", "s"])
        self.assertNotIn("w", card.link.writes)

    def test_calibrate_prepares_then_servos(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=67 duty=30.18% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo follow delta=9",
            "servo step ccr=67 duty=30.18% adc=812",
            "servo done ccr=67 adc=812 target=812 status=OK", "ok",
            "rst high-z", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
        ])
        out = pico_vid.calibrate(card, 812, persist=False, settle=2.0)
        self.assertEqual(card.link.writes, ["v", "p", "s", "c 812", "J", "s",
                                            "s", "s", "s"])
        self.assertEqual(out["idle"]["avg"], 813)
        self.assertFalse(out["persisted"])

    def test_calibrate_persists_when_idle_matches(self):
        card = make_card([
            STATUS_EMPTY_SLOT, "ok",
            "calib prepared ccr=67 duty=30.18% rst=low", "ok",
            "adc avg=700 n=100 mv=564", "ok",
            "servo follow delta=9",
            "servo step ccr=67 duty=30.18% adc=812",
            "servo done ccr=67 adc=812 target=812 status=OK", "ok",
            "rst high-z", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "adc avg=813 n=100 mv=655", "ok",
            "stock ccr=67 saved rst=hz", "ok",
        ])
        out = pico_vid.calibrate(card, 812, persist=True, settle=2.0)
        self.assertTrue(out["persisted"])
        self.assertEqual(card.link.writes[-1], "w")


class I2CTest(unittest.TestCase):
    def test_scan_parses_addresses(self):
        card = make_card(["i2c scan: 20 25 5c", "ok"])
        self.assertEqual(card.i2c_scan(), [0x20, 0x25, 0x5C])
        self.assertEqual(card.link.writes, ["i s"])

    def test_empty_scan(self):
        card = make_card(["i2c scan:", "ok"])
        self.assertEqual(card.i2c_scan(), [])
        self.assertEqual(card.link.writes, ["i s"])

    def test_read_frame_and_bytes(self):
        card = make_card(["i2c ok 00 80", "ok"])
        self.assertEqual(card.i2c_read(0x25, 0x00, 2), [0x00, 0x80])
        self.assertEqual(card.link.writes, ["i r 25 00 2"])

    def test_single_byte_read(self):
        card = make_card(["i2c ok 24", "ok"])
        self.assertEqual(card.i2c_read(0x25, 0x04), [0x24])
        self.assertEqual(card.link.writes, ["i r 25 04 1"])

    def test_baud_frame(self):
        card = make_card(["i2c baud 400000", "ok"])
        self.assertEqual(card.i2c_baud(400000), 400000)
        self.assertEqual(card.link.writes, ["i f 400000"])

    def test_release_frame(self):
        card = make_card(["i2c released", "ok"])
        self.assertEqual(card.i2c_release(), ["i2c released"])
        self.assertEqual(card.link.writes, ["i q"])

    def test_bus_low_raises(self):
        card = make_card(["err i2c-bus-low"])
        with self.assertRaises(pico_vid.CardError) as ctx:
            card.i2c_scan()
        self.assertIn("i2c-bus-low", str(ctx.exception))
        self.assertEqual(card.link.writes, ["i s"])

    def test_read_error_raises(self):
        card = make_card(["err i2c -2"])
        with self.assertRaises(pico_vid.CardError) as ctx:
            card.i2c_read(0x25, 0x00, 4)
        self.assertIn("i2c -2", str(ctx.exception))

    def test_bad_usage_raises(self):
        card = make_card(["err usage i s | i r <addr> <reg> <n> "
                          "| i f <hz> | i q"])
        with self.assertRaises(pico_vid.CardError):
            card.i2c_release()  # any command surfaces the err line

    def test_address_and_length_validated_before_send(self):
        for args in ((0x07, 0x00, 1), (0x80, 0x00, 1), (0x25, 0x100, 1),
                     (0x25, 0x00, 0), (0x25, 0x00, 33)):
            card = make_card([])
            with self.assertRaises(ValueError):
                card.i2c_read(*args)
            self.assertEqual(card.link.writes, [])

    def test_baud_validated_before_send(self):
        card = make_card([])
        with self.assertRaises(ValueError):
            card.i2c_baud(12345)
        self.assertEqual(card.link.writes, [])


if __name__ == "__main__":
    unittest.main()