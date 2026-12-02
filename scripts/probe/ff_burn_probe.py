#!/usr/bin/env python3
"""One-shot FF writability probe on CMP 90HX.

Single-row FF write probe.  The row and word are REQUIRED arguments: this
script never guesses a payload.  A record whose data field is 0 burns nothing
(the hardware only programs bits that go 0->1), so data==0 is rejected here
instead of producing a false "write rejected" verdict.

Decodes the word with the GA10x layout, prints (chain, block, data) and the
global bit indices, and requires the target row to read 0 before writing.
Writes only FUSEADDR, FUSEWDATA (that exact word), FUSECTRL (0/1/2).
No DEBUGCTRL writes, no retry, no other rows.  Afterwards FUSECTRL/FUSEADDR
are put back: FUSECTRL only when the controller is IDLE and the register
differs from its saved value.  restore_ok requires all three saved registers
(FUSECTRL/FUSEADDR/DEBUGCTRL) to read back unchanged; a failure during restore
goes to restore_error and never replaces the probe verdict.

Run: sudo python3 ff_burn_probe.py --row 0x14D --word 0x060001C1
     (word from docs/90hx-ga102-fuse-rescan.md section 5)
"""
import argparse
import json
import mmap
import os
import struct
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DEFAULT_OUTPUT = os.path.join(ROOT, "artifacts/90hx/ff_burn_probe_result.json")

BDF = "0000:01:00.0"
SYS = f"/sys/bus/pci/devices/{BDF}"
RESOURCE = f"{SYS}/resource0"

FUSE_CTRL = 0x820000
FUSE_ADDR = 0x820004
FUSE_RDATA = 0x820008
FUSE_WDATA = 0x82000C
DEBUG_CTRL = 0x820060
CMD_IDLE = 0
CMD_READ = 1
CMD_WRITE = 2
STATE_MASK = 0x001F0000
STATE_IDLE = 4 << 16

# ROW / WORD come from the command line; see _parse_args() at the bottom.


def decode_word(w: int) -> dict:
    """GA10x FF record decode (see ga10xffencoder.h)."""
    chain = (((w >> 30) & 3) << 5) | (w & 0x1F)
    is_iff = (w >> 5) & 1
    block = (w >> 6) & 0x1FFF
    data = (w >> 19) & 0x7FF
    return {"chain": chain, "type": "IFF" if is_iff else "FF",
            "block": block, "data": data,
            "global_bits": [block * 11 + i for i in range(11) if (data >> i) & 1]}


def _parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--row", required=True, type=lambda s: int(s, 0),
                    help="target spare row, e.g. 0x14D")
    ap.add_argument("--word", required=True, type=lambda s: int(s, 0),
                    help="FF record word, e.g. 0x060001C1")
    ap.add_argument("--bdf", default="0000:01:00.0")
    ap.add_argument("--allow-zero-data", action="store_true",
                    help="permit a record whose data field is 0 (whole-block clear). "
                         "Such a row reads back 0 either way, so the write cannot be "
                         "confirmed by row readback -- verify the effect from the "
                         "shadows after a cold boot.")
    ap.add_argument("-o", "--output", default=DEFAULT_OUTPUT)
    return ap.parse_args(argv)

SHADOWS = {
    "GPC_DISABLE": 0x820350,
    "GPC_DEFECTIVE": 0x8205C4,
    "TPC_GPC0_DISABLE": 0x820760,
    "TPC_GPC1_DISABLE": 0x820764,
    "TPC_GPC2_DISABLE": 0x820768,
    "TPC_GPC3_DISABLE": 0x82076C,
    "TPC_GPC4_DISABLE": 0x820770,
    "TPC_GPC5_DISABLE": 0x820774,
    "TPC_GPC6_DISABLE": 0x820778,
    "PES_DISABLE": 0x820690,
    "PES_DEFECTIVE": 0x820698,
    "FBP_DISABLE": 0x820364,
    "FBIO_DISABLE": 0x82036C,
    "ROP_L2_DISABLE": 0x8202C4,
    "NVENC_DISABLE": 0x820414,
    "NVDEC_DISABLE": 0x820378,
    "NVJPG_DISABLE": 0x820370,
    "OFA_DISABLE": 0x8202D8,
    "DISPLAY_DISABLE": 0x82037C,
    "DISPLAY_DEFECTIVE": 0x8205D8,
    "NVLINK_DISABLE": 0x820684,
    "ECC_EN": 0x820228,
    "SS_FFMA": 0x82059C,
    "SS_FMLA32": 0x8207D8,
    "SS_IMLA4": 0x8207EC,
    "EN_SW_OVERRIDE": 0x820040,
    "DIS_SW_OVR": 0x820084,
    "FUSE_EN_PROGRAM": 0x820078,
}


