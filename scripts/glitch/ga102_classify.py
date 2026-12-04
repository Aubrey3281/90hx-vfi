#!/usr/bin/env python3
"""Read-only Goldilocks classifier for CMP 90HX (GA102 + uP9512P).

Checks, per docs/90hx-ga102-fuse-rescan.md:

  hard gates (all four must hold):
    DISABLE_SW_OVERRIDE_STATUS (0x820084) bit0 == 0
    CRC_STATUS (0x820070) H0 nibble == 5      # 0x4555 -> H0 = bits[7:4]
    PLM_FUSECTRL (0x8200F8) == 0xFFFFFFFF
    PCIe link up (config header readable, current_link_speed not "Unknown")

  state:
    FUSECTRL (0x820000) IDLE reads 0xE0040000 (both SENSE_DONE bits set).
    `fusectrl_idle` is reported so a shot whose sense did not run is not
    counted as evidence either way.

  burn readiness (reported separately, not part of `goldilocks`):
    the 16 security aliases derived from OTP row0/row1 read 0, and
    OPT_SECURE_FUSE_WDATA_WR_SECURE (0x82048C) == 0 and SBFE (0x820314) == 0.
    A window with DSOV=0 but any of these still set cannot burn; treating it
    as a pass wastes the window.

BAR0 is mapped read-only; no register writes.  `--from-json` decodes an
existing dump (artifacts/*.json) without root or hardware, for tests and for
re-checking a capture offline.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import struct
import sys
import time
from pathlib import Path
from typing import Any

REG_DSOV = 0x00820084
REG_FUSECTRL = 0x00820000   # IDLE reads 0xE0040000 (both SENSE_DONE bits)
REG_WDATA_WR_SECURE = 0x0082048C
REG_SBFE = 0x00820314   # GA102; GA100 uses 0x821108

# 16 security aliases derived from OTP row0/row1 (GA102 layout).
# GA100 also has OPT_IST_DEBUG_FA which does not exist on GA102.
# field width per alias: PRIVKEY_ACC_DIS is row0[8:6] (3 bits), everything else 1 bit
ALIAS_WIDTH = {"PRIVKEY_ACC_DIS": 0x7}
SBFE_ALIAS = "SECURED_BURN_FEATURE_ENABLE"  # same register as REG_SBFE

ALIAS16 = {
    "DEBUG_FEATURE_SW_OVERRIDE_ENABLE": 0x00820148,
    "DEBUG_SW_OVERRIDE_ENABLE": 0x00820E20,
    "HDCP_RAM_ACCESS_DIS": 0x008207F4,
    "PRIVKEY_ACC_DIS": 0x00820324,
    "PRIV_SEC_EN": 0x00820434,
    "SECURED_BURN_FEATURE_ENABLE": 0x00820314,
    "SECURE_FUSE_RESENSE_DISABLE": 0x00821058,
    "SECURE_GSP_DEBUG_DIS": 0x0082074C,
    "SECURE_MINION_DEBUG_DIS": 0x008206FC,
    "SECURE_NVDEC_DEBUG_DIS": 0x00820644,
    "SECURE_PMU_DEBUG_DIS": 0x00820640,
    "SECURE_PRI_SOURCE_ISOLATION_EN": 0x00820410,
    "SECURE_SECENGINE_DEBUG_DIS": 0x0082063C,
    "SECURE_XUSB_DEBUG_DIS": 0x00820B98,
    "SFK_ACC_DIS": 0x008205A8,
    "XV2CLK_RESET_RETIME_DISABLE": 0x00821064,
}
REG_CRC_STATUS = 0x00820070
REG_PLM_FUSECTRL = 0x008200F8

# IORESOURCE_MEM_64 from linux/ioport.h: set on the sysfs `resource` flags
# line of a 64-bit memory BAR.
IORESOURCE_MEM_64 = 0x00100000

SCAN_SCRIPT = Path(__file__).resolve().parent.parent / "scan" / "ga102_row_dump.py"


class CardLinkDown(RuntimeError):
    """The card did not answer on PCIe config space after a reset."""


def restore_config(bdf: str, wait_s: float = 1.5) -> bool:
    """Reprogram BAR0 and enable memory decode after a PEX_RST reset.

    A fundamental reset clears the PCI COMMAND register (and BARs on this
    platform), so an unbound card's resource0 reads all-ones until the
    original BAR0 address is written back and memory decode is enabled.
    Refuses to touch config space while a driver is bound.
    """
    sysdir = f"/sys/bus/pci/devices/{bdf}"
    if not os.path.isdir(sysdir):
        return False
    if os.path.islink(os.path.join(sysdir, "driver")):
        raise RuntimeError(f"{bdf} has a driver bound; unbind/blacklist it first")
    with open(os.path.join(sysdir, "resource")) as fh:
        fields = fh.readline().split()
    start = int(fields[0], 16)
    # A missing flags column means the 32-bit assumption.
    flags = int(fields[2], 16) if len(fields) > 2 else 0
    if start == 0:
        return False  # no assigned BAR0; do not write zero over config space
    cfg = os.path.join(sysdir, "config")
    try:
        fd = os.open(cfg, os.O_RDWR)
    except PermissionError as exc:
        raise PermissionError(f"cannot open {cfg} (run with sudo)") from exc
    try:
        deadline = time.monotonic() + wait_s
        while struct.unpack("<I", os.pread(fd, 4, 0x00))[0] == 0xFFFFFFFF:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        bar0 = struct.unpack("<I", os.pread(fd, 4, 0x10))[0]
        if (bar0 & 0xFFFFFFF0) != (start & 0xFFFFFFF0):
            os.pwrite(fd, struct.pack("<I", start & 0xFFFFFFFF), 0x10)
        if flags & IORESOURCE_MEM_64:
            high = (start >> 32) & 0xFFFFFFFF
            if struct.unpack("<I", os.pread(fd, 4, 0x14))[0] != high:
                os.pwrite(fd, struct.pack("<I", high), 0x14)
        cmd = struct.unpack("<H", os.pread(fd, 2, 0x04))[0]
        if (cmd & 0x0002) == 0:
            os.pwrite(fd, struct.pack("<H", cmd | 0x0002), 0x04)
        return struct.unpack("<I", os.pread(fd, 4, 0x00))[0] != 0xFFFFFFFF
    finally:
        os.close(fd)


def classify_values(dsov: int, crc: int, plm: int, link: bool = True,
                    aliases: dict[str, int] | None = None,
                    wdata_wr_secure: int | None = None,
                    sbfe: int | None = None,
                    fusectrl: int | None = None) -> dict[str, Any]:
    """Pure decode of the checks; no hardware access.

    `goldilocks` covers only the four hard gates.  `burn_ready` additionally
    requires the 16 row0/1 aliases to read 0 plus WDATA_WR_SECURE==0 and
    SBFE==0; it is None unless the complete alias set and both of those
    registers were supplied.
    """
    h0 = (crc >> 4) & 0xF
    h1 = crc & 0xF
    checks = {
        # An unreadable BAR0 returns 0xFFFFFFFx / 0xBADF1020, whose bit0 is
        # clear; only a real 0 may report the window.
        "dsov_zero": dsov == 0,
        "crc_h0_5": h0 == 5,
        "plm_fusectrl_all_ones": (plm & 0xFFFFFFFF) == 0xFFFFFFFF,
        "pci_link": bool(link),
    }
    nonzero_aliases = {}
    if aliases is not None:
        nonzero_aliases = {k: v for k, v in aliases.items()
                           if v & ALIAS_WIDTH.get(k, 0x1)}
    burn_checks: dict[str, bool] = {}
    burn_ready = None
    complete_aliases = (aliases is not None
                        and all(k in aliases for k in ALIAS16))
    if complete_aliases:
        # SBFE is an alias and a dedicated gate; when its own value is
        # available the dedicated check covers it, so it is left out of the
        # alias set to avoid counting the same bit twice.
        gate_aliases = nonzero_aliases
        if sbfe is not None:
            gate_aliases = {k: v for k, v in nonzero_aliases.items()
                            if k != SBFE_ALIAS}
        burn_checks["aliases_all_zero"] = not gate_aliases
        if wdata_wr_secure is not None:
            burn_checks["wdata_wr_secure_zero"] = (wdata_wr_secure & 1) == 0
        if sbfe is not None:
            burn_checks["sbfe_zero"] = (sbfe & 1) == 0
        if wdata_wr_secure is not None and sbfe is not None:
            burn_ready = all(checks.values()) and all(burn_checks.values())
    return {
        "dsov": dsov,
        "dsov_valid": dsov in (0, 1),
        "crc_status": crc,
        "crc_h0": h0,
        "crc_h1": h1,
        "plm_fusectrl": plm,
        "fusectrl": fusectrl,
        "fusectrl_idle": (fusectrl == 0xE0040000) if fusectrl is not None else None,
        **checks,
        "goldilocks": all(checks.values()),
        "failing": [name for name, ok in checks.items() if not ok],
        "aliases": aliases,
        "aliases_nonzero": nonzero_aliases,
        "wdata_wr_secure": wdata_wr_secure,
        "sbfe": sbfe,
        **burn_checks,
        "burn_ready": burn_ready,
        "burn_failing": [n for n, ok in burn_checks.items() if not ok],
    }


def _pick(named: dict[str, Any], shadows: dict[str, Any],
          short: str, shadow: str | None) -> int:
    if short in named:
        return int(named[short])
    if shadow and shadow in shadows:
        return int(shadows[shadow])
    raise KeyError(f"missing {short} in dump (named/shadows)")


def classify_from_json(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Decode a ga102_row_dump.py artifact without touching hardware."""
    dump = json.loads(Path(path).read_text())
    named = dump.get("named") or {}
    shadows = dump.get("shadows") or {}
    regs = dump.get("regs") or {}

    def opt(short: str, off: int) -> int | None:
        """Find an OPT register by its dump label, shadow name, or address."""
        for key in (f"NV_FUSE_OPT_{short}", f"OPT_{short}", short):
            if key in named:
                return int(named[key])
            if key in shadows:
                return int(shadows[key])
        key = f"0x{off:08X}"
        if key in regs:
            return int(regs[key])
        return None

    aliases: dict[str, int] = {}
    missing: list[str] = []
    for name, off in ALIAS16.items():
        value = opt(name, off)
        if value is None:
            missing.append(f"OPT_{name}")
        else:
            aliases[name] = value
    wdata_wr_secure = opt("SECURE_FUSE_WDATA_WR_SECURE", REG_WDATA_WR_SECURE)
    if wdata_wr_secure is None:
        missing.append("OPT_SECURE_FUSE_WDATA_WR_SECURE")
    sbfe = aliases.get(SBFE_ALIAS)
    if sbfe is None:
        sbfe = opt("SECURED_BURN_FEATURE_ENABLE", REG_SBFE)

    result = classify_values(
        _pick(named, shadows, "DISABLE_SW_OVERRIDE_STATUS",
              "NV_FUSE_DISABLE_SW_OVERRIDE_STATUS"),
        _pick(named, shadows, "CRC_STATUS", "NV_FUSE_CRC_STATUS"),
        _pick(named, shadows, "PLM_FUSECTRL", None),
        link=True,
        aliases=aliases or None,
        wdata_wr_secure=wdata_wr_secure,
        sbfe=sbfe,
    )
    meta = dump.get("metadata") or {}
    result.update({
        "source": str(path),
        "bdf": meta.get("bdf"),
        "device": meta.get("device"),
        "timestamp_utc": meta.get("timestamp_utc"),
        "missing": missing,
    })
    return result


