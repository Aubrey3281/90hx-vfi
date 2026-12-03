# 90HX MSVDD FB injector

Target: Manli CMP 90HX (`10de:220d`), stock card. Pico 2 (RP2350A or RP2350B)
injector. This document covers the wiring, the build and the measurement gates
up to the window sweep. The fuse side (gate values, FF bit map, burn order) is
`90hx-ga102-fuse-rescan.md`; the tap points are `90hx-glitch-points.md`.

## 1. Premises

- The report this plan is built on is a third party's, not reproduced here:
  `MSVDD`, not `NVVDD`, must be lowered; a single pulse of about 100 us covering
  tens of us after the `PEX_RST` release is enough; on UPI/PWMVID boards the Vref
  network has to change because the PWMVID range bottoms out at 0.3 V.
- The FB plan avoids the PWMVID floor entirely: it injects current into the
  MSVDD controller's error-amplifier input, so the loop servos the rail down to
  any voltage, with no change to the PWMVID network.
- Board facts below come from the MSI MS-V389 Rev6.2 boardview (shipped under
  `docs/`), not from the Manli card. Every position and every fitted/not-fitted
  part must be confirmed on the card (§7).
- The stock MSVDD voltage, the rail's voltage while `PEX_RST` is held, the FB
  fall time and the U503 PGOOD threshold are all unmeasured (§12).

## 2. Wiring

Three probes plus ground; NVVDD is untouched.

| # | Signal | Pico | Card-side point | Inline |
|---|---|---|---|---|
| ② | `PEX_RST*` | `GP22` | slot-side `PEX_RST*` pad (CN5001 A11 net) | none, direct; drive low / high-Z only |
| ③ | MSVDD readback | `GP42/ADC2` (RP2350A: `GP26`) | `TP513` (`MSVDD_SENSE_GPU`) | 1 k (ADC isolation) |
| ⑤ | FB injection | `GP4` | `U503` pin 31 (`PS_MSVDD_FB`), or the `R561.2` / `R1940.1` pad | 22 k → node A (4.7 nF to GND) → BAT54 (anode at A) → 33 k + 100 k pot |
| ④ | ground | `GND` | screw hole / large GND pad | none |

- Schematic: `img/90hx-msvdd-fb-injector.svg`; board map: `img/90hx-msvdd-tap-map.svg`.
- `U503` is the MSVDD controller (uP9512P class, same package as `U812`, back
  side, about 15.7 mm from `U812` toward the PCIe edge).
- `TP513` is the middle via of the three left of the screw hole near the PCIe
  edge: left `TP510` = `GPU_NVVDD_SENSE`, middle `TP513`, right `TP512` =
  `MSVDD_SENSE_RTN`. The spacing is 1.27 mm; keep `TP512` as the ADC return if a
  second ground wire is added.
- `U503` pin 31 is the FB input. `R561` (0 Ohm) links it to the EAP network,
  `R1940` (0 Ohm) to the DAC/OP6 network; either pad on the FB side
  (`R561.2`, `R1940.1`) is a usable soldering point. Pins 30 (COMP) and 32
  (FBRTN) are adjacent — do not bridge them.
- The FB node is a 10.14 kOhm node (`R271` 10 k + `R309` 38.3 + `R328` 100 to the
  MSVDD plane). Do not put a capacitor or a low-impedance source on it.

## 3. BOM

| Part | Value | Purpose |
|---|---|---|
| D1 | BAT54 (or 1N4148) | blocks reverse current when GP4 is high-Z |
| R1 | 22 k | ramp resistor, with C1 gives about 100 us |
| C1 | 4.7 nF | ramp capacitor at node A |
| R2 | 33 k | fixed part of the injection resistor |
| RV1 | 100 k linear pot | depth setting; wire as a rheostat |
| C2 | 100 nF | ADC filter at the Pico side of ③ |
| R3 | 1 k | ③ series resistor |
| — | perfboard, 30AWG, Kapton | Pico side only; the card gets wires only |

## 4. Depth and limits

The loop keeps `VFB = VEAP`, so an injected current `I` lowers the rail by

```
dV = I * 10.14 kOhm        I = (3.3 V - Vf - VFB) / Rseries
```

with `Vf` about 0.3 V (BAT54 at tens of uA) and `VFB` about `VMSVDD`. The pot
sets `Rseries`:

| RV1 | Rseries | I (Vf 0.3 V, VFB 0.7 V) | dV |
|---|---:|---:|---:|
| 100 k | 155 k | 15.2 uA | 0.15 V |
| 75 k | 130 k | 18.1 uA | 0.18 V |
| 50 k | 105 k | 22.4 uA | 0.23 V |
| 25 k | 80 k | 29.4 uA | 0.30 V |
| 0 | 55 k | 42.7 uA | 0.43 V |

Limits, from the uP9512P datasheet:

