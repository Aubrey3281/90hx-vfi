# CMP 90HX (GA102, `10de:220d`) fuse FF bit map and burn plan

Sample base: 5 independent fuse images (90HX + 3080 ×2 with different floorsweep + 3090 + 3080 Ti).
Data: `artifacts/90hx/rescan_90hx.json`, `artifacts/ga102_ref/{suanlix_3080_a,suanlix_3080_b,UCloud_3090_b,UCloud_3080ti_a}.json`.
Authoritative bit map: `docs/ga102_ff_field_map.json` (all coordinates in this document match it).
Authoritative source: relative paths under `integ/gpu_drv/stage_rel/` in the NVIDIA internal SDK driver tree (leaked material, not in this repository):
- `drivers/common/inc/hwref/ampere/ga102/dev_bus.h` (record type bit, IFF opcodes)
- `diag/mods/gpu/fuse/encoding/ga10xffencoder.{h,cpp}` (record format and encoding rules)
- `diag/mods/gpu/fuse/hwaccess/ga10xfuseaccessor.cpp` (official burn loop: burns only `target & ~cached`)

`dev_fuse.h` (registers, field widths, OTP alias table) ships with the repository at `vendor/hwref/ampere/ga102/dev_fuse.h`.

---

## 1. Record format

```
bit 31:30 + 4:0   chain (7 bit, values seen: 1, 2, 7, 9, 12, 14)
bit 5             type (0 = FF, 1 = IFF)
bit 18:6          block (13 bit)
bit 29:19         data (11 bit)
linear bit index = block*11 + i (i = bit position within data, from LSB)
valid image = rows in increasing order, later write wins per (chain, block)
```

Burn word = `(data << 19) | (block << 6) | chain`.

**Later write wins** is directly observed in this card's data: 90HX chain2 block 0x12 is required twice (row 0xF8 → 0x124), data goes from `0x065` to `0x65D`, including one bit going 1→0. This is whole-block replacement, not a bitwise OR.

## 2. Array layout

| Region | Rows | Contents |
|---|---:|---|
| 0x000–0x0EC | 237 | **OTP** (security config, trim, ID, defective bits, UCODE version) |
| 0x0ED–0x14C | 96 (90HX) | **FF record area** (T=0) |
| 0x14D–0x205 | 185 | all-zero spare rows (appendable) |
| 0x206–0x23F | 58 | **IFF area** (T=1; `IFF_RECORD=0x023F0206`) |
| 0x240–0x2FF | 192 | 0x240–0x243 = `0xFFFFFFFF`, the rest stable data |
| 0x300–0x3FF | 256 | reads 0 (beyond the 768-row valid array) |

- Valid array = 768 rows, matching the MODS comment "Number of fuse rows = 768 (Ref : GA10x fuse IAS)".
- OTP row coverage: 570 OTP fuses in `dev_fuse.h` have `__PRI_ALIAS` / `__RED_ALIAS`; bits of rows 0x00–0xEC reproduce 568/570 shadow values identically (the two exceptions are registers whose shadow is masked).
- **All `*_DEFECTIVE` are OTP**, not changeable. The only defective bit on the 90HX is `NVLINK_DEFECTIVE=1`; the disable bits of GPC/TPC/PES/ROP/FBP/LTC/L2/NVDEC/NVENC/DISPLAY/OFA are all FF.
- 0x0E3–0x0EC are OTP version fields: the `0x00010001` values there are `FPF_MINION_UCODE*_VERSION`; block 0x400 / 0x540 and bit 11264 / 14784 / 14791 produced by decoding them as records are all artifacts.

## 3. Gates and state (live values)

| Register | Offset | Value | Note |
|---|---|---:|---|
| `FUSECTRL` | 0x820000 | 0xE0040000 | IDLE |
| `DISABLE_SW_OVERRIDE_STATUS` (DSOV) | 0x820084 | 1 | must read 0 for the goldilocks window |
| `ENABLE_FUSE_PROGRAM_STATUS` (EFP) | 0x820078 | 1 | burn prerequisite; must stay 1 inside the goldilocks window |
| `OPT_SECURED_BURN_FEATURE_ENABLE` (SBFE) | **0x820314** | 1 | GA102 address; on the GA100, 0x821108 is `ROP_DISABLE` here |
| `OPT_PRIV_SEC_EN` | 0x820434 | 1 | OPT write protection |
| `OPT_SECURE_FUSE_WDATA_WR_SECURE` | 0x82048C | 1 | must be cleared to 0 before writing FUSEWDATA |
| `OPT_SECURE_FUSE_CTRL_WR_SECURE` | 0x8205B4 | 0 | not in the way |
| `EN_SW_OVERRIDE` | 0x820040 | 1 | shadow writable |
| `CRC_STATUS` | 0x820070 | 0x4555 | H0/H1 = 5 (CRC_PRESENT_NO_ERRORS) |
| `PLM_FUSECTRL` / `PLM_OPT` | 0x8200F8 / 0x8200FC | 0xFFFFFFFF | all enabled |
| `PLM_FUSEWDATA` | 0x8200F4 | 0xFFFFFF8F | RW1C enable bit; read once after a driverless power-up to confirm, never written by any flow |