def _load_scan_module():
    spec = importlib.util.spec_from_file_location("ga102_row_dump", SCAN_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCAN_SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def live_link(sysdir: str) -> bool:
    """True when the endpoint answers config space and reports a link speed.

    A card held in reset reads all-ones; a dropped link reports 'Unknown' or
    is unreadable.  This is the endpoint side of the link, not DLActive.
    """
    try:
        with open(os.path.join(sysdir, "config"), "rb", buffering=0) as fh:
            if fh.read(4) in (b"", b"\xff\xff\xff\xff"):
                return False
    except OSError:
        return False
    try:
        speed = Path(sysdir, "current_link_speed").read_text().strip()
    except OSError:
        return True
    return speed not in ("", "Unknown")


def classify_bdf(bdf: str | None = None, force: bool = False) -> dict[str, Any]:
    """Read the four registers from a live card.  Requires root for BAR0."""
    scan = _load_scan_module()
    if bdf:
        sysdir = f"/sys/bus/pci/devices/{bdf}"
        if not os.path.isdir(sysdir):
            raise CardLinkDown(f"no such device: {bdf}")
        boot0 = scan.probe_boot0(bdf, sysdir)
    else:
        bdf, sysdir, boot0 = scan.find_target(force)
        if not bdf:
            raise CardLinkDown("no GA102 found; pass --bdf or --force")
    # Only rewrite config space when the readback is all-ones (link just came
    # back).  A valid non-GA102 boot word is a different card: never touch it.
    if boot0 in (None, 0xFFFFFFFF):
        restore_config(bdf)
        boot0 = scan.probe_boot0(bdf, sysdir)
        if boot0 in (None, 0xFFFFFFFF):
            raise CardLinkDown(f"{bdf}: config space unreadable after reset")
    arch = (boot0 >> 24) & 0xFF
    if not force and arch != scan.GA102_ARCH:
        raise SystemExit(f"{bdf}: PMC_BOOT_0 arch 0x{arch:02X} is not GA102 "
                         f"(0x{scan.GA102_ARCH:02X}); use --force only for GA102")

    try:
        bar = scan.Bar0(os.path.join(sysdir, "resource0"), readonly=True)
    except (PermissionError, OSError) as exc:
        raise SystemExit(f"cannot open resource0 read-only: {exc}") from exc
    try:
        dsov = bar.rd(REG_DSOV)
        crc = bar.rd(REG_CRC_STATUS)
        plm = bar.rd(REG_PLM_FUSECTRL)
        fusectrl = bar.rd(REG_FUSECTRL)
        aliases = {k: bar.rd(o) for k, o in ALIAS16.items()}
        wdata = bar.rd(REG_WDATA_WR_SECURE)
        sbfe = bar.rd(REG_SBFE)
    finally:
        bar.close()

    result = classify_values(dsov, crc, plm, link=live_link(sysdir),
                             aliases=aliases,
                             wdata_wr_secure=wdata, sbfe=sbfe,
                             fusectrl=fusectrl)
    driver_link = os.path.join(sysdir, "driver")
    driver = os.path.basename(os.path.realpath(driver_link)) \
        if os.path.islink(driver_link) else None
    result.update({
        "source": "bar0",
        "bdf": bdf,
        "driver": driver,
        "vendor": Path(sysdir, "vendor").read_text().strip(),
        "device": Path(sysdir, "device").read_text().strip(),
        "pmc_boot_0": boot0,
    })
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--bdf", help="PCI BDF (e.g. from lspci -D)")
    src.add_argument("--from-json", metavar="PATH",
                     help="decode an existing ga102_row_dump artifact")
    ap.add_argument("--force", action="store_true",
                    help="with --bdf, skip the GA102 family check; when "
                         "auto-detecting, also scan non-display-class devices")
    ap.add_argument("--compact", action="store_true", help="one-line JSON")
    ap.add_argument("--burn-ready", action="store_true",
                    help="require burn_ready (aliases + WDATA_WR_SECURE + SBFE) "
                         "instead of only the four hard gates")
    ap.add_argument("--exit-code", action="store_true",
                    help="exit 0 only when the selected predicate holds")
    args = ap.parse_args(argv)

    try:
        result = (classify_from_json(args.from_json) if args.from_json
                  else classify_bdf(args.bdf, args.force))
    except (CardLinkDown, RuntimeError, PermissionError) as exc:
        print(json.dumps({"pci_link": False, "goldilocks": False,
                          "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False,
                     indent=None if args.compact else 2))
    if args.exit_code:
        ok = result["goldilocks"]
        if args.burn_ready:
            ok = result.get("burn_ready") is True
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())