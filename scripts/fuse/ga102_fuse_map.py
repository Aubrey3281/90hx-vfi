#!/usr/bin/env python3
"""Parse the GA102 dev_fuse.h into reg offset / PLM / row-alias tables.
Offline only, no hardware.

The header is shipped with this repository at
vendor/hwref/ampere/ga102/dev_fuse.h; it is the GA102 fuse register header
from NVIDIA's driver SDK.  Only that file is read.

Output: artifacts/maps/ga102_fuse_map.json
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HEADER_REL = "vendor/hwref/ampere/ga102/dev_fuse.h"
HEADER = os.path.join(ROOT, HEADER_REL)
NV_BASE, NV_END = 0x00820000, 0x00825FFF

re_reg = re.compile(
    r'^#define\s+(NV_FUSE_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]{8})\s+/\*\s*([A-Za-z0-9\-]{4})')
re_plm = re.compile(
    r'^#define\s+(NV_FUSE_[A-Z0-9_]+)__PRIV_LEVEL_MASK\s+(0x[0-9A-Fa-f]{8})')
re_alias = re.compile(
    r'^#define\s+(NV_FUSE_[A-Z0-9_]+)__(PRI|RED)_ALIAS_(\d+)\s+(0x[0-9A-Fa-f]+)')
re_alias_data = re.compile(
    r'^#define\s+(NV_FUSE_[A-Z0-9_]+)__(?:PRI|RED)_ALIAS_\d+_DATA\s+(\d+):(\d+)')


def main():
    regs, plms, aliases = {}, {}, {}
    with open(HEADER, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip()
            m = re_reg.match(line)
            if m:
                name, off, acc = m.group(1), int(m.group(2), 16), m.group(3)
                if not (NV_BASE <= off <= NV_END):
                    continue
                if name not in regs:
                    regs[name] = {"offset": off, "acc": acc}
                continue
            m = re_plm.match(line)
            if m:
                plms.setdefault(m.group(1), int(m.group(2), 16))
                continue
            m = re_alias.match(line)
            if m:
                name, kind = m.group(1), m.group(2)
                aliases.setdefault(name, {})[kind] = int(m.group(4), 16)
                continue
            m = re_alias_data.match(line)
            if m:
                name, hi, lo = m.group(1), int(m.group(2)), int(m.group(3))
                if name in aliases:
                    for k in list(aliases[name]):
                        if not k.endswith("_bits"):
                            aliases[name][k + "_bits"] = [lo, hi]

    for name, plm in plms.items():
        if name in regs:
            regs[name]["plm"] = plm

    out = os.path.join(ROOT, "artifacts/maps/ga102_fuse_map.json")
    with open(out, "w") as f:
        json.dump({"header": HEADER_REL, "regs": regs, "aliases": aliases}, f, indent=1)

    print(f"regs={len(regs)} plms={len(plms)} aliases={len(aliases)}")
    for probe in ["NV_FUSE_FUSECTRL", "NV_FUSE_FUSEADDR", "NV_FUSE_FUSERDATA",
                  "NV_FUSE_FUSEWDATA", "NV_FUSE_EN_SW_OVERRIDE",
                  "NV_FUSE_ENABLE_FUSE_PROGRAM_STATUS",
                  "NV_FUSE_DISABLE_SW_OVERRIDE_STATUS",
                  "NV_FUSE_OPT_SECURED_BURN_FEATURE_ENABLE",
                  "NV_FUSE_OPT_PRIV_SEC_EN",
                  "NV_FUSE_OPT_SECURE_FUSE_WDATA_WR_SECURE",
                  "NV_FUSE_OPT_SECURE_FUSE_CTRL_WR_SECURE",
                  "NV_FUSE_OPT_GPC_DISABLE", "NV_FUSE_OPT_ROP_DISABLE"]:
        print(f"  {probe}: {regs.get(probe)}")
    sec = {n: a for n, a in aliases.items() if a.get("PRI") in (0, 1)}
    print(f"row0/1 security aliases: {len(sec)}")
    for n, a in sorted(sec.items(), key=lambda kv: (kv[1].get("PRI", 99), kv[1].get("PRI_bits", [99])[0])):
        print(f"  {n}: row{a.get('PRI')} bits{a.get('PRI_bits')} (red row{a.get('RED')})")


if __name__ == "__main__":
    sys.exit(main())