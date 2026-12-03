# 90HX MSVDD PWMVID injector

Target: Manli CMP 90HX (`10de:220d`), stock card. Pico 2 (RP2350A or RP2350B)
injector. This document covers the wiring, the build and the measurement gates
up to the window sweep, starting from a stock card (R972 and R568 fitted, no
wire on the card). The fuse side (gate values, FF bit map, burn order) is
`90hx-ga102-fuse-rescan.md`; the tap points are `90hx-glitch-points.md`.

NVVDD (`U812`, `R972`) is not touched: the Pico drives the MSVDD controller's
VID input instead of the GPU's `GPIO28`.

## 1. Premises

- The report this plan is built on is a third party's, not reproduced here:
  `MSVDD`, not `NVVDD`, must be lowered; a single pulse of about 100 us covering
  tens of us after the `PEX_RST` release is enough; on UPI/PWMVID boards the
  Vref network has to change because the PWMVID range bottoms out at 0.3 V.
- This plan replaces the GPU's PWMVID on MSVDD: `R568` (0 Ohm) is removed and
  the Pico drives `U503` pin 39 through a 1.8 V divider. The GPU keeps
  its NVVDD PWMVID (`R972`) untouched.
- The PWMVID transfer of this board (`U503` network from the MSI boardview,
  uP9512P datasheet Figure 4) is `Vout = REFIN = 0.301 + 0.998 * D`. The 0 %
  floor is about 0.29-0.30 V; the measured NVVDD twin (same resistor values)
  reads 293 mV at `CCR=2` held in reset, with the dip transient undershooting
  to about 0.21-0.22 V. So the stock network covers the top of the 0.2-0.3 V
  band with its steady floor and the bottom only with its transient edge;
  stage 2 (§9.4) lowers `R595` to move the steady floor to about 0.24 V.
- Board facts below come from the MSI MS-V389 Rev6.2 boardview (shipped under
  `docs/`), not from the Manli card. Every position and every fitted/not-fitted
  part must be confirmed on the card (§7).
- Stock MSVDD, the rail's voltage while `PEX_RST` is held, the MSVDD dip
  fall time and the `U503` PGOOD threshold are unmeasured (§12).

## 2. Wiring

Three probes plus ground; NVVDD is untouched.

| # | Signal | Pico | Card-side point | Inline |
|---|---|---|---|---|
| 1 | MSVDD PWMVID | `GP2` | `R568` pin 2 = `U503` pin 39 (`PS_MSVDD_PWMVID_IN`) | 1 k / 1.2 k divider (1.8 V), 100 Ohm series |
| 2 | `PEX_RST*` | `GP22` | slot-side `PEX_RST*` pad (CN5001 A11 net) | none, direct; drive low / high-Z only |
| 3 | MSVDD readback | `GP42/ADC2` (RP2350A: `GP26`) | `TP513` (`MSVDD_SENSE_GPU`) | 1 k (ADC isolation) |
| 4 | ground | `GND` | screw hole / large GND pad | none |

- Schematic: `img/90hx-msvdd-pwmvid-injector.svg`.
- `U503` is the MSVDD controller (uP9512P class, same package as `U812`, back
  side, about 15.7 mm from `U812` toward the PCIe edge). `R568` sits next to
  it, between `R557` (10 k to 1V8) and `R559` (10 k to GND).
- `R568` pin 1 is the GPU side (`GPIO28_MSVDD_PWM_VID`, `G1.BT13`), pin 2 the
  controller side. Remove `R568`; solder wire 1 to pad 2. Confirm with the
  meter before power-up: pad 2 is continuous to `U503` pin 39, `R557` and
  `R559`; pad 1 is open.
- With the GPU driving, `U503` pin 39 is a 1.8 V PWM; with `R568` removed and
  the Pico off, the two 10 k resistors hold the pin at 0.9 V, the datasheet's
  VID tri-state level. Do not leave it there with the card powered: the Pico
  must own the pin before the VRM enables.
- `TP513` is the middle via of the three left of the screw hole near the PCIe
  edge: left `TP510` = `GPU_NVVDD_SENSE` (about 0.746 V at idle), middle
  `TP513`, right `TP512` = `MSVDD_SENSE_RTN`. Spacing 1.27 mm. `TP513` reaches
  the MSVDD plane through `R314` (0 Ohm) and `R328` (100 Ohm); check the
  continuity in §7.

## 3. BOM

| Part | Value | Purpose |
|---|---|---|
| R1 | 1 k, 1/4 W | divider upper arm (GP2) |
| R2 | 1.2 k, 1/4 W | divider lower arm to GND |
| R3 | 100 Ohm, 1/4 W | series into the VID pad |
| R4 | 1 k | 3 series resistor |
| C1 | 100 nF | 3 filter at the Pico side |
| — | perfboard, 30AWG, 24AWG, Kapton | Pico side only; the card gets wires only |

