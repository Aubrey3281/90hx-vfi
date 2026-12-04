# 90HX MSVDD glitch

Target: Manli CMP 90HX (`10de:220d`), stock card. Pico 2 (RP2350A or RP2350B)
driving the MSVDD controller's PWMVID input. One firmware serves both reference
networks. This document starts at a stock card (`R972` and `R568` fitted, no
wire on the card) and ends at a window shot. The fuse side (gate values, FF bit
map, burn order) is `90hx-ga102-fuse-rescan.md`; the tap points are
`90hx-msvdd-glitch-points.md`.

## 1. Premises

- The report this plan is built on is a third party's and has not been repeated
  on this card: `MSVDD`, not `NVVDD`, has to be pulled to 0.2-0.3 V for about
  100 us around the `PEX_RST` release, which opens the fuse goldilocks window
  (`DSOV=0`, `CRC_STATUS.H0=5`).
- One firmware, two reference networks: `REF_NET=stock` keeps `R570` fitted,
  `REF_NET=direct` has `R570` bridged with solder. The same CCR means a
  different voltage in the two, so a flash slot records which network wrote it
  (§4).
- Board facts below come from the MSI MS-V389 Rev6.2 boardview shipped under
  `docs/`, not from the Manli card. Every position and every fitted/not-fitted
  part must be confirmed on the card (§6).
- Stock MSVDD and the rail's fall time are unmeasured; the depth numbers in §3
  are predictions until `record-v0` and the held-reset trace replace them.
- The GPU's own PWMVID (`R972`, NVVDD) is not touched.

## 2. Wiring

| # | Signal | Pico | Card-side point | Inline |
|---|---|---|---|---|
| ① | MSVDD PWMVID | `GP2` | `R568` pad 2 = `U503` pin 39 (`PS_MSVDD_PWMVID_IN`) | 1 k / 1.2 k divider, 100 Ohm series |
| ② | `PEX_RST*` | `GP22` | slot-side `PEX_RST*` pad | none; low or high-Z only |
| ③ | MSVDD readback | `GP42/ADC2` (RP2350A: `GP26`) | `TP513` (`MSVDD_SENSE_GPU`) | 1 k |
| ④ | ground | `GND` | screw hole / large GND pad | none |

- Schematic: `img/90hx-msvdd-glitch.svg` (below).

![90HX MSVDD PWMVID wiring](img/90hx-msvdd-glitch.svg)

- With ① attached, the VID net sees 1.70 V high and 0.10 V low: the divider
  (1 k / 1.2 k) plus the 100 Ohm series loads against `R557` (10 k to 1V8) and
  `R559` (10 k to GND). The duty is unchanged; only the amplitude shrinks.
- With the Pico high-Z, `R557`/`R559` put about 0.2 V on the net (0.28 V is
  the upper bound when the Pico is unpowered and its pin clamps). That is a
  valid low for `U503` (VIL <= 0.6 V), i.e. 0 % duty, which is why the Pico
  must be powered and driving before the card's VRM enables.
- `R568` pin 1 is the GPU side (`GPIO28_MSVDD_PWM_VID`), pin 2 the controller
  side. Remove `R568`; solder ① to pad 2 only.
- `TP513` is the middle via of the three by the screw hole near the PCIe edge:
  `TP510` = `GPU_NVVDD_SENSE`, `TP512` = `MSVDD_SENSE_RTN`.

## 3. Voltage model

`D = CCR / 222` at 675.7 kHz (150 MHz / 222); one CCR step is 0.45 % duty.

| Network | Transfer |
|---|---|
| stock (`R570` fitted) | `V = 0.301 + 0.998 * D + e` |
| direct (`R570` bridged) | `V = 1.59 * D + e` |

`e` is the systematic offset of the converter, not noise. The NVVDD twin on
this board (same resistor values) measured `e = +35..+41 mV` over `CCR 24..120`
and `-17 mV` at `CCR 2`, in reset.

