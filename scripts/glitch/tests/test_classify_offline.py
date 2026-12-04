import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "glitch"))

import ga102_classify as gc  # noqa: E402

RESCAN = ROOT / "artifacts" / "90hx" / "rescan_90hx.json"


class ClassifyValuesTest(unittest.TestCase):
    def test_locked_card(self):
        result = gc.classify_values(1, 0x4555, 0xFFFFFFFF, link=True)
        self.assertFalse(result["goldilocks"])
        self.assertEqual(result["failing"], ["dsov_zero"])
        self.assertEqual(result["crc_h0"], 5)

    def test_ga100_style_crc_also_decodes(self):
        result = gc.classify_values(0, 0x0055, 0xFFFFFFFF, link=True)
        self.assertTrue(result["goldilocks"])

    def test_bad_crc_h0(self):
        result = gc.classify_values(0, 0x4545, 0xFFFFFFFF, link=True)
        self.assertFalse(result["goldilocks"])
        self.assertIn("crc_h0_5", result["failing"])

    def test_dsov_sentinel_is_not_a_window(self):
        # An unreadable BAR0 returns 0xBADF1020 / 0xFFFFFFFx, whose bit0 is
        # clear; only a real 0 may report the window.
        result = gc.classify_values(0xBADF1020, 0x4555, 0xFFFFFFFF, link=True)
        self.assertFalse(result["goldilocks"])
        self.assertEqual(result["failing"], ["dsov_zero"])
        self.assertFalse(result["dsov_valid"])

    def test_crc_sentinel_is_not_a_window(self):
        result = gc.classify_values(0, 0xBADF5040, 0xFFFFFFFF, link=True)
        self.assertFalse(result["goldilocks"])
        self.assertIn("crc_h0_5", result["failing"])

    def test_dsov_outside_zero_one_is_invalid(self):
        result = gc.classify_values(2, 0x4555, 0xFFFFFFFF, link=True)
        self.assertFalse(result["goldilocks"])
        self.assertFalse(result["dsov_valid"])

    def test_link_down_blocks_goldilocks(self):
        result = gc.classify_values(0, 0x4555, 0xFFFFFFFF, link=False)
        self.assertFalse(result["goldilocks"])
        self.assertEqual(result["failing"], ["pci_link"])


class BurnReadinessTest(unittest.TestCase):
    def _aliases(self, **over):
        a = {k: 0 for k in gc.ALIAS16}
        a.update(over)
        return a

    def test_privkey_three_bit_field_counts_as_nonzero(self):
        # row0[8:6], 90HX reads 4 -> bit0 is clear, so `v & 1` would miss it
        result = gc.classify_values(0, 0x4555, 0xFFFFFFFF,
                                    aliases=self._aliases(PRIVKEY_ACC_DIS=4),
                                    wdata_wr_secure=0, sbfe=0)
        self.assertEqual(result["aliases_nonzero"], {"PRIVKEY_ACC_DIS": 4})
        self.assertFalse(result["burn_ready"])
        self.assertIn("aliases_all_zero", result["burn_failing"])

    def test_all_aliases_zero_and_gates_open_is_burn_ready(self):
        result = gc.classify_values(0, 0x4555, 0xFFFFFFFF,
                                    aliases=self._aliases(),
                                    wdata_wr_secure=0, sbfe=0)
        self.assertTrue(result["burn_ready"])
        self.assertEqual(result["burn_failing"], [])

    def test_gates_still_set_blocks_burn_ready(self):
        result = gc.classify_values(0, 0x4555, 0xFFFFFFFF,
                                    aliases=self._aliases(),
                                    wdata_wr_secure=1, sbfe=1)
        self.assertFalse(result["burn_ready"])
        self.assertIn("wdata_wr_secure_zero", result["burn_failing"])
        self.assertIn("sbfe_zero", result["burn_failing"])

    def test_burn_ready_is_none_without_alias_readings(self):
        result = gc.classify_values(0, 0x4555, 0xFFFFFFFF)
        self.assertIsNone(result["burn_ready"])

    def test_sbfe_alias_is_not_counted_twice(self):
        result = gc.classify_values(0, 0x4555, 0xFFFFFFFF,
                                    aliases=self._aliases(
                                        SECURED_BURN_FEATURE_ENABLE=1),
                                    wdata_wr_secure=0, sbfe=1)
        self.assertIn("sbfe_zero", result["burn_failing"])
        self.assertNotIn("aliases_all_zero", result["burn_failing"])
        self.assertEqual(result["aliases_nonzero"],
                         {"SECURED_BURN_FEATURE_ENABLE": 1})


