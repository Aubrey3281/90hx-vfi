/*
 * Board header for the RP2350B (QFN-80) MSVDD FB injector, 16 MiB QSPI flash.
 *
 * Pins are defined in firmware/90hx/board.h; this header only tells the SDK
 * which package variant and flash size to build for.  It exists so the build
 * does not inherit an RP2350A board's 4 MiB flash size or ADC mapping.
 */
#ifndef _BOARDS_PWMVID_2350B_H
#define _BOARDS_PWMVID_2350B_H

pico_board_cmake_set(PICO_PLATFORM, rp2350)

#define PWMVID_2350B

// QFN-80 package: GP0-GP47, ADC0-ADC7 on GP40-GP47.
#define PICO_RP2350A 0

pico_board_cmake_set_default(PICO_FLASH_SIZE_BYTES, (16 * 1024 * 1024))
#ifndef PICO_FLASH_SIZE_BYTES
#define PICO_FLASH_SIZE_BYTES (16 * 1024 * 1024)
#endif

#endif