The stock network cannot reach 0.2-0.3 V steadily: `CCR = 2` gives about
0.30 V, so only the falling edge enters the band. In the direct network a CCR
selects the voltage:

| Target | CCR, `e = 0` | CCR, `e = +40 mV` |
|---|---:|---:|
| 0.746 V (NVVDD idle; MSVDD unmeasured) | 104 | 99 |
| 0.40 V | 56 | 50 |
| 0.30 V | 42 | 36 |
| 0.25 V | 35 | 29 |
| 0.20 V | 28 | 22 |

All rows are direct-network values. The 0.746 V row is NVVDD's measured idle
voltage, not an MSVDD measurement: the stock MSVDD point must come from
`record-v0`. **Every CCR used for a shot comes from the `transfer` measurement
on this card (§6, §8), never from this table.**

## 4. Firmware

Build (`firmware/90hx`), four valid combinations; the configure step prints
`Reference network: stock` or `Reference network: direct`:

```sh
# RP2350B rig, stock network
cmake -S firmware/90hx -B build -G Ninja -DPICO_SDK_PATH=/path/to/pico-sdk -DREF_NET=stock
ninja -C build                        # build/pwmvid.uf2
# RP2350A (pico2), stock network
cmake -S firmware/90hx -B build-a -G Ninja -DPICO_SDK_PATH=/path/to/pico-sdk \
      -DPICO_BOARD=pico2 -DREF_NET=stock
ninja -C build-a
# direct network: the same two commands with -DREF_NET=direct and a fresh build dir
```

Offline builds: the SDK fetches picotool from GitHub. Pass
`-Dpicotool_DIR=<prefix>/picotool` for a prebuilt one, or set
`PICOTOOL_FETCH_FROM_GIT_PATH=<dir>` to a populated `_deps` tree.

Constraints are network-specific and live in the firmware only:

| | stock | direct |
|---|---|---|
| `PWM_WRAP` | 221 | 221 |
| `CCR_MIN` (`d`, steady) | 2 | 28 (about 0.20 V) |
| `DIP_MIN` (`g` steps) | 2 | 20 |
| `STEP_MAX` (largest `g` level drop) | none | 50 (about 0.36 V) |
| `STEP_DWELL` (spacing of two drops) | — | 80 us |
| `CCR_ABS_MAX` | 150 | 150 (about 1.07 V) |
| `BOOT_DUTY_PCT` (`p`, `e`, slot-less boot) | 45 % = CCR 100 | 45 % = CCR 100 |

`ccr_limit()` is `CCR_ABS_MAX` without a slot and `stock_ccr + 15 %` (clamped to
`CCR_ABS_MAX`) with one; `d`, `c` and every `g` step are validated against it.

Serial contract (USB CDC, one line per command, every command ends with `ok` or
`err <reason>`):

| Command | Function |
|---|---|
| `v` | `pwmvid clk=150MHz mode=normal\|calib wrap=221 ccr=100 duty=45.05% adc= mv= stock= flash=valid\|none net=stock\|direct lim= rst=hz\|low` |
| `d <ccr>` | steady duty, `CCR_MIN..ccr_limit()`; else `err ccr-range <min>..<lim>` |
| `s` | `adc avg=<n> n=<n> mv=<n>` (100 ms average) |
| `c <target>` | ADC servo; `servo done ccr= adc= target= status=OK\|CLOSEST_BACK\|OVERSHOOT\|CCR_LIMIT\|ABORTED`, and a rail that does not follow in the commanded direction ends with `err not-following` |
| `p` / `e` | reset low, then 45 %; `e` also erases the stock slot |
| `j` / `J` | `PEX_RST` low / high-Z |
| `r` | `PEX_RST` low pulse, 100 ms |
| `g <post_us> <t_us>:<ccr> ...` | one step list, t=0 = `PEX_RST` release |
| `w` | persist `cur_ccr` as `stock_ccr`; refused below CCR 70 (`err stock-too-low`); `stock ccr=<n> net=<stock\|direct> saved rst=hz` |
| `y` | dump the last `g` capture |
| `b` | reboot to BOOTSEL |

