# 90HX + Pico 2 PWMVID injector

Target card: Manli CMP 90HX (GA102, `10de:220d`), NVVDD controller uP9512P (U812)
Controller: RP2350B (QFN-80, 16 MiB flash); RP2350A boards are also supported, the only difference is the ADC pin

This document defines the injector wiring, components, soldering order, power-up order, and stock voltage calibration, and gives the safety rules (§8), the optional capture stage (§9), and the firmware and host tools (§10). Photographs of the tap points are in `90hx-glitch-points.md`; the prerequisites, records, and conclusions of the fuse goldilocks window experiments are in `90hx-goldilocks.md`; the goldilocks parameters for 90HX are not yet determined, see `90hx-ga102-fuse-rescan.md` — this document provides no glitch parameters.

## 1. Conclusions

- NVVDD on 90HX is controlled only by the 675 kHz PWMVID duty cycle on U812 pin39 (`PS_NVVDD_PWMVID_IN`).
- The uP9512P SMBus has no `VOUT_COMMAND`: datasheet Table 8 (0x01–0x3D) holds only configuration and readback, `VOUT(0x2D)` is read-only, and the `IICV` offset is positive only, 0–150 mV.
- The GA100 project ([pico-ga100vfi](https://github.com/dalzyu/pico-ga100vfi)) uses a four-wire "I2C SDA/SCL + PEX_RST" arrangement that does not carry over; that project's MP2888B PMBus timeline is invalid for 90HX.
- R972 must be removed, and the Pico 2 injects PWMVID on the U812 side; the Pico 2 is still the controller, but the firmware outputs a 675 kHz PWM and does not use I2C.
- Card-side ①②③ are all probes and can be disconnected at any time; R972 is removed and V0 is recorded (§6.2).

## 2. Wiring table

| Wire | Signal | Pico 2 | Card-side solder point | Inline component | Cable |
|---|---|---|---|---|---|
| ① | PWMVID output | `GP2` | R972 pin2 / U812 pin39 | R1 1k + R2 1.2k divider; R3 100Ω series | 30AWG |
| ② | `PEX_RST` | `GP22` | **slot-side `PEX_RST*`** back pad (CN5001 A11 / U54 pin2 / R711.1 net) | none, direct connection | 30AWG, shortest |
| ③ | NVVDD readback | **RP2350B: `GP42/ADC2`**; RP2350A: `GP26/ADC0` | `GPU_NVVDD_SENSE` | R4 1k | 30AWG |
| ④ | ground | `GND` | card GND | none | 24AWG |
| ⑤ optional | GPU PWMVID capture | `GP3` + `3V3` | R972 pin1 | R5 10k, R6 10k, Q1 BC847/2N3904 | 30AWG |

- Wire by GPIO number only; physical header positions follow the board silkscreen, and the header position of GP42 on RP2350B varies by board. If the board does not bring out GP42, pick any exposed ADC pin (GP40/41/43–47) and rebuild with `cmake ... -DPIN_NVVDD_ADC=<pin>`.
- R972 pin2 is the U812 side, pin1 the GPU side (`GPIO0_NVVDD_PWMVID`). After R972 is removed, pin2 is connected to U812 pin39 and open to pin1; confirm with a multimeter before soldering.
- All components sit on a Pico-side perfboard; on the card, solder wires only, no components.
- ⑤ is hardware provision only: the firmware defines the `GP3` pin but has no read code, and the capture stage takes part in no measurement (see §9).

## 3. Bill of materials

| Component | Specification | Qty | Purpose |
|---|---|---|---|
| R1 | 1 kΩ 1/4W through-hole | 1 | PWM divider upper arm |
| R2 | 1.2 kΩ 1/4W through-hole | 1 | Divider lower arm to Pico GND |
| R3 | 100 Ω 1/4W through-hole | 1 | Series into VID, limits fault short-circuit current |
| R4 | 1 kΩ 1/4W through-hole | 1 | ADC isolation |
| R5 | 10 kΩ 1/4W through-hole | 1 | Optional capture stage base |
| R6 | 10 kΩ 1/4W through-hole | 1 | Optional capture stage collector pull-up |
| Q1 | BC847 or 2N3904, TO-92 | 1 | Optional capture stage inverter |
| Perfboard | about 2×4 cm | 1 | Carries all components |
| Header | 2.54 mm 1×6 | 1 | Board-side interface (2.54 or 2.0 mm depending on the board) |
| Wire | 30AWG Kynar/enamel | ~1 m | ①②③⑤ |
| Wire | 24AWG | ~15 cm | ④ |
| Fixing | Kapton, heat-shrink, UV glue/hot glue | — | Strain relief |

All through-hole, no 0402/0603; the card is unmodified apart from removing R972.

## 4. Schematic

![90HX + Pico 2 injector](img/90hx-pico2-injector.svg)

Solid lines are the required four wires, dashed lines the optional capture stage.

## 5. Divider and levels

- High level: 3.3 × 1.2/(1.0 + 1.2) = 1.80 V.
- Output impedance: 1k∥1.2k = 545 Ω; 645 Ω with R3 100 Ω in series. The VID pin is high-impedance, and at about 15 pF τ≈10 ns, far below the 1.48 µs period of 675 kHz; **the divider changes amplitude only, not duty cycle**.
- GP2 load: 3.3/2.2k = 1.5 mA.
- uP9512P VID limits: VIL ≤0.6 V, VIH ≥1.2 V, tri-state 0.9 V typ/1 µs, abs max 6 V. 1.8 V/0 V has 0.6 V margin; with Pico 3V3 at about ±3% the high level is 1.75–1.85 V, still ≥1.2 V.
- Duty resolution: 150 MHz/222 = 675.7 kHz, 222 steps (current firmware configuration).

## 6. Soldering order and standards

### 6.1 Solder ③④ first (② optional, run the POST pre-check first)

If ② is soldered first, slot-less firmware holds the card in reset at power-up. If the slot does not show the device at POST, some BIOSes hide the slot root port as well, and `J`+rescan will not get it back. The power-up that records V0/baseline must keep the card visible at POST: the Pico stays at `rst=hz` (run `J` first, and the Pico must not lose power when the host reboots), or ② is disconnected during POST; reconnect ② / send `J` after the system is up.

1. `GPU_NVVDD_SENSE`: solder 30AWG to the sense point; R4 sits on the Pico side (photographs of the tap points are in the NVVDD section of `90hx-glitch-points.md`).

2. GND: solder 24AWG to the nearest screw hole/large GND pad; confirm continuity to the PCIe edge-finger GND with a multimeter.
3. ⑤ optional: solder to R972 pin1 in the same batch; leave empty if not fitted.
4. Label every wire (①–⑤); route the probe wires along the back, clear of screw posts/memory/fans, with a service loop.
5. Wrap the ends of ① and ② in Kapton separately; do not connect them at this stage.
6. Pre-check (recommended): with R972 still fitted and ① disconnected, ② can be connected first. The Pico holds reset during POST, the host can POST but does not see the card; some BIOSes hide the slot root port, and `J`+rescan does not help (see above). To enumerate, first let the card be visible at POST (Pico `rst=hz` / disconnect ②), then `J`/connect ② once up. If the host hangs at POST, fix that before removing R972.

### 6.2 Record stock voltage V0 (R972 fitted, ① disconnected; run `J` first if ② is soldered)

- A new board with no stock slot calibrates at power-up: GP2=30%, GP22 low.
- ② not connected: the card is unaffected and boots stock normally.
- ② connected: if the Pico holds reset during POST, `lspci` does not see the card, and some BIOSes hide the slot root port (see 6.1), so `J`+rescan does not help. Keep the card visible at POST per 6.1; once the system is up, send `release` (`J`) so the GPU re-runs the VBIOS boot (the state driverless V0 needs); if the card is enumerated, `J`+rescan re-enumerates it.
- Confirm `mode=calib rst=hz` with `pico_vid.py status` before recording.
- With `nvidia` not loaded (`blacklist nvidia` does not stop a setuid `nvidia-modprobe`; procedure in `90hx-goldilocks.md` §1) the card is post-boot idle; wait for the GPU to settle (≥30 s).
- `pico_vid.py record-v0 --out artifacts/90hx/v0.json`: 20 samples at 0.25 s intervals; spread ≤3 counts is stable; instability is an error, wait and rerun.
- Read `GPU_NVVDD_SENSE` once with a multimeter in parallel as a cross-check; note `mv`.
- **Do not** read the duty cycle through the NPN capture stage instead of this step (reason in §9).
- If `v` shows `mode=normal` (slot already stored): run `erase-stock` first (pulls reset low, GP2=30%), then `J` (② disconnected), then record.
- Immediately after recording, save a driverless baseline: `sudo /usr/bin/python3 scripts/scan/ga102_row_dump.py -o artifacts/90hx/baseline_before_mod.json` (full dump of 768 rows; the card must be enumerated and the driver empty; writes are limited to FUSEADDR/FUSECTRL CMD_READ). `modprobe -r nvidia` clears memory-enable in the PCI `COMMAND` register; if the driver was just unloaded or `resource0` reads all 1s, run `sudo /usr/bin/python3 scripts/glitch/ga102_classify.py --bdf <bdf> --compact` first (it writes BAR0 back and sets MEM), then dump; if auto-finding the card fails, pass the BDF explicitly.
- Power can be removed once recording is done. `p` changes only the current session state and does not write flash; the next power-up "no slot → reset low + 30%" comes from the firmware boot logic and needs no prior `p`.

### 6.3 Remove R972

- 0402 0Ω. Heat both pads with two irons and lift straight up, or hot air at 350°C with a small nozzle and Kapton shielding the neighbouring 0402s.
- Clean with solder wick, inspect the pads under magnification; do not blow neighbouring parts away.
- After removal confirm: pin2 ↔ U812 pin39 connected; pin2 ↔ pin1 open. Photographs of the tap points are in `90hx-glitch-points.md` (R972 / PWMVID section).

### 6.4 Solder ① (and ② if not yet soldered)

- Pre-tin 30AWG, solder ① to the R972 pin2 pad and ② to the `PEX_RST*` pad; fix with Kapton + UV glue.
- Leave pin1 empty (unless fitting the optional capture stage of §9).
- Soldering must be done with the whole machine powered off; afterwards restore the probe wires and reinstall the card.
- On this power-up the firmware starts with GP2=30% and PEX_RST low (slot-less default); the card is held in reset and will not attempt to boot at 30%. Normal startup resumes only after calibration is written with `w`.

### 6.5 Static checks (Pico powered off, card-side probe wires disconnected)

| Measurement | Expected |
|---|---|
| GP2 → GND | ≈2.2 kΩ (R1+R2) |
| VID terminal → GND | ≈1.3 kΩ (R3+R2) |
| GP22 → GND | high-impedance (no short) |
| Between wires | no short |

With the card connected these resistances are affected by on-card nets; measure with the card-side powered off and the probe wires disconnected.

## 7. Power-up and V0 calibration

### 7.1 Pico only

- Card-side probe wires disconnected. The VID terminal should output 675 kHz.
- With a scope: look for a 0–1.8 V square wave.
- Without a scope: read the averaged divided voltage on a multimeter DC range = 1.8 V × duty (e.g. duty 40% → 0.72 V); a multimeter with frequency/duty ranges also reads it directly. Multimeter bandwidth is limited, so this is a sanity check only; the exact duty follows the firmware CCR.
- GP22 must never show a high drive; firmware mode decides between low (card held in reset) and high-impedance, but neither may output high.
- **Capture self-check (no card)**: `glitch --dip 60 --pw 50 --gap 50 --pulses 1 --delay 100 --post 200` should return `trace=ok rst=held steps=5` (in calib mode `g` does not release reset); `--delay 1500` also returns `trace=ok`. Then `trace --out trace.json`; the header should be `n=6502 first=0 t0=501 ns_per=2001 over=0 ring=16384` and the samples reasonable noise, not all 0/all 3FF. On `trace=off` or `err capture-window-lost`, reflash/troubleshoot first; do not try it on the card. If nvidia is bound to the 90HX, prefix the subcommand with `--allow-driver-bound` (①/② must be disconnected); `record-v0`/`calibrate` are not covered.
- **Self-check pass criteria** (all must hold before the card is connected): `status` shows `ccr=67`, `rst=low`; GP22 high-impedance can be verified; ADC 0/full-scale correct; with `set 67/200` the average voltage on ① changes proportionally; `g` returns `trace=ok` and `trace` has a non-empty window.

### 7.2 Stock calibration (ADC servo)

`pico_vid.py calibrate --v0 <counts> --persist --refine` runs steps 1–13 in order; the mapping follows.

Run the ② self-check before calibrating: after `j` the card-side live config (first 2 bytes of `sudo setpci -s <bdf> 00.w` or `/sys/bus/pci/devices/<bdf>/config`) should be `ffff` and the root port `LnkSta` `DLActive-`; after `J` it should be `10de:220d`, `DLActive+`. **But an x1 riser that drops its own link also shows config all FF, so a config flip alone does not prove ② works**: with `j` both card-side `PEX_RST*` and Pico-side GP22 should read 0 V to GND, with `J` both 3.3 V. No flip/wrong level = the low level is not reaching `PEX_RST*`; fix ② first. Do not run `p`/`calibrate` at that point (the card would keep running at the 30% low voltage). If contact is doubtful, clamp a jumper from Pico GP22 straight to the card pad, bypassing the perfboard/probe.

Reset chain [inferred] (boardview): slot `PERST#` (CN5001 A11) = `PEX_RST*` (3.3 V) → U54 (`u_and_2in`, VCC=`3V3_SEQ`, pin1 tied to VCC as a buffer; R712 100 k pull-down) → `PEX_RST_AND*` (U811 pin1/2, R711.2) → U811 (VCC=1V8, buffer; R987 100 k pull-down) → `PEX_RST_BUF*` → GPU ball BT28; R711 (0 Ω) bridges the U54 input and output and its population is unmeasured. Both 100 k pull-downs fail safe to "reset asserted": if either stage has no output the GPU is held in reset and cannot be "released". **The probe may only go to the slot-side `PEX_RST*`**: it is driven push-pull by the host, so a direct-connection GP22 pulling low contends with the host (the node sits at 1.5 V, see `90hx-goldilocks.md` §2.7); `PEX_RST_AND*`/`PEX_RST_BUF*` are push-pull outputs and must never be probed. Level criteria: slot-side `PEX_RST*` should be 0 V with `j` and 3.3 V with `J`; U811 input/output is 1.8 V logic. Reference the probe tip to a card GND screw.

Card-side tap points for ①②③ (boardview crops and photographs) are in `90hx-glitch-points.md`.

**With the link down `lspci` may still list `10de:220d`** (the sysfs entry is not cleared), so that is not proof the card is online; judge by whether the first 4 bytes of `/sys/bus/pci/devices/<bdf>/config` are `ffffffff`. `rst-test` performs this pre-check and reports "link already down" instead of sending a reset.

① self-check: with the card in reset, `set 120` should raise the ADC to about 1094 (881 mV), `set 67` lower it to about 794 (640 mV) (measured 796 within 2 s), `set 90` return 926; a static ADC means the ① probe is not contacting (R972 pin2 / U812 pin39). While held in reset the uP9512P cannot sink current, so the 30% droop relies on GPU leakage/load discharge; after `p`, `calibrate` polls the ADC and requires it below `v0-20` counts (`--prepare-timeout`, default 10 s) before servoing, otherwise it errors and does not persist — this is exactly the gate that prevents "30% did not droop, servo returns OK at gap=0, wrong CCR written into stock". If a droop is clearly slow one time, check ① first, or use `--release-first` (the GPU discharges while running; one low-voltage boot).

1. `p`: GP2=30%, GP22 low, the card stays in reset. A new board already powers up in this state with no slot; `p` just re-aligns.
2. Connect Pico USB to the same host (prefer a standby-powered port or a powered USB hub) and confirm the Pico is powered first.
3. Power the card. Before PGOOD the uP9512P ignores PWMVID and outputs the boot divider; step only after the rail is stable.
4. Change one step first and confirm the ADC follows (>2–3 LSB). If the rail is up but the ADC does not move, wait for PGOOD/VID takeover and do not keep stepping up; if `s` shows rail≈0, take the fallback in this section with `--release-first`.
5. Step toward V0 (upward from 30% initially; downward when the idle recheck is above V0), 100 ms per step; target window |ADC−V0| ≤2 LSB. One step may exceed the window, so take **the step closest to V0** (back off and compare if you overshoot); do not oscillate up and down to hit 2 LSB.
6. Step back immediately when the ADC exceeds V0+20 mV; do not start from a high duty.
7. Note the CCR once the servo converges; do not write flash before `w`.
8. `J` releases `PEX_RST` and the card boots at the current voltage; **the host may not have enumerated this card during calibration, which is normal** (it did not take part in POST while held in reset).
9. Wait for the GPU to settle (`wait_stable_idle`: 4 consecutive readings within ≤2 counts, 30 s maximum). The reset state is unloaded and idle has load/load-line; if |ADC−V0| >5 counts, fine-tune with the same servo at idle (`--refine`); the idle value is final.
10. `w` writes flash and releases reset, the state switches to normal.
11. **Cold-reboot the host** (if no driver is loaded after `w`, a reboot will not load nvidia): the Pico starts normally on `stock_ccr` (GP22 high-impedance) and the card is enumerated at POST. `lspci -nn` shows `10de:220d`; `ga102_classify.py --bdf ... --compact` should still be locked (window not open); `ga102_row_dump.py --readonly` matches the baseline.
12. `pulse` (100 ms low pulse) test: if `lspci` loses the card after release, `echo 1 > /sys/bus/pci/rescan`; `ga102_classify.py` writes the BAR0 address back and re-enables memory decode. Then run `--readonly` against the baseline.
13. Only then start shallow, short duty-cycle perturbations (`glitch --dip <stock-4> ...`), `classify` after every shot; confirm the dip is visible in `trace` first, then go deeper.
    - `g` in calib mode only captures and does not release `PEX_RST` (trailer `rst=held`); with the card connected, run `w` to enter normal before `g`, otherwise the card will not boot.
    - `classify` reports link down: **do not send the next shot**. Wait 1 s and retry once; if still down, rescan/cold boot, then `classify` the current state first. campaign also stops here (it will not reset a possibly opened card with extra pulses).

- If `s` shows the rail up (e.g. 0.5–0.7 V) but `c` reports `NOT_FOLLOWING`: manually `d <current+10>` then `s` to confirm the VID path actually works; only ten steps with no movement means a PGOOD/EN problem — a single step not moving may just mean the step is smaller than 2 counts.
- The servo uses the same ADC in the same session, cancelling ADC gain/offset and multimeter cross-instrument error.
- To recalibrate an already calibrated card: `erase-stock` first (erase slot, PEX_RST low, GP2=30%), then follow this section; a new board with no slot enters calib at power-up.
- uP9512P ignores PWMVID before PGOOD (datasheet PWMVID Function); wait for PGOOD/rail stability before stepping.
- V0 holds only when driverless and post-boot idle; under load the voltage follows load-line and is not a reference.
- The main path is **calibration while held in reset**: the uP9512P PGOOD is its own output and is independent of the GPU `PEX_RST`; as long as the board VRM EN does not depend on the GPU booting, the rail still comes up from the boot divider while held in reset, PGOOD goes high, and the rail then follows the 30% duty. This is a board-level assumption, judged by an actual `s` reading (GA100 only proves the rail does not drop within 1 ms of reset, not that it holds indefinitely).
  - `p` → `s`: the rail should be up; the first-step following check in `calibrate` should pass.
  - Fallback condition: `s` measures rail ≈0 (or `c` reports `NOT_FOLLOWING` on the first step with the ADC stuck at 0), meaning this board's VRM enable really depends on the GPU booting (an unverified board-level difference; do not guess thresholds). Then use `calibrate --release-first`: let the GPU attempt one boot at 30% (it may hang GFW at low voltage), servo to V0, then restart with an `r` pulse; recovery is reset/cold boot, not repeated glitches. If `lspci` does not see the card after `r`, rescan/cold boot before judging; do not retry `g` immediately.
- For finer voltage than one step, dither between adjacent CCR values in firmware to subdivide the average duty; get integer steps working first.

### 7.3 Host requirements during calibration

During calibration and glitch experiments the GPU must have no driver bound: a voltage initialized by the driver is not the glitch-time state, and BAR0 reads/writes also contend with the driver. Isolation steps (`modprobe -r nvidia*`, removing the setuid bit from `nvidia-modprobe`), isolation verification, and the x1 link criteria are in `90hx-goldilocks.md` §1.

## 8. Safety rules

- **Power sequencing**: Pico USB must come from the same host/same supply domain as the 90HX; the Pico must be powered first and already output the correct duty before the card VRM is enabled. If the USB port powers up with the host, prefer a standby-powered USB port or internal USB; otherwise the Pico and the card power up together, and the Pico pulling reset low within ms while the VRM PGOOD also takes ms leaves a short window. After the first power-up, run `status` to confirm `rst=low`; if unsure, run `p` once and continue. Never unplug the Pico or the probe wires while the card is powered. With the Pico unpowered, R2 pulls VID to 0 V, the uP9512P sees 0% duty, and NVVDD droops.
- **Do not reset or power-cycle the Pico during calibration**: with no stock slot, a reset returns to calib (GP2=30%, PEX_RST low) and the card is held in reset; only after `w` does a reset restore normal startup on `stock_ccr`. Run `w` first after calibration, then continue. USB re-enumeration does not change state, but power loss/reset does.
- **Driverless is not "driver unbind"**: during glitch/V0 the `lspci -nnk` driver must be empty; an nvidia bind re-locks the VRM and BAR0 access contends with the driver. Steps in `90hx-goldilocks.md` §1. `campaign --execute` checks `/sys/bus/pci/devices/<bdf>/driver` before starting and refuses when bound.
- **GP22 never drives high; a direct connection does no long `hold`**: it only outputs low or releases high-impedance. The slot-side `PEX_RST*` is driven push-pull by the host at 3.3 V; with a direct connection, GP22 pulling low contends with the host: the PCH slot node sits at 1.5 V (verbal report) and cannot reset the card; on a PEG slot, `hold` can drive config to all `FF`, but root port DLActive keeps toggling during `hold`. The firmware sets no drive strength for GP22 (default 4 mA); the actual sink current has not been measured, but it operates outside the nominal point of that setting, stressing both the Pico pin and the host PERST# driver. A series diode on the GPIO only blocks reverse voltage and does not limit this sink current.
- **1V8 is not a clean voltage knob**: `1V8` also supplies U811 (the `PEX_RST_BUF*` buffer; if it fails, the 100 k pull-down on R987 keeps the GPU in reset), U2, M6–M12, and the GPU 1.8 V IO/PLL/AFE balls. The first measured sign of a 1.8 V droop is the reset being released by coupling (`90hx-goldilocks.md` §3); too deep a droop can also stop the GPU from booting ("no sense events") — neither is a goldilocks window; that boot accumulated 158 AER Correctable entries. Before each series-resistor step, confirm the steady voltage on C61587 with a multimeter.
- **R972 must be removed**: do not drive in parallel on a node that still has R972. Do not drive the GPU-side pad directly with 3.3 V.
- **Do not add** pull-ups, clamps, or extra capacitance to the VID net; the divider is the only load.
- **1.8 V domain**: uP9512P VID abs max is 6 V, but the net is designed for 1.8 V; the divider output is 1.8 V. Do not use a "series resistor" without a lower arm as a divider.
- **Never connect TP514 to GND or a low-impedance source**: with R93 fitted that commands U4 to boost (limit depends on OVP, unmeasured); with R93 open it injects current straight into the GPU BP44 sense pin. Both are forbidden.
- **No crowbar while the current limit is unknown**: both bucks have OCSET = 6.81 k, and the current limit needs the controller manual; before that is known, a crowbar only enters current limit/hiccup with uncontrolled edges.
- **No probe writes to unknown BAR0/config offsets**: BAR0 `0x700`/`0xFF8` already read back all 1s or `0xbadf5040`, and `0xbadf1020` is the sentinel for an unmapped page; after a probe write, all 1s/sentinel readback cannot tell whether the write took effect and makes the window unreadable. Write only fields with header definitions; if a write does not read back, run `r`+classify first.
- **Solder with power off**: ESD mat, wrist strap; discharge before soldering.
- **Fuse writes**: `PLM` is RW1C — writing 1 clears the enable bit, and writing the original value back has no effect; only `PEX_RST`/cold boot restores it. One probe write of `0xFFFFFFFF` during experiments cleared 11 PLMs, so no flow writes PLM (the XVE PLM at config `0xFF8` is the same kind). The live value of `PLM_FUSEWDATA` (0x8200F4) is obtained once per driverless power-up. `ff_burn_probe.py` is the only script that writes fuses; this document authorizes no fuse writes. The PMGR I2C2 PLM is read-only at level 0 and `OPT_SECURE_PMGR_I2C2_WR_SECURE=1`; do not write it or its PLM; before tying the Pico into TP501/TP503, measure the level, add a 100 Ω series resistor, hold the GPU in reset, and read only.
- **Reading validity**: `DSOV` accepts only 0/1; all 1s, `0xbadf1020`, `0xbadf5040` mean BAR0 is unreadable; an endpoint config of all `FF` may be reset or a self-inflicted x1 link drop. classify must run with the link up; do not write while BAR0 is unreadable.
- **Do not reuse GA100 parameters**: `354/-60/198/150/117` belong to GA100 + MP2888B; 90HX has no goldilocks parameters yet.
- **Fallback: the rail does not move while held in reset** (boards whose VRM EN depends on the GPU booting): `J` releases reset, wait for the rail to come up and the GPU to boot (it may hang at low voltage); use `set`/`servo` to bring the ADC to V0; `p` pulls reset low again, then `J` lets the card boot cleanly at V0; then recheck per §7.2, steps 9–13, and `w`. This path costs one low-voltage boot attempt that may hang GFW; recovery is `p`/cold boot, not repeated glitches. `campaign` does not take this path automatically.

## 9. Optional capture stage (hardware provision only)

- Status: the firmware defines the `GP3` pin but has no read code; the stage is not wired into the firmware and takes part in no measurement or decision.
- Purpose (provision only): tell whether the GPU still drives PWMVID after reset (present/absent, frequency, edges), **not for reading the duty cycle**.
- Circuit: R5 10k from R972 pin1 to the Q1 base; emitter GND; collector to GP3, R6 10k collector→3V3. Logic inverted.
- Not used to calibrate stock voltage: a saturated BJT at 675 kHz (1.48 µs period) can have hundreds of ns of storage time, biasing the duty reading high by ten to thirty-odd percent; setting a fixed voltage with it would set NVVDD wrong. Use the ADC servo of §7 for the stock reference.
- If true duty measurement or pass-through is needed later: use a proper 1.8 V level translator (74LVC1T45 + local 1.8 V LDO) or a comparator; or add a Baker clamp (BAT85, anode base/cathode collector) to the NPN stage and verify with an oscilloscope. The NPN stage is not good enough for pass-through.

## 10. Firmware and host tools

Firmware is in `firmware/90hx/` (`board.h`, `pwmvid.c`, `CMakeLists.txt`), the host side in `scripts/glitch/`: `pico_vid.py`, `ga102_classify.py`, `campaign.py`, plus the experiment helpers `fb_sweep.py` (1V8 FB injection sweep, log to `artifacts/90hx/fb_sweep.jsonl`), `dl_probe.py` (root port DLActive observation), `open_drain_check.py` (DLActive acceptance during a 1V8 droop), `pex_check.py` (GP5 static PEX check). All need no driver, the link up, and `sudo` (the serial device is `root:dialout`).

- Pins: `GP2` PWM output; `GP22` reset; **RP2350B reads back on `GP42/ADC2` (RP2350A uses `GP26/ADC0`)**; `GP3` hardware provision only (firmware defines the pin, no read code); `GP4` 1V8 FB injection; `GP5` PEX_DVDD actuator; `GP0/GP1` read-only I2C. `GP4/GP5` are high-impedance with internal pull-ups/downs disabled when off: with the series-diode arrangement, high-impedance is off; a PNP high-side build needs an extra 10 k pull-up.
- Normal startup (valid slot): reads `stock_ccr` from flash, `main()` sets GP2 on its first line, before USB/stdio; GP22 high-impedance.
- Slot-less power-up: GP2=30%, GP22 low; with ① unsoldered, `J` lets the card boot stock to record V0.
- Calibration (`p` or `e`): GP22 low, GP2=30%; `c <v0>` servos, `w` writes flash and returns to normal; `e` erases the slot and enters calibration.
- `GP22`: outputs low or releases high-impedance only; never drives high.
- PWM: 150 MHz / 222 = 675.7 kHz; duty = CCR/222; the divider does not change duty.
- ADC: 12-bit, 3.3 V reference; 100 ms average.
- During `g` the ADC captures into a DMA ring buffer (32 KiB / 16384 samples, about 2 µs/sample), best-effort: if the capture fails to start, `g` still runs and the trailer says `trace=off`. `y` dumps the samples by absolute index — 1500 before and 6000 after t0 (t0 = PEX_RST release); the header `first`, `t0`, `ns_per` give the time axis.
- The capture window is 1500 samples before t0 (about 3 ms) / 6000 samples after (about 12 ms); `y` prints only the samples still in the ring buffer and clips the rest (`n`/`first` reflect the clipping); that is not an error. Only t0 falling outside the ring (about 16384 samples ≈ 32 ms) reports `err capture-window-lost`: `g --post` above about 20 ms triggers it (it waits another 12 ms after the last step before stopping DMA); `--delay` above 3 ms only clips the early window. The glitch itself still runs, just without a complete waveform.
- Serial commands (shared with `pico_vid.py`, locked by `test_fw_host_contract`):

| Command | Function |
|---|---|
| `v` | Status: clock, mode, wrap, ccr, duty, adc, mv, stock, flash validity, rst |
| `d <ccr>` | Set duty (2..219) |
| `s` | ADC 100 ms average |
| `c <target_counts>` | Step toward the target in both directions (up initially, down allowed at idle); first-step following check; returns the closest step |
| `p` | Enter calibration: GP2=30%, PEX_RST low |
| `e` | Erase the stock slot and enter calibration (GP2=30%, PEX_RST low); the 12-byte slot readback must be all 0xFF, otherwise print `err stock-erase-failed`, do not enter calib, do not touch PEX_RST |
| `j` / `J` | PEX_RST held low / released high-impedance |
| `r` | PEX_RST 100 ms low pulse |
| `g <dip_ccr> [pw gap pulses delay post]` | One glitch plus ADC capture; default 50 50 3 117 200 (µs); t=0 is the PEX_RST release edge (calib mode marks only, no release); the first dip is at t=−`delay`, the dip train may extend past the release; the reset low always precedes the first dip: for `delay` ≤900 it is fixed at t=−1000 µs (the default 117 takes this path), for >900 it is t=−(delay+100) µs; clamps `pw`/`gap` ≥5, `pulses` 1..16, `delay` 0..5000, `post` 0..100000; trailer `glitch done dip=… steps=… trace=ok\|off rst=hz\|held` |
| `w` | Write the current CCR to flash, read back from XIP and verify magic/version/ccr/sum; on failure print `err stock-write-failed` and leave stock/mode/calib unchanged, do not touch PEX_RST; on success release reset and switch to normal |
| `y` | Dump the ADC capture of the last `g` (`first`/`t0`/`ns_per`/`over`/`ring`, t0=PEX_RST release) |
| `b` | Reboot into BOOTSEL |
| `z <a_ns> <b_ns> <c_ns> [n]` | ns-level PERST# shaping: low a → n × (release b, low c) → release; `n=0` is a single low pulse of width a; a/b/c 0..100 ms, n 0..16 (default 1); calib mode does not release (`bmeas=0`); echoes `a/b/c/n/ameas/bmeas/cmeas` (firmware measurement of the first segment, including loop overhead) |
| `k <pre_us> [post_us]` | 1V8 FB injection (GP4 high = injection): inject for `pre` µs; with `post`>0, release PEX_RST first and then hold the injection for `post` µs; `=0` leaves reset alone; 0..30 s |
| `m <delay_us> <hold_us>` | Release PEX_RST first, then inject on GP4 for `hold` µs after `delay` µs; 0..30 s |
| `x <delay_us> <width_us> [hold_us]` | Release PEX_RST first, then raise GP5 for `width` (1..100 ms) after `delay`, optionally hold for `hold`; delay/hold 0..30 s |
| `n <hold_us>` | Raise GP5 for `hold` µs only, PEX_RST untouched; 0..30 s |
| `i s` / `i r <addr> <reg> [n]` / `i f <hz>` / `i q` | Read-only I2C (GP0/GP1): scan, read register, set clock, release pins |

- Host subcommands (25): `status`, `adc`, `set`, `servo`, `hold`, `release`, `pulse`, `persist`, `prepare` (= `p`), `erase-stock` (= `e`), `glitch` (= `g`), `runt` (= `z`), `fb-inject` (= `k`), `rst-inj` (= `m`), `crowbar` (= `x`), `pex-inj` (= `n`), `rst-test` (pre-checks the link, then `hold`→config all FF→`release`→poll for recovery), `trace`, `i2c-scan`/`i2c-read`/`i2c-baud`/`i2c-release`, `bootsel`, `record-v0`, `calibrate` (`prepare` internally first).
- `z` timing uses the 16-bit counter of the idle PWM slice 0 (150 MHz, 6.67 ns/tick, extended to 32 bits in software); the RP2350 DWT has no cycle counter (`DWT_CTRL.NOCYCCNT=1`, per the source comment). Measured: segments requested ≤680 ns land at 946–2006 ns; 1.5–6.8 µs run 14%–41% long; ≥10 µs is within 10%; the source of the edge jitter is not located.
- Host guards: when `10de:220d` has a driver bound, every state-changing command (`set`/`servo`/`hold`/`release`/`pulse`/`persist`/`prepare`/`erase-stock`/`glitch`/`runt`/`fb-inject`/`rst-inj`/`crowbar`/`pex-inj`/`rst-test`/`record-v0`/`calibrate`) fails immediately and exits 1 (`--allow-driver-bound` is only for Pico bench self-checks with ①/② disconnected; `record-v0`/`calibrate` require no driver even with the flag), and the other read-only commands still work; `calibrate` sends the read-only `v` first and requires `flash=none` (otherwise it points to `erase-stock` and sends no state-changing command when refusing); after `p` it requires the 30% rail to drop below `v0-20` counts before servoing (`--prepare-timeout`, default 10 s), otherwise it errors and writes no slot; `record-v0` requires `flash=none` and `rst=hz`. `glitch` parses the `glitch done` echo and errors if any of `dip/pw/gap/pulses/delay/post/steps/trace` is missing.
- Host dependencies: `pyserial` (`python3 -m pip install --user pyserial`; as root use `apt install python3-serial`); `tests/` use FakeLink and do not need it.
- `/dev/ttyACM0` is `root:dialout`; if the user is not in the `dialout` group, use `sudo /usr/bin/python3 scripts/glitch/pico_vid.py ...`.
- Build (default `pwmvid_2350b`, RP2350B / 16 MiB): `PICO_SDK_PATH=... cmake -S firmware/90hx -B build -G Ninja && ninja -C build`; RP2350A boards add `-DPICO_BOARD=pico2` and the ADC switches to `GP26`. SDK 2.3.1 UF2 needs picotool; offline, prebuild picotool 2.3.1 and pass `-Dpicotool_DIR=<prefix>/picotool`.
- Build artifacts (`arm-none-eabi-gcc 14.2.1` + `pico-sdk 2.3.1`, zero warnings for both board types):
  - RP2350B (active-high, matching the series-diode arrangement): builds `pwmvid.uf2`, release copy saved as `90hx-pwmvid-2350b.uf2` (the same file as `90hx-pwmvid.uf2` and `90hx-pwmvid-2350b-diode.uf2`), 144,384 B, SHA-256 `db21f031cc2b57b0231aa0398fd59feea82a15858ec3f9f3222dd16662e8bf3e`. Source default `FB_INJ_ACTIVE_LOW=0` (diode/N-MOS); a PNP high side needs a separate explicit `-DFB_INJ_ACTIVE_LOW=1` build.
  - RP2350A: builds `pwmvid.uf2`, release copy saved as `90hx-pwmvid-rp2350a.uf2`, 143,360 B, SHA-256 `86138224d16c7e0d3d16a458d7cb96b942dff42ce47ce9ad52a0f8a3ba393a21`; build only, not run on a board. That artifact contains only `i`/`k` (`k` capped at 2 s) and defaults to active-low, differing from the current source command set and default polarity.
  - On-board smoke test on the B board (card installed, Pico normal): `status` normal/valid/stock=90/rst=hz; `runt --a-ns 1000000 --b-ns 0 --c-ns 0 --n 0` → `ameas=1000873`; `--a-ns 1500/3300/10000` → `ameas=1786/4226/10860`; `--b-ns 1000 --c-ns 2000` → `bmeas=1166 cmeas=2126`; segments requested ≤680 ns measure 0.9–2.0 µs.
- Verdict: `ga102_classify.py`'s four hard gates are `DSOV=0`, `CRC_STATUS.H0=5`, `PLM_FUSECTRL=0xFFFFFFFF`, link; `--burn-ready` additionally requires all 16 aliases 0 + `WDATA_WR_SECURE.bit0=0` + `SBFE.bit0=0`, and any missing register makes `burn_ready=null`. `--from-json` takes data from the dump's `named/shadows/regs` and lists missing items in `missing`. `restore_config` writes the high 32 bits for a 64-bit BAR as well (`IORESOURCE_MEM_64`). `--force`: with `--bdf` it skips the GA102 family check; when auto-finding the card it also scans non-display-class devices (still requires `PMC_BOOT_0[31:24]==0xB7`). Live errors/unreachable link exit 1; `--exit-code` only controls the exit code for "not goldilocks / not burn-ready". Full dumps still use `ga102_row_dump.py`. [pico-ga100vfi](https://github.com/dalzyu/pico-ga100vfi)'s `classify.py` is GA100-only; do not use it.
- `ga102_row_dump.py --readonly` does not write the sysfs `rom` and does not compute a ROM fingerprint (`metadata.rom_sha256_note` explains why, `restore_ok=null`); it does not call `nvidia-smi` when driverless; `--force` also relaxes the display-class filter; `restore_ok` requires `FUSECTRL`/`FUSEADDR`/`DEBUGCTRL` all back to before. There are 72 shadow labels (`PLM_DEBUGCTRL` at 0x8200E0).
- campaign defaults to dry-run; only `--execute` opens the serial port and BAR0. Before starting it requires `mode=normal`, `flash=valid`, `rst=hz`, no driver; each JSONL line appends the firmware's effective values `eff_dip_ccr/eff_pw/eff_gap/eff_pulses/eff_delay/eff_post` and `steps` alongside the requested parameters (the firmware clamps, so they may differ); on a link drop it retries classification once and never sends an extra pulse, and stops if that still fails.

## 11. Relation to [ga100vfi](https://github.com/kate-land/ga100vfi) P8/P9

- P8/P9 are bench fixtures: `J1.1` GPU_PWM_1V8 input, `J1.2` VRM_PWM_1V8 output (100Ω series), `J1.3` NVVDD_SENSE (0–1.2 V, 2:1 divider), GND; 1.8 V IO, 675 kHz.
- P8/P9 do not drive `PEX_RST`; in PASSIVE they output Hi-Z. Their bench documentation states "full-intercept, not a native bypass"; with R972 removed, PASSIVE leaves the uP9512P VID floating. Do not connect to a live card without fallback/qualification.
- The Pico-only approach here does not use P8/P9. If P8/P9 are used on the bench, `J1.1/J1.2/J1.3/GND` go to the same card-side points; `PEX_RST` is still driven by the Pico `GP22`, and there is no hardware trigger between the two boards — USB command-level synchronization is ms jitter and cannot make a µs window.

## 12. Open items

- 90HX stock NVVDD is measured: CCR 90 (40.54%) → 926 counts / 746 mV (idle after a driverless VBIOS boot; `artifacts/90hx/v0.json`); the uP9512P voltage step follows from the servo data of adjacent CCR values.
- The 1.8 V divider and the actual uP9512P VID waveform/edges: within datasheet limits, not measured on the card.
- `PEX_RST` held low across power-up and host enumeration after release: not measured on 90HX; rescan/reboot when it does not enumerate.
- NPN capture stage: hardware provision only, the firmware has no GP3 read code; the storage-time error is inferred and needs a scope measurement.
- DMA capture is measured on the RP2350B: `trace=ok`, `ns_per=2001`, `t0=501`, window 6502 samples, `over=0`; the offset of the actual reset edge from `t0` is not measured on the card.
- The `trace=off` trigger condition (DMA channel unavailable) is not measured.
- The x1 riser has hit a link drop while driverless idle (see `90hx-goldilocks.md` §1); recheck `LnkSta`/`DLActive` after long driverless idle, and a down link can only be recovered by power-cycling.
- The judgement and assumptions of the goldilocks experiments are in `90hx-goldilocks.md` §3; 90HX has no hit parameters yet.

## 13. References

Repository paths and public references follow.

- `docs/90hx-glitch-points.md`: R972, `PEX_RST*`, `GPU_NVVDD_SENSE` locations; R972/U812 is a 1.8 V net.
- Factory `SEL_VID_PWM` is 675 kHz: NVVDD on 90HX is controlled by this PWMVID. GA102 has a fuse macro supply switch `NV_PGC6_BSI_FUSEPS18_CTRL` (GA100 does not); MODS toggles it only around burning (see `90hx-goldilocks.md` §2.4).
- uP9512P datasheet (uP9512P-DS-F0000): Pin 39 VID/PWMVID; Table 8 (0x01–0x3D); Electrical Characteristics (VID VIL ≤0.6 V, VIH ≥1.2 V, tri-state 0.9 V typ/1 µs, Other Pins −0.3–6 V).
- [pico-ga100vfi `firmware/board.h`](https://github.com/dalzyu/pico-ga100vfi/blob/main/firmware/board.h): `PIN_PEX_RST=22`, `PIN_NVVDD_ADC=26` (RP2350A).
- [pico-ga100vfi `firmware/pwmvid.c`](https://github.com/dalzyu/pico-ga100vfi/blob/main/firmware/pwmvid.c): PEX_RST only pulled low/released high-impedance; the existing implementation is I2C-only.
- The GA100 project's PWMVID sequence plan ([ga100vfi](https://github.com/kate-land/ga100vfi), the public repository holds only a README): `PWM_HZ=675000`, 240 ticks.
- The GA100 project's bench acceptance documentation (same repository, unpublished): J1 mapping, 1.8 V IO, bench limitations.
- Register names, addresses, and sense/PLM semantics: the NVIDIA internal SDK driver tree (leaked material, not in this repository), `dev_fuse.h`, `dev_gc6_island.h` under `integ/gpu_drv/stage_rel/drivers/common/inc/hwref/ampere/ga102/`; the fuse accessor sources (`ga10xfuseaccessor.cpp`, `amperefuseaccessor.cpp`, `lrfuseaccessor.cpp`) also come from that tree's MODS `gpu/fuse/hwaccess/`.
