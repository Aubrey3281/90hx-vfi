#!/usr/bin/env python3
"""Human-readable GA102 fuse capability report.

Scans a card with ga102_row_dump.py (or reads an existing dump) and decodes,
per floorplan unit, which lanes the fuse array marks defective, which are
disabled by fuses, and the fuse-level maximum that clearing the disable bits
would give.  Offline decode; the scan itself is read-only.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

DUMP_SCRIPT = Path(__file__).resolve().with_name("ga102_row_dump.py")

# OPT register offsets, GA102 (vendor/hwref/ampere/ga102/dev_fuse.h).
REGS = {
    "GPC_DISABLE": 0x00820350,
    "GPC_DEFECTIVE": 0x008205C4,
    "PES_DISABLE": 0x00820690,
    "PES_DEFECTIVE": 0x00820698,
    "ROP_DISABLE": 0x00821108,
    "ROP_DEFECTIVE": 0x00821114,
    "FBP_DISABLE": 0x00820364,
    "FBP_DEFECTIVE": 0x008205CC,
    "FBIO_DISABLE": 0x0082036C,
    "FBIO_DEFECTIVE": 0x008205D4,
    "LTC_DISABLE": 0x008202C4,
    "LTC_DEFECTIVE": 0x008205E8,
    "NVDEC_DISABLE": 0x00820378,
    "NVDEC_DEFECTIVE": 0x008205E0,
    "NVENC_DISABLE": 0x00820414,
    "NVENC_DEFECTIVE": 0x008205DC,
    "DISPLAY_DISABLE": 0x0082037C,
    "DISPLAY_DEFECTIVE": 0x008205D8,
    "OFA_DISABLE": 0x008202D8,
    "OFA_DEFECTIVE": 0x008202F0,
    "NVJPG_DISABLE": 0x00820370,
    "NVJPG_DEFECTIVE": 0x008205BC,
    "NVLINK_DISABLE": 0x00820684,
    "NVLINK_DEFECTIVE": 0x0082068C,
}
for _i, _off in enumerate((0x008205C8, 0x00820508, 0x0082050C, 0x00820514,
                           0x00820564, 0x008205AC, 0x00820B84)):
    REGS[f"TPC_GPC{_i}_DISABLE"] = 0x00820760 + 4 * _i
    REGS[f"TPC_GPC{_i}_DEFECTIVE"] = _off
for _i in range(6):
    REGS[f"L2SLICE_FBP{_i}_DISABLE"] = 0x00821200 + 4 * _i
    REGS[f"L2SLICE_FBP{_i}_DEFECTIVE"] = 0x00821240 + 4 * _i

# group counts and per-group lane widths.
UNITS = (
    {"name": "GPC", "groups": 1, "width": 7,
     "disable": "GPC_DISABLE", "defective": "GPC_DEFECTIVE"},
    {"name": "TPC", "groups": 7, "width": 6,
     "disable": "TPC_GPC{i}_DISABLE", "defective": "TPC_GPC{i}_DEFECTIVE",
     "label": "GPC{i}",
     "notes": ["GPC3 lane 0 sits at FF bit 1@144 by inference; every other TPC "
               "position is established (docs/90hx-ga102-fuse-rescan.md 4.1/4.2)."]},
    {"name": "PES", "groups": 7, "width": 3,
     "disable": "PES_DISABLE", "defective": "PES_DEFECTIVE",
     "label": "GPC{i}",
     "notes": ["3 lanes per GPC; established."]},
    {"name": "ROP", "groups": 7, "width": 2,
     "disable": "ROP_DISABLE", "defective": "ROP_DEFECTIVE",
     "label": "GPC{i}",
     "notes": ["2 lanes per GPC; established."]},
    {"name": "FBP", "groups": 1, "width": 6,
     "disable": "FBP_DISABLE", "defective": "FBP_DEFECTIVE",
     "notes": ["the 90HX has no DRAM chips on FBP3 (docs/90hx-ga102-fuse-"
               "rescan.md 7)."]},
    {"name": "FBIO", "groups": 1, "width": 6,
     "disable": "FBIO_DISABLE", "defective": "FBIO_DEFECTIVE",
     "notes": ["Which of the FBP/FBIO registers is which is unknown; the two "
               "values are identical."]},
    {"name": "LTC", "groups": 6, "width": 2,
     "disable": "LTC_DISABLE", "defective": "LTC_DEFECTIVE",
     "label": "FBP{i}",
     "notes": ["2 lanes per FBP; on the 90HX the FBP3 pair is fuse-only."]},
    {"name": "L2 slice", "groups": 6, "width": 8,
     "disable": "L2SLICE_FBP{i}_DISABLE", "defective": "L2SLICE_FBP{i}_DEFECTIVE",
     "label": "FBP{i}",
     "notes": ["8 lanes per FBP; the FBP index order is a convention. On the "
               "90HX the FBP3 slice is fuse-only."]},
    {"name": "NVDEC", "groups": 1, "width": 2,
     "disable": "NVDEC_DISABLE", "defective": "NVDEC_DEFECTIVE",
     "notes": ["FF position of NVDEC_DISABLE (1@82) is inferred; bit 83 is not "
               "cleared by the burn plan."]},
    {"name": "NVENC", "groups": 1, "width": 1,
     "disable": "NVENC_DISABLE", "defective": "NVENC_DEFECTIVE",
     "notes": ["FF bit identity of the three engine bits (1@{64,84,305}) is "
               "unknown."]},
    {"name": "DISPLAY", "groups": 1, "width": 1,
     "disable": "DISPLAY_DISABLE", "defective": "DISPLAY_DEFECTIVE",
     "notes": ["FF bit identity of the three engine bits (1@{64,84,305}) is "
               "unknown."]},
    {"name": "OFA", "groups": 1, "width": 1,
     "disable": "OFA_DISABLE", "defective": "OFA_DEFECTIVE",
     "notes": ["FF bit identity of the three engine bits (1@{64,84,305}) is "
               "unknown."]},
    {"name": "NVJPG", "groups": 1, "width": 1,
     "disable": "NVJPG_DISABLE", "defective": "NVJPG_DEFECTIVE"},
    {"name": "NVLink", "groups": 1, "width": 1,
     "disable": "NVLINK_DISABLE", "defective": "NVLINK_DEFECTIVE",
     "defective_any": 3,
     "notes": ["NVLINK_DEFECTIVE is OTP; the 90HX board has no NVLink connector."]},
)


def _resolve(payload):
    """Register reader: named shadows, then alias shadows, then the window.

    A dump that covers the whole fuse block (rows present, aliases present, or
    a CMD_READ mode) reads absent registers as 0, which is what the dump
    itself means by a missing offset.
    """
    named = payload.get("named") or {}
    shadows = payload.get("shadows") or {}
    regs = payload.get("regs") or {}
    mode = str((payload.get("metadata") or {}).get("mode", ""))
    complete = bool(payload.get("rows")) or bool(shadows) or "CMD_READ" in mode

    def get(short):
        if short in named:
            return int(named[short])
        full = "NV_FUSE_OPT_" + short
        if full in shadows:
            return int(shadows[full])
        if ("0x%08X" % REGS[short]) in regs:
            return int(regs["0x%08X" % REGS[short]])
        return 0 if complete else None

    return get


def build_report(payload):
    get = _resolve(payload)
    units = []
    for spec in UNITS:
        width = spec["width"]
        packed = "{i}" not in spec["disable"]
        shared = {}
        if packed:
            shared = {"disable": get(spec["disable"]),
                      "defective": get(spec["defective"])}
        groups, raw = [], {}
        defective, disabled = [], []
        known = True
        for gi in range(spec["groups"]):
            label = spec["label"].format(i=gi) if spec.get("label") else ""
            if packed:
                dis_name, def_name = spec["disable"], spec["defective"]
                dis_val, def_val = shared["disable"], shared["defective"]
                lo = gi * width
            else:
                dis_name = spec["disable"].format(i=gi)
                def_name = spec["defective"].format(i=gi)
                dis_val, def_val = get(dis_name), get(def_name)
                lo = 0
            raw[dis_name], raw[def_name] = dis_val, def_val
            if dis_val is None or def_val is None:
                known = False
            g_dis = [] if dis_val is None else [
                i for i in range(width) if dis_val >> (lo + i) & 1]
            if def_val is None:
                g_def = []
            elif spec.get("defective_any"):
                g_def = (list(range(width))
                         if def_val >> lo & ((1 << spec["defective_any"]) - 1)
                         else [])
            else:
                g_def = [i for i in range(width) if def_val >> (lo + i) & 1]
            base = gi * width
            off = set(g_def) | set(g_dis)
            groups.append({"label": label, "disabled": g_dis,
                           "defective": g_def,
                           "enabled": [i for i in range(width) if i not in off]})
            defective += [base + i for i in g_def]
            disabled += [base + i for i in g_dis]
        total = spec["groups"] * width
        n_enabled = (total - len(set(defective) | set(disabled))) if known else None
        entry = {
            "name": spec["name"],
            "total": total,
            "defective": defective,
            "disabled": disabled,
            "n_defective": len(defective) if known else None,
            "n_disabled": len(disabled) if known else None,
            "n_enabled": n_enabled,
            "max": (total - len(defective)) if known else None,
            "groups": groups,
            "raw": raw,
            "notes": spec.get("notes", []),
        }
        entry["gain"] = entry["max"] - n_enabled if known else None
        units.append(entry)

    by_name = {u["name"]: u for u in units}
    tpc = by_name["TPC"]
    sm_now = None if tpc["n_enabled"] is None else tpc["n_enabled"] * 2
    sm_max = None if tpc["max"] is None else tpc["max"] * 2
    meta = payload.get("metadata") or {}
    fp = meta.get("fingerprint") or {}
    return {
        "metadata": {
            "target": f"{meta.get('vendor', '?')}:{meta.get('device', '?')}",
            "device": meta.get("device"),
            "pmc_boot_0": meta.get("pmc_boot_0"),
            "rows": meta.get("rows"),
            "pdi": fp.get("pdi"),
            "rows_sha256": fp.get("rows_sha256"),
            "rom_sha256": fp.get("rom_sha256"),
            "sources": {
                "named": len(payload.get("named") or {}),
                "shadows": len(payload.get("shadows") or {}),
                "regs": len(payload.get("regs") or {}),
            },
        },
        "units": units,
        "summary": {
            "sm_now": sm_now,
            "sm_max": sm_max,
            "sm_gain": (sm_max - sm_now) if None not in (sm_now, sm_max) else None,
        },
    }


def _ranges(indices):
    if not indices:
        return "-"
    parts = []
    start = prev = indices[0]
    for i in indices[1:]:
        if i == prev + 1:
            prev = i
            continue
        parts.append(f"{start}" if start == prev else f"{start}-{prev}")
        start = prev = i
    parts.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ", ".join(parts)


def _lane_text(unit, key):
    if unit["total"] == 1:
        return "yes" if any(g[key] for g in unit["groups"]) else "no"
    parts = []
    for group in unit["groups"]:
        if not group[key]:
            continue
        parts.append((group["label"] + " " if group["label"] else "")
                     + _ranges(group[key]))
    return ", ".join(parts) or "-"


def _is_90hx(report):
    return report["metadata"].get("device") == "0x220d"


def _hex(value):
    return "-" if value is None else f"0x{value:X}"


def _rows_text(value):
    return "-" if value is None else str(value)


def _fmt(value):
    return "?" if value is None else str(value)


def _fmt_signed(value):
    return "?" if value is None else f"+{value}"


def format_report(report, source=None, brief=False):
    meta = report["metadata"]
    is_90hx = _is_90hx(report)
    out = ["GA102 fuse capability report (offline decode of a read-only dump)"]
    if source:
        out.append(f"dump    : {source}")
    boot = meta.get("pmc_boot_0")
    out.append(f"target  : {meta['target']}  "
               f"PMC_BOOT_0={'-' if boot is None else '0x%08X' % boot}  "
               f"rows={_rows_text(meta.get('rows'))}")
    card = f"card    : pdi={_fmt(meta.get('pdi'))} rows_sha256={_fmt(meta.get('rows_sha256'))}"
    if meta.get("rom_sha256"):
        card += f" rom_sha256={meta['rom_sha256']}"
    out.append(card)
    src = meta["sources"]
    out.append(f"sources : named={src['named']} shadows={src['shadows']} regs={src['regs']}")
    caveat = ("caveat  : fuse-level arithmetic only; whether the board actually has the "
              "corresponding memory chips, engines and connectors is not checked.")
    if _is_90hx(report):
        caveat += (" Every change also needs the goldilocks window "
                   "(README; docs/90hx-goldilocks.md 3).")
    out.append(textwrap.fill(caveat, width=100, subsequent_indent="          "))
    out.append("")
    out.append(f"{'UNIT':<20}{'TOTAL':>6}{'DEFECT':>8}{'DISABLED':>10}"
               f"{'ENABLED':>9}{'FUSE-MAX':>10}{'GAIN':>7}")
    for unit in report["units"]:
        out.append(f"{unit['name']:<20}{unit['total']:>6}"
                   f"{_fmt(unit['n_defective']):>8}{_fmt(unit['n_disabled']):>10}"
                   f"{_fmt(unit['n_enabled']):>9}{_fmt(unit['max']):>10}"
                   f"{_fmt_signed(unit['gain']):>7}")
    out.append("")
    out.extend(_summary_lines(report))
    if brief:
        return "\n".join(out) + "\n"

    for unit in report["units"]:
        out.append("")
        if unit["name"] == "TPC":
            out.append(f"TPC  ({unit['total']} lanes: 7 GPC x 6 TPC, 2 SM per TPC)")
        elif unit["total"] == 1:
            out.append(f"{unit['name']}  (1 lane)")
        else:
            out.append(f"{unit['name']}  ({unit['total']} lanes)")
        out.append(f"  defective : {_lane_text(unit, 'defective')}")
        out.append(f"  disabled  : {_lane_text(unit, 'disabled')}")
        out.append(f"  enabled   : {_lane_text(unit, 'enabled')}")
        max_text = _fmt(unit["max"]) + ("" if unit["max"] is None else
                                        f"  (gain {_fmt_signed(unit['gain'])})")
        out.append(f"  fuse-max  : {max_text}")
        out.append(textwrap.fill(
            "regs      : " + "  ".join(f"{k}={_hex(v)}" for k, v in unit["raw"].items()),
            width=100, subsequent_indent="              "))
        notes = [n for n in unit["notes"] if is_90hx or "90HX" not in n]
        if unit["name"] == "NVLink" and unit["max"] == 0:
            notes.append("every lane is defect-marked, so the fuse maximum is 0.")
        for note in notes:
            out.append(textwrap.fill(note, width=100,
                                     initial_indent="  note      : ",
                                     subsequent_indent="              "))
    return "\n".join(out) + "\n"


def _unit(report, name):
    return next(u for u in report["units"] if u["name"] == name)


def _ratio(unit):
    return f"{_fmt(unit['n_enabled'])}/{_fmt(unit['max'])}"


def _summary_lines(report):
    summary = report["summary"]
    tpc = _unit(report, "TPC")
    out = ["SUMMARY (fuse-level, whole card)"]
    sm = (f"SM        {_fmt(summary['sm_now'])} now, {_fmt(summary['sm_max'])} fuse-max"
          f" ({_fmt_signed(summary['sm_gain'])} SM)")
    g3 = tpc["groups"][3]
    if 0 in g3["disabled"] and 0 not in g3["defective"]:
        sm += "; stage 3 (GPC3 lane 0) rests on the unverified 1@144 identity"
    out.append(textwrap.fill(sm, width=100, subsequent_indent="          "))
    out.append(f"  engines  NVENC {_ratio(_unit(report, 'NVENC'))}, "
               f"DISPLAY {_ratio(_unit(report, 'DISPLAY'))}, "
               f"OFA {_ratio(_unit(report, 'OFA'))}, "
               f"NVJPG {_ratio(_unit(report, 'NVJPG'))}, "
               f"NVDEC {_ratio(_unit(report, 'NVDEC'))}")
    memory = (f"  memory   FBP {_ratio(_unit(report, 'FBP'))}, "
              f"FBIO {_ratio(_unit(report, 'FBIO'))}, "
              f"LTC {_ratio(_unit(report, 'LTC'))}, "
              f"L2 {_ratio(_unit(report, 'L2 slice'))}")
    if _is_90hx(report):
        memory += "; FBP3 is fuse-only on the 90HX"
    out.append(memory)
    nvlink = _unit(report, "NVLink")
    line = (f"  NVLink   {_fmt(nvlink['n_enabled'])} active, fuse-max "
            f"{_fmt(nvlink['max'])}")
    if not nvlink["max"]:
        line += "; every lane is defect-marked (OTP)"
    elif _is_90hx(report):
        line += "; the 90HX board has no connector"
    out.append(line)
    return out


def _scan(bdf, out):
    """Run the read-only dumper; it prints its own progress and refuses unsafe cards."""
    cmd = [sys.executable, str(DUMP_SCRIPT)]
    if bdf:
        cmd.append(bdf)
    cmd += ["-o", out]
    return subprocess.run(cmd).returncode


def _load(path):
    try:
        with open(path) as f:
            payload = json.load(f)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read dump {path}: {exc}")
    if not isinstance(payload, dict):
        sys.exit(f"{path}: not a ga102_row_dump.py JSON object")
    return payload


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dump", nargs="?",
                    help="existing ga102_row_dump.py JSON; omit to scan now")
    ap.add_argument("--bdf", default=None,
                    help="PCI BDF to scan (default: auto-find the GA102)")
    ap.add_argument("--keep-dump", default=None, metavar="PATH",
                    help="keep the JSON written by the live scan at PATH")
    ap.add_argument("--brief", action="store_true",
                    help="table and summary only, no per-unit detail")
    ap.add_argument("--json", action="store_true",
                    help="print the report as JSON instead of text")
    args = ap.parse_args(argv)

    source = args.dump
    if source:
        payload = _load(source)
    else:
        out = args.keep_dump
        if not out:
            fd, out = tempfile.mkstemp(prefix="ga102_scan_", suffix=".json")
            os.close(fd)
        rc = _scan(args.bdf, out)
        if rc != 0 or not os.path.exists(out):
            sys.exit("scan failed; see the messages above")
        payload = _load(out)
        source = out if args.keep_dump else "live scan (dump discarded; --keep-dump to keep)"
        if not args.keep_dump:
            try:
                os.unlink(out)
            except OSError:
                pass

    report = build_report(payload)
    if args.json:
        json.dump(report, sys.stdout, indent=1)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(format_report(report, source=source, brief=args.brief))
    return 0


if __name__ == "__main__":
    sys.exit(main())