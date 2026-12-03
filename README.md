# 90hx-msvdd-fb — CMP 90HX (GA102) MSVDD FB-injection unlock research

**Not yet repeated on this card.** No fuse bit has been burned and the card is
stock; the third-party report says the MSVDD dip opens the window, and this branch
carries everything needed to repeat it.

Branch `fb-msvdd` carries the MSVDD FB-injection plan only. The PWMVID-on-MSVDD
plan (probe on the VRM VID input, R568 removed) is on `pwmvid-msvdd`; the earlier
NVVDD work is on `main`.

Target: Manli CMP 90HX (`10de:220d`, GA102, 50 SM), stock — R972 and R568 are
fitted and nothing is soldered on the NVVDD side. Goal: open the fuse goldilocks
window (`DSOV=0`) with a ~100 us MSVDD dip around the `PEX_RST` release, then burn
the FF records that enable TPC/PES/ROP lanes and change `PCIE_DEVIDA/B`
(`docs/90hx-ga102-fuse-rescan.md` §5).

## Contents

```
firmware/90hx/            Pico 2 MSVDD FB injector (board.h / pwmvid.c / CMakeLists.txt)
scripts/glitch/pico_vid.py       serial client: status adc hold release pulse
                                 fb-inject rst-inj rst-test trace bootsel
scripts/glitch/fb_sweep.py       per-shot sweep: preflight, guards, classify, log
scripts/glitch/ga102_classify.py four hard gates + burn-ready (read-only)
scripts/glitch/dl_probe.py       root-port DLActive observation (hold verification)
scripts/scan/ga102_row_dump.py   read-only fuse dump (768 rows + 72 shadows)
scripts/scan/ga102_capability.py defective / disabled / fuse-max report
scripts/fuse/ga102_fuse_map.py   parse dev_fuse.h (offline)
scripts/probe/ff_burn_probe.py   the only script that writes fuses
artifacts/90hx/rescan_90hx.json  stock dump of this card
artifacts/ga102_ref/             reference GA102 dumps behind the bit map
artifacts/maps/                  dev_fuse.h parse output
docs/90hx-msvdd-fb-injector.md   wiring, BOM, build/flash, gates, procedure
docs/90hx-glitch-points.md       tap points and the missing-photo list
docs/90hx-ga102-fuse-rescan.md   gate values, FF bit map, burn plan
vendor/hwref/ampere/ga102/       NVIDIA dev_fuse.h (registers, OTP aliases)
```

## Usage

```sh
# build and flash (BOOTSEL: hold the button, plug USB, copy the UF2)
PICO_SDK_PATH=/path/to/pico-sdk cmake -S firmware/90hx -B build -G Ninja
ninja -C build                       # build/pwmvid.uf2
python3 scripts/glitch/pico_vid.py bootsel   # or the BOOTSEL button

# one injection: 1 ms into FB, then release PEX_RST and keep injecting 200 us
sudo python3 scripts/glitch/pico_vid.py hold
sudo python3 scripts/glitch/pico_vid.py fb-inject --pre-us 1000 --post-us 200
sudo python3 scripts/glitch/pico_vid.py trace --out trace.json
sudo python3 scripts/glitch/pico_vid.py release

# depth / fall-time measurement (post_us = 0, card stays held)
sudo python3 scripts/glitch/fb_sweep.py --plan static --pre 1000,3000,10000

# window sweep; pre/post from the measured fall time
sudo python3 scripts/glitch/fb_sweep.py --plan sweep --pre 1000,2000,5000 --post 100,500,1000

# window / burn readiness
python3 scripts/glitch/ga102_classify.py --bdf <bdf> --burn-ready --compact

# offline tests
python3 -m unittest discover -s scripts/glitch/tests -v
```

## Hazard warning

`scripts/probe/ff_burn_probe.py` is the **only script that writes fuses**; it
requires an explicit `--row/--word` (no payload guessing) and refuses data==0
words unless `--allow-zero-data` is passed. `PLM` (including `PLM_FUSEWDATA`
0x8200F4) is RW1C: writing 1 clears the enable bit, writing the original value
back has no effect, and only `PEX_RST`/cold boot restores it; no flow writes PLM.
All other scripts are read-only.

## Status

Ready: firmware (both Pico board types build warning-free), host tools, the
offline test suite, and the plan documents. The 90HX fuse bit map and the burn
plan are unchanged (`docs/ga102_ff_field_map.json`,
`docs/90hx-ga102-fuse-rescan.md`).

Not done: the window has not been hit; MSVDD's stock and held voltage, the FB
fall time, the U503 PGOOD threshold and the Manli tap positions are unmeasured
(§12 of the injector document). The bench photos listed in
`docs/90hx-glitch-points.md` are still missing.

## License

The code and documentation authored in this repository are released under the MIT
License; see `LICENSE`.

Exceptions, not covered by the MIT License:

- `vendor/hwref/ampere/ga102/dev_fuse.h` is a copyrighted header file from NVIDIA.
- The MSI boardview files under `docs/` (`.cad` / `.pdf`) and their screenshots are
  material from Micro-Star International.