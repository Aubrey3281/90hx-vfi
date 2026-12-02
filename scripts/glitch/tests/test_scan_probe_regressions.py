"""Offline regressions for the row dumper and the FF burn probe.

Both modules are loaded by path so the tests need no package layout and never
touch hardware: every BAR0 access goes through a stub object.
"""
import hashlib
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, ROOT / relpath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


probe = _load("ff_burn_probe", "scripts/probe/ff_burn_probe.py")
dump = _load("ga102_row_dump", "scripts/scan/ga102_row_dump.py")


class FakeBar:
    """Minimal BAR0 stand-in: a dword map plus a write log."""

    def __init__(self, fusectrl, fuseaddr, debugctrl, fail_off=None):
        self.regs = {probe.FUSE_CTRL: fusectrl,
                     probe.FUSE_ADDR: fuseaddr,
                     probe.DEBUG_CTRL: debugctrl}
        self.writes = []
        self.fail_off = fail_off

    def rd(self, off):
        return self.regs[off]

    def wr(self, off, val):
        if off == self.fail_off:
            raise RuntimeError(f"write 0x{off:06X} failed")
        self.writes.append((off, val))
        self.regs[off] = val


IDLE = probe.STATE_IDLE


class FusectrlRestoreValueTest(unittest.TestCase):
    def test_idle_and_equal_writes_nothing(self):
        self.assertIsNone(probe.fusectrl_restore_value(IDLE, IDLE))

    def test_idle_and_different_returns_saved_value(self):
        self.assertEqual(probe.fusectrl_restore_value(IDLE, IDLE | 0x8),
                         IDLE | 0x8)

    def test_busy_controller_is_never_written(self):
        busy = 0x1 << 16
        self.assertIsNone(probe.fusectrl_restore_value(busy, IDLE))

    def test_busy_controller_equal_value_writes_nothing(self):
        busy = 0x1 << 16
        self.assertIsNone(probe.fusectrl_restore_value(busy, busy))


class RestoreMatchesTest(unittest.TestCase):
    BEFORE = {"fusectrl": IDLE, "fuseaddr": 0x14D, "debugctrl": 0x11}

    def test_all_three_equal(self):
        self.assertTrue(probe.restore_matches(self.BEFORE, dict(self.BEFORE)))

    def test_fusectrl_drift_fails(self):
        after = dict(self.BEFORE, fusectrl=IDLE | 0x1)
        self.assertFalse(probe.restore_matches(self.BEFORE, after))

    def test_fuseaddr_drift_fails(self):
        self.assertFalse(probe.restore_matches(
            self.BEFORE, dict(self.BEFORE, fuseaddr=0x200)))

    def test_debugctrl_drift_fails(self):
        self.assertFalse(probe.restore_matches(
            self.BEFORE, dict(self.BEFORE, debugctrl=0x13)))

    def test_unreadable_register_fails(self):
        self.assertFalse(probe.restore_matches(
            self.BEFORE, dict(self.BEFORE, debugctrl=None)))

    def test_missing_key_fails(self):
        self.assertFalse(probe.restore_matches(
            self.BEFORE, {"fusectrl": IDLE, "fuseaddr": 0x14D}))


class RestoreFuseRegsTest(unittest.TestCase):
    def setUp(self):
        self.before = {"fusectrl": IDLE, "fuseaddr": 0x14D,
                       "debugctrl": 0x11}

    def _bar(self, fusectrl=None, fail_off=None):
        return FakeBar(IDLE if fusectrl is None else fusectrl, 0x14D, 0x11,
                       fail_off=fail_off)

    def test_idle_same_value_sends_only_addr(self):
        bar = self._bar()
        snap, err = probe.restore_fuse_regs(bar, self.before)
        self.assertIsNone(err)
        self.assertEqual(bar.writes, [(probe.FUSE_ADDR, 0x14D)])
        self.assertTrue(probe.restore_matches(self.before, snap))

    def test_idle_changed_value_restores_ctrl(self):
        bar = self._bar(fusectrl=IDLE | 0x1)
        snap, err = probe.restore_fuse_regs(bar, self.before)
        self.assertIsNone(err)
        self.assertEqual(bar.writes[0], (probe.FUSE_CTRL, IDLE))
        self.assertEqual(bar.writes[1], (probe.FUSE_ADDR, 0x14D))
        self.assertTrue(probe.restore_matches(self.before, snap))

    def test_busy_controller_leaves_ctrl_alone_and_reports_drift(self):
        busy = 0x2 << 16
        bar = self._bar(fusectrl=busy)
        snap, err = probe.restore_fuse_regs(bar, self.before)
        self.assertIsNone(err)
        self.assertEqual(bar.writes, [(probe.FUSE_ADDR, 0x14D)])
        self.assertEqual(snap["fusectrl"], busy)
        self.assertFalse(probe.restore_matches(self.before, snap))

    def test_write_failure_is_reported_not_raised(self):
        bar = self._bar(fusectrl=IDLE | 0x1, fail_off=probe.FUSE_CTRL)
        snap, err = probe.restore_fuse_regs(bar, self.before)
        self.assertIn("RuntimeError", err)
        self.assertFalse(probe.restore_matches(self.before, snap))