**PLM is RW1C**: writing 1 clears the enable bit, writing the original value back has no effect; on the host side only `PEX_RST`/cold boot restores the enable bit. No flow therefore writes PLM; the live value of `PLM_FUSEWDATA` (0x8200F4) is read once after each driverless power-up.

The live values come from one driverless read with the link up: `DSOV=1`, `CRC_STATUS=0x4555`, `PLM_FUSECTRL=0xFFFFFFFF`, `PLM_FUSEWDATA=0xFFFFFF8F`, link=true, goldilocks=false.

`0x8200E0` is the priv-level mask of `PLM_DEBUGCTRL`; the GA102 has no IFF priv-level mask.

Security alias decision notes: of the 16 row0/1 derived aliases, `PRIVKEY_ACC_DIS` is a **3-bit field** (row0 bits 8:6, this card reads 4), the other 15 are 1 bit. Deciding "is it cleared to 0" requires masking by field width (`0x7` for PRIVKEY); testing bit0 only would miss a value like 4. `burn_ready` in `scripts/glitch/ga102_classify.py` implements this; when the alias set or `WDATA_WR_SECURE`/`SBFE` is missing, `burn_ready=null` (readiness not judged). `--from-json` takes values from the dump's `named/shadows/regs`; missing items are listed in `missing`.

Goldilocks window criteria (**community flow, not a conclusion of this tree**): `DSOV=0` and `CRC_STATUS.H0=5`; order inside the window `FUSECTRL=3(SENSE_CTRL)` → `0x820040=1` → `0x820314=0` → `0x82048C=0` → write row / read back. `SENSE_CTRL` is required: when the glitch clears all row0-derived bits, `EFP` drops too; `SENSE_CTRL` resamples the control rows back to 1 while DSOV stays 0.

The GA102 has a fuse macro power switch `NV_PGC6_BSI_FUSEPS18_CTRL` (`0x0011802c`, reads `0x10`, RESET=1; the GA100 lacks this register); the host cannot write it or its PLM (`0x001183e8`). NVVDD glitching at 5000 shots, PERST# shaping at 276 shots, and probing of the software re-sense paths (`SENSE_CTRL`+`PRIV2INTFC`, `FUSETIME`/`DEBUGCTRL`, `NV_XVE_RESET_CTRL` bit17, `OPT_SECURE_*` shadows) have zero effect on `DSOV`/CRC within the tested coverage; SBR, FLR and `remove`+rescan leave the readings unchanged, and a hot reset does not produce a fundamental reset by default. All these experiments assume "PERST# release re-runs INIT sense": the MODS source treats fundamental reset as the only re-sense means on Ampere (strong inference), and this card has not directly shown the state machine re-running (see `90hx-goldilocks.md` §3). Each of the 16 security aliases has a redundant copy in row0/row1 (this card row0=row1=`0x09AABD17`), so flipping them requires suppressing both copies; the level 0 arm flow stops at clearing `SBFE`/`WDATA_WR_SECURE` and can only continue if the glitch has already cleared those bits to 0. Facts in `90hx-goldilocks.md` §2, judgement in §3.

## 4. Bit map (`docs/ga102_ff_field_map.json`)

### 4.1 Established (44 items, unique across five cards)

