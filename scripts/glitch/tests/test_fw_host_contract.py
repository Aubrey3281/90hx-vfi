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

    def test_i2c_command_registered(self):
        text = FIRMWARE.read_text()
        self.assertIn("case 'i':", text)
        self.assertIn("i", pico_vid.PROTOCOL_COMMANDS)

    def test_i2c_has_no_data_write_path(self):
        # The only bus write is the one-byte register address with a
        # repeated START (nostop = true) that precedes a read.
        text = FIRMWARE.read_text()
        calls = re.findall(r"i2c_write_timeout_us\(([^;]*)\)", text)
        self.assertEqual(len(calls), 1, calls)
        # Address argument may be a cast, but it must be a single address
        # byte with a repeated START (nostop = true) and no payload.
        self.assertRegex(calls[0].replace(" ", ""),
                         r"^I2C_BUS,\(uint8_t\)addr,&r,1,true,I2C_TO_US$")


if __name__ == "__main__":
    unittest.main()