- OVP trips when `VFB > 1.5 VEAP` for 5 us, UVP when `VFB < 0.5 VEAP` for 5 us;
  both latch and need a 5VCC re-power or an EN restart. During the injection the
  FB node is driven through about 8.65 kOhm (`R271` parallel to `R561`+`R562`+
  `R560`+`R584`), so the first microseconds see a larger FB step than the steady
  state. Keep the single-step `dV` at or below **0.35 V** until a depth step has
  been run without a latch.
- `U503` PGOOD (pin 38) also enables `PEXVDD` and the `NVVDD` DrMOS through `U39`;
  a PGOOD drop takes the whole card down. The datasheet gives no PGOOD threshold.
- Soak at depth for at most 1 s: below about 0.2 V the low side stays on for the
  whole injection.
- Both edges are shaped by `R1`/`C1` (about 100 us): GP4 high drives the current
  up through the diode, GP4 high-Z lets `C1` discharge through the same path, so
  the release edge is a ramp, not a step. This is what keeps the leading and
  trailing edges out of the OVP/UVP comparators. The discharge is also slow:
  with `D1` at node A the tail decays as `(R2 + RV1) · C1` (about 155–625 us),
  so a shot's injection reaches a few time constants past its `post` value.

## 5. Firmware

Build (both Pico variants are supported; the ADC pin differs):

```sh
PICO_SDK_PATH=/path/to/pico-sdk cmake -S firmware/90hx -B build -G Ninja
ninja -C build                        # build/pwmvid.uf2   (RP2350B, 16 MiB)
cmake -S firmware/90hx -B build-a -G Ninja -DPICO_BOARD=pico2
ninja -C build-a                      # RP2350A build
```

Flash: `python3 scripts/glitch/pico_vid.py bootsel` (or hold BOOTSEL while
plugging USB) and copy `pwmvid.uf2` to the `RP2350` drive. Power-up state:
`PEX_RST` high-Z, injection off, card boots stock.

Serial contract (each command ends with `ok` or `err <reason>`):

| Command | Function |
|---|---|
| `v` | `fb injector clk=150MHz adc=<n> mv=<n> rst=low\|hz trace=valid\|none` |
| `s` | `adc avg=<n> n=<n> mv=<n>` (100 ms average) |
| `j` / `J` | `PEX_RST` low / high-Z |
| `r` | `PEX_RST` low pulse, 100 ms |
| `k <pre> [post]` | inject `pre` us; if `post>0`: release `PEX_RST` (t0) and keep injecting `post` us; else t0 = injection start. Echo `fb inj done pre= post= premeas= postmeas= rst= trace= t0=rel\|injstart` |
| `m <delay> <hold>` | release `PEX_RST` (t0), inject for `hold` us after `delay` us. Echo includes `trace=` |
| `y` | `trace n= first= t0= ns_per= over= ring=`, then samples (3 ms before t0, 12 ms after) |
| `b` | reboot to BOOTSEL |

`PRE_PIN`/`FB` polarity: `FB_INJ_ACTIVE_LOW=0` (default) means GP4 high =
injection, for the series diode of §2. A PNP/P-MOS base driver needs
`-DFB_INJ_ACTIVE_LOW=1`.

## 6. Pico-only self-check (no card)

1. `status` → `rst=hz`; `adc` returns a value (the pin floats, that is fine).
2. `fb-inject --pre-us 1000 --post-us 0` → `trace=ok`, `t0=injstart`,
   `premeas` ≈ 1000.
3. `trace` → `n` samples, `ns_per` about 2000, `over=0`, not all `000`/`FFF`.
4. `hold` → `rst=low`; `release` → `rst=hz`; `pulse` → 100 ms low.

## 7. Phase 0 — card measurements (multimeter, 10 minutes)

Power off:

1. `TP513` ↔ any `MSVDD` capacitor ≈ 100 Ohm (confirms `R314` is fitted).
2. `U503` pin 31 ↔ `R561.2` / `R1940.1` = 0 Ohm; `R561` and `R1940` fitted.
3. `R972` and `R568` fitted (stock); no wire on `R972.2`, `U503.39` or
   `GPIO0_NVVDD_PWMVID`.
4. Injection chain: GP4 side ↔ FB pad ≥ 55 kOhm at any pot position; no short to
   ground or to pin 30/32.

Power on, no driver bound (`modprobe -r nvidia_uvm nvidia_drm nvidia_modeset
nvidia`; `chmod u-s /usr/bin/nvidia-modprobe`; verify `lsmod` empty):

5. `TP513` = **stock MSVDD** (record; the repo has no value for this rail).
   `TP510` should read about 0.746 V as a cross-check of the meter.
6. `hold`, then `TP513` = **MSVDD while held**, and `TP510`, `TP514` unchanged.
   **If `TP513` is about 0 here, stop**: the FB plan assumes the rail is alive
   during the reset, so the rail's behaviour under reset has to be explained
   before any injection.
7. `release`.

## 8. Depth and fall time

