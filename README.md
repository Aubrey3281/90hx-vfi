# 90hx-msvdd-pwmvid — CMP 90HX (GA102) MSVDD PWMVID-injection unlock research

**Not yet repeated on this card.** No fuse bit has been burned and the card is
stock; the third-party report says the MSVDD dip opens the window, and this branch
carries everything needed to repeat it.

Branch `pwmvid-msvdd` carries the MSVDD PWMVID plan only: the Pico drives the
MSVDD controller's VID input, `R568` is removed, the GPU keeps NVVDD. The MSVDD
FB-injection plan is on `fb-msvdd`; the earlier NVVDD work is on `main`.

Target: Manli CMP 90HX (`10de:220d`, GA102, 50 SM), stock — R972 and R568 are
fitted and nothing is soldered on the card. Goal: open the fuse goldilocks
window (`DSOV=0`) with an MSVDD dip around the `PEX_RST` release, then burn the
FF records that enable TPC/PES/ROP lanes (`docs/90hx-ga102-fuse-rescan.md` §5).
`PCIE_DEVIDA/B` (the 3080 ID) is located in the bit map (§4.1); no burn word for
it is derived yet.

## Contents

```
firmware/90hx/            Pico 2 MSVDD PWMVID injector (board.h / pwmvid.c / CMakeLists.txt)
scripts/glitch/pico_vid.py       serial client: status adc set servo hold release pulse
                                 persist prepare erase-stock glitch rst-test trace bootsel
                                 record-v0 calibrate
scripts/glitch/campaign.py       dip grid: dry-run by default, --execute for hardware
scripts/glitch/ga102_classify.py four gates + FUSECTRL state + burn-ready (read-only)
scripts/glitch/dl_probe.py       root-port DLActive observation (hold verification)
scripts/scan/ga102_row_dump.py   read-only fuse dump (768 rows + 72 shadows)
scripts/scan/ga102_capability.py defective / disabled / fuse-max report
scripts/fuse/ga102_fuse_map.py   parse dev_fuse.h (offline)
scripts/probe/ff_burn_probe.py   the only script that writes fuses
artifacts/90hx/rescan_90hx.json  stock dump of this card
artifacts/ga102_ref/             reference GA102 dumps behind the bit map
artifacts/maps/                  dev_fuse.h parse output
docs/90hx-msvdd-pwmvid-injector.md  wiring, BOM, build/flash, calibration, sweep
docs/90hx-glitch-points.md       tap points (photos of this card)
docs/90hx-ga102-fuse-rescan.md   gate values, FF bit map, burn plan
vendor/hwref/ampere/ga102/       NVIDIA dev_fuse.h (registers, OTP aliases)
```

## Usage

```sh
# build and flash (BOOTSEL: hold the button, plug USB, copy the UF2)
PICO_SDK_PATH=/path/to/pico-sdk cmake -S firmware/90hx -B build -G Ninja
ninja -C build                       # build/pwmvid.uf2
python3 scripts/glitch/pico_vid.py bootsel   # or the BOOTSEL button

# stock MSVDD (R568 fitted, wire 1 not connected): erase slot, release, record
sudo python3 scripts/glitch/pico_vid.py erase-stock
sudo python3 scripts/glitch/pico_vid.py release
sudo python3 scripts/glitch/pico_vid.py record-v0 --out artifacts/90hx/msvdd_v0.json

# after R568 removal and wire 1: servo MSVDD to V0, persist, cold reboot
sudo python3 scripts/glitch/pico_vid.py calibrate --v0 <counts> --persist --refine

# one dip with the ADC trace; t=0 is the PEX_RST release
sudo python3 scripts/glitch/pico_vid.py glitch --dip 6 --pw 100 --gap 50 --pulses 1 --delay 60 --post 200
sudo python3 scripts/glitch/pico_vid.py trace --out trace.json

# window sweep (dry run first; --execute arms it) and verdict
python3 scripts/glitch/campaign.py --stock-ccr <ccr> --deltas <ccr-2>,<ccr-4>,<ccr-6>
sudo python3 scripts/glitch/campaign.py --bdf <bdf> --execute --stock-ccr <ccr> --deltas <ccr-2>,<ccr-4>,<ccr-6>
python3 scripts/glitch/ga102_classify.py --bdf <bdf> --burn-ready --compact   # needs sudo for BAR0

# offline tests
python3 -m unittest discover -s scripts/glitch/tests -v
```

## Hazard warning

`scripts/probe/ff_burn_probe.py` is the **only script that writes fuses**; it
requires an explicit `--row/--word` (no payload guessing) and refuses data==0
words unless `--allow-zero-data` is passed. `PLM` (including `PLM_FUSEWDATA`
0x8200F4) is RW1C: writing 1 clears the enable bit, writing the original value
back has no effect, and only `PEX_RST`/cold boot restores it; no flow writes PLM.
No other script writes registers or fuses: `pico_vid.py` and `campaign.py` drive
`PEX_RST` and the MSVDD VID, and `ga102_classify.py` only rewrites BAR0/MEM
decode when config space reads all-ones.

`R568` must be removed before wire 1 is connected: do not drive the VID node in
parallel with the GPU. `GP22` drives `PEX_RST*` low or high-Z only, never high.

## Status

Ready: firmware (both Pico board types build warning-free), host tools, the
offline test suite, and the plan documents. Bit map: `docs/ga102_ff_field_map.json`;
burn plan: `docs/90hx-ga102-fuse-rescan.md`.

Not done: the window has not been hit; MSVDD's stock and held voltage, the dip
fall time, the U503 PGOOD threshold and the tap-point continuity are unmeasured
(§12 of the injector document).

## License

The code and documentation authored in this repository are released under the MIT
License; see `LICENSE`.

Exceptions, not covered by the MIT License:

- `vendor/hwref/ampere/ga102/dev_fuse.h` is a copyrighted header file from NVIDIA.
- The MSI boardview files under `docs/` (`.cad` / `.pdf`) are material from
  Micro-Star International.