class FromJsonTest(unittest.TestCase):
    def test_real_90hx_dump_is_locked(self):
        result = gc.classify_from_json(RESCAN)
        self.assertIsNone(result["bdf"])
        self.assertEqual(result["device"], "0x220d")
        self.assertEqual(result["dsov"], 1)
        self.assertEqual(result["crc_h0"], 5)
        self.assertEqual(result["plm_fusectrl"], 0xFFFFFFFF)
        self.assertFalse(result["goldilocks"])

    def test_real_90hx_dump_reports_burn_state(self):
        result = gc.classify_from_json(RESCAN)
        self.assertTrue(result["aliases"])
        self.assertIsNotNone(result["wdata_wr_secure"])
        self.assertIsNotNone(result["sbfe"])
        self.assertIs(result["burn_ready"], False)
        self.assertEqual(result["missing"], [])
        self.assertFalse(result["goldilocks"])

    def test_named_only_dump_reads_opt_prefixed_labels(self):
        dump = json.loads(RESCAN.read_text())
        dump.pop("shadows", None)
        dump.pop("regs", None)
        with tempfile.NamedTemporaryFile("w", suffix=".json",
                                         delete=False) as fh:
            json.dump(dump, fh)
            path = fh.name
        try:
            result = gc.classify_from_json(path)
        finally:
            Path(path).unlink()
        self.assertEqual(result["wdata_wr_secure"], 1)
        self.assertEqual(result["sbfe"], 1)
        self.assertNotIn("OPT_SECURE_FUSE_WDATA_WR_SECURE",
                         result["missing"])
        self.assertNotIn("OPT_SECURED_BURN_FEATURE_ENABLE",
                         result["missing"])
        self.assertIn("OPT_HDCP_RAM_ACCESS_DIS", result["missing"])
        self.assertIsNone(result["burn_ready"])
        self.assertFalse(result["goldilocks"])

    def test_synthetic_goldilocks(self):
        dump = json.loads(RESCAN.read_text())
        dump["named"]["DISABLE_SW_OVERRIDE_STATUS"] = 0
        with tempfile.NamedTemporaryFile("w", suffix=".json",
                                         delete=False) as fh:
            json.dump(dump, fh)
            path = fh.name
        try:
            result = gc.classify_from_json(path)
        finally:
            Path(path).unlink()
        self.assertTrue(result["goldilocks"])
        self.assertEqual(result["failing"], [])

    def test_missing_register_is_an_error(self):
        with self.assertRaises(KeyError):
            gc._pick({}, {}, "CRC_STATUS", "NV_FUSE_CRC_STATUS")


class MainExitCodeTest(unittest.TestCase):
    def _run(self, argv):
        out = io.StringIO()
        with mock.patch.object(gc, "classify_bdf",
                               side_effect=gc.CardLinkDown("link down")), \
                mock.patch("sys.stdout", out):
            rc = gc.main(argv)
        return rc, json.loads(out.getvalue())

    def test_link_failure_returns_one_without_exit_code_flag(self):
        rc, payload = self._run(["--bdf", "0000:01:00.0"])
        self.assertEqual(rc, 1)
        self.assertFalse(payload["pci_link"])

    def test_link_failure_returns_one_with_exit_code_flag(self):
        rc, _ = self._run(["--bdf", "0000:01:00.0", "--exit-code"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()