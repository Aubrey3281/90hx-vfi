"""The driver guard fires only for a bound 10de:220d card."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pico_vid  # noqa: E402


class BoundDriverTest(unittest.TestCase):
    def _card(self, root, bdf="0000:01:00.0", vendor="0x10de",
              device="0x220d", driver=None):
        d = Path(root) / bdf
        d.mkdir(parents=True)
        (d / "vendor").write_text(vendor + "\n")
        (d / "device").write_text(device + "\n")
        if driver:
            target = Path(root) / "drivers" / driver
            target.mkdir(parents=True, exist_ok=True)
            (d / "driver").symlink_to(target)
        return d

    def test_missing_sysfs_is_ignored(self):
        self.assertIsNone(pico_vid.bound_driver("/nonexistent/sysfs"))

    def test_unbound_card(self):
        with tempfile.TemporaryDirectory() as td:
            self._card(td)
            self.assertIsNone(pico_vid.bound_driver(td))

    def test_other_device_is_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            self._card(td, device="0x2208", driver="nvidia")
            self.assertIsNone(pico_vid.bound_driver(td))

    def test_bound_card_returns_driver(self):
        with tempfile.TemporaryDirectory() as td:
            self._card(td, driver="nvidia")
            self.assertEqual(pico_vid.bound_driver(td), "nvidia")


class DriverGateTest(unittest.TestCase):
    def test_read_only_allowed(self):
        self.assertTrue(pico_vid.driver_gate("status", "nvidia"))

    def test_unbound_allows_everything(self):
        self.assertTrue(pico_vid.driver_gate("record-v0", None))

    def test_bound_glitch_refused_by_default(self):
        self.assertFalse(pico_vid.driver_gate("glitch", "nvidia"))

    def test_bound_glitch_allowed_on_bench(self):
        self.assertTrue(pico_vid.driver_gate("glitch", "nvidia", True))

    def test_bound_runt_refused_by_default(self):
        self.assertFalse(pico_vid.driver_gate("runt", "nvidia"))
        self.assertTrue(pico_vid.driver_gate("runt", "nvidia", True))

    def test_v0_never_allowed_with_driver(self):
        self.assertFalse(pico_vid.driver_gate("record-v0", "nvidia", True))
        self.assertFalse(pico_vid.driver_gate("calibrate", "nvidia", True))


if __name__ == "__main__":
    unittest.main()