class Bar0:
    def __init__(self):
        self.fd = os.open(RESOURCE, os.O_RDWR | os.O_SYNC)
        self.mm = mmap.mmap(
            self.fd, 0x1000000, mmap.MAP_SHARED,
            mmap.PROT_READ | mmap.PROT_WRITE, offset=0,
        )

    def rd(self, off):
        return struct.unpack_from("<I", self.mm, off)[0]

    def wr(self, off, val):
        if off not in (FUSE_ADDR, FUSE_CTRL, FUSE_WDATA):
            raise RuntimeError(f"refusing BAR0 write 0x{off:06X}")
        if off == FUSE_CTRL and (val & 0x3) not in (CMD_IDLE, CMD_READ, CMD_WRITE):
            raise RuntimeError(f"refusing FUSECTRL command 0x{val & 0x3:X}")
        if off == FUSE_WDATA and val != WORD:
            raise RuntimeError(f"refusing FUSEWDATA 0x{val:08X}")
        struct.pack_into("<I", self.mm, off, val & 0xFFFFFFFF)

    def close(self):
        self.mm.close()
        os.close(self.fd)


def poll_idle(bar, timeout_ms=5000):
    for _ in range(timeout_ms):
        if (bar.rd(FUSE_CTRL) & STATE_MASK) == STATE_IDLE:
            return True
        time.sleep(0.001)
    return False


def read_row(bar, row):
    bar.wr(FUSE_CTRL, CMD_IDLE)
    bar.wr(FUSE_ADDR, row)
    bar.wr(FUSE_CTRL, CMD_READ)
    if not poll_idle(bar, 2000):
        raise RuntimeError(f"CMD_READ row 0x{row:X} timeout")
    val = bar.rd(FUSE_RDATA)
    bar.wr(FUSE_CTRL, CMD_IDLE)
    return val


SNAPSHOT_REGS = (("fusectrl", FUSE_CTRL), ("fuseaddr", FUSE_ADDR),
                 ("debugctrl", DEBUG_CTRL))


def hex_or_none(value):
    """Format a register read that may have failed as 'None'."""
    return "None" if value is None else f"0x{value:08X}"


def fusectrl_restore_value(now, before):
    """FUSECTRL value to write back, or None when it must be left alone.

    FUSECTRL is not written while the controller is busy, and a register that
    already matches its saved value is left alone.
    """
    if (now & STATE_MASK) != STATE_IDLE:
        return None
    return None if now == before else before


def restore_matches(before, after):
    """True only when all three saved registers read back unchanged."""
    return all(after.get(k) is not None and after.get(k) == v
               for k, v in before.items())


def restore_fuse_regs(bar, before):
    """Put FUSECTRL/FUSEADDR back and snapshot the three registers.

    Returns (snapshot, error); a failure here is reported separately and never
    replaces the probe verdict.  DEBUGCTRL is never written.
    """
    error = None
    try:
        target = fusectrl_restore_value(bar.rd(FUSE_CTRL), before["fusectrl"])
        if target is not None:
            bar.wr(FUSE_CTRL, target)
        bar.wr(FUSE_ADDR, before["fuseaddr"])
    except BaseException as exc:
        error = f"{type(exc).__name__}: {exc}"
    snap = {}
    for name, off in SNAPSHOT_REGS:
        try:
            snap[name] = bar.rd(off)
        except BaseException as exc:
            snap[name] = None
            if error is None:
                error = f"{type(exc).__name__}: {exc}"
    return snap, error


