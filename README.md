# 90hx-msvdd-glitch — CMP 90HX (GA102) MSVDD voltage-glitch unlock research

**Not yet repeated on this card.** No fuse bit has been burned; the third-party
report says an MSVDD dip around the `PEX_RST` release opens the fuse goldilocks
window (`DSOV=0`, `CRC_STATUS.H0=5`), and this branch carries everything needed
to repeat it.

Branch `msvdd-pwmvid-v2` carries the unified MSVDD PWMVID plan; the earlier NVVDD
work is on `main`.

Target: Manli CMP 90HX (`10de:220d`, GA102, 50 SM), starting stock: `R972`
(NVVDD) and `R568` (MSVDD PWMVID) fitted, nothing soldered on the card. The
Pico 2 drives the MSVDD controller's VID input for about 100 us of 0.2-0.3 V
around the reset release; NVVDD is not touched. One firmware serves both
reference networks: `REF_NET=stock` (`R570` fitted) and `REF_NET=direct`
(`R570` bridged). Fuse side: `docs/90hx-ga102-fuse-rescan.md`.

## Contents

```
firmware/90hx/            Pico 2 MSVDD PWMVID injector (pwmvid.c / board.h / CMakeLists.txt)
scripts/glitch/pico_vid.py       serial client: status adc set servo hold release pulse
                                 persist prepare erase-stock glitch transfer rst-test trace
                                 bootsel record-v0 calibrate
scripts/glitch/campaign.py       dip grid: dry-run by default, --execute for hardware
scripts/glitch/ga102_classify.py four gates + FUSECTRL state + burn-ready (read-only)
scripts/glitch/dl_probe.py       root-port DLActive observation (hold / one step list)
scripts/glitch/tests/            offline suite (protocol, campaign, firmware contract)
scripts/scan/ga102_row_dump.py   read-only fuse dump (768 rows + 72 shadows)
scripts/scan/ga102_capability.py defective / disabled / fuse-max report
scripts/fuse/ga102_fuse_map.py   parse dev_fuse.h (offline)
scripts/probe/ff_burn_probe.py   the only script that writes fuses
artifacts/90hx/rescan_90hx.json  stock dump of this card
artifacts/ga102_ref/             reference GA102 dumps behind the bit map
docs/90hx-msvdd-glitch.md        premises, wiring, model, firmware, calibration, window shots
docs/90hx-msvdd-glitch-points.md tap points (photos of this card)
docs/90hx-ga102-fuse-rescan.md   gate values, FF bit map, burn plan
docs/ga102_ff_field_map.json     the bit map itself
vendor/hwref/ampere/ga102/       NVIDIA dev_fuse.h (registers, OTP aliases)
```

## Usage

```sh
# build and flash (BOOTSEL: hold the button, plug USB, copy the UF2)
PICO_SDK_PATH=/path/to/pico-sdk cmake -S firmware/90hx -B build -G Ninja -DREF_NET=stock
ninja -C build                       # build/pwmvid.uf2
cmake -S firmware/90hx -B build-direct -G Ninja -DPICO_SDK_PATH=/path/to/pico-sdk -DREF_NET=direct
ninja -C build-direct                # after R570 is bridged
python3 scripts/glitch/pico_vid.py bootsel   # or the BOOTSEL button
# add -DPICO_BOARD=pico2 for an RP2350A board

# stock MSVDD: R568 fitted, wire 1 not connected
sudo python3 scripts/glitch/pico_vid.py erase-stock
sudo python3 scripts/glitch/pico_vid.py release
sudo python3 scripts/glitch/pico_vid.py record-v0 --out artifacts/90hx/msvdd_v0.json

# after R568 removal and wire 1: measure the transfer (reset must be held), then servo and persist
sudo python3 scripts/glitch/pico_vid.py prepare
sudo python3 scripts/glitch/pico_vid.py transfer --ccrs 60,80,100,120 --hold 1.0
sudo python3 scripts/glitch/pico_vid.py calibrate --v0 <counts> --persist --refine

# held-reset waveform: reset low, rail at the stock level, one step, read the trace
sudo python3 scripts/glitch/pico_vid.py prepare
sudo python3 scripts/glitch/pico_vid.py set <stock_ccr>
sudo python3 scripts/glitch/pico_vid.py glitch --steps 0:2 --post 300
sudo python3 scripts/glitch/pico_vid.py trace --summary

# one live shot with the ADC trace; t=0 is the PEX_RST release
sudo python3 scripts/glitch/pico_vid.py glitch --steps -60:2 --post 200
sudo python3 scripts/glitch/pico_vid.py trace --out trace.json

# window sweep (dry run first; --execute arms it) and verdict
python3 scripts/glitch/campaign.py --dips 2 --starts -120,-100,-80,-60,-40,-20,0 \
  --holds 150,200,300 --stock-ccr <ccr>
sudo python3 scripts/glitch/campaign.py --bdf <bdf> --execute --dips 2 \
  --starts -120,-100,-80,-60,-40,-20,0 --holds 150,200,300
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
No other script writes registers or fuses: `pico_vid.py` and `campaign.py` drive
`PEX_RST` and the MSVDD VID, and `ga102_classify.py` only rewrites BAR0/MEM
decode when config space reads all-ones.

`R568` must be removed before wire ① is connected: do not drive the VID node in
parallel with the GPU. `GP22` drives `PEX_RST*` low or high-Z only, never high.
The Pico must be powered and outputting its duty before the card's VRM enables
(high-Z is 0 % duty); never reflash, reset or unplug the Pico while the card is
powered. In the direct network `REFIN` at 0 V is below the 0.1 V disable.

## Status

Ready: firmware (four builds: stock/direct x RP2350B/pico2, warning-free), host
tools, the offline test suite, and the documents. Bit map:
`docs/ga102_ff_field_map.json`; burn plan: `docs/90hx-ga102-fuse-rescan.md`.

Not done: the window has not been hit, and MSVDD's stock value and fall time
are unmeasured. The tap-point photo (`img/11_r568_r570_area_photo.jpg`) is of
the stock card, before any wire.

## License

The code and documentation authored in this repository are released under the MIT
License; see `LICENSE`.

Exceptions, not covered by the MIT License:

- `vendor/hwref/ampere/ga102/dev_fuse.h` is a copyrighted header file from NVIDIA.
- The MSI boardview files under `docs/` (`.cad` / `.pdf`) are material from
  Micro-Star International.