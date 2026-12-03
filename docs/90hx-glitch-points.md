# 90HX tap points (MSVDD PWMVID plan)

Target: Manli 90HX three-fan, stock. All points are on the back of the card,
PCIe edge up. The photos are from this card; use the meter to confirm each point
before soldering.

Wiring, BOM and the measurement gates: `90hx-msvdd-pwmvid-injector.md`.

## PEX_RST\*

![② Slot-side PEX_RST* pad: bare round pad beside U811 (red circle), PCIe gold fingers above](img/07_pex_rst_probe_pad_photo.jpg)

- Slot-side `PEX_RST*` (CN5001 A11 net), 3.3 V push-pull, driven by the host.
- The Pico drives it low or leaves it high-Z, never high.

## Three-via row: TP510 / TP513 / TP512

![TP513 = MSVDD_SENSE_GPU, the middle via of the row left of the screw hole](img/10_tp_row_photo.jpg)

- One row of three vias left of the screw hole near the PCIe edge, 1.27 mm apart.
- Left `TP510` = `GPU_NVVDD_SENSE` (about 0.746 V at idle), middle `TP513` =
  `MSVDD_SENSE_GPU`, right `TP512` = `MSVDD_SENSE_RTN`.
- Wire 3 solders to `TP513`; `TP512` is the return if a second ground wire is
  added.
- Confirm with the meter: `TP510` about 0.746 V at idle, `TP513` at MSVDD,
  `TP512` at 0 V.

## R568 / U503 VID tap

![R568 (0 Ohm) between R557 and R559, next to U503; the U503-side pad is the wire-1 point](img/11_r568_tap_photo.jpg)

- `U503` is the MSVDD controller (uP9512P class, back side, about 15.7 mm from
  `U812` toward the PCIe edge). `R568` sits next to it, between `R557` (10 k to
  1V8) and `R559` (10 k to GND).
- `R568` pin 1 = GPU `GPIO28_MSVDD_PWM_VID`; pin 2 = `U503` pin 39.
  Remove `R568` and solder wire 1 to pad 2 (the `U503` side).
- Confirm before power-up: pad 2 is continuous to `U503` pin 39 / `R557` /
  `R559`; pad 1 is open. Do not bridge the two pads.
- The divider (1 k / 1.2 k) and the 100 Ohm series sit on the Pico-side
  perfboard; only a wire lands on the card.

## GND

- Nearest screw hole or a large ground pad; confirm continuity to the PCIe
  edge-finger ground with the meter.