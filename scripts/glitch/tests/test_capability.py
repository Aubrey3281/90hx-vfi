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
    named = dict(named)
    named.setdefault("PTOP_NUM_GPCS", 7)
    named.setdefault("PTOP_TPC_PER_GPC", 6)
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
        l2 = _unit(self.report, "L2")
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

    def test_card_line(self):
        self.assertEqual(self._text().splitlines()[0],
                         "NVIDIA CMP 90HX | 10DE:220D | ? | GPU ?")

    def test_reference_device_name(self):
        payload = _dump(NAMED_90HX)
        payload["metadata"]["device"] = "0x2204"
        line = cap.format_chart(cap.build_report(payload)).splitlines()[0]
        self.assertTrue(line.startswith("NVIDIA GeForce RTX 3090 | 10DE:2204 |"))

    def test_header_and_sm_row(self):
        lines = [line for line in self._text().splitlines() if line.startswith("  ")]
        self.assertTrue(lines[0].startswith("  UNIT "))
        self.assertNotIn("BAR", lines[0])
        self.assertIn("OPEN", lines[0])
        self.assertLess(lines[0].index("OPEN"), lines[0].index("MAX"))
        self.assertTrue(lines[1].startswith("  SM "))
        self.assertTrue(lines[2].startswith("  TPC "))
        self.assertIn(" 50 ", lines[1])
        self.assertIn(" 84 ", lines[1])

    def test_bar_lengths_track_unit_size(self):
        import re
        rows = {}
        names = ("SM",) + cap.CHART_ORDER
        for line in self._text().splitlines():
            for name in names:
                if line.startswith(f"  {name} ") and (
                        name == "SM" or line[2 + len(name)] == " "):
                    rows[name] = line
                    break
        bar = lambda line: re.search(r"[█▓▒░]+", line).group(0)
        self.assertEqual(len(bar(rows["SM"])), cap.BAR_WIDTH)
        self.assertEqual(len(bar(rows["L2"])), round(48 / 84 * cap.BAR_WIDTH))
        self.assertEqual(len(bar(rows["TPC"])), round(42 / 84 * cap.BAR_WIDTH))
        self.assertEqual(len(bar(rows["NVLink"])),
                         max(2, round(1 / 84 * cap.BAR_WIDTH)))
        self.assertNotIn("▒", bar(rows["NVJPG"]))
        self.assertNotIn("█", bar(rows["NVLink"]))

    def test_open_open_before_die_total_and_defects_are_red(self):
        payload = _dump(dict(NAMED_90HX, TPC_GPC0_DEFECTIVE=0x1))
        text = self._text(cap.build_report(payload))
        sm = next(line for line in text.splitlines() if line.startswith("  SM "))
        self.assertIn(" 50 ", sm)
        self.assertIn("82", sm)   # one TPC defect removes two SM from open
        self.assertIn("84", sm)   # die total still 84
        self.assertIn("+32", sm)  # gain excludes the defective pair
        self.assertIn("▒", sm)

    def test_color_codes_only_when_asked(self):
        self.assertNotIn("\x1b[", self._text())
        text = self._text(color=True)
        for key in ("enabled", "gain", "defective"):
            self.assertIn(f"\x1b[38;5;{cap.PAINT[key]}m", text)
        self.assertIn(f"\x1b[38;5;245m", text)  # fingerprint line is grey

    def test_unknown_dump_is_dotted(self):
        payload = _dump({"GPC_DISABLE": 0x1}, rows=False,
                        mode="read-only shadow snapshot")
        text = self._text(cap.build_report(payload))
        self.assertIn("░░", text)
        self.assertIn("?", text)

    def test_chart_has_no_detail_blocks(self):
        text = self._text()
        self.assertNotIn("regs", text)
        self.assertNotIn("note", text)
        self.assertNotIn("dump", text)

    def test_fingerprint_is_three_full_lines(self):
        lines = self._text().rstrip().splitlines()
        self.assertEqual([line.split(" = ")[0] for line in lines[-3:]],
                         ["pdi", "rows_sha256", "rom_sha256"])
        self.assertTrue(all(" = " in line for line in lines[-3:]))
        self.assertNotIn("..", "".join(lines[-3:]))

    def test_json_roundtrip(self):
        text = json.dumps(self.report)
        self.assertEqual(json.loads(text)["summary"]["sm_max"], 84)


