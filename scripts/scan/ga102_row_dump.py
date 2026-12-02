#!/usr/bin/env python3
"""Standalone GA102 fuse dumper (rent-a-card friendly).

Dumps, in one boot, everything needed for the (chain, block, bit) mapping work:
  1. fuse main-array rows 0x000-0x2FF via FUSEADDR/FUSECTRL CMD_READ
  2. the paired OPT disable/defective shadows + gates + topology registers
  3. stability re-reads of representative rows

Safety: writes are whitelisted to FUSEADDR (0x820004) and FUSECTRL
(0x820000) with command CMD_READ/0 only.  No FUSEWDATA, no OPT writes,
no DEBUGCTRL changes.  FUSEADDR/FUSECTRL are restored afterwards.
--readonly writes nothing at all, including no "1"/"0" to sysfs rom: the ROM
fingerprint is skipped (rom_sha256 null, reason in metadata) instead.

Dependencies: Python 3 stdlib only, root (sudo) for resource0 RW.

Usage:
  sudo python3 ga102_row_dump.py                 # auto-find the GA102
  sudo python3 ga102_row_dump.py BB:DD.F       # explicit BDF
  sudo python3 ga102_row_dump.py -o out.json     # explicit output
  sudo python3 ga102_row_dump.py --force ...     # also scan non-display devices
  sudo python3 ga102_row_dump.py --readonly ...  # shadows only (ro sysfs)

Multiple GA102 cards in one machine: pass each BDF explicitly and dump
every card, so the auto-finder cannot pick the wrong one.

FF row reads need bare metal or a privileged container; a plain container
with read-only /sys can still capture the named shadows via --readonly.
"""
import argparse
import hashlib
import json
import mmap
import os
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone

FUSE_CTRL = 0x820000
FUSE_ADDR = 0x820004
FUSE_RDATA = 0x820008
DEBUG_CTRL = 0x820060
CMD_READ = 1
STATE_MASK = 0x001F0000
STATE_IDLE = 4 << 16
N_ROWS = 0x300  # GA102 valid array = 768 rows (0x000-0x2FF)

GA102_ARCH = 0xB7  # PMC_BOOT_0[31:24] for the GA10x family (GA100 = 0x17)
GA102_GPCS = 7      # physical die topology, unlike the fused-off masks
GA102_TPC_PER_GPC = 6