| Field | chain@bit | Width | 90HX / 3080a / 3080b / 3090 / 3080Ti |
|---|---|---:|---|
| `GPC_DISABLE` | 1@75 | 7 | 3 / 0x10 / 0x40 / 0 / 0 |
| `TPC_GPC0_DISABLE` | 1@126 | 6 | 3F / 1 / 1 / 8 / 0 |
| `TPC_GPC1_DISABLE` | 1@132 | 6 | 3F / 0 / 1 / 0 / 8 |
| `TPC_GPC2_DISABLE` | 1@138 | 6 | 1 / 0 / 0 / 0 / 20 |
| `TPC_GPC4_DISABLE` | 1@150 | 6 | 1 / **3F** / 0 / 0 / 0 |
| `TPC_GPC5_DISABLE` | 1@156 | 6 | 1 / **20** / 0 / 0 / 0 |
| `TPC_GPC6_DISABLE` | 1@162 | 6 | 1 / 0 / **3F** / 0 / 0 |
| `PES_DISABLE` | 1@168 | 21 | 3F / 0x7000 / 0x1C0000 / 0 / 0 |
| `ROP_DISABLE` | 1@189 | 14 | F / 0x300 / 0x3000 / 0 / 0 |
| `LTC_DISABLE` | 1@237 | 12 | C0 / C0 / C0 / 0 / 0 |
| `L2SLICE_FBP3_DISABLE` | 1@273 | 8 | FF / FF / FF / 0 / — |
| `IDDQ_REV` | 2@170 | 3 | 4 / 4 / 4 / 5 / — |
| `FT_REV` | 2@251 | 11 | 0x60 / 0xA1 / 0x21 / 0x120 / — |
| `INT_TS_A` / `_B` | 2@296 / 2@306 | 10 | 0x3BB / 0x3AA, same on all cards |
| `SCI_TEMP_COEFF_ADJ_A` / `_B` | 2@316 / 2@326 | 10 | 0x3C7 / 0x3B9, same on all cards |
| `PCIE_DEVIDA` / `_B` | 2@531 / 2@547 | 16 | 220D/2206/2206/2204/2208, DB = A+0x40 |
| `PCIE_MAGIC_BITS_C` / `_D` | 2@636 / 2@668 | 32 | C=0x1FBE0; D=0x16E80000 / 0x10A80000… |
| `ADC_CAL_GPC0..6` | 2@764+16i | 16 | varies per card (calibration values) |
| `ADC_CAL_SHARED` / `_SENSE` | 2@876 / 2@1061 | 16 / 25 | varies per card |
| `TS_DIS_MASK` | 2@1232 | 21 | 0 / 0 / 0x38 / 0 / 0x1C0 |
| `TS_CAL_AVG` | 2@1253 | 8 | 63, same on all cards |
| `TS_CAL_OFFSET_0/3/5/6/7` | 2@1261/1276/1286/1291/1296 | 5 | see JSON |
| `FUSE_FILE_VERSION` / `SKU_ID` | 2@1301 / 2@1309 | 8 | 0x60/0x6C…; 0x2C/0x0B… |
| `FBA..FBE_PADS_TRIM` | 2@1344+12i | 12 | varies per card |

**Per-unit arrays established**:
- `PES_DISABLE` 3 bits per GPC (3080a GPC4 → bit12–14 = 0x7000; 3080b GPC6 → bit18–20 = 0x1C0000; 90HX GPC0/1 → 0x3F)
- `ROP_DISABLE` 2 bits per GPC (GPC4 → 0x300; GPC6 → 0x3000; GPC0/1 → 0xF)
- `LTC_DISABLE` 2 bits per FBP (FBP3 → 0xC0 on three cards)
- `L2SLICE_FBP*_DISABLE` 8 bits per FBP (FBP3 → 0xFF)
- `TPC_GPC*_DISABLE` 6 bits per GPC, starting at 126, step 6

### 4.2 Inferred (supported but not unique)

| Field | Position | Basis | Competing candidates |
|---|---|---|---|
| `TPC_GPC3_DISABLE` | 1@144 | the six established TPC fields leave exactly 144–149 open | 1@64, 1@84, 1@305, 2@563/729/1169, 14@1439 |
| `FBP_DISABLE` + `FBIO_DISABLE` | 1@{69, 231} | the only two 6-bit slots matching 8/8/8/0/0 | which one sits where is unknown (values identical, cannot be distinguished) |
| `L2SLICE_FBP0/1/2/4/5` | 1@{249,257,265,281,289} | the five slots around the established FBP3@273 | index order is a convention |
| `NVDEC_DISABLE` | 1@82 | the only chain1 slot; value pattern 3/2/2/2/2 | 2@107, 2@146, 2@571, 2@1149, 2@1164 |
| `NVLINK_DISABLE` | 1@304 | the only (1,1,0) bit on chain1 | 2@177, 2@189 |
| `SPARE_FS` | 1@90 | the only chain1 slot matching the 32-bit value 1 | 1@305, 2@572 |
| `NVENC/DISPLAY/OFA_DISABLE` | 1@{64, 84, 305} | the three engine bits unique to the 90HX | identity of each is unknown |
| `TS_CAL_OFFSET_1/2/4` | 2@{1266,1271,1281} | step 5 | — |
| `PCIE_MAGIC_BITS_A` | 2@572 | 32-bit step with C@636, D@668 | — |
| `SM_SPEED_SELECT_*` (8 of them) | 2@1144+3k | eight slots, value pattern matches | per-item identity follows header order |
| `SCI_BG_VOLTAGE` / `TS_CALIBRATE` | 2@{339, 348} | paired (63 vs 64) | the two may be swapped |

