# 90HX glitch points

- Target card: Manli 90HX three-fan
- Design inferred: PG132 SKU 100 (3080 reference design)
- Reference boardview: MSI GeForce RTX3080 MS-V389 Rev6.2
- High similarity; a few non-critical areas do not match the physical card
- All on the card back, PCIe edge up; the blue marks are all tap points

See [`90hx-pico2-injector.md`](90hx-pico2-injector.md) for full wiring, bill of materials, soldering order and power-up calibration; see [`90hx-goldilocks.md`](90hx-goldilocks.md) for goldilocks experiments.

![Card-side tap points: PEX_RST, R972 / PWMVID (U812), GPU_NVVDD_SENSE and NVVDD](img/09_glitch_points.png)

## PEX_RST\*

![PEX_RST\* net](img/01_pex_rst.png)

- The strip above is PCIe

![② Slot-side PEX_RST\* tap point: bare round pad beside U811 (red circle), PCIe gold fingers above](img/07_pex_rst_probe_pad_photo.jpg)

## R972 / PWMVID

![uP9512P (U812) location](img/02_u812_up9512p_location.png)

![R972 pin2 net (to U812 pin39)](img/03_r972_pin2_to_u812_pin39.png)

![Two pads remaining after R972 (0402 0Ω) removal (red circles): left is uP9512P-side pin2 (to U812 pin39), right is GPU-side pin1](img/06_r972_removed_photo.jpg)

- Part: R972, 0Ω, 0402 (must be removed)
- pin1 = `GPIO0_NVVDD_PWMVID` (right, GPU side, output)
- pin2 = `PS_NVVDD_PWMVID_IN` (**optional**, left, to pin39, uP9512P VID input)
- **1.8 V, not 3.3 V**

## NVVDD

- The strip above is PCIe
- All equivalent; prefer GPU_NVVDD_SENSE, NVVDD may not match the 90HX

![GPU_NVVDD_SENSE](img/04_gpu_nvvdd_sense.png)

![③ GPU_NVVDD_SENSE tap point: leftmost of the three vias in a row right of the screw hole (red circle)](img/08_gpu_nvvdd_sense_photo.jpg)

![NVVDD](img/05_nvvdd.png)

## GND

- Omitted