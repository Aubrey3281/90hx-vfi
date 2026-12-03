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


STATUS_LINE = "fb injector clk=150MHz adc=812 mv=654 rst=hz trace=none"


class StatusAndAdcTest(unittest.TestCase):
    def test_status_parses_firmware_line(self):
        card = make_card([STATUS_LINE, "ok"])
        status = card.status()
        self.assertEqual(card.link.writes, ["v"])
        self.assertEqual(status["clk"], 150)
        self.assertEqual(status["adc"], 812)
        self.assertEqual(status["mv"], 654)
        self.assertEqual(status["rst"], "hz")

    def test_adc_parses(self):
        card = make_card(["adc avg=812 n=12345 mv=654", "ok"])
        self.assertEqual(card.adc(), {"avg": 812, "n": 12345, "mv": 654})


class ResetFrameTest(unittest.TestCase):
    def test_hold_and_release(self):
        card = make_card(["rst low", "ok", "rst high-z", "ok"])
        self.assertEqual(card.hold(), ["rst low"])
        self.assertEqual(card.release(), ["rst high-z"])
        self.assertEqual(card.link.writes, ["j", "J"])

    def test_pulse(self):
        card = make_card(["rst pulse 100ms", "ok"])
        self.assertEqual(card.pulse(), ["rst pulse 100ms"])
        self.assertEqual(card.link.writes, ["r"])


class InjectionFrameTest(unittest.TestCase):
    def test_fb_inject_echo(self):
        card = make_card([
            "fb inj done pre=2000 post=200 premeas=2003 postmeas=201 "
            "rst=hz trace=ok t0=rel",
            "ok",
        ])
        summary = card.fb_inject(2000, 200)
        self.assertEqual(card.link.writes, ["k 2000 200"])
        self.assertEqual(summary["pre"], 2000)
        self.assertEqual(summary["post"], 200)
        self.assertEqual(summary["premeas"], 2003)
        self.assertEqual(summary["postmeas"], 201)
        self.assertEqual(summary["trace"], "ok")
        self.assertEqual(summary["t0"], "rel")

    def test_fb_inject_missing_echo_field_raises(self):
        card = make_card(["fb inj done pre=2000 post=0", "ok"])
        with self.assertRaises(pico_vid.CardError):
            card.fb_inject(2000, 0)

    def test_fb_inject_client_rejects_out_of_range(self):
        card = make_card([])
        with self.assertRaises(ValueError):
            card.fb_inject(-1, 0)
        with self.assertRaises(ValueError):
            card.fb_inject(0, 30_000_001)
        self.assertEqual(card.link.writes, [])

    def test_rst_inj_echo(self):
        card = make_card([
            "rst-inj done delay=50 hold=1000 rst=hz trace=ok",
            "ok",
        ])
        summary = card.rst_inj(50, 1000)
        self.assertEqual(card.link.writes, ["m 50 1000"])
        self.assertEqual(summary["delay"], 50)
        self.assertEqual(summary["hold"], 1000)
        self.assertEqual(summary["trace"], "ok")


class ErrorPathTest(unittest.TestCase):
    def test_firmware_err_line_raises(self):
        card = make_card(["err usage k <pre_us> [post_us]"])
        with self.assertRaises(pico_vid.CardError) as ctx:
            card.fb_inject(1000, 0)
        self.assertIn("usage k", str(ctx.exception))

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
        card = make_card(["err no-capture (run 'k' or 'm' first)"])
        with self.assertRaises(pico_vid.CardError):
            card.trace()


class BootselTest(unittest.TestCase):
    def test_bootsel_returns_to_prompt(self):
        card = make_card(["reboot to BOOTSEL", "ok"])
        card.bootsel()
        self.assertEqual(card.link.writes, ["b"])
        self.assertTrue(card.link.closed is False)


if __name__ == "__main__":
    unittest.main()