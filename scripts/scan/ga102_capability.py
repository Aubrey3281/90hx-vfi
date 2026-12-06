#!/usr/bin/env python3
"""GA102 fuse capability chart.

Scans one or more cards with ga102_row_dump.py (or reads existing dumps) and
draws, per floorplan unit, how many lanes the fuse array marks defective, how
many are fuse-disabled, and the fuse-level maximum.  Without arguments every
GA102 on the bus is scanned, sorted by PCI slot.  The default output is a
compact coloured bar chart; --sm prints card/SM/blank blocks and --full adds
lanes, raw registers and notes.  Offline decode; scanning is read-only.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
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
    {"name": "l2", "groups": 6, "width": 8,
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


def ga102_topology(payload):
    """(GPC count, TPC per GPC) from the dump; (None, None) when absent."""
    named = payload.get("named") or {}
    shadows = payload.get("shadows") or {}
    gpc = named.get("PTOP_NUM_GPCS")
    tpc = named.get("PTOP_TPC_PER_GPC")
    if gpc is None:
        gpc = shadows.get("NV_FUSE_PTOP_NUM_GPCS")
    if tpc is None:
        tpc = shadows.get("NV_FUSE_PTOP_TPC_PER_GPC")
    if gpc is None or tpc is None:
        return None, None
    return int(gpc) & 0x1F, int(tpc) & 0x1F


def _ga102_error(payload):
    gpc, tpc = ga102_topology(payload)
    if (gpc, tpc) == (7, 6):
        return None
    seen = "absent" if gpc is None else f"{gpc} GPC x {tpc} TPC"
    return (f"die topology {seen} is not GA102 (7 GPC x 6 TPC); "
            f"this report decodes the GA102 fuse layout only")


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


def _row_area(row_map, lo, hi, keep):
    """Written / empty / keep-to-reserve counts for one row band."""
    span = range(lo, hi + 1)
    if not row_map or any(row not in row_map for row in span):
        return None
    written = sum(1 for row in span if row_map[row] != 0)
    kept = sum(1 for row in span if row_map[row] == 0 and row in keep)
    return {"total": hi - lo + 1, "written": written,
            "empty": hi - lo + 1 - written - kept, "keep": kept}


def _row_areas(payload):
    raw = payload.get("rows") or {}
    row_map = {}
    for key, value in raw.items():
        try:
            row_map[int(key)] = int(value)
        except (TypeError, ValueError):
            pass
    return {"ff": _row_area(row_map, FF_AREA[0], FF_AREA[1], KEEP_ROWS),
            "iff": _row_area(row_map, IFF_AREA[0], IFF_AREA[1], set())}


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
            "vendor": meta.get("vendor"),
            "device": meta.get("device"),
            "bdf": meta.get("bdf"),
            "identity": meta.get("identity") or {},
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
        "row_areas": _row_areas(payload),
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
PAINT = {"enabled": 151, "gain": 153, "defective": 203, "unknown": 245}
GLYPH = {"enabled": "█", "gain": "▓", "defective": "▒", "unknown": "░"}

FF_AREA = (0x0ED, 0x205)   # record area plus the appendable spare rows
IFF_AREA = (0x206, 0x23F)
KEEP_ROWS = set(range(0x201, 0x206))  # the 5 rows that must stay free before IFF

DEVICE_NAMES = {
    "0x220d": "NVIDIA CMP 90HX",
    "0x2204": "NVIDIA GeForce RTX 3090",
    "0x2206": "NVIDIA GeForce RTX 3080",
    "0x2208": "NVIDIA GeForce RTX 3080 Ti",
}


def _paint(text, key, color):
    if not color or not text:
        return text
    return f"\x1b[38;5;{PAINT[key]}m{text}\x1b[0m"


def _segments(unit, width):
    """Bar widths for enabled / clearable / defective, proportional to lanes."""
    if unit["n_enabled"] is None:
        return None
    return _segments_from([unit["n_enabled"], unit["max"] - unit["n_enabled"],
                           unit["total"] - unit["max"]], width)


def _segments_from(counts, width):
    raw = [c / sum(counts) * width for c in counts]
    base = [int(x) for x in raw]
    for i in sorted(range(3), key=lambda i: raw[i] - base[i],
                    reverse=True)[:width - sum(base)]:
        base[i] += 1
    # A small but non-zero class must stay visible.
    if width >= sum(1 for c in counts if c):
        for i, c in enumerate(counts):
            if c and not base[i]:
                j = max(range(3), key=lambda k: base[k])
                if base[j] > 1:
                    base[j] -= 1
                    base[i] += 1
    return base


def _bar(unit, scale, color=True):
    width = (BAR_WIDTH if not unit["total"] else
             max(2, round(unit["total"] / scale * BAR_WIDTH)))
    seg = _segments(unit, width)
    if seg is None:
        return _paint(GLYPH["unknown"] * width, "unknown", color)
    return "".join(_paint(GLYPH[key] * n, key, color)
                   for n, key in zip(seg, ("enabled", "gain", "defective")))


CHART_ORDER = ("TPC", "GPC", "PES", "ROP", "FBP", "FBIO", "LTC", "l2",
               "NVDEC", "NVENC", "DISPLAY", "OFA", "NVJPG", "NVLink")


def _sm_unit(report):
    summary = report["summary"]
    die_sm = _unit(report, "TPC")["total"] * 2
    return {"name": "SM", "total": die_sm,
            "n_enabled": summary["sm_now"], "max": summary["sm_max"],
            "gain": summary["sm_gain"]}


def _row_line(unit, scale, color=True):
    """Bar length tracks the unit size; numbers are now / open / die / gain."""
    plain = (BAR_WIDTH if not unit["total"] else
             max(2, round(unit["total"] / scale * BAR_WIDTH)))
    bar = _bar(unit, scale, color)
    pad = " " * (BAR_WIDTH - plain)
    if unit["n_enabled"] is None:
        current = open_ = max_ = gain = "?"
    else:
        current = str(unit["n_enabled"])
        open_ = str(unit["max"])
        max_ = str(unit["total"])
        gain = _fmt_signed(unit["gain"])
    return (f"  {unit['name']:<7}{current:>4}  {bar}{pad} "
            f"{open_:>4} {max_:>4} {gain:>5}")


def _header_line():
    return (f"  {'UNIT':<7}{'NOW':>4}  {'':<{BAR_WIDTH}} "
            f"{'OPEN':>4} {'MAX':>4} {'GAIN':>5}")


def _chart_lines(report, color=True):
    rows = [_sm_unit(report)] + [_unit(report, n) for n in CHART_ORDER]
    scale = max((u["total"] for u in rows if u["total"]), default=1)
    return [_row_line(unit, scale, color) for unit in rows]


def _legend(color=True):
    items = (("enabled", "enabled"), ("gain", "disabled"),
             ("defective", "defective"), ("unknown", "unknown"))
    return "  " + "   ".join(
        f"{_paint(GLYPH[key], key, color)} {label}" for key, label in items)


def _card_line(report):
    meta = report["metadata"]
    ident = meta.get("identity") or {}
    smi = ident.get("nvidia_smi") or []
    model = ident.get("Model")
    if not model and len(smi) == 6:
        model = smi[1]
    device = (meta.get("device") or "?").lower()
    if not model:
        model = DEVICE_NAMES.get(device, f"NVIDIA GA102 {device.upper()}")
    vendor = (meta.get("vendor") or "?").upper().replace("0X", "")
    dev = device.upper().replace("0X", "")
    bdf = meta.get("bdf") or "?"
    index = smi[0] if len(smi) == 6 else "?"
    return f"{model} | {vendor}:{dev} | {bdf} | GPU {index}"


def _fingerprint_lines(report):
    meta = report["metadata"]
    return [f"{key} = {meta.get(key) or '-'}"
            for key in ("pdi", "rows_sha256", "rom_sha256")]


def _row_table_lines(report, color=True):
    areas = report["row_areas"]
    out = [f"  {'ROWS':<6}{'':<{BAR_WIDTH}} {'WRITTEN':>8} {'EMPTY':>6} "
           f"{'KEEP':>5} {'TOTAL':>6}"]
    scale = max((a["total"] for a in areas.values() if a), default=1)
    for key, label in (("ff", "FF"), ("iff", "IFF")):
        area = areas.get(key)
        if not area:
            out.append(f"  {label:<6}{'':<{BAR_WIDTH}} {'?':>8} {'?':>6} "
                       f"{'?':>5} {'?':>6}")
            continue
        written, empty, keep = area["written"], area["empty"], area["keep"]
        width = max(2, round(area["total"] / scale * BAR_WIDTH))
        seg = _segments_from([written, empty, keep], width)
        bar = "".join(_paint(GLYPH[part] * n, part, color)
                      for n, part in zip(seg, ("enabled", "gain", "defective")))
        out.append(f"  {label:<6}{bar}{' ' * (BAR_WIDTH - width)} "
                   f"{_paint(f'{written:>8}', 'enabled', color)}"
                   f" {_paint(f'{empty:>6}', 'gain', color)}"
                   f" {_paint(f'{keep:>5}', 'defective', color)}"
                   f" {area['total']:>6}")
    return out


def _chart_body(report, color):
    out = [_card_line(report), "", _header_line()]
    out.extend(_chart_lines(report, color))
    out.append("")
    out.append(_legend(color))
    out.append("")
    out.extend(_row_table_lines(report, color))
    return out


def format_chart(report, source=None, color=True):
    out = _chart_body(report, color)
    out.append("")
    out.extend(_paint(line, "unknown", color)
               for line in _fingerprint_lines(report))
    return "\n".join(out) + "\n"


def format_full(report, source=None, color=True):
    """Chart plus per-unit lanes, raw registers and notes."""
    meta = report["metadata"]
    is_90hx = _is_90hx(report)
    out = _chart_body(report, color)
    out.append("")
    if source:
        out.append(f"dump    : {source}")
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
        out.append(f"  open      : {max_text}")
        out.append(f"  die       : {_fmt(unit['total'])}")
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
    out.append("")
    out.extend(_paint(line, "unknown", color)
               for line in _fingerprint_lines(report))
    return "\n".join(out) + "\n"


def _unit(report, name):
    return next(u for u in report["units"] if u["name"] == name)


def format_sm(report, color=True):
    """Card line, header, SM line, blank: one block per card, sorted by slot."""
    unit = _sm_unit(report)
    return (f"{_card_line(report)}\n"
            f"{_header_line()}\n"
            f"{_row_line(unit, max(unit['total'] or 1, 1), color)}\n")


def _slot_key(report):
    bdf = report["metadata"].get("bdf") or ""
    m = re.match(r"^(?:([0-9a-fA-F]{4}):)?([0-9a-fA-F]{2}):"
                 r"([0-9a-fA-F]{2})\.([0-7])$", bdf)
    if not m:
        return (0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF)
    return (int(m.group(2), 16), int(m.group(3), 16),
            int(m.group(4), 16), int(m.group(1) or 0, 16))


def _dump_module():
    if not DUMP_SCRIPT.exists():
        sys.exit(f"missing dumper: {DUMP_SCRIPT}")
    spec = importlib.util.spec_from_file_location("ga102_row_dump", DUMP_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _keep_path(base, bdf, multi):
    if not base:
        return None
    tag = bdf.replace(":", "").replace(".", "")
    if "{bdf}" in base:
        return base.format(bdf=tag)
    if not multi:
        return base
    path = Path(base)
    return str(path.with_name(f"{path.stem}_{tag}{path.suffix}"))


def _scan(bdf, out):
    """Run the read-only dumper; it prints its own progress and refuses unsafe cards."""
    cmd = [sys.executable, str(DUMP_SCRIPT)]
    if bdf:
        cmd.append(bdf)
    cmd += ["-o", out]
    # The dump summary is noise for a chart; errors still go to stderr.
    return subprocess.run(cmd, stdout=subprocess.DEVNULL).returncode


def _load(path):
    try:
        with open(path) as f:
            payload = json.load(f)
    except (OSError, ValueError) as exc:
        sys.exit(f"cannot read dump {path}: {exc}")
    if not isinstance(payload, dict):
        sys.exit(f"{path}: not a ga102_row_dump.py JSON object")
    return payload


def _jobs(args, ap):
    if args.dump and args.bdf:
        ap.error("give dump files or --bdf, not both")
    if args.keep_dump and not args.full:
        ap.error("--keep-dump needs --full; the compact chart keeps no JSON")
    if args.dump:
        return [("dump", path) for path in args.dump]
    bdfs = args.bdf
    if not bdfs:
        mod = _dump_module()
        targets = mod.find_targets(force=False) or mod.find_targets(force=True)
        if not targets:
            sys.exit("no GA102 found (7 GPC x 6 TPC); pass --bdf or a dump")
        bdfs = [bdf for bdf, _dir, _boot in targets]
    return [("scan", bdf) for bdf in bdfs]


def _render(reports, args, color):
    if args.json:
        json.dump(reports[0][0] if len(reports) == 1 else
                  [report for report, _src in reports],
                  sys.stdout, indent=1)
        sys.stdout.write("\n")
        return
    if args.sm:
        for report, _src in reports:
            print(format_sm(report, color))
        return
    fmt = format_full if args.full else format_chart
    texts = [fmt(report, source=src, color=color) for report, src in reports]
    sys.stdout.write("\n".join(texts))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dump", nargs="*",
                    help="existing ga102_row_dump.py JSON file(s); omit to scan")
    ap.add_argument("--bdf", action="append", default=None, metavar="BDF",
                    help="PCI BDF to scan, repeatable (default: every GA102)")
    ap.add_argument("--keep-dump", default=None, metavar="PATH",
                    help="keep the scan JSON at PATH; {bdf} is expanded "
                         "(requires --full)")
    ap.add_argument("--full", action="store_true",
                    help="add per-unit lanes, raw registers and notes")
    ap.add_argument("--sm", action="store_true",
                    help="card line, SM line and a blank line per card, "
                         "sorted by PCI slot")
    ap.add_argument("--json", action="store_true",
                    help="print the report as JSON instead of text")
    ap.add_argument("--no-color", action="store_true",
                    help="disable ANSI colour (also when stdout is not a tty)")
    args = ap.parse_args(argv)
    jobs = _jobs(args, ap)
    multi = len(jobs) > 1
    color = (not args.no_color and sys.stdout.isatty()
             and not os.environ.get("NO_COLOR"))

    reports, failed = [], 0
    for kind, ref in jobs:
        if kind == "dump":
            payload, source = _load(ref), ref
        else:
            keep = _keep_path(args.keep_dump, ref, multi)
            if keep:
                out = keep
            else:
                fd, out = tempfile.mkstemp(prefix="ga102_scan_", suffix=".json")
                os.close(fd)
            rc = _scan(ref, out)
            if rc != 0 or not os.path.exists(out):
                print(f"scan failed: {ref}", file=sys.stderr)
                failed = 1
                continue
            payload = _load(out)
            source = keep if keep else "live scan (dump discarded)"
            if not keep:
                try:
                    os.unlink(out)
                except OSError:
                    pass
        err = _ga102_error(payload)
        if err:
            print(f"refusing ({ref}): {err}", file=sys.stderr)
            failed = 1
            continue
        reports.append((build_report(payload), source))

    reports.sort(key=lambda item: _slot_key(item[0]))
    if not reports:
        sys.exit(failed or 1)
    _render(reports, args, color)
    if failed:
        sys.exit(1)
    return 0


if __name__ == "__main__":
    sys.exit(main())