## 4. Levels and limits

- Divider: high level 3.3 * 1.2 / (1.0 + 1.2) = 1.80 V; source impedance
  1 k // 1.2 k = 545 Ohm, 645 Ohm with `R3`. It changes the amplitude only, not
  the duty; 675.7 kHz = 150 MHz / 222, so the duty step is 1/222.
- uP9512P VID limits: VIL <= 0.6 V, VIH >= 1.2 V, tri-state 0.9 V typ, 1 us;
  abs max 6 V. The 1.8 V high level has 0.6 V margin.
- Transfer: `Vout = 0.301 + 0.998 * D` from the datasheet formula with
  `R570` 6.19 k, `R595` 20.5 k, `R573` 4.32 k, `R574` 16.5 k, `R577` 309 Ohm;
  the NVVDD twin measured a +40 mV offset at mid duty, so treat absolute
  values as +-40 mV. `CCR=2` (0.9 %) is the lowest duty the firmware allows;
  `CCR=219` the highest.
- OVP trips at `VFB > 1.5 VEAP` and UVP at `VFB < 0.5 VEAP`, both for 5 us and
  both latch until a 5VCC re-power or an EN restart (datasheet). The NVVDD twin
  took 5000 deep PWMVID dips without a latch, so `U503` is expected to behave
  the same, but the PGOOD chain makes a latch expensive (§11).
- `U503` PGOOD (pin 38) enables `PEXVDD` and the `NVVDD` DrMOS through `U39`:
  a PGOOD drop takes the whole card down. The datasheet gives no threshold.
- Depth, stage 1 (stock network): a dip can hold only the 0.29-0.30 V floor;
  the 0.21-0.22 V point exists only on the falling edge, whose length is
  measured per shot with the ADC trace.
- Depth, stage 2 (`R595` = 27 k, §9.4): `Vout = 0.240 + 1.045 * D`, so the
  steady floor is about 0.24 V and `CCR=2..11` selects 0.25-0.29 V. The whole
  curve shifts down (stock duty about 40 mV low) and the boot divider drops to
  0.577 V with `R563` fitted, 0.699 V with `R563` not fitted (30 k:
  0.219 + 1.061 * D, boot 0.539/0.657 V). The swap is reversible; a card that
  does not POST at the lower boot voltage goes back to 20.5 k.
- `R595` is a bottom-side 0402, 20.7 mm from `U812` toward the PCIe edge.

## 5. Firmware

Build (both Pico variants are supported; the ADC pin differs):

```sh
PICO_SDK_PATH=/path/to/pico-sdk cmake -S firmware/90hx -B build -G Ninja
ninja -C build                        # build/pwmvid.uf2   (RP2350B, 16 MiB)
cmake -S firmware/90hx -B build-a -G Ninja -DPICO_BOARD=pico2
ninja -C build-a                      # RP2350A build
```

Flash: `python3 scripts/glitch/pico_vid.py bootsel` (or hold BOOTSEL while
plugging USB) and copy `pwmvid.uf2` to the `RP2350` drive.

Serial contract (each command ends with `ok` or `err <reason>`):

| Command | Function |
|---|---|
| `v` | `pwmvid clk=150MHz mode=normal\|calib wrap=221 ccr= duty= adc= mv= stock= flash= rst=hz\|low` |
| `d <ccr>` | set duty (2..219) |
| `s` | `adc avg=<n> n=<n> mv=<n>` (100 ms average) |
| `c <target>` | ADC servo toward the stock target counts |
| `p` / `e` | prepare calibration / erase stock slot + prepare |
| `j` / `J` | `PEX_RST` low / high-Z |
| `r` | `PEX_RST` low pulse, 100 ms |
| `g <dip> [pw gap pulses delay post]` | one dip train, t=0 = `PEX_RST` release; defaults 50 50 3 117 200 us; clamps `pw`/`gap` >= 5, `pulses` 1..16, `delay` 0..5000, `post` 0..100000 |
| `w` | persist the current CCR as `stock_ccr`, release, switch to normal |
| `y` | dump the last `g` capture (`first`/`t0`/`ns_per`/`over`/`ring`, 3 ms before / 12 ms after t0) |
| `b` | reboot to BOOTSEL |

`g` timing: reset is asserted at `-1000 us` (fixed for `delay` <= 900), the
first dip starts at `-delay`, each pulse is `pw` low and `gap` high, release at
t=0. In calib mode `g` does not release (`rst=held`).

## 6. Pico-only self-check (no card)

1. `status` -> `rst=hz`; `adc` returns a value (the pin floats, that is fine).
2. `glitch --dip 60 --pw 50 --gap 50 --pulses 1 --delay 100 --post 200` ->
   `trace=ok rst=held steps=5` (calib mode does not release).
