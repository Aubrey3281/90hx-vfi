import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "glitch"))

import pico_vid  # noqa: E402

FIRMWARE = ROOT / "firmware" / "90hx" / "pwmvid.c"


class FirmwareHostContractTest(unittest.TestCase):
    def test_command_sets_match(self):
        text = FIRMWARE.read_text()
        cases = set(re.findall(r"case '(.)':", text))
        self.assertTrue(cases, "no dispatch cases found in pwmvid.c")
        self.assertEqual(cases, set(pico_vid.PROTOCOL_COMMANDS))

    def test_firmware_sources_exist(self):
        self.assertTrue(FIRMWARE.is_file())
        self.assertTrue((ROOT / "firmware" / "90hx" / "board.h").is_file())
        self.assertTrue((ROOT / "firmware" / "90hx" / "CMakeLists.txt").is_file())

    def test_firmware_limits_pinned(self):
        text = FIRMWARE.read_text()
        for literal in ("#define CCR_ABS_MAX   150u",
                        "#define BOOT_DUTY_PCT 45u",
                        "#define STOCK_VERSION     2u",
                        "#define STOCK_FLOOR 70u"):
            self.assertIn(literal, text)
        direct = text.index("#if REF_NET_DIRECT")
        other = text.index("#else", direct)
        for literal in ("#define CCR_MIN 28u", "#define DIP_MIN 20u",
                        "#define STEP_MAX 50u", "#define STEP_DWELL 80u"):
            self.assertIn(literal, text[direct:other])
        self.assertIn("#define CCR_MIN 2u", text[other:])
        self.assertIn("#define STEP_MAX 0u", text[other:])
        self.assertIn("#define STEP_DWELL 0u", text[other:])

    def test_glitch_has_no_dip_train(self):
        text = FIRMWARE.read_text()
        body = text[text.index("static void cmd_glitch"):]
        body = body[:body.index("\n}\n") + 3]
        self.assertIn("t_us>:<ccr>", body)
        self.assertNotIn("pulses", body)

    def test_removed_commands_stay_out(self):
        # The injector has no FB/PEX/I2C actuator and no sub-us reset shaper;
        # a reintroduced command would need a matching host-side change.
        for letter in "zkminx":
            self.assertNotIn(letter, pico_vid.PROTOCOL_COMMANDS)


if __name__ == "__main__":
    unittest.main()