The card stays held: `k ... 0` never releases `PEX_RST`, so this cannot open a
window. Each `k` overwrites the capture ring, so take one shot per trace.

1. Set the pot to 100 k (maximum R, dV about 0.15 V).
2. `hold`, then one shot per injection time:
   `fb-inject --pre-us 1000 --post-us 0` → `trace --out trace_1000.json`; repeat
   with `--pre-us 3000` and `--pre-us 10000`. t0 is the injection start, so each
   trace holds 3 ms of baseline before t0 and 12 ms of ramp after it. Check
   `over=0`; `ns_per` should stay near 2000.
3. Fall time: read the 0→90 % edge after t0 from the 1 ms trace. The window
   holds the first 12 ms of the injection; if the rail is still falling at
   t0+12 ms, record "> 12 ms" and take the depth from step 4. A `pre` above about
   20 ms puts t0 outside the ring (`y` reports `capture-window-lost`); traces use
   `pre` ≤ 10 ms.
4. Depth: if the ramp settles inside the window, the plateau in the same trace
   gives `dV` for that pot setting. Otherwise use a meter soak shot,
   `fb-inject --pre-us 1000000 --post-us 0` (1 s, the soak limit), and read
   `TP513` while it runs. Convert counts with `mv` from `adc`.
5. Step deeper: 75 k, 50 k, 25 k. After every step, `release`, then
   `ga102_classify.py --compact` and check that `TP514` (PEXVDD, 0.95–0.99 V) and
   `TP510` are unchanged. A PGOOD drop or a missing card means this depth is not
   usable; go back one step.

## 9. Sweep

`pre` must cover the release with the rail already low: the measured fall time
times 1.5 and times 3, plus 1/2/5/10/20 ms. `post` must cover the sense window:
100/200/500/1000/2000 us. Example:

```sh
sudo python3 scripts/glitch/fb_sweep.py --plan sweep \
  --pre 1000,2000,5000,10000 --post 100,200,500,1000,2000 \
  --note "pot=25k"
```

Per shot: `hold` → config all-`FF` twice → `k` → wait `--settle` (2 s) → read
MSVDD (a 0 stops the run: UVP/OVP latch, power-cycle) → read `FUSECTRL` (must be
`0xE0040000` IDLE) → classify. Log: `artifacts/90hx/msvdd_fb_sweep.jsonl`.

Stop conditions: `GOLDILOCKS` (exit 0), `DSOV_ZERO` without a clean window
(exit 1), `BLOCKED` (exit 2), plan exhausted (exit 4). The sweep never sends
`pulse`; after a hit, do not reset the card.

## 10. After a hit

1. Do not send `pulse`, `hold`, `release` or a rescan that resets the card.
2. `ga102_classify.py --bdf <bdf> --burn-ready --compact`; `burn_ready=true` is
   required. `DSOV=0` without burn-ready is recorded, not burned.
3. Burn in the order of `90hx-ga102-fuse-rescan.md` §5: row `0x14D` first
   (`--word 0x060001C1`) as the write-path check, then the rest.

## 11. Safety rules

- Driverless for every injection; `--allow-driver-bound` covers `hold`/`release`
  on a Pico-only bench, never an injection.
- `GP22` low or high-Z only, never high. `PEX_RST*` is push-pull 3.3 V on the
  slot side.
- Injection off (GP4 high-Z) except during a shot; pot at maximum R at power-up.
- Never bridge `U503` pin 30/32; never tie the FB node to ground or to a supply.
- MSVDD about 0 after a shot and the card not back after `release`+rescan →
  power-cycle; do not retry the shot before the rail is back.
- Soak at depth ≤ 1 s; no fuse writes from this document.
- Solder with the machine unplugged; verify every new wire with the meter before
  power-up.

## 12. Unknowns

| Item | Why it matters | How to settle |
|---|---|---|
| Stock MSVDD value | the depth table assumes about 0.7 V | `TP513` with the card idle |
| MSVDD while held | if it is low, the plan's start state is different | `hold` + `TP513` |
| FB fall time | sets `pre` | one `k <pre> 0` shot + `trace` |
| U503 PGOOD threshold | a drop takes PEXVDD/NVVDD with it | depth steps at `TP514` |
| Manli positions | boardview is an MSI reference | Phase 0 continuity |
| Window persistence | the burn must happen in the same window | classify before and after the burn |

## 13. References

- uP9512P datasheet (uP9512-DS-F0001): pin 31 FB, pin 28 DAC, pin 29 EAP,
  OVP/UVP comparators, PWMVID network figure.
- MSI GeForce RTX3080 MS-V389 Rev6.2 boardview (`docs/`): `U503`, `R271`, `R328`,
  `R561`, `R562`, `R560`, `R584`, `TP510/512/513`.
- `docs/90hx-ga102-fuse-rescan.md`: gate values, FF bit map, burn plan.
- `docs/90hx-glitch-points.md`: tap points and the photos still to take.