3. `trace` -> `n` samples, `ns_per` about 2000, `over=0`, not all `000`/`FFF`.
4. `hold` -> `rst=low`; `release` -> `rst=hz`; `pulse` -> 100 ms low.

## 7. Phase 0 - card measurements (multimeter, 10 minutes)

Power off:

1. `R568` fitted; no wire on `U503.39`, `R557` or `R559`.
2. `TP513` <-> any `MSVDD` capacitor about 100 Ohm (confirms `R314` fitted).
3. `TP510` <-> `TP513` and `TP513` <-> `TP512` not shorted.
4. `R972` fitted and nothing soldered on the NVVDD side.

Power on, no driver bound (`modprobe -r nvidia_uvm nvidia_drm nvidia_modeset
nvidia`; `chmod u-s /usr/bin/nvidia-modprobe`; verify `lsmod` empty):

5. `TP513` = **stock MSVDD** (record; the repo has no value for this rail).
   `TP510` about 0.746 V as a cross-check of the meter.
6. With `PEX_RST` held (`hold`), `TP513` reads whatever the GPU's tri-state
   leaves; `TP514` (`PEXVDD`, 0.95-0.99 V) and `TP510` must stay up. Record
   the value; after the mod the Pico defines this rail, but a rail that dies
   during reset would break the calibration-while-held path.
7. `release`.

## 8. From stock to a calibrated rail

1. Solder wires 3 and 4 (and 2) first: at power-up a slot-less Pico holds
   `PEX_RST` low, so the card does not appear at POST. Keep the Pico at
   `rst=hz` / send `J` once the host is up, or connect 2 after POST.
2. Record V0 for MSVDD with `R568` still fitted and wire 1 not connected:
   `erase-stock` (fresh Pico: no slot, it already powers up in calib; erase is
   the supported way back if a slot from an earlier rail is stored), then
   `release`, wait for the GPU boot to settle (>= 30 s), then
   `record-v0 --out artifacts/90hx/msvdd_v0.json`. Spread must be <= 3 counts.
   Cross-check with the meter on `TP513`.
3. Power off; remove `R568`; solder wire 1 to pad 2 (the `U503` side); check
   pad 2 <-> `U503.39` = 0 Ohm, pad 1 open.
4. Power on: the Pico is in calib (`GP2` = 30 %, `PEX_RST` low). Self-checks:
   `hold` -> config all-ones, root port `DLActive-`; `set 120` raises the ADC,
   `set 67` lowers it (the rail follows the duty).
5. `calibrate --v0 <V0 counts> --persist --refine`. The rail must fall below
   `v0 - 20` counts on the 30 % duty before the servo (the VID path and the
   output caps are proven); the servo then steps to V0, releases, and the idle
   recheck decides whether the slot is written. `status` must end at
   `mode=normal flash=valid`.
6. Cold-reboot the host. `lspci -nn` shows `10de:220d`; `ga102_classify.py`
   still reads locked; `rst-test` passes; a `pulse` leaves the readings
   unchanged.

## 9. Glitch, trace, sweep

Per shot: `hold` -> config all-`FF` twice -> `g` -> wait 50 ms -> classify ->
read `FUSECTRL` (must be `0xE0040000` IDLE; otherwise the sense did not run and
the shot is not evidence). One `g` per trace: each shot overwrites the ring.

### 9.1 Depth prechecks (shallow to deep)

Dip only as far as the floor and check the PGOOD chain after every step:
`glitch --dip 26 ...`, then `18`, `12`, `8`, `6`, `2` (about 0.42 down to
0.29 V), `pw` 100 us, `delay` 60, one pulse, `post` 200. After each: `trace`,
classify, and check `TP514` (PEXVDD) and `TP510` (NVVDD) on the meter. A
collapsed rail, a missing card or a black screen means this depth is not
usable; go back one step.

### 9.2 The window shape

The release is at t=0 and the fuse sense starts within tens of us. Place the
dip so its low part covers `0..+100 us`: `pw 100`/`delay 60` covers
`-60..+40`; `pw 200`/`delay 120` covers `-120..+80`. The trace shows where the
rail actually sits relative to t=0; `R595` unchanged means the bottom of the
dip is the 0.29 V floor plus the edge undershoot.

### 9.3 Campaign

```sh
# dry run: the plan as JSONL, no hardware
python3 scripts/glitch/campaign.py --stock-ccr <ccr> \
  --deltas <ccr-2>,<ccr-4>,<ccr-6>,<ccr-8> \
  --pws 100,200,300 --delays 0,20,40,60,80,100,120 --pulses 1 --post 200

# real shots; log defaults to artifacts/90hx/msvdd_pwmvid_attempts.jsonl
sudo python3 scripts/glitch/campaign.py --bdf <bdf> --execute \
  --stock-ccr <ccr> --deltas <ccr-2>,<ccr-4>,<ccr-6>,<ccr-8> \
  --pws 100,200,300 --delays 0,20,40,60,80,100,120 --pulses 1 --post 200
```