NAMED = {
    # topology / identity
    "PMC_BOOT_0": 0x00000000,
    "PTOP_FS4": 0x0002241C,
    "PTOP_NUM_GPCS": 0x00022430,
    "PTOP_TPC_PER_GPC": 0x00022434,
    "PTOP_NUM_FBPS": 0x00022438,
    "PTOP_NUM_FBPAS": 0x0002243C,
    # fuse controller / gates
    "FUSECTRL": FUSE_CTRL,
    "FUSEADDR": FUSE_ADDR,
    "FUSERDATA": FUSE_RDATA,
    "FUSETESTRDATA": 0x82005C,
    "DEBUGCTRL": DEBUG_CTRL,
    "PRIV2INTFC": 0x820028,
    "EN_SW_OVERRIDE": 0x820040,
    "IFF_RECORD": 0x820050,
    "CRC_STATUS": 0x820070,
    "ENABLE_FUSE_PROGRAM_STATUS": 0x820078,
    "DISABLE_FUSE_PROGRAM_STATUS": 0x82007C,
    "DISABLE_SW_OVERRIDE_STATUS": 0x820084,
    "IFF_SW_FUSING": 0x820088,
    "OPT_SECURED_BURN_FEATURE_ENABLE": 0x820314,   # GA102 SBFE (GA100: 0x821108)
    "OPT_PRIV_SEC_EN": 0x820434,
    "OPT_SECURE_FUSE_WDATA_WR_SECURE": 0x82048C,
    "OPT_SECURE_FUSE_CTRL_WR_SECURE": 0x8205B4,
    # PLMs (read-only here; never write these)
    "PLM_FUSECTRL": 0x8200F8,
    "PLM_FUSEWDATA": 0x8200F4,
    "PLM_DEBUGCTRL": 0x8200E0,
    "PLM_OPT": 0x8200FC,
    # disable / defective masks (the pairing side of the mapping)
    "GPC_DISABLE": 0x820350,
    "GPC_DEFECTIVE": 0x8205C4,
    "FBP_DISABLE": 0x820364,
    "FBP_DEFECTIVE": 0x8205CC,
    "FBIO_DISABLE": 0x82036C,
    "NVDEC_DISABLE": 0x820378,
    "NVDEC_DEFECTIVE": 0x8205E0,
    "DISPLAY_DISABLE": 0x82037C,
    "DISPLAY_DEFECTIVE": 0x8205D8,
    "NVENC_DISABLE": 0x820414,
    "NVENC_DEFECTIVE": 0x8205DC,
    "OFA_DISABLE": 0x8202D8,
    "ROP_DISABLE": 0x821108,
    "ROP_DEFECTIVE": 0x821114,
    "PES_DISABLE": 0x820690,
    "PES_DEFECTIVE": 0x820698,
    "NVLINK_DISABLE": 0x820684,
    "NVLINK_DEFECTIVE": 0x82068C,
    "LTC_DISABLE": 0x8202C4,
    "NVJPG_DISABLE": 0x820370,
    "L2SLICE_FBP0_DISABLE": 0x821200,
    "L2SLICE_FBP1_DISABLE": 0x821204,
    "L2SLICE_FBP2_DISABLE": 0x821208,
    "L2SLICE_FBP3_DISABLE": 0x82120C,
    "L2SLICE_FBP4_DISABLE": 0x821210,
    "L2SLICE_FBP5_DISABLE": 0x821214,
    "ECC_EN": 0x820228,
    "DEVIDA": 0x8204D8,
    "DEVIDB": 0x82056C,
    "PDI_0": 0x820344,
    "PDI_1": 0x820348,
}
for _i in range(7):  # TPC_GPC0..6 disable shadows
    NAMED[f"TPC_GPC{_i}_DISABLE"] = 0x820760 + 4 * _i
_TPC_DEFECTIVE = {0: 0x8205C8, 1: 0x820508, 2: 0x82050C, 3: 0x820514,
                  4: 0x820564, 5: 0x8205AC, 6: 0x820B84}
for _i, _off in _TPC_DEFECTIVE.items():
    NAMED[f"TPC_GPC{_i}_DEFECTIVE"] = _off

STABILITY_ROWS = (0, 1, 0x0ED, 0x14C, 0x14D, 0x205, 0x206, 0x23F, 0x2FF)  # 0x0ED = first FF record row
FUSE_WINDOW = (0x00820000, 0x00825FFF)  # NV_FUSE block per ga102/dev_fuse.h


def gpu_identity(bdf):
    """Per-card identity so dumps of the same SKU stay distinguishable."""
    ident = {}
    try:
        for line in open(f"/proc/driver/nvidia/gpus/{bdf}/information"):
            key, sep, val = line.partition(":")
            if sep and val.strip():
                ident[key.strip()] = val.strip()
    except OSError:
        pass
    if not os.path.islink(f"/sys/bus/pci/devices/{bdf}/driver"):
        # nvidia-smi loads the module on use; skip it while the card is
        # unbound so a driverless dump stays driverless.
        return ident
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,name,uuid,vbios_version,serial,pci.bus_id",
             "--format=csv,noheader"], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, universal_newlines=True,
            timeout=10).stdout.strip().splitlines()
    except Exception:  # identity is auxiliary: never block the dump
        return ident
    want = _bdf_key(bdf)
    for line in out:
        cols = [c.strip() for c in line.split(",")]
        if len(cols) == 6 and _bdf_key(cols[5]) == want:
            ident["nvidia_smi"] = cols
            break
    return ident