def main():
    args = _parse_args()
    global ROW, WORD, BDF, SYS, RESOURCE
    ROW, WORD, BDF = args.row, args.word, args.bdf
    SYS = f"/sys/bus/pci/devices/{BDF}"
    RESOURCE = f"{SYS}/resource0"
    dec = decode_word(WORD)
    print(f"target row 0x{ROW:X}  word 0x{WORD:08X}  -> chain {dec['chain']} "
          f"block 0x{dec['block']:03X} data 0x{dec['data']:03X} "
          f"bits {dec['global_bits']}")
    if dec["type"] == "IFF":
        raise SystemExit("refusing: word has type=IFF; this probe writes FF rows only")
    if dec["data"] == 0 and not args.allow_zero_data:
        raise SystemExit("refusing: data field is 0. On a blank row nothing is "
                         "burned, and the row reads back 0 either way, so the "
                         "readback would be a false negative. Pass "
                         "--allow-zero-data only for an intentional whole-block "
                         "clear, and confirm it from the shadows after a cold boot.")
    if dec["data"] == 0:
        print("WARNING: data==0 -> this row cannot be confirmed by row readback; "
              "it only takes effect as last-writer-wins on the block image.")
    vendor = open(f"{SYS}/vendor").read().strip()
    device = open(f"{SYS}/device").read().strip()
    print(f"# {BDF} {vendor}:{device}")
    if vendor != "0x10de" or device != "0x220d":
        sys.exit("refusing: not 10de:220d")

    bar = Bar0()
    before_ctrl = bar.rd(FUSE_CTRL)
    before_addr = bar.rd(FUSE_ADDR)
    before_debug = bar.rd(DEBUG_CTRL)
    print(f"[before] FUSECTRL=0x{before_ctrl:08X} FUSEADDR=0x{before_addr:08X} DEBUGCTRL=0x{before_debug:08X}")

    result = {
        "metadata": {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "bdf": BDF,
            "row": ROW,
            "word": WORD,
        },
        "before": {"fusectrl": before_ctrl, "fuseaddr": before_addr, "debugctrl": before_debug},
        "abort": None,
        "restore_error": None,
        "readback": None,
        "region_changes": None,
        "shadow_changes": None,
    }

    try:
        # --- preconditions ---
        if (before_ctrl & STATE_MASK) != STATE_IDLE:
            result["abort"] = f"FUSECTRL not idle: 0x{before_ctrl:08X}"
            return
        if before_debug & 0x2:
            result["abort"] = f"DEBUGCTRL.RWL set: 0x{before_debug:08X}"
            return

        print("[pre] dumping 0x0ED-0x205 and shadows")
        region_before = {r: read_row(bar, r) for r in range(0x0ED, 0x206)}
        shadows_before = {n: bar.rd(o) for n, o in SHADOWS.items()}
        print(f"  row 0x{ROW:03X} = 0x{region_before[ROW]:08X}")
        print(f"  0x14C = 0x{region_before[0x14C]:08X}")
        if region_before[ROW] != 0:
            result["abort"] = f"row 0x{ROW:X} is not blank: 0x{region_before[ROW]:08X}"
            return
        for r in (ROW - 1, ROW + 1):
            if r in region_before:
                print(f"  0x{r:03X} = 0x{region_before[r]:08X}")

        # --- one CMD_WRITE ---
        print(f"\n*** BURN row 0x{ROW:X} <- FUSEWDATA 0x{WORD:08X} "
              f"(chain {dec['chain']} block 0x{dec['block']:03X} data 0x{dec['data']:03X}) ***")
        bar.wr(FUSE_CTRL, CMD_IDLE)
        bar.wr(FUSE_ADDR, ROW)
        bar.wr(FUSE_WDATA, WORD)
        bar.wr(FUSE_CTRL, CMD_WRITE)
        done = poll_idle(bar, 5000)
        bar.wr(FUSE_CTRL, CMD_IDLE)
        print(f"[write] poll_idle={done} FUSECTRL=0x{bar.rd(FUSE_CTRL):08X}")
        if not done:
            result["abort"] = "CMD_WRITE did not return idle; NO RETRY"
            return

        # --- readback ---
        rb = read_row(bar, ROW)
        result["readback"] = rb
        print(f"[readback] row 0x{ROW:X} = 0x{rb:08X}")
        if rb == 0:
            print("VERDICT: write did not take (gate/PLM rejected or no bits blown); row remains blank")
        elif rb == WORD:
            print("VERDICT: FF spare row is writable; single-bit probe landed")
        else:
            print("VERDICT: UNEXPECTED partial/other value; STOP and investigate")

        # --- region / shadow post-check ---
        print("\n[post] re-reading 0x0ED-0x205 and shadows")
        region_after = {r: read_row(bar, r) for r in range(0x0ED, 0x206)}
        shadows_after = {n: bar.rd(o) for n, o in SHADOWS.items()}
        changes = {f"0x{r:03X}": [f"0x{region_before[r]:08X}", f"0x{region_after[r]:08X}"]
                   for r in region_before if region_before[r] != region_after[r]}
        schanges = {n: [f"0x{shadows_before[n]:08X}", f"0x{shadows_after[n]:08X}"]
                    for n in shadows_before if shadows_before[n] != shadows_after[n]}
        result["region_changes"] = changes
        result["shadow_changes"] = schanges
        print("region changes:", changes if changes else "none")
        print("shadow changes:", schanges if schanges else "none")
    except BaseException as exc:
        result["abort"] = f"{type(exc).__name__}: {exc}"
        print(f"ABORT: {result['abort']}")
    finally:
        saved = {"fusectrl": before_ctrl, "fuseaddr": before_addr,
                 "debugctrl": before_debug}
        after, restore_error = restore_fuse_regs(bar, saved)
        result["restore_error"] = restore_error
        result["after"] = {
            "fusectrl": after["fusectrl"], "fuseaddr": after["fuseaddr"],
            "debugctrl": after["debugctrl"],
            "restore_ok": restore_matches(saved, after),
        }
        print(f"[after] FUSECTRL={hex_or_none(after['fusectrl'])} FUSEADDR={hex_or_none(after['fuseaddr'])} DEBUGCTRL={hex_or_none(after['debugctrl'])}")
        print(f"restore_ok={result['after']['restore_ok']} restore_error={restore_error}")
        bar.close()
        out = args.output
        with open(out, "w") as f:
            json.dump(result, f, indent=1)
        print(f"saved -> {out}")


if __name__ == "__main__":
    main()