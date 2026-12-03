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

    def test_no_pwm_or_calibration_commands(self):
        # The injector never drives a VRM VID pin and has no flash slot; a
        # reintroduced command would need a matching host-side change.
        for letter in "dcpewzgnxi":
            self.assertNotIn(letter, pico_vid.PROTOCOL_COMMANDS)


if __name__ == "__main__":
    unittest.main()