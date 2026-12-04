# 90HX MSVDD glitch: tap points

Boardview coordinates are MSI MS-V389 Rev6.2, bottom side, in mil; they are a
reference, not a measurement of the Manli card. Every point below is confirmed
with the meter before it is used. Wiring and levels: `90hx-msvdd-glitch.md` §2.

## 1. `PEX_RST*` pad (②)

- Net: slot-side `PEX_RST*` (CN5001 A11), 3.3 V push-pull, high-Z at rest.
- Point: the bare probe pad on the slot side of the card, beside `U811`
  (red circle in the photo).
- Meter, card unpowered: the pad is not shorted to GND or to 3.3 V.
- Use: `GP22` drives it low or leaves it high-Z. Never drive it high.

![PEX_RST probe pad](img/07_pex_rst_probe_pad_photo.jpg)

## 2. `TP510` / `TP513` / `TP512` row (③)

- Nets: `TP510` = `GPU_NVVDD_SENSE`, `TP513` = `MSVDD_SENSE_GPU`,
  `TP512` = `MSVDD_SENSE_RTN`.
- Boardview: `TP513` at (3526.8, 323.7) mil; the three vias are 1.27 mm apart.
- Meter, card unpowered: `TP513` to any MSVDD capacitor about 100 Ohm
  (`R314`); `TP510`, `TP513`, `TP512` not shorted to each other.
- Use: ③ on `TP513` only. `TP510` is the NVVDD cross-check, `TP512` the
  return.

![TP510/TP513/TP512 via row](img/10_tp_row_photo.jpg)

## 3. `R568` / `U503` area (①)

- Nets: `R568` pad 1 = `GPIO28_MSVDD_PWM_VID` (GPU side); pad 2 = `U503`
  pin 39 `PS_MSVDD_PWMVID_IN`.
- Boardview: `U503` at (6097.7, 1442.8) mil, on the back side about 15.7 mm
  from `U812` toward the PCIe edge; `R568` at (6240.2, 1366.1) mil, between
  `R557` (10 k to 1V8, 65 mil away) and `R559` (10 k to GND, 32 mil away).
- Meter, card unpowered, before removal: `R568` = 0 Ohm.
- Meter, after removal: pad 2 continuous to `U503` pin 39, `R557`, `R559`;
  pad 1 open.
- Use: remove `R568`, solder ① to pad 2 only.

![R568 and R570 around U503](img/11_r568_r570_area_photo.jpg)

Stock card, back side, before any wire: `R568` (lower-left arrow) and `R570`
(upper-right arrow) around `U503`. Wire ① goes on `R568` pad 2 after removal;
the direct build bridges `R570`. Both points are in this one frame.

## 4. `R570` / `C550` area (direct network)

- Nets: `R570` (6.19 k) sits between `PS_MSVDD_REFADJ` (U503 pin 40, with
  `R563` 49.9 k to GND and `C530` to GND) and `PS_MSVDD_REFADJ_R` (with
  `R595` 20.5 k to `VREF`, `R573` 4.32 k toward `REFIN`, `C550` to
  `REF_G`). Bridging it ties those two nodes. `REFIN` (pin 1) itself holds
  only `R580` (0 Ohm to `REFIN_RC`).
- Boardview: `R570` at (6248.0, 1307.1) mil, 35 mil from `C530` at
  (6280.7, 1294.8); `C550` at (6254.9, 1120.6) mil, `R573` at
  (6250.0, 1250.0); `R563` (49.9 k, `REFADJ` to GND) at (6345.3, 1265.7) mil.
- Meter: `R570` is 6.19 k on its own; in circuit the two pads read lower
  (`R563` 49.9 k, the `R573`/`R574`/`R577` chain and `R595` 20.5 k sit around
  them), so the bridge is judged by about 0 Ohm across it.
- Use: bridge `R570` with a thin blob and Kapton over `C530`; `C550` removal
  is optional.
- Photo: the same frame as §3; `R570` is the upper-right arrow.

## 5. Ground (④)

- Net: GND.
- Point: the nearest screw hole to the Pico; the Pico's own USB ground is not
  a substitute.
- Meter: screw hole to the edge-finger ground, 0 Ohm.
- Use: ④, one wire, no probe.