# 90HX tap points (MSVDD FB plan)

Target: Manli 90HX three-fan, stock. All points are on the back of the card,
PCIe edge up. Positions come from the MSI MS-V389 Rev6.2 boardview; verify each
one on the card before soldering.

Wiring, BOM and the measurement gates: `90hx-msvdd-fb-injector.md`.

## PEX_RST\*

![PEX_RST* net](img/01_pex_rst.png)

![② Slot-side PEX_RST* pad: bare round pad beside U811 (red circle), PCIe gold fingers above](img/07_pex_rst_probe_pad_photo.jpg)

- Slot-side `PEX_RST*` (CN5001 A11 net), 3.3 V push-pull, driven by the host.
- The Pico drives it low or leaves it high-Z, never high.

## Three-via row: TP510 / TP513 / TP512

![Board map: via row, VRM zone, U503](img/90hx-msvdd-tap-map.svg)

- One row of three vias left of the screw hole near the PCIe edge, 1.27 mm apart.
- Left `TP510` = `GPU_NVVDD_SENSE` (about 0.746 V at idle), middle `TP513` =
  `MSVDD_SENSE_GPU`, right `TP512` = `MSVDD_SENSE_RTN`.
- ③ solders to `TP513`; `TP512` is the return if a second ground wire is added.

![待补：TP510/TP513/TP512 照片](img/10_tp_row_photo.jpg)

## U503 FB tap

- `U503` is the MSVDD controller (uP9512P class, back side, about 15.7 mm from
  `U812` toward the PCIe edge).
- FB is pin 31. Solder the injection wire to `R561.2` or `R1940.1` (both on the
  FB net) or to pin 31 itself. Pins 30 (COMP) and 32 (FBRTN) are adjacent.
- The series chain (22 k / diode / 33 k + pot) sits on the Pico-side perfboard;
  only a wire lands on the card.

![待补：U503 与 R561/R1940 位置](img/11_u503_fb_tap_photo.jpg)

![待补：③ 焊在 TP513 上的照片](img/12_tp513_probe_photo.jpg)

## GND

- Nearest screw hole or a large ground pad; confirm continuity to the PCIe
  edge-finger ground with the meter.

## Photos still to take

| File | What it must show |
|---|---|
| `img/10_tp_row_photo.jpg` | the three via row with the screw hole and the PCIe edge in frame, labels for TP510 / TP513 / TP512 |
| `img/11_u503_fb_tap_photo.jpg` | `U503` with pin 1 orientation visible, and `R561` / `R1940` marked |
| `img/12_tp513_probe_photo.jpg` | ③ soldered to the middle via, strain relief visible |
| `img/13_fb_inject_wiring_photo.jpg` | the perfboard with D1 / R1 / C1 / R2 / RV1 and their labels |

`img/01_pex_rst.png`, `img/02_u812_up9512p_location.png` and
`img/07_pex_rst_probe_pad_photo.jpg` are the existing boardview crops/photos; the
overview photo `09_glitch_points.png` belonged to the NVVDD plan and is not part
of this branch.