### 4.3 Explicitly unknown

- Which of {64, 84, 305} is which of the three engine bits (`NVENC`/`DISPLAY`/`OFA`).
- Separately from bits 64/84/305: which of 69/231 is `FBP` and which is `FBIO`.
- PCIe single-bit group (`DISABLE_GEN3_SPEED`, `PCIE_BOOT_GEN23_DISABLE`, `PCIE_BOOT_GEN3_DISABLE`, `XVE_10B_TAG_REQUESTER_DISABLE`): all 1 on the 90HX, at least one is on chain2, position unknown.
- Always-1 group (`SCI_BG_VALID`, `SLT_DONE`, `IST_DISABLE`, `RESET_DELAY_DISABLE`, `XTAL16X_FSM_DISABLE`, `XP_DYNAMIC_EQ_TRAINING_CTRL`): **never cleared in any case**.
- The 12 IFF patches unique to the 90HX (rows 0x206–0x21D, targets 0xC800/4/8, 0xC844/848, `PTRIM_SYS_JTAGINTFC`): do not change with FF and stay permanently in effect.

## 5. Burn plan

Goal: enable GPC0/1, enable TPC0–6, enable all PES/ROP, and NVDEC depending on the probe result. Current values of all target blocks are in the table below; from spare row 0x14D on, the `CMD_READ` read-back must be 0 before each row is written.

The in-session order is not optional: **0x14D also serves as write-path validation** (its data is non-zero, so the read-back is meaningful); burn it first and compare the read-back, and continue only after it passes.

### Stage 1 (8 rows, one window) → 82 SM

| Row | Block | old | mask | new | Word | Clears | Basis |
|---|---|---|---|---|---|---|---|
| 0x14D | 0x07 | 0x0E0 | 0x020 | 0x0C0 | `0x060001C1` | lin82 | NVDEC probe (reference-0, safe) |
| 0x14E | 0x0B | 0x7E0 | 0x7E0 | 0x000 | `0x000002C1` | 126–131 | TPC0 established |
| 0x14F | 0x0C | 0x07F | 0x7FF | 0x000 | `0x00000301` | 132–143 | TPC1, TPC2 established |
| 0x150 | 0x0F | 0x1F8 | 0x7FF | 0x000 | `0x000003C1` | 168–173 | PES established |
| 0x151 | 0x11 | 0x03C | 0x7FF | 0x000 | `0x00000441` | 189–192 | ROP established |
| 0x154 | 0x0E | 0x104 | 0x7FF | 0x000 | `0x00000381` | 156, 162 | TPC5, TPC6 established |
| 0x153 | 0x0D | 0x082 | 0x080 | 0x002 | `0x00100341` | 150 | TPC4 only (established), bit144 kept |
| 0x152 | 0x06 | 0x640 | 0x600 | 0x040 | `0x02000181` | 75, 76 | GPC, **last** |

Expected after cold boot: GPC=0, TPC0/1/2/4/5/6=0, TPC3=1, PES=0, ROP=0 → **41 TPC = 82 SM**; `NVDEC_DISABLE` reads 2 (if it is at bit82).

### Stage 2 (1 row, conditional) → both NVDEC enabled

Only if `NVDEC_DISABLE == 2` after stage 1:

| Row | Block | old | mask | new | Word | Clears |
|---|---|---|---|---|---|---|
| 0x155 | 0x07 | 0x0C0 | 0x040 | 0x080 | `0x040001C1` | lin83 (bit84 kept) |

If it reads 3, leave it alone — bit83 is 1 on all five reference cards; it belongs to the always-1 group or is the second NVDEC bit, and clearing it blindly is risky.

### Stage 3 (1 row, PCIe capacitors must be added first) → 84 SM

