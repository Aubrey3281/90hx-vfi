// Pin map for the 90HX MSVDD FB injector (RP2350A or RP2350B; this rig is a
// 16 MiB RP2350B, see firmware/90hx/boards/pwmvid_2350b.h).
//
// Single source of truth for the firmware side; mirrors
// docs/90hx-msvdd-fb-injector.md (wiring table, schematic
// docs/img/90hx-msvdd-fb-injector.svg).
//
//   GP22 -> PEX_RST* pad.  3.3 V push-pull net (slot side): driven LOW only,
//           then released to high-Z.  Never driven high.
//   GP26/ADC0 (RP2350A) or GP42/ADC2 (RP2350B) <- TP513 MSVDD_SENSE_GPU
//           through 1k.
//   GP4  -> Schottky -> series R -> U503 pin 31 (PS_MSVDD_FB).  High = inject,
//           high-Z = off.
#ifndef BOARD_90HX_H
#define BOARD_90HX_H

#define PIN_PEX_RST    22
#define PIN_FB_INJ     4

// ADC pins follow the package: GP26-GP29 on RP2350A (QFN-60), GP40-GP47 on
// RP2350B (QFN-80).  PICO_RP2350A comes from the board header (pico/stdlib.h
// must be included first).
#ifndef PICO_RP2350A
#error "include the Pico SDK board header before board.h"
#endif
#if PICO_RP2350A
#define SENSE_ADC_BASE 26
#define PIN_MAX        29
#ifndef PIN_SENSE_ADC
#define PIN_SENSE_ADC  26
#endif
#else
#define SENSE_ADC_BASE 40
#define PIN_MAX        47
#ifndef PIN_SENSE_ADC
#define PIN_SENSE_ADC  42
#endif
#endif

#define SENSE_ADC_CH (PIN_SENSE_ADC - SENSE_ADC_BASE)

#if PIN_PEX_RST > PIN_MAX || PIN_SENSE_ADC > PIN_MAX || PIN_FB_INJ > PIN_MAX
#error "pin outside the package's GPIO range"
#endif
#if PIN_SENSE_ADC < SENSE_ADC_BASE || PIN_SENSE_ADC > SENSE_ADC_BASE + 7
#error "PIN_SENSE_ADC must be an ADC pin for this package"
#endif
#if PIN_PEX_RST == PIN_SENSE_ADC || PIN_PEX_RST == PIN_FB_INJ || \
    PIN_SENSE_ADC == PIN_FB_INJ
#error "pin conflict in board.h"
#endif

#endif  // BOARD_90HX_H
