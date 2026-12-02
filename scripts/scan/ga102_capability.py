#!/usr/bin/env python3
"""GA102 fuse capability chart.

Scans a card with ga102_row_dump.py (or reads an existing dump) and draws, per
floorplan unit, how many lanes the fuse array marks defective, how many are
fuse-disabled, and the fuse-level maximum.  The default output is a compact
coloured bar chart; --full adds lanes, raw registers and notes.  Offline
decode; the scan itself is read-only.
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


BAR_WIDTH = 28
# Pale 256-colour codes; each segment also has its own glyph so the chart still
# reads without colour.
PAINT = {"enabled": 151, "gain": 153, "defective": 181, "unknown": 245}
GLYPH = {"enabled": "█", "gain": "▓", "defective": "░", "unknown": "·"}


def _paint(text, key, color):
    if not color or not text:
        return text
    return f"\x1b[38;5;{PAINT[key]}m{text}\x1b[0m"


def _segments(unit, width):
    """Bar widths for enabled / clearable / defective, proportional to lanes."""
    if unit["n_enabled"] is None:
        return None
    total = unit["total"]
    counts = [unit["n_enabled"], unit["max"] - unit["n_enabled"],
              total - unit["max"]]
    raw = [c / total * width for c in counts]
    base = [int(x) for x in raw]
    for i in sorted(range(3), key=lambda i: raw[i] - base[i],
                    reverse=True)[:width - sum(base)]:
        base[i] += 1
    return base


def _bar(unit, scale, color=True):
    width = max(2, round(unit["total"] / scale * BAR_WIDTH))
    seg = _segments(unit, width)
    if seg is None:
        return _paint(GLYPH["unknown"] * width, "unknown", color)
    return "".join(_paint(GLYPH[key] * n, key, color)
                   for n, key in zip(seg, ("enabled", "gain", "defective")))


CHART_ORDER = ("TPC", "GPC", "PES", "ROP", "FBP", "FBIO", "LTC", "L2 slice",
               "NVDEC", "NVENC", "DISPLAY", "OFA", "NVJPG", "NVLink")


def _chart_lines(report, color=True):
    out = []
    scale = max(u["total"] for u in report["units"])
    for name in CHART_ORDER:
        unit = _unit(report, name)
        plain = max(2, round(unit["total"] / scale * BAR_WIDTH))
        bar = _bar(unit, scale, color)
        pad = " " * (BAR_WIDTH - plain)
        if unit["n_enabled"] is None:
            counts, gain = "?/?", "?"
        else:
            counts = f"{unit['n_enabled']}/{unit['total']}"
            gain = _fmt_signed(unit["gain"])
        out.append(f"  {name:<9}{bar}{pad} {counts:>6}{gain:>6}")
    return out


def _legend(color=True):
    items = (("enabled", "enabled"), ("gain", "clearable via FF"),
             ("defective", "defective / OTP"), ("unknown", "unknown"))
    return "  " + "   ".join(
        f"{_paint(GLYPH[key], key, color)} {label}" for key, label in items)


def format_chart(report, source=None, color=True):
    meta = report["metadata"]
    summary = report["summary"]
    sm = (f"{_fmt(summary['sm_now'])} → {_fmt(summary['sm_max'])} SM "
          f"({_fmt_signed(summary['sm_gain'])})")
    head = f"GA102 {meta['target']}   {sm}"
    out = [head, ""]
    out.extend(_chart_lines(report, color))
    out.append("")
    out.append(_legend(color))
    tail = "fuse-level only; board fit is not checked."
    if _is_90hx(report):
        tail += " Every change also needs the goldilocks window."
    out.append(f"  {tail}")
    return "\n".join(out) + "\n"


def format_full(report, source=None, color=True):
    """Chart plus per-unit lanes, raw registers and notes."""
    meta = report["metadata"]
    is_90hx = _is_90hx(report)
    out = [format_chart(report, source, color).rstrip(), ""]
    boot = meta.get("pmc_boot_0")
    out.append(f"target  : {meta['target']}  "
               f"PMC_BOOT_0={'-' if boot is None else '0x%08X' % boot}  "
               f"rows={_rows_text(meta.get('rows'))}")
    card = (f"card    : pdi={_fmt(meta.get('pdi'))} "
            f"rows_sha256={_fmt(meta.get('rows_sha256'))}")
    if meta.get("rom_sha256"):
        card += f" rom_sha256={meta['rom_sha256']}"
    out.append(card)
    src = meta["sources"]
    out.append(f"sources : named={src['named']} shadows={src['shadows']} "
               f"regs={src['regs']}")
    caveat = ("caveat  : fuse-level arithmetic only; board fit (memory chips, engines, "
              "connectors) is not checked.")
    if is_90hx:
        caveat += " Goldilocks window: README; docs/90hx-goldilocks.md 3."
    out.append(textwrap.fill(caveat, width=100, subsequent_indent="          "))

    for name in CHART_ORDER:
        unit = _unit(report, name)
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
        if name == "NVLink" and unit["max"] == 0:
            notes.append("every lane is defect-marked, so the fuse maximum is 0.")
        for note in notes:
            out.append(textwrap.fill(note, width=100,
                                     initial_indent="  note      : ",
                                     subsequent_indent="              "))
    return "\n".join(out) + "\n"


def _unit(report, name):
    return next(u for u in report["units"] if u["name"] == name)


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
    ap.add_argument("--full", action="store_true",
                    help="add per-unit lanes, raw registers and notes")
    ap.add_argument("--json", action="store_true",
                    help="print the report as JSON instead of text")
    ap.add_argument("--no-color", action="store_true",
                    help="disable ANSI colour (also when stdout is not a tty)")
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
        color = (not args.no_color and sys.stdout.isatty()
                 and not os.environ.get("NO_COLOR"))
        fmt = format_full if args.full else format_chart
        sys.stdout.write(fmt(report, source=source, color=color))
    return 0


if __name__ == "__main__":
    sys.exit(main())