The campaign refuses a bound driver, a calib-mode Pico, a missing slot and a
held reset. On a link drop it records the shot, waits once, retries the
classification and stops; it never sends a `pulse`.

### 9.4 Second depth stage: `R595` = 27 k

The stock network can only hold the top of the 0.2-0.3 V band (§4). If the
stock-floor sweep does not open the window, change the Vref network the way the
third-party report does. This is the same class of work as removing `R568`.

1. Power off. `R595` is a bottom-side 0402, 20.7 mm from `U812` toward the PCIe
   edge. Replace 20.5 k with 27 k (1 %); the revert is the same swap back.
   Measure `R563` (49.9 k, `REFADJ` to GND) first: it sets the boot divider.
2. The transfer becomes `Vout = 0.240 + 1.045 * D`: the steady floor is about
   0.24 V, `CCR=2..11` gives 0.25-0.29 V, `CCR=12..22` gives 0.29-0.34 V, and
   stock duty lands about 40 mV low. The boot divider drops to 0.577 V with
   `R563` fitted, 0.699 V with it not fitted. 30 k is the lower variant
   (`Vout = 0.219 + 1.061 * D`, boot 0.539/0.657 V).
3. Power on (calib mode; `GP2` = 30 % now about 0.53 V), check `TP513` follows,
   then `erase-stock`, `calibrate --v0 <the same V0 counts> --persist --refine`
   (the V0 voltage does not change, only the CCR that produces it), cold
   reboot, `rst-test`.
4. Sweep `CCR=2..22` with the same grid; the band is `CCR=2..11`.
5. A card that does not POST at the lower boot voltage goes back to 20.5 k and
   is re-servoed the same way.

## 10. After a hit

1. Do not send `pulse`, `hold`, `release` or a rescan that resets the card.
2. `ga102_classify.py --bdf <bdf> --burn-ready --compact`; `burn_ready=true` is
   required. `DSOV=0` without burn-ready is recorded, not burned.
3. Burn in the order of `90hx-ga102-fuse-rescan.md` §5: row `0x14D` first
   (`--word 0x060001C1`) as the write-path check, then the rest.

## 11. Safety rules

- Driverless for every shot; `--allow-driver-bound` only covers `hold`/`release`
  on a Pico-only bench, never a glitch or a calibration.
- `GP22` low or high-Z only, never high. `PEX_RST*` is push-pull 3.3 V on the
  slot side.
- Never drive the VID node in parallel with a fitted `R568`; wire 1 goes on
  only after the part is removed. Do not add pull-ups or capacitance to the
  VID pad beyond `R3`/the divider.
- Power sequencing: the Pico must be powered and already outputting the slot
  duty before the card's VRM enables; never unplug the Pico or a probe wire
  while the card is powered.
- MSVDD about 0 after a shot and the card not back after `release`+rescan ->
  power-cycle; do not retry before the rail is back.
- Long soaks at a low duty (depth calibration) only while `PEX_RST` is held,
  and no longer than a few seconds.
- Solder with the machine unplugged; verify every new wire with the meter
  before power-up.
- No fuse writes from this document.

## 12. Unknowns

| Item | Why it matters | How to settle |
|---|---|---|
| Stock MSVDD value | the depth table uses V0 from it | `TP513` with the card idle |
| MSVDD while held (GPU-driven) | tells whether the rail survives reset | `hold` + `TP513` before the mod |
| Suppression of the edge undershoot | the 0.2-0.25 V point is transient only | one `g` per trace at `CCR=2` |
| Dip fall time | sets `delay`/`pw` | same trace |
| U503 PGOOD threshold | a drop takes PEXVDD/NVVDD with it | depth steps at `TP514` |
| Manli positions | boardview is an MSI reference | Phase 0 continuity |
| R595 stage (27 k) | moves the steady floor to 0.24 V; not yet run on this card | §9.4, then boot at `TP513` and `lspci` |
| Window persistence | the burn must happen in the same window | classify before and after the burn |

## 13. References

- uP9512P datasheet (uP9512-DS-F0001): Figure 4 PWMVID network, `REFADJ`
  (pin 40), `REFIN` (pin 1), `VREF` (pin 2), VID limits, OVP/UVP.
- MSI GeForce RTX3080 MS-V389 Rev6.2 boardview (`docs/`): `U503`, `R557`,
  `R559`, `R568`, `R570`, `R573`, `R574`, `R577`, `R595`, `R271`, `R314`,
  `R328`, `TP510/512/513`.
- `docs/90hx-ga102-fuse-rescan.md`: gate values, FF bit map, burn plan.
- `docs/90hx-glitch-points.md`: tap points and the photos still to take.