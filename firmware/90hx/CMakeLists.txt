cmake_minimum_required(VERSION 3.13)

# Build from firmware/90hx:
#   PICO_SDK_PATH=/path/to/pico-sdk cmake -S firmware/90hx -B build -G Ninja
#   ninja -C build
# Defaults to the local pwmvid_2350b board header (RP2350B, 16 MiB flash).
# Pass -DPICO_BOARD=... to override (e.g. pico2 for an RP2350A board) and
# -DREF_NET=stock|direct for the reference network (default stock).
if(NOT DEFINED PICO_SDK_PATH AND DEFINED ENV{PICO_SDK_PATH})
    set(PICO_SDK_PATH $ENV{PICO_SDK_PATH})
endif()
if(NOT DEFINED PICO_SDK_PATH)
    message(FATAL_ERROR "PICO_SDK_PATH is not set (pass -DPICO_SDK_PATH=... or export it)")
endif()

# Board selection must be resolved before pico_sdk_import.cmake: that include
# runs the SDK's pre-load step.  Default to the local RP2350B header.
set(PICO_BOARD_HEADER_DIRS ${CMAKE_CURRENT_LIST_DIR}/boards
    CACHE STRING "Pico board header directories" FORCE)
if(NOT DEFINED PICO_BOARD)
    set(PICO_BOARD pwmvid_2350b CACHE STRING "Pico board" FORCE)
endif()

include(${PICO_SDK_PATH}/external/pico_sdk_import.cmake)

project(pwmvid_90hx C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
pico_sdk_init()

add_executable(pwmvid pwmvid.c)
# Optional ADC pin override, e.g. -DPIN_MSVDD_ADC=43 when the board does not
# break out GP42.  Must be an ADC pin for the package (GP26-29 / GP40-47).
if(DEFINED PIN_MSVDD_ADC)
    target_compile_definitions(pwmvid PRIVATE PIN_MSVDD_ADC=${PIN_MSVDD_ADC})
    message(STATUS "ADC pin override: PIN_MSVDD_ADC=${PIN_MSVDD_ADC}")
endif()

# Reference network of the MSVDD controller: `stock` keeps R570 fitted
# (V = 0.301 + 0.998 * D), `direct` has R570 bridged (V = 1.59 * D).  The two
# are never interchangeable: the flash slot records which one wrote it.
set(REF_NET "stock" CACHE STRING "Reference network: stock (R570 fitted) or direct (R570 bridged)")
if(REF_NET STREQUAL "direct")
    set(REF_NET_DIRECT 1)
elseif(REF_NET STREQUAL "stock")
    set(REF_NET_DIRECT 0)
else()
    message(FATAL_ERROR "REF_NET must be stock or direct")
endif()
target_compile_definitions(pwmvid PRIVATE REF_NET_DIRECT=${REF_NET_DIRECT})
message(STATUS "Reference network: ${REF_NET}")
target_link_libraries(pwmvid
    pico_stdlib
    hardware_pwm
    hardware_adc
    hardware_dma
    hardware_flash
    hardware_sync
)

pico_enable_stdio_usb(pwmvid 1)
pico_enable_stdio_uart(pwmvid 0)
pico_add_extra_outputs(pwmvid)