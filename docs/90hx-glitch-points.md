# 90HX tap points (MSVDD FB plan)

Target: Manli 90HX three-fan, stock. All points are on the back of the card,
PCIe edge up. The photos are from this card; use the meter to confirm each point
before soldering.

Wiring, BOM and the measurement gates: `90hx-msvdd-fb-injector.md`.

## PEX_RST\*

![② Slot-side PEX_RST* pad: bare round pad beside U811 (red circle), PCIe gold fingers above](img/07_pex_rst_probe_pad_photo.jpg)

- Slot-side `PEX_RST*` (CN5001 A11 net), 3.3 V push-pull, driven by the host.
- The Pico drives it low or leaves it high-Z, never high.

## Three-via row: TP510 / TP513 / TP512

![TP513 = MSVDD_SENSE_GPU, the middle via of the row left of the screw hole](img/10_tp_row_photo.jpg)

- One row of three vias left of the screw hole near the PCIe edge, 1.27 mm apart.
- Left `TP510` = `GPU_NVVDD_SENSE` (about 0.746 V at idle), middle `TP513` =
  `MSVDD_SENSE_GPU` (circled), right `TP512` = `MSVDD_SENSE_RTN`.
- ③ solders to `TP513`; `TP512` is the return if a second ground wire is added.
- Confirm with the meter: `TP510` about 0.746 V at idle, `TP513` at MSVDD,
  `TP512` at 0 V.

## U503 FB tap

![U503 (PS_MSVDD_WB) with the FB pad circled below-right of it](img/11_u503_fb_tap_photo.jpg)

- `U503` is the MSVDD controller (uP9512P class, back side, about 15.7 mm from
  `U812` toward the PCIe edge).
- FB is pin 31. Solder the injection wire to `R561.2` or `R1940.1` (both on the
  FB net) or to pin 31 itself. Pins 30 (COMP) and 32 (FBRTN) are adjacent.
- The series chain (22 k / diode / 33 k + pot) sits on the Pico-side perfboard;
  only a wire lands on the card.

![待补：③ 焊在 TP513 上的照片](img/12_tp513_probe_photo.jpg)

## GND

- Nearest screw hole or a large ground pad; confirm continuity to the PCIe
  edge-finger ground with the meter.

## Photos still to take

| File | What it must show |
|---|---|
| `img/12_tp513_probe_photo.jpg` | ③ soldered to the middle via, strain relief visible |
| `img/13_fb_inject_wiring_photo.jpg` | the perfboard with D1 / R1 / C1 / R2 / RV1 and their labels |