class FindTargetTest(unittest.TestCase):
    DEVICES = [
        ("0000:00:02.0", "/sys/02", "0x030000", (0xB7 << 24, 7, 6)),  # GA102
        ("0000:00:03.0", "/sys/03", "0x0b400000", (0xB7 << 24, 7, 6)),  # audio class
        ("0000:00:04.0", "/sys/04", "0x030000", (0x17 << 24, 8, 6)),   # GA100
        ("0000:00:05.0", "/sys/05", "0x030000", (0xB7 << 24, 6, 4)),   # GA104
        ("0000:00:06.0", "/sys/06", "0x030000", (0xB7 << 24, 7, 6)),   # second GA102
    ]

    def setUp(self):
        self.calls = []
        self.devices = list(self.DEVICES)
        self._pci = dump.pci_devices
        self._probe = dump.probe_card
        dump.pci_devices = self._fake_pci_devices
        dump.probe_card = self._fake_probe_card

    def tearDown(self):
        dump.pci_devices = self._pci
        dump.probe_card = self._probe

    def _fake_pci_devices(self, display_only=True):
        self.calls.append(display_only)
        for bdf, d, cls, _probe in self.devices:
            if not display_only or cls.startswith("0x03"):
                yield bdf, d

    def _fake_probe_card(self, bdf, sysdir):
        for known, _d, _cls, probe in self.devices:
            if known == bdf:
                return probe
        return None

    def test_display_class_only_by_default(self):
        bdf, _d, boot = dump.find_target()
        self.assertEqual(bdf, "0000:00:02.0")
        self.assertEqual(self.calls, [True])

    def test_force_lifts_class_filter(self):
        self.devices = self.DEVICES[:2]
        bdf, _d, _boot = dump.find_target(force=True)
        self.assertEqual(bdf, "0000:00:02.0")
        self.assertEqual(self.calls, [False])

    def test_force_still_requires_ga102_topology(self):
        self.devices = self.DEVICES[2:3]
        bdf, _d, _boot = dump.find_target(force=True)
        self.assertIsNone(bdf)
        self.assertEqual(self.calls, [False])

    def test_auto_find_skips_non_ga102_dies(self):
        self.devices = [self.DEVICES[3], self.DEVICES[4]]
        bdf, _d, _boot = dump.find_target()
        self.assertEqual(bdf, "0000:00:06.0")

    def test_find_targets_returns_every_ga102(self):
        self.devices = [self.DEVICES[0], self.DEVICES[3], self.DEVICES[4]]
        found = [bdf for bdf, _d, _boot in dump.find_targets()]
        self.assertEqual(found, ["0000:00:02.0", "0000:00:06.0"])


class CardFingerprintTest(unittest.TestCase):
    def test_enable_rom_false_leaves_rom_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "vendor").write_text("0x10de\n")
            (p / "rom").write_text("keep")
            fp = dump.card_fingerprint(td, {}, {}, enable_rom=False)
            self.assertIsNone(fp["rom_sha256"])
            self.assertEqual((p / "rom").read_text(), "keep")
            self.assertEqual(fp["pci_ids"]["vendor"], "0x10de")

    def test_rom_enabled_path_still_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "rom").write_text("")
            fp = dump.card_fingerprint(td, {}, {})
            self.assertEqual(fp["rom_sha256"],
                             hashlib.sha256(b"1").hexdigest())
            self.assertEqual((p / "rom").read_text(), "0")


class RowDumpRestoreTest(unittest.TestCase):
    BEFORE = {"fusectrl": IDLE, "fuseaddr": 0x14D, "debugctrl": 0}

    def test_all_three_match(self):
        self.assertTrue(dump.restored(self.BEFORE, dict(self.BEFORE)))

    def test_fusectrl_drift_fails(self):
        after = dict(self.BEFORE, fusectrl=IDLE | 1)
        self.assertFalse(dump.restored(self.BEFORE, after))

    def test_unreadable_register_fails(self):
        after = dict(self.BEFORE, debugctrl=None)
        self.assertFalse(dump.restored(self.BEFORE, after))


class NamedTableTest(unittest.TestCase):
    def test_no_address_is_shared_by_two_labels(self):
        seen = {}
        for label, off in dump.NAMED.items():
            self.assertNotIn(off, seen,
                             f"0x{off:08X} used by {seen.get(off)} and {label}")
            seen[off] = label


if __name__ == "__main__":
    unittest.main()


class DumpTopologyTest(unittest.TestCase):
    def test_ga102(self):
        self.assertEqual(dump.topology({"PTOP_NUM_GPCS": 7,
                                        "PTOP_TPC_PER_GPC": 6}), (7, 6))

    def test_masks_low_bits(self):
        self.assertEqual(dump.topology({"PTOP_NUM_GPCS": 0x107,
                                        "PTOP_TPC_PER_GPC": 0x6}), (7, 6))

    def test_unreadable(self):
        self.assertEqual(dump.topology({}), (None, None))


class ProbeCardTest(unittest.TestCase):
    def test_missing_resource_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(dump.probe_card("x", d))

    def test_short_resource_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "resource0")
            with open(path, "wb") as f:
                f.write(b"\0" * 16)
            self.assertIsNone(dump.probe_card("x", d))
