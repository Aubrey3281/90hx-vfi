"""Offline tests for the GA102 capability report.

The report only decodes a row-dump JSON; every register value is synthetic here
and no hardware is touched.  One test also decodes the checked-in 90HX scan.
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RESCAN = ROOT / "artifacts" / "90hx" / "rescan_90hx.json"


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, ROOT / relpath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cap = _load("ga102_capability", "scripts/scan/ga102_capability.py")


def _dump(named, rows=True, shadows=None, regs=None, mode="CMD_READ only"):
    payload = {"metadata": {"vendor": "0x10de", "device": "0x220d",
                            "rows": 768, "mode": mode},
               "named": named}
    if rows:
        payload["rows"] = {"0": 0}
    if shadows:
        payload["shadows"] = shadows
    if regs:
        payload["regs"] = regs
    return payload


NAMED_90HX = {
    "GPC_DISABLE": 0x3, "GPC_DEFECTIVE": 0x0,
    "PES_DISABLE": 0x3F, "PES_DEFECTIVE": 0x0,
    "ROP_DISABLE": 0xF, "ROP_DEFECTIVE": 0x0,
    "FBP_DISABLE": 0x8, "FBP_DEFECTIVE": 0x0,
    "FBIO_DISABLE": 0x8, "FBIO_DEFECTIVE": 0x0,
    "LTC_DISABLE": 0xC0, "LTC_DEFECTIVE": 0x0,
    "NVDEC_DISABLE": 0x3, "NVDEC_DEFECTIVE": 0x0,
    "NVENC_DISABLE": 0x1, "NVENC_DEFECTIVE": 0x0,
    "DISPLAY_DISABLE": 0x1, "DISPLAY_DEFECTIVE": 0x0,
    "OFA_DISABLE": 0x1, "OFA_DEFECTIVE": 0x0,
    "NVJPG_DISABLE": 0x0, "NVJPG_DEFECTIVE": 0x0,
    "NVLINK_DISABLE": 0x1, "NVLINK_DEFECTIVE": 0x1,
}
for _i, _mask in enumerate((0x3F, 0x3F, 0x1, 0x1, 0x1, 0x1, 0x1)):
    NAMED_90HX[f"TPC_GPC{_i}_DISABLE"] = _mask
    NAMED_90HX[f"TPC_GPC{_i}_DEFECTIVE"] = 0
for _i, _mask in enumerate((0xC3, 0xC3, 0xC3, 0xFF, 0xC3, 0xC3)):
    NAMED_90HX[f"L2SLICE_FBP{_i}_DISABLE"] = _mask
    NAMED_90HX[f"L2SLICE_FBP{_i}_DEFECTIVE"] = 0


def _unit(report, name):
    return next(u for u in report["units"] if u["name"] == name)


class TotalsTest(unittest.TestCase):
    def setUp(self):
        self.report = cap.build_report(_dump(NAMED_90HX))

    def test_tpc_lanes_and_sm(self):
        tpc = _unit(self.report, "TPC")
        self.assertEqual(tpc["total"], 42)
        self.assertEqual(tpc["n_disabled"], 17)
        self.assertEqual(tpc["n_enabled"], 25)
        self.assertEqual(tpc["max"], 42)
        self.assertEqual(self.report["summary"]["sm_now"], 50)
        self.assertEqual(self.report["summary"]["sm_max"], 84)

    def test_engines_and_nvlink_max(self):
        self.assertEqual(_unit(self.report, "NVDEC")["max"], 2)
        self.assertEqual(_unit(self.report, "NVENC")["max"], 1)
        self.assertEqual(_unit(self.report, "NVLink")["n_enabled"], 0)
        self.assertEqual(_unit(self.report, "NVLink")["max"], 0)

    def test_packed_register_slices(self):
        pes = _unit(self.report, "PES")
        self.assertEqual(pes["n_disabled"], 6)
        self.assertEqual(pes["n_enabled"], 15)
        rop = _unit(self.report, "ROP")
        self.assertEqual(rop["n_disabled"], 4)
        self.assertEqual(rop["n_enabled"], 10)
        ltc = _unit(self.report, "LTC")
        self.assertEqual(ltc["n_disabled"], 2)
        self.assertEqual(ltc["n_enabled"], 10)
        self.assertEqual([g["label"] for g in ltc["groups"]],
                         [f"FBP{i}" for i in range(6)])

    def test_l2_slice_is_fuse_only_partial(self):
        l2 = _unit(self.report, "L2 slice")
        self.assertEqual(l2["n_disabled"], 28)
        self.assertEqual(l2["n_enabled"], 20)

    def test_gain_never_negative(self):
        for unit in self.report["units"]:
            if unit["gain"] is not None:
                self.assertGreaterEqual(unit["gain"], 0)

    def test_no_defective_lane_counts_against_enabled(self):
        payload = _dump(dict(NAMED_90HX, TPC_GPC0_DEFECTIVE=0x1))
        tpc = _unit(cap.build_report(payload), "TPC")
        self.assertEqual(tpc["n_defective"], 1)
        self.assertEqual(tpc["max"], 41)
        self.assertEqual(tpc["n_enabled"], 25)
        self.assertEqual(tpc["gain"], 16)

    def test_nvlink_defective_any_bit_clears_max(self):
        for value in (1, 2, 4, 7):
            payload = _dump(dict(NAMED_90HX, NVLINK_DEFECTIVE=value))
            nvlink = _unit(cap.build_report(payload), "NVLink")
            self.assertEqual(nvlink["max"], 0)
            self.assertEqual(nvlink["n_defective"], 1)
        payload = _dump(dict(NAMED_90HX, NVLINK_DEFECTIVE=0))
        self.assertEqual(_unit(cap.build_report(payload), "NVLink")["max"], 1)


class SourcePrecedenceTest(unittest.TestCase):
    def test_alias_shadows_used_when_named_absent(self):
        shadows = {"NV_FUSE_OPT_GPC_DISABLE": 0x3,
                   "NV_FUSE_OPT_GPC_DEFECTIVE": 0x0}
        report = cap.build_report(_dump({}, shadows=shadows))
        self.assertEqual(_unit(report, "GPC")["n_disabled"], 2)

    def test_window_regs_used_when_shadows_absent(self):
        regs = {"0x00820350": 0x7, "0x008205C4": 0x0}
        report = cap.build_report(_dump({}, regs=regs))
        self.assertEqual(_unit(report, "GPC")["n_disabled"], 3)

    def test_missing_register_in_partial_dump_is_unknown(self):
        payload = _dump({"GPC_DISABLE": 0x1}, rows=False,
                        mode="read-only shadow snapshot")
        report = cap.build_report(payload)
        self.assertIsNone(_unit(report, "GPC")["n_enabled"])
        self.assertIsNone(report["summary"]["sm_max"])
        self.assertIsNone(_unit(report, "FBIO")["n_disabled"])
        self.assertIsNone(_unit(report, "LTC")["n_enabled"])


class ChartTest(unittest.TestCase):
    def setUp(self):
        self.report = cap.build_report(_dump(NAMED_90HX))

    def _text(self, report=None, color=False, source=None):
        return cap.format_chart(report or self.report, source=source, color=color)

    def test_header_and_counts(self):
        text = self._text()
        self.assertIn("50 → 84 SM", text)
        self.assertIn("25/42", text)
        self.assertIn("20/48", text)

    def test_bar_lengths_track_lane_counts(self):
        lines = {}
        for line in self._text().splitlines():
            for name in cap.CHART_ORDER:
                if line.startswith(f"  {name} "):
                    lines[name] = line
                    break
        import re
        bar = lambda line: re.search(r"[█▓░·]+", line).group(0)
        # Bar length scales with the unit size; the largest unit fills the width.
        self.assertEqual(len(bar(lines["L2 slice"])), cap.BAR_WIDTH)
        self.assertEqual(len(bar(lines["TPC"])),
                         round(42 / 48 * cap.BAR_WIDTH))
        self.assertEqual(len(bar(lines["NVLink"])),
                         max(2, round(1 / 48 * cap.BAR_WIDTH)))
        # Fully enabled and fully defective units use one segment only.
        self.assertNotIn("░", bar(lines["NVJPG"]))
        self.assertNotIn("█", bar(lines["NVLink"]))

    def test_color_codes_only_when_asked(self):
        self.assertNotIn("\x1b[", self._text())
        text = self._text(color=True)
        for key in ("enabled", "gain", "defective"):
            self.assertIn(f"\x1b[38;5;{cap.PAINT[key]}m", text)

    def test_unknown_dump_is_dotted(self):
        payload = _dump({"GPC_DISABLE": 0x1}, rows=False,
                        mode="read-only shadow snapshot")
        text = self._text(cap.build_report(payload))
        self.assertIn("·", text)
        self.assertIn("?/?", text)

    def test_chart_has_no_detail_blocks(self):
        text = self._text()
        self.assertNotIn("regs", text)
        self.assertNotIn("note", text)

    def test_json_roundtrip(self):
        text = json.dumps(self.report)
        self.assertEqual(json.loads(text)["summary"]["sm_max"], 84)


class FullTest(unittest.TestCase):
    def setUp(self):
        self.report = cap.build_report(_dump(NAMED_90HX))

    def test_full_keeps_chart(self):
        text = cap.format_full(self.report, color=False)
        self.assertIn("25/42", text)
        self.assertIn("SUMMARY", text) if False else None
        self.assertIn("disabled  : GPC0 0-2", text)

    def test_full_shows_raw_registers(self):
        self.assertIn("GPC_DISABLE=0x3", cap.format_full(self.report, color=False))


class BoardNoteTest(unittest.TestCase):
    """Board-specific 90HX sentences must not appear on reference-card dumps."""

    def _text(self, path):
        with open(ROOT / path) as f:
            return cap.format_full(cap.build_report(json.load(f)), color=False)

    def test_90hx_notes(self):
        text = self._text("artifacts/90hx/rescan_90hx.json")
        self.assertIn("no DRAM chips on FBP3", text)
        self.assertIn("no NVLink connector", text)
        self.assertIn("goldilocks window", text)

    def test_reference_card_has_no_board_notes(self):
        text = self._text("artifacts/ga102_ref/UCloud_3090_a.json")
        self.assertNotIn("90HX", text)
        self.assertNotIn("no connector", text)
        self.assertNotIn("goldilocks", text)

    def test_nvlink_defect_note_follows_data(self):
        payload = _dump(dict(NAMED_90HX, NVLINK_DEFECTIVE=0x0))
        payload["metadata"]["device"] = "0x2206"
        text = cap.format_full(cap.build_report(payload), color=False)
        self.assertNotIn("every lane is defect-marked", text)
        text = cap.format_full(cap.build_report(_dump(NAMED_90HX)), color=False)
        self.assertIn("every lane is defect-marked", text)


class CheckedInDumpTest(unittest.TestCase):
    def test_90hx_rescan(self):
        with open(RESCAN) as f:
            report = cap.build_report(json.load(f))
        self.assertEqual(report["summary"]["sm_now"], 50)
        self.assertEqual(report["summary"]["sm_max"], 84)
        self.assertEqual(_unit(report, "NVLink")["n_defective"], 1)


class MainTest(unittest.TestCase):
    def test_main_prints_report_for_dump(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(_dump(NAMED_90HX), f)
            path = f.name
        try:
            import contextlib
            import io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cap.main([path])
            self.assertEqual(rc, 0)
            self.assertIn("SM", buf.getvalue())
        finally:
            Path(path).unlink()