| Row | Block | old | mask | new | Word | Clears | Basis |
|---|---|---|---|---|---|---|---|
| 0x156 | 0x0D | 0x002 | 0x7FF | 0x000 | `0x00000341` | 144 | TPC3 probe (later write overrides the block at 0x153) |

**Why the capacitors must be added first**: about 4 of the candidate identities for bit144 are PCIe class (`DISABLE_GEN3_SPEED`, `PCIE_BOOT_GEN23/GEN3_DISABLE`, `XVE_10B_TAG_REQUESTER_DISABLE`). If it is one of them, clearing it raises the link speed on the next cold boot; on a board without the added capacitors (x4 routing) the branch with unstable link training or failed enumeration cannot be ruled out — exactly the path of "BAR0 unreadable, no write-back to fix it". Once the capacitors are added, the consequence of that branch becomes "the link speeds up", which is the expected behavior.

After burning this row, cold boot and read `TPC_GPC3_DISABLE`: 0 → TPC3 is indeed at 144 (84 SM, 42 TPC); still 1 → TPC3 is not at 144, what was enabled is some engine/PCIe bit (84 SM does not hold, still 82), and the cleared bit can be identified from the other shadows.

### Verification method (important)

6 of the 10 rows are **data=0 records** (whole-block clear: 0x14E/0x14F/0x150/0x151/0x154/0x156). After such a record is written the **row always reads back 0**, so a read-back cannot tell whether the write succeeded — taking "read-back 0" as "write rejected" is a false negative.

Actionable verification protocol:

1. **Burn 0x14D first** (data `0x0C0`, non-zero). The read-back must equal `0x060001C1`; if not, the write path is not open — stop immediately and do not write the remaining rows.
2. Only after the first row passes do the other rows have a trustworthy premise (same window, same write path).
3. **The 6 data=0 rows get no row verification**; their effect can only be confirmed from the shadows after a cold boot: whether `TPC_GPC*_DISABLE`, `PES_DISABLE`, `ROP_DISABLE` read 0.
4. If a mask is still non-zero after the cold boot, the corresponding data=0 record did not land; rewrite the same block with a higher row number in the next window (later write wins).
5. `ff_burn_probe.py` refuses data=0 words by default; add `--allow-zero-data` only for rows whose write path has been confirmed and that really need a whole-block clear.

Register restore in `ff_burn_probe.py`: `FUSECTRL` is written back only when IDLE and different from before, `FUSEADDR` is written back; `restore_ok` requires all three of `FUSECTRL`/`FUSEADDR`/`DEBUGCTRL` to return to before; a restore failure goes into `restore_error` and does not overwrite `abort`. The `CMD_WRITE` main path stays a single write with no retry; no flow writes PLM.

### Order and budget

- Sub-unit rows first, GPC last: if the window fails midway the state is "sub-units nominally enabled, GPC still off", not "GPC on, all TPC off".
- Read back with `CMD_READ` immediately after each row; on mismatch stop (write the correct value with a higher row number in the next window).
- Row budget: stage 1 uses 8 rows, stages 2/3 use 1 each; 185 spare rows exist (0x14D-0x205), and the encoder requires 5 spare rows before IFF, leaving 180 usable (last writable row 0x200, with 0x201-0x205 kept free).
- All changes are reversible: FF is whole-block later-write-wins, so writing the old value back restores it. Only OTP is irreversible; this plan touches no OTP bit.

## 6. Best / worst

| | Scenario | Outcome |
|---|---|---|
| Best | TPC3 at 144, NVDEC at 82, all three stages burned after adding capacitors | **84 SM (42 TPC) + dual NVDEC**, everything else unchanged, 3 windows |
| Common | TPC3 at 144, NVDEC not at 82 | 84 SM, NVDEC stays at 1, 2 windows |
| Conservative | stage 1 only | 82 SM, 1 window |
| Worst (within fuse logic) | TPC3 not at 144 | 82 SM; the cleared bit144 is some engine or PCIe switch; if it is PCIe and the card is cold-booted before the capacitors are added, link training/enumeration failure is possible (→ add the capacitors before burning this row to avoid it) |

## 6.1 Per-card capability report