def _bdf_key(text):
    """Normalize a BDF with or without an 8-digit PCI domain to (bus, dev, fn)."""
    try:
        _dom, rest = text.strip().lower().split(":", 1)
        bus_s, dev_fn = rest.split(":", 1)
        dev, fn = dev_fn.split(".", 1)
        return int(bus_s, 16), int(dev, 16), int(fn, 16)
    except (ValueError, IndexError):
        return None


def rom_sha256(sysdir, limit=1 << 20):
    """Hash the VBIOS ROM. Best effort: needs an unbound device and a ROM BAR."""
    path = os.path.join(sysdir, "rom")
    try:
        with open(path, "w") as f:
            f.write("1")
    except OSError:
        return None
    try:
        digest = hashlib.sha256()
        total = 0
        with open(path, "rb") as f:
            while total < limit:
                chunk = f.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
                total += len(chunk)
        return digest.hexdigest() if total else None
    except OSError:
        return None
    finally:
        try:
            with open(path, "w") as f:
                f.write("0")
        except OSError:
            pass


def card_fingerprint(sysdir, rows, named, error=None, enable_rom=True):
    """Stable per-card fingerprint: fuse rows + PDI + ROM + PCI ids.

    enable_rom=False leaves rom_sha256 null and touches no sysfs node, for
    read-only runs that must not flip the ROM BAR.
    """
    fp = {"pci_ids": {}}
    for name in ("vendor", "device", "subsystem_vendor",
                 "subsystem_device", "revision", "class"):
        try:
            fp["pci_ids"][name] = open(os.path.join(sysdir, name)).read().strip()
        except OSError:
            pass
    if error is None and len(rows) == N_ROWS and all(
            i in rows for i in range(N_ROWS)):
        blob = struct.pack(f"<{N_ROWS}I", *(rows[i] for i in range(N_ROWS)))
        fp["rows_sha256"] = hashlib.sha256(blob).hexdigest()
    else:
        fp["rows_sha256"] = None
        fp["partial"] = True
    pdi_lo, pdi_hi = named.get("PDI_0", 0), named.get("PDI_1", 0)
    fp["pdi"] = f"{pdi_hi:08x}{pdi_lo:08x}" if (pdi_lo or pdi_hi) else None
    fp["rom_sha256"] = rom_sha256(sysdir) if enable_rom else None
    return fp


def pci_devices(display_only=True):
    """Yield NVIDIA PCI devices; display_only keeps class 0x03 devices."""
    base = "/sys/bus/pci/devices"
    for bdf in sorted(os.listdir(base)):
        d = os.path.join(base, bdf)
        try:
            ven = open(os.path.join(d, "vendor")).read().strip()
            cls = open(os.path.join(d, "class")).read().strip()
        except OSError:
            continue
        if ven == "0x10de" and (not display_only or cls.startswith("0x03")):
            yield bdf, d


PTOP_GPC = 0x00022430
PTOP_TPC_PER_GPC = 0x00022434


def probe_card(bdf, sysdir):
    """(PMC_BOOT_0, GPC count, TPC per GPC) from BAR0 in one mapping.

    A non-GPU NVIDIA function can expose a resource0 smaller than the 16 MB
    BAR0 window; mmap then raises ValueError, and a short map raises
    struct.error on the PTOP reads.  Both mean "not a GA102", not a crash.
    """
    try:
        fd = os.open(os.path.join(sysdir, "resource0"), os.O_RDONLY | os.O_SYNC)
    except OSError:
        return None
    try:
        try:
            mm = mmap.mmap(fd, 0x1000000, mmap.MAP_SHARED, mmap.PROT_READ)
        except (OSError, ValueError):
            return None
        try:
            return (struct.unpack_from("<I", mm, 0)[0],
                    struct.unpack_from("<I", mm, PTOP_GPC)[0],
                    struct.unpack_from("<I", mm, PTOP_TPC_PER_GPC)[0])
        except struct.error:
            return None
        finally:
            mm.close()
    finally:
        os.close(fd)


def probe_boot0(bdf, sysdir):
    probe = probe_card(bdf, sysdir)
    return None if probe is None else probe[0]