class FullTest(unittest.TestCase):
    def setUp(self):
        self.report = cap.build_report(_dump(NAMED_90HX))

    def test_full_keeps_chart_and_detail(self):
        text = cap.format_full(self.report, color=False)
        self.assertTrue(text.startswith("NVIDIA CMP 90HX"))
        self.assertIn("disabled  : GPC0 0-2", text)

    def test_full_shows_raw_registers(self):
        self.assertIn("GPC_DISABLE=0x3", cap.format_full(self.report, color=False))

    def test_full_shows_dump_path(self):
        text = cap.format_full(self.report, source="rows.json", color=False)
        self.assertIn("dump    : rows.json", text)

    def _run(self, payload):
        import contextlib
        import io
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(payload, f)
            path = f.name
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                try:
                    code = cap.main([path])
                except SystemExit as exc:
                    code = exc.code
        finally:
            Path(path).unlink()
        return code, out.getvalue(), err.getvalue()

    def test_main_refuses_non_ga102(self):
        payload = _dump(NAMED_90HX)
        payload["named"]["PTOP_NUM_GPCS"] = 6
        payload["named"]["PTOP_TPC_PER_GPC"] = 4
        code, _out, err = self._run(payload)
        self.assertEqual(code, 1)
        self.assertIn("not GA102", err)

    def test_main_refuses_missing_topology(self):
        payload = _dump(NAMED_90HX)
        del payload["named"]["PTOP_NUM_GPCS"]
        code, _out, err = self._run(payload)
        self.assertEqual(code, 1)
        self.assertIn("absent", err)

    def test_sm_block(self):
        import contextlib
        import io
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(_dump(NAMED_90HX), f)
            path = f.name
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cap.main([path, "--sm"])
            self.assertEqual(rc, 0)
            lines = buf.getvalue().splitlines()
            self.assertTrue(lines[0].startswith("NVIDIA CMP 90HX"))
            self.assertTrue(lines[1].startswith("  UNIT "))
            self.assertTrue(lines[2].startswith("  SM "))
            self.assertEqual(lines[3], "")
            self.assertEqual(len(lines), 4)
        finally:
            Path(path).unlink()

    def test_sm_sorted_by_slot(self):
        import contextlib
        import io
        paths = []
        try:
            for bdf, device in (("0000:05:00.0", "0x220d"),
                                ("0000:01:00.0", "0x2206")):
                payload = _dump(NAMED_90HX)
                payload["metadata"]["bdf"] = bdf
                payload["metadata"]["device"] = device
                with tempfile.NamedTemporaryFile("w", suffix=".json",
                                                 delete=False) as f:
                    json.dump(payload, f)
                    paths.append(f.name)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cap.main(paths + ["--sm"])
            lines = [line for line in buf.getvalue().splitlines()
                     if line.startswith("NVIDIA")]
            self.assertIn("0000:01:00.0", lines[0])
            self.assertIn("0000:05:00.0", lines[1])
        finally:
            for path in paths:
                Path(path).unlink()

    def test_keep_dump_requires_full(self):
        import contextlib
        import io
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                cap.main(["rows.json", "--keep-dump", "out.json"])


class BoardNoteTest(unittest.TestCase):
    """Board-specific 90HX sentences must not appear on reference-card dumps."""

    def _text(self, path):
        with open(ROOT / path) as f:
            return cap.format_full(cap.build_report(json.load(f)), color=False)

    def test_90hx_notes(self):
        text = self._text("artifacts/90hx/rescan_90hx.json")
        self.assertIn("no DRAM chips on FBP3", text)
        self.assertIn("no NVLink connector", text)
        self.assertIn("Goldilocks window", text)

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


class RowTableTest(unittest.TestCase):
    def setUp(self):
        with open(ROOT / "artifacts/90hx/rescan_90hx.json") as f:
            self.report = cap.build_report(json.load(f))

    def test_90hx_row_counts(self):
        ff = self.report["row_areas"]["ff"]
        self.assertEqual((ff["total"], ff["written"], ff["empty"], ff["keep"]),
                         (281, 96, 180, 5))
        iff = self.report["row_areas"]["iff"]
        self.assertEqual((iff["total"], iff["written"], iff["empty"], iff["keep"]),
                         (58, 51, 7, 0))

    def test_table_numbers(self):
        text = cap.format_chart(self.report, color=False)
        ff = next(line for line in text.splitlines()
                  if line.startswith("  FF "))
        self.assertEqual(ff.split()[2:6], ["96", "180", "5", "281"])
        iff = next(line for line in text.splitlines()
                   if line.startswith("  IFF "))
        self.assertEqual(iff.split()[2:6], ["51", "7", "0", "58"])

    def test_row_bars(self):
        import re
        text = cap.format_chart(self.report, color=False)
        ff = next(line for line in text.splitlines()
                  if line.startswith("  FF "))
        iff = next(line for line in text.splitlines()
                   if line.startswith("  IFF "))
        ff_bar = re.search(r"[█▓▒]+", ff).group(0)
        iff_bar = re.search(r"[█▓▒]+", iff).group(0)
        self.assertEqual(len(ff_bar), cap.BAR_WIDTH)
        self.assertEqual(len(iff_bar), round(58 / 281 * cap.BAR_WIDTH))
        self.assertEqual(set(ff_bar), {"█", "▓", "▒"})
        self.assertEqual(set(iff_bar), {"█", "▓"})

    def test_table_colours(self):
        text = cap.format_chart(self.report, color=True)
        self.assertIn(
            f"\x1b[38;5;{cap.PAINT['enabled']}m{96:>8}", text)
        self.assertIn(f"\x1b[38;5;{cap.PAINT['gain']}m{180:>6}", text)
        self.assertIn(f"\x1b[38;5;{cap.PAINT['defective']}m{5:>5}", text)

    def test_missing_rows_are_unknown(self):
        payload = _dump(NAMED_90HX)
        text = cap.format_chart(cap.build_report(payload), color=False)
        ff = next(line for line in text.splitlines()
                  if line.startswith("  FF "))
        self.assertIn("?", ff)


class CheckedInDumpTest(unittest.TestCase):
    def test_reference_fingerprint_is_complete(self):
        with open(ROOT / "artifacts/ga102_ref/suanlix_3080_a.json") as f:
            text = cap.format_chart(cap.build_report(json.load(f)))
        self.assertIn(
            "rows_sha256 = 27cd1fe64ac30fc6136b8dc391c2f6a5"
            "2034ccf65338ab61c607e86ddf63b806", text)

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