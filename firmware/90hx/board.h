// Pin map for the 90HX MSVDD PWMVID injector (RP2350A or RP2350B; this rig is
// a 16 MiB RP2350B, see firmware/90hx/boards/pwmvid_2350b.h).
//
// Single source of truth for the firmware side; mirrors
// docs/90hx-msvdd-glitch.md (wiring table, schematic
// docs/img/90hx-msvdd-glitch.svg).
//
//   GP2  -> R1 1k / R2 1.2k divider -> R3 100R -> R568 pin2 (U503 pin39,
//           PS_MSVDD_PWMVID_IN).  3.3 V PWM becomes 1.8 V at the pad.
//   GP22 -> PEX_RST* pad.  3.3 V push-pull net (slot side): driven LOW only,
//           then released to high-Z.  Never driven high.
//   GP26/ADC0 (RP2350A) or GP42/ADC2 (RP2350B) <- TP513 MSVDD_SENSE_GPU
//           through 1 k.
//
// Build with -DREF_NET=stock (R570 fitted, V = 0.301 + 0.998 * D) or
// -DREF_NET=direct (R570 bridged, V = 1.59 * D).  Calibration starts at 45 %
// duty (CCR 100) in both.
#ifndef BOARD_90HX_H
#define BOARD_90HX_H

#define PIN_PWMVID_OUT 2
#define PIN_PEX_RST    22

// ADC pins follow the package: GP26-GP29 on RP2350A (QFN-60), GP40-GP47 on
// RP2350B (QFN-80).  PICO_RP2350A comes from the board header (pico/stdlib.h
// must be included first).
#ifndef PICO_RP2350A
#error "include the Pico SDK board header before board.h"
#endif
#if PICO_RP2350A
#define MSVDD_ADC_BASE 26
#define PIN_MAX        29
#ifndef PIN_MSVDD_ADC
#define PIN_MSVDD_ADC  26
#endif
#else
#define MSVDD_ADC_BASE 40
#define PIN_MAX        47
#ifndef PIN_MSVDD_ADC
#define PIN_MSVDD_ADC  42
#endif
#endif

#define MSVDD_ADC_CH (PIN_MSVDD_ADC - MSVDD_ADC_BASE)

#if PIN_PWMVID_OUT > PIN_MAX || PIN_PEX_RST > PIN_MAX || PIN_MSVDD_ADC > PIN_MAX
#error "pin outside the package's GPIO range"
#endif
#if PIN_MSVDD_ADC < MSVDD_ADC_BASE || PIN_MSVDD_ADC > MSVDD_ADC_BASE + 7
#error "PIN_MSVDD_ADC must be an ADC pin for this package"
#endif
#if PIN_PWMVID_OUT == PIN_PEX_RST || PIN_PWMVID_OUT == PIN_MSVDD_ADC || \
    PIN_PEX_RST == PIN_MSVDD_ADC
#error "pin conflict in board.h"
#endif

#endif  // BOARD_90HX_H