`scripts/scan/ga102_capability.py` decodes one or more dumps from §3, or scans now; without
arguments it scans every GA102 on the bus and skips other dies. Non-GA102 dumps are refused too
(PTOP must report 7 GPC x 6 TPC), so a GA104/GA106 card cannot produce a GA102-shaped report.
It draws, per unit
(GPC / TPC / PES / ROP / FBP / FBIO / LTC / L2 / NVDEC / NVENC / DISPLAY / OFA / NVJPG / NVLink),
a bar over all die lanes, scaled by unit size (enabled / disabled / defective), under a
unit / now / open / max / gain header: open is the good lane count (die minus defective), max is every lane the die
carries, and gain is open minus now. A second table splits the FF band (0x0ED-0x205,
spare rows included) and the IFF band (0x206-0x23F) into written / empty / keep-to-reserve rows
and draws the same stacked bar, coloured green / blue / red; on the stock 90HX that is FF 96/180/5 of 281 and IFF 51/7/0 of 58.
`--full` adds the lane lists, raw registers and notes. `--sm` prints a card line, a header line,
an SM line and a blank line per card, sorted by PCI slot. The
bar spans every lane the die carries, defective included; the gain column is what clearing the
disable bits would add. That arithmetic is on the fuse array only: it ignores whether the board carries the memory chips,
engines and connectors (§7) and assumes the goldilocks window is open. On the stock 90HX the report
shows 25/42 TPC enabled (50 SM) and 84 SM at fuse level, of which stage 3 depends on the unverified
TPC3 identity (§4.2); PES 15/21, ROP 10/14, LTC 10/12, L2 20/48, NVDEC 0/2, NVENC/DISPLAY/OFA 0/1,
NVJPG 1/1, FBP/FBIO 5/6, NVLink 0 and fuse-max 0.

## 7. Explicitly out of reach

| Item | Reason |
|---|---|
| NVLink | `NVLINK_DEFECTIVE` is OTP, permanently 1, clearing `NVLINK_DISABLE` does nothing; the board has no connector. |
| FBP3 / 384-bit | The FBP/FBIO fuse bits can be cleared, but FBP3 has no memory chips on the board; DRAM must be soldered on and the VBIOS memory table handled first. |
| Permanent unlock without glitching | `DISABLE_SW_OVERRIDE` is OTP, the GA102 has no RIR; every FF change needs a fresh goldilocks window. |
| Retail-card OTP differences | HDCP/MCHIP/TTU and similar keep the CMP factory values. |
| 90HX-only IFF patches | Do not change with FF; the targets are not fully identified and may lock some SKU behavior. |

## 8. Residual risks and resolution

| Unknown | Resolution |
|---|---|
| Is TPC3 at 144 | a GA102 with `TPC_GPC3_DISABLE` set ≥2 (48/72 SM bins, CMP 50HX); or the stage 3 read-back |
| Is NVDEC at 82 | a card with `NVDEC_DISABLE ∉ {2,3}`; or the stage 1/2 read-back |
| Engine bit assignment | a card with exactly one engine at 1 (A40 class without display outputs, CMP 50HX) |
| PCIe single-bit group position | as above; do not touch suspicious link bits before adding the capacitors |
| FBP vs FBIO assignment | a card with `FBP_DISABLE ≠ FBIO_DISABLE` (may not exist among consumer cards); no effect on burning |
| Always-1 group identity | not needed — never cleared |
| Is the goldilocks window reachable on the GA102 | the only mandatory hardware prerequisite; GA100 goldilocks parameters cannot be reused across cards. The NVVDD, PERST# shaping and software path experiments done have zero effect within the tested coverage, but all assume "PERST# release re-runs INIT sense" (strong inference, not directly observed on this card), and `hold` through the ② direct connection has been observed as unreliable; judgement in `90hx-goldilocks.md` §3 |

## 9. Reading notes

1. The FF record area starts at 0x0ED; 0x0E3–0x0EC are OTP version fields such as `FPF_MINION_UCODE*_VERSION`, and decoding them as records produces artifacts at block 0x400 / 0x540, bit 11264 / 14784 / 14791.
2. All `*_DEFECTIVE` are OTP, not on chain2; `NVLINK_DEFECTIVE` is row 0x1C[9:7], permanently 1.
3. `PCIE_DEVIDA/B` are at ch2@531/547 and store the original value; the `devid<<1` at `@530/@546` is a misread.
4. `SBFE` is at 0x820314; `0x821108` is `ROP_DISABLE`.
5. FBP/FBIO can only fall in {1@69, 1@231}; the packing interpretation of the low region {61,69} does not match the 3080 samples.
6. PLM is RW1C: writing 1 clears the enable bit, writing the original value back has no effect; only `PEX_RST`/cold boot restores it. No flow writes PLM.
7. Of TPC3–6, TPC4/5/6 are established; TPC3 is inferred (1@144).