`g` semantics:

- 1..8 steps, `t_us` in -5000..20000, strictly increasing (`err step-order`),
  `ccr` in `DIP_MIN..ccr_limit()`; `post_us` in 0..100000.
- Direct network: no two consecutive levels may drop more than 50 CCR (about
  0.36 V), otherwise `err step-too-big`, and a downward change must come at
  least 80 us after the previous level change, otherwise `err step-dwell`:
  two quick small drops move the reference like one deep drop. A deep dip
  needs a mid level held for a real dwell; the documented -200/-50 profile
  holds it for 150 us. The stock network has no such limits (its two-pole
  reference is slower).
- Reset is asserted at `min(-1000 us, t_first - 100 us)`, so the card is
  already held when the rail moves. A step at `t = 0` runs before the release.
- Reset is released at t = 0; in calib mode the release is skipped
  (`rst=held`), which is what makes the held-reset trace (§7) safe.
- The restore level (`stock_ccr`, or the level at command time when no slot
  exists) is written at `t_last + post_us` and again after the loop, so no step
  list can leave the rail low while the GPU runs.
- Echo: `glitch done steps=<n> post=<us> first=<t> last=<t> restore=<ccr>
  adc=<n> trace=ok|off rst=hz|held`. Errors: `usage`, `step-range`,
  `steps-range 1..8`, `time-range`, `post-range`, `step-order`.
- Trace: free-running ADC into a 16 Ki-sample ring, about 1 ms before the
  release (the capture starts at the reset assertion) and 12 ms after it, at
  about 2 us per sample. A step earlier than -900 us extends the pre-window; a
  shot longer than about 20 ms wraps the ring and loses the waveform.

## 5. Pico-only self-check

No card, only USB power:

1. `status` -> `net=stock` or `net=direct` for the flashed build, `mode=calib`,
   `ccr=100`, `flash=none`, `rst=low` on a fresh Pico.
2. `pico_vid.py glitch --steps 0:60 --post 200` -> `steps=1 post=200
   first=0 last=0 restore=100 trace=ok rst=held`.
3. `pico_vid.py trace --summary` -> `n` samples, `ns_per` about 2000,
   `over=0`. The summary voltages are meaningless with the ADC input floating;
   only `n`, `ns_per` and `over` are checked here.

## 6. From stock to a calibrated rail

Power off, `R568` and `R972` fitted, no wire on the card:

1. `R568` measures 0 Ohm; `R972` fitted; nothing soldered on the card.
2. `TP513` to any MSVDD capacitor reads about 100 Ohm (`R314` fitted).
3. `TP510`, `TP513` and `TP512` are not shorted to each other.
4. `R316` and `R564` must read **open**. They are option links: a fitted
   `R316` ties `REFIN_RC` to the `THERM_OVERT*` pull-up (10 k to 1V8), which
   lifts REFIN to 1.21 V in boot instead of 0.68 V and takes the rail out of
   PWMVID control; a fitted `R564` ties the `REFADJ` buffer output to the
   DrMOS `TMON` bus. The NVVDD twins `R352`/`R995` sit in the same positions
   and are open on this card (the measured NVVDD floor 0.293 V matches the
   no-pull-up formula). Stop if either reads 0 Ohm. `R563` (49.9 k, `REFADJ`
   to GND) is fitted.

Power on driverless (`modprobe -r nvidia_uvm nvidia_drm nvidia_modeset nvidia`,
`chmod u-s /usr/bin/nvidia-modprobe`, `lsmod` empty):

5. `TP513` by meter is the stock MSVDD (record it; the repo has no value for
   this rail). `TP510` about 0.746 V is the meter's cross-check.
6. Stop if step 5 is not a plausible rail (0.6-1.0 V): the tap or `R314` is
   wrong, and nothing below can work.

Solder ③, ④, then ②; keep the Pico on a standby-powered USB port from here on:

7. `erase-stock`, `J`, wait >= 30 s for the GPU boot to settle. If `lspci`
   does not list the card after `J`, `echo 1 | sudo tee
   /sys/bus/pci/rescan` once.
8. `record-v0 --out artifacts/90hx/msvdd_v0.json` with `R568` fitted and ①
   disconnected; the spread must be <= 3 counts. Stop on a larger spread.
9. Power off. Remove `R568`; solder ① to pad 2. Meter: pad 2 continuous to
   `U503` pin 39, pad 1 open.

Power the Pico first, then the card:

10. `status` -> `mode=calib ccr=100 flash=none rst=low` (no slot: the card is
    held in reset).
11. `transfer --ccrs 60,80,100,120 --hold 1.0`. The four points must rise
    monotonically and land near 0.57, 0.66, 0.75 and 0.84 V (stock network).
    A rail that does not move, or that sits at the boot divider (about 0.68 V),
    means the VRM ignores PWMVID while reset is held: use
    `calibrate --release-first` in step 12.
12. `calibrate --v0 <the record-v0 counts> --persist --refine`. The rail must
    give three readings within two counts at 45 % before the servo, the servo
    must end `OK` or `CLOSEST_BACK` on its best observed step, and the idle
    recheck decides whether the slot is written. `status` must end
    `mode=normal flash=valid`.
13. Cold-reboot the host: `lspci -nn` shows `10de:220d`, `rst-test` passes
    (`hold` -> config all-ones, release + rescan -> card back).

## 7. Held-reset waveform test

This comes before any live shot: if the trace does not reach 0.2-0.3 V here, no
live shot will.

1. `p` (reset low, 45 %), `d <stock_ccr>`, `s` near V0. One `g` per trace;
   each shot overwrites the ring.
2. Stock network: `glitch --steps 0:2 --post 300`.
3. Direct network, first alone: `glitch --steps 0:56 --post 300`; then the
   two-level shape `glitch --steps -200:56,-50:31 --post 350`.
4. `trace --summary` gives `min_mv`, `min_at_us`, `max_mv`, `max_at_us` and
   `at_mv` at -300..+1000 us. The number to read is the time at which the rail
   is inside 0.2-0.3 V, and how long it stays there.
5. Stop conditions: the rail never reaches 0.3 V; the minimum is above 0.3 V
   (the network cannot go deep enough); the rail is still low 150 us after
   the restore time (`t_last + post_us`), i.e. the controller latched: power
   cycle, do not shoot live.
6. Return to normal mode before any live shot: after the last `g` the rail is
   back at the stock CCR, so `persist` stores the same value and leaves calib.
   `status` must show `mode=normal ccr=<stock_ccr>`; a `glitch` in calib mode
   never releases the card (`rst=held`) and is not evidence.

## 8. Direct-network upgrade

Only if the stock network cannot hold the band (§7, step 5).

1. Power off. Bridge `R570` with a thin solder blob and cover `C530` with
   Kapton first: `R570` is 35 mil from `C530`.
2. Optional: remove `C550` (returns the `REFADJ` pin to its stock 10 nF load;
   the DC transfer does not change).
3. Flash the `REF_NET=direct` build. The slot written by the stock build is
   rejected on the recorded network -> calib with reset held.
4. `erase-stock`, then `transfer --ccrs 40,56,80,100,104 --hold 1.0`: the
   points must rise monotonically and follow `V = 1.59 * D` (56 about 0.40 V,
   100 about 0.72 V, 104 about 0.74 V).
5. `calibrate --v0 <the same counts> --persist --refine`; cold reboot;
   `rst-test`.

## 9. Window shots

Goldilocks window: `DSOV=0` and `CRC_STATUS.H0=5`, read per shot with
`ga102_classify.py`. `FUSECTRL` must be `0xE0040000` (IDLE) after the shot;
otherwise the sense did not run and the row is not evidence.

Stock network, single level (the dip holds the 0.29-0.30 V floor, the band is
entered on the edge):