def _ga102_probe(probe):
    return (probe[1] & 0x1F, probe[2] & 0x1F) == (GA102_GPCS, GA102_TPC_PER_GPC)


def find_targets(force=False):
    """Every GA102 on the bus: GA10x arch plus 7 GPC x 6 TPC topology.

    force lifts the display-class filter so a card that lost its class code is
    still considered; the arch and topology checks always apply.
    """
    found = []
    for bdf, d in pci_devices(display_only=not force):
        probe = probe_card(bdf, d)
        if probe is None:
            continue
        if not force and (probe[0] >> 24) & 0xFF != GA102_ARCH:
            continue
        if _ga102_probe(probe):
            found.append((bdf, d, probe[0]))
    return found


def find_target(force=False):
    """First GA102 on the bus, or (None, None, None)."""
    targets = find_targets(force)
    return targets[0] if targets else (None, None, None)


def topology(named):
    """(GPC count, TPC per GPC) from PTOP; (None, None) when unreadable."""
    gpc = named.get("PTOP_NUM_GPCS")
    tpc = named.get("PTOP_TPC_PER_GPC")
    if gpc is None or tpc is None:
        return None, None
    return gpc & 0x1F, tpc & 0x1F


def restored(before, after):
    """True only when all three saved fuse registers read back unchanged."""
    return all(after.get(k) is not None and after.get(k) == v
               for k, v in before.items())


class Bar0:
    """BAR0 mmap with a write whitelist: FUSEADDR + FUSECTRL CMD_READ/0."""

    ALLOWED = {FUSE_ADDR, FUSE_CTRL}

    def __init__(self, resource, readonly=False):
        self.readonly = readonly
        flags = os.O_RDONLY if readonly else os.O_RDWR
        self.fd = os.open(resource, flags | os.O_SYNC)
        prot = mmap.PROT_READ if readonly else mmap.PROT_READ | mmap.PROT_WRITE
        self.mm = mmap.mmap(self.fd, 0x1000000, mmap.MAP_SHARED, prot, offset=0)

    def rd(self, off):
        return struct.unpack_from("<I", self.mm, off)[0]

    def wr(self, off, val):
        if off not in self.ALLOWED:
            raise RuntimeError(f"refusing BAR0 write 0x{off:06X}")
        if off == FUSE_CTRL and (val & 0x3) not in (0, CMD_READ):
            raise RuntimeError(f"refusing FUSECTRL command 0x{val & 0x3:X}")
        struct.pack_into("<I", self.mm, off, val & 0xFFFFFFFF)

    def close(self):
        self.mm.close()
        os.close(self.fd)


def fuse_read(bar, row):
    if (bar.rd(FUSE_CTRL) & STATE_MASK) != STATE_IDLE:
        raise RuntimeError(f"FUSECTRL not IDLE before row 0x{row:X}")
    bar.wr(FUSE_ADDR, row)
    ctrl = bar.rd(FUSE_CTRL)
    bar.wr(FUSE_CTRL, (ctrl & ~0x3) | CMD_READ)
    for _ in range(50000):
        st = bar.rd(FUSE_CTRL)
        if (st & STATE_MASK) == STATE_IDLE:
            return bar.rd(FUSE_RDATA)
    raise RuntimeError(f"fuse read timeout row=0x{row:X} ctrl=0x{st:08X}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("bdf", nargs="?", default=None,
                    help="PCI BDF (default: auto-find GA102)")
    ap.add_argument("-o", "--output", default=None, help="output JSON path")
    ap.add_argument("--force", action="store_true",
                    help="skip the GA102 family check and also auto-find "
                         "NVIDIA devices that do not report display class")
    ap.add_argument("--readonly", action="store_true",
                    help="read shadows only; skip fuse rows (works on "
                         "containers with read-only sysfs)")
    args = ap.parse_args()

    if args.bdf:
        sysdir = f"/sys/bus/pci/devices/{args.bdf}"
        if not os.path.isdir(sysdir):
            sys.exit(f"no such device: {args.bdf}")
        probe = probe_card(args.bdf, sysdir)
        boot0 = probe[0] if probe else None
    else:
        args.bdf, sysdir, boot0 = find_target(args.force)
        if not args.bdf:
            sys.exit("no GA102 found (BAR0 may be unreadable; run "
                     "ga102_classify.py --bdf <bdf> first); pass a BDF "
                     "explicitly or use --force")

    vendor = open(os.path.join(sysdir, "vendor")).read().strip()
    device = open(os.path.join(sysdir, "device")).read().strip()

    if boot0 is None:
        sys.exit("cannot read BAR0 (PMC_BOOT_0); run with sudo, "
                 "or pass the correct BDF")
    if boot0 == 0xFFFFFFFF:
        sys.exit(f"{args.bdf}: BAR0 reads all-ones (memory decode off or link "
                 f"down); run `ga102_classify.py --bdf {args.bdf}` first to "
                 "restore BAR0/COMMAND.MEM, then retry")
    arch = (boot0 >> 24) & 0xFF
    print(f"# target {args.bdf} {vendor}:{device} PMC_BOOT_0=0x{boot0:08X}")
    if vendor != "0x10de":
        sys.exit("refusing: not an NVIDIA device")
    if not args.force and arch != GA102_ARCH:
        sys.exit(f"refusing: PMC_BOOT_0 arch 0x{arch:02X} is not GA102 "
                 f"(0x{GA102_ARCH:02X}); use --force to override")

    try:
        bar = Bar0(os.path.join(sysdir, "resource0"), readonly=args.readonly)
    except (PermissionError, OSError) as exc:
        if isinstance(exc, PermissionError) or exc.errno in (30, 13):
            sys.exit("cannot open resource0 read-write "
                     f"({exc}); run with sudo, or use --readonly")
        raise
    before = {"fusectrl": bar.rd(FUSE_CTRL), "fuseaddr": bar.rd(FUSE_ADDR),
              "debugctrl": bar.rd(DEBUG_CTRL)}
    if before["debugctrl"] & 0x2:
        bar.close()
        sys.exit("DEBUGCTRL.RWL is set (RIR domain); refusing")

    named = {label: bar.rd(off) for label, off in NAMED.items()}
    gpc, tpc_pg = topology(named)
    if (gpc, tpc_pg) != (GA102_GPCS, GA102_TPC_PER_GPC):
        bar.close()
        sys.exit(f"refusing: die topology {gpc} GPC x {tpc_pg} TPC is not GA102 "
                 f"({GA102_GPCS} GPC x {GA102_TPC_PER_GPC} TPC); this tool only "
                 f"decodes the GA102 fuse layout")
    # full fuse register window: every non-zero dword in 0x00820000-0x00825FFF
    # (plain BAR0 reads, no commands); this is what the 3-SKU differential
    # solver needs, the short NAMED list alone leaves most FF 1-bit fuses
    # without reference values
    regs = {}
    for off in range(FUSE_WINDOW[0], FUSE_WINDOW[1] + 1, 4):
        try:
            val = bar.rd(off)
        except Exception:
            break
        if val:
            regs[f"0x{off:08X}"] = val


    rows, error = {}, None
    t0 = time.time()
    if not args.readonly:
        try:
            for row in range(N_ROWS):
                rows[row] = fuse_read(bar, row)
        except BaseException as exc:
            error = f"{type(exc).__name__}: {exc}"
    dt = time.time() - t0

    stability = {}
    if not args.readonly:
        for row in STABILITY_ROWS:
            try:
                v1 = fuse_read(bar, row)
                v2 = fuse_read(bar, row)
                stability[row] = {"v1": v1, "v2": v2, "stable": v1 == v2}
            except Exception as exc:
                stability[row] = {"error": str(exc)}
        bar.wr(FUSE_ADDR, before["fuseaddr"])
        bar.wr(FUSE_CTRL, before["fusectrl"])
    after = {"fusectrl": bar.rd(FUSE_CTRL), "fuseaddr": bar.rd(FUSE_ADDR),
             "debugctrl": bar.rd(DEBUG_CTRL)}
    bar.close()

    out = args.output or (f"ga102_{'shadows' if args.readonly else 'rows'}_"
                          f"{device[2:]}_{args.bdf.replace(':', '')}.json")
    mode = ("read-only shadow snapshot (no fuse rows)" if args.readonly else
            "CMD_READ only; writes limited to FUSEADDR and "
            "FUSECTRL CMD_READ/0")
    payload = {
        "metadata": {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "bdf": args.bdf, "vendor": vendor, "device": device,
            "pmc_boot_0": boot0, "rows": N_ROWS,
            "read_seconds": round(dt, 2),
            "readonly": args.readonly,
            "mode": mode,
            "identity": gpu_identity(args.bdf),
            "fingerprint": card_fingerprint(sysdir, rows, named, error,
                                            enable_rom=not args.readonly),
            "rom_sha256_note": ("not computed: --readonly never writes sysfs "
                                "rom" if args.readonly else None),
        },
        "before": before, "after": after,
        "restore_ok": (None if args.readonly else restored(before, after)),
        "error": error,
        "named": named,
        "regs": regs,
        "rows": {str(k): v for k, v in rows.items()},
        "stability": {str(k): v for k, v in stability.items()},
    }
    with open(out, "w") as f:
        json.dump(payload, f, indent=1)
    os.chmod(out, 0o644)

    nz = [r for r, v in rows.items() if v not in (0, 0xFFFFFFFF)]
    ff_rows = [r for r, v in rows.items() if v == 0xFFFFFFFF]
    zero_rows = [r for r, v in rows.items() if v == 0]
    if args.readonly:
        print(f"readonly: shadows only, {len(named)} named registers")
    else:
        print(f"rows={len(rows)} nonzero={len(nz)} zero={len(zero_rows)} "
              f"all-ones={len(ff_rows)} ({dt:.1f}s) "
              f"restore_ok={payload['restore_ok']}")
    print(f"fuse-window registers: {len(regs)} non-zero of "
          f"{(FUSE_WINDOW[1] - FUSE_WINDOW[0]) // 4 + 1}")
    fp = payload["metadata"]["fingerprint"]
    print(f"card fingerprint: pdi={fp.get('pdi')} "
          f"rows_sha256={fp.get('rows_sha256')} "
          f"rom_sha256={fp.get('rom_sha256')}")
    if error:
        print(f"ERROR: {error}")

    def runs(idx):
        out_r = []
        for r in idx:
            if out_r and r == out_r[-1][1] + 1:
                out_r[-1][1] = r
            else:
                out_r.append([r, r])
        return " ".join(f"{a:#05x}-{b:#05x}" for a, b in out_r)

    if not args.readonly:
        print(f"nonzero runs: {runs(sorted(nz))}")
    tpc_dis = " ".join(f"{named['TPC_GPC%d_DISABLE' % i]:#x}" for i in range(7))
    print(f"key masks: GPC={named['GPC_DISABLE']:#x} "
          f"TPC0..6={tpc_dis} "
          f"PES={named['PES_DISABLE']:#x} FBP={named['FBP_DISABLE']:#x} "
          f"ROP={named['ROP_DISABLE']:#x}")
    gpc = named["PTOP_NUM_GPCS"] & 0x1F
    tpc_pg = named["PTOP_TPC_PER_GPC"] & 0x1F
    gpc_dis = named["GPC_DISABLE"]
    sm = 0
    for i in range(gpc):
        if gpc_dis >> i & 1:
            continue
        t = named.get(f"TPC_GPC{i}_DISABLE", 0)
        sm += (tpc_pg - bin(t & ((1 << tpc_pg) - 1)).count("1")) * 2
    print(f"topology: {gpc} GPC x {tpc_pg} TPC -> enabled SM ~= {sm}")
    print(f"saved -> {out}")


if __name__ == "__main__":
    sys.exit(main())