```sh
python3 scripts/glitch/pico_vid.py glitch --steps -60:2 --post 200
python3 scripts/glitch/pico_vid.py glitch --steps -120:2 --post 300   # start grid
python3 scripts/glitch/pico_vid.py trace --summary
```

Direct network, two levels: `mid` is the CCR measured for 0.46 V, `dip` the CCR
measured for 0.25 V. Never a single deep step from the stock level.

```sh
python3 scripts/glitch/pico_vid.py glitch --steps -200:<mid>,-50:<dip> --post 350
```

Campaign (dry run first; `--stock-ccr` is read from `v` when `--execute` runs
without it):

```sh
python3 scripts/glitch/campaign.py --dips 2 --starts -120,-100,-80,-60,-40,-20,0 \
  --holds 150,200,300 --stock-ccr <stock_ccr>
sudo python3 scripts/glitch/campaign.py --bdf <bdf> --execute --dips 2 \
  --starts -120,-100,-80,-60,-40,-20,0 --holds 150,200,300
```

The campaign refuses a bound driver, a calib-mode Pico, a missing slot, a held
reset, a `ccr` away from `stock_ccr`, any dip that is not at least 2 CCR below
stock, and the direct network entirely (one step per shot is not a legal
direct-network shape). It logs `eff_steps`, `eff_post`, `eff_first`, `eff_last`,
`eff_restore` from the firmware echo, stops on the first goldilocks verdict and
never sends a `pulse`. Stop the sweep as soon as the window is reported: the
next shot resets the card away from it.

## 10. After a hit

1. No `pulse`, `hold`, `release` or rescan; the window lives only until the
   next reset.
2. `python3 scripts/glitch/ga102_classify.py --bdf <bdf> --burn-ready --compact`;
   `burn_ready=true` is required. `DSOV=0` without burn-ready is recorded, not
   burned.
3. Burn in the order of `90hx-ga102-fuse-rescan.md` §5: row `0x14D` first
   (`--word 0x060001C1`) as the write-path check, then the rest.

## 11. Safety rules

- Pico first and always powered while the card is powered: high-Z on ① is 0 %
  duty, which in the direct network is `REFIN` 0 V, below the 0.1 V disable.
- Never `b`, reflash or unplug the Pico with the card powered.
- Driverless for every shot; `--allow-driver-bound` is for a Pico-only bench.
- `GP22` low or high-Z only, never driven high.
- ① goes on only after `R568` is removed and only on pad 2.
- Never reuse a CCR table from the other network.
- `transfer` and `set` refuse with `PEX_RST` released: on a live card the
  first level would droop the rail. Only the servo may move the rail while
  the GPU runs, and only by single CCR steps.
- `w` refuses a stock below CCR 70: a stray low duty must not become the
  value every boot uses.
- Rail about 0 after a shot and the card not back after `release` + rescan ->
  power-cycle, no retry.
- Long soaks at a low duty only with `PEX_RST` held, and only for seconds.
- No fuse writes from this document.

## 12. Unknowns

| Item | Why it matters | How to settle |
|---|---|---|
| Stock MSVDD | the depth table is relative to it | `TP513` with the card idle |
| MSVDD fall time | sets the step time and `post_us` | held-reset trace, §7 |
| `e` inside 0.2-0.3 V | the two transfer points are linear extrapolations | `transfer` at the CCRs actually used |
| GPU reset edge versus t0 | the sense may start before or after the release | trace + classify per shot |
| Sense timing relative to the release | decides which `t_us` can work | window sweep |
| `U503` PGOOD chain | a drop takes PEXVDD and NVVDD with it | depth steps at `TP514`/`TP510` |
| Manli refdes parity | boardview is an MSI reference | §6 continuity checks |
| `R316` / `R564` population | both are option links that must be open; fitted, they tie `REFIN_RC` to a 1V8 pull-up (REFIN 1.21 V) or the `REFADJ` buffer to the `TMON` bus | meter, §6 step 4 |