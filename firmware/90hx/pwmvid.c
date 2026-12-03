// MSVDD FB injector for the CMP 90HX (GA102), Raspberry Pi Pico 2.
//
// Wiring: docs/90hx-msvdd-fb-injector.md (schematic
// docs/img/90hx-msvdd-fb-injector.svg).
//   GP22 -> PEX_RST*      (drive low only, then high-Z; never drive high)
//   GP26/ADC0 (RP2350A) or GP42/ADC2 (RP2350B) <- TP513 MSVDD_SENSE_GPU via 1k
//   GP4  -> Schottky -> series R -> U503 pin 31 (PS_MSVDD_FB); high = inject
//
// Power-up state: PEX_RST high-Z, injection off (high-Z).  The card boots
// stock; nothing is driven until a command arrives.
//
// Serial protocol (USB CDC, line oriented; every command ends with "ok" or
// "err <reason>"):
//   v                             status line
//   s                             ADC average over 100 ms
//   j / J                         hold / release PEX_RST
//   r                             PEX_RST low pulse, 100 ms
//   k <pre_us> [post_us]          FB injection; post_us>0 releases PEX_RST
//   m <delay_us> <hold_us>        release PEX_RST first, then inject
//   y                             dump the last injection ADC capture
//   b                             reboot into BOOTSEL
//
// `k` and `m` capture the ADC into a ring buffer so `y` can show the rail
// around t0.  For `k` with post_us>0 t0 is the PEX_RST release; with
// post_us=0 it is the injection start, so the window holds 3 ms of baseline
// and 12 ms of ramp.

#include <stdio.h>

#include "pico/stdlib.h"
#include "hardware/adc.h"
#include "hardware/clocks.h"
#include "hardware/dma.h"
#include "pico/bootrom.h"

#include "board.h"

static bool rst_held;
static uint32_t last_adc;

// --------------------------------------------------------------- actuation
// The slot-side PEX_RST* is driven push-pull by the host: drive low, release
// to high-Z.  Never drive high.
static void card_ctl_init(void) {
    gpio_init(PIN_PEX_RST);
    gpio_disable_pulls(PIN_PEX_RST);
    gpio_set_dir(PIN_PEX_RST, GPIO_IN);
    rst_held = false;
}

static void rst_low(void) {
    gpio_set_dir(PIN_PEX_RST, GPIO_OUT);
    gpio_put(PIN_PEX_RST, 0);
    rst_held = true;
}

static void rst_release(void) {
    gpio_set_dir(PIN_PEX_RST, GPIO_IN);
    gpio_disable_pulls(PIN_PEX_RST);
    rst_held = false;
}

// Injecting current I into the MSVDD controller's FB node lowers the rail by
// I * Rtop (Rtop = R271 + R309 + R328 = 10.14 kOhm on the reference board),
// because the loop keeps VFB = VEAP:
//   I = (3.3 V - Vf - VFB) / Rseries.
// The pin is high-Z (input) at power-up and whenever the injection is off.
//
// FB_INJ_ACTIVE_LOW selects the switch (CMake default 0 = series diode):
//   0 (default): series diode with the pin driving the anode, or an N-MOS in
//                series with the resistor.  Pin high = on; high-Z = off.
//   1:           high-side PNP or P-MOS, active-low.  Pin low = on; high-Z =
//                off (base/gate pull-up on the board).
#ifndef FB_INJ_ACTIVE_LOW
#define FB_INJ_ACTIVE_LOW 0
#endif

// Longest single injection hold: 30 s is enough for a slow multimeter while
// staying well inside the uint32 microsecond counter.
#define FB_INJ_MAX_US 30000000L

static void fb_inj_init(void) {
    gpio_init(PIN_FB_INJ);
    gpio_disable_pulls(PIN_FB_INJ);
    gpio_set_drive_strength(PIN_FB_INJ, GPIO_DRIVE_STRENGTH_12MA);
    gpio_set_dir(PIN_FB_INJ, GPIO_IN);
}

static void fb_inj_set(bool on) {
    if (on) {
        gpio_set_dir(PIN_FB_INJ, GPIO_OUT);
#if FB_INJ_ACTIVE_LOW
        gpio_put(PIN_FB_INJ, 0);              // base/gate low: PNP or P-MOS on
#else
        gpio_put(PIN_FB_INJ, 1);              // diode anode high
#endif
    } else {
        gpio_set_dir(PIN_FB_INJ, GPIO_IN);    // high-Z: nothing drives FB
        gpio_disable_pulls(PIN_FB_INJ);
    }
}

// ---------------------------------------------------------------- ADC
static void adc_setup(void) {
    adc_init();
    adc_gpio_init(PIN_SENSE_ADC);
    adc_select_input(SENSE_ADC_CH);
}

static uint32_t adc_avg_ms(uint32_t ms, uint32_t *n_out) {
    uint64_t deadline = time_us_64() + (uint64_t)ms * 1000u;
    uint32_t n = 0;
    uint64_t acc = 0;
    do {
        acc += adc_read();
        n++;
    } while (time_us_64() < deadline);
    if (n_out) *n_out = n;
    if (!n) return 0;
    last_adc = (uint32_t)((acc + n / 2u) / n);
    return last_adc;
}

// ------------------------------------------------------------- ADC capture
// Free-running ADC into a 32 KiB DMA ring, best effort: if no DMA channel or
// the capture cannot start, the injection still runs and reports trace=off.
// Absolute sample index k lives at trace_buf[k & TRACE_MASK]; `y` prints the
// window around t0 using those absolute indices, so an unwrapped buffer never
// mixes in uninitialised samples.
#define TRACE_RING_BITS   15   // DMA ring size is 2^15 bytes
#define TRACE_SAMPLES     (1u << (TRACE_RING_BITS - 1))  // 16384 halfwords
#define TRACE_MASK        (TRACE_SAMPLES - 1u)
#define TRACE_COUNT_INIT  0x0FFFFFFFu
#define TRACE_PRE         1500u   // 3 ms before t0 at 2 us/sample
#define TRACE_POST        6000u   // 12 ms after t0
#define TRACE_TAIL_US     12000u  // capture time left for TRACE_POST

static uint16_t trace_buf[TRACE_SAMPLES] __attribute__((aligned(1u << TRACE_RING_BITS)));
static int trace_dma = -1;
static uint32_t trace_consumed;
static uint32_t trace_t0;
static uint32_t trace_sample_ns;
static uint64_t trace_t_start;
static bool trace_ok;
static bool trace_valid;
static bool trace_overflow;

static uint32_t trace_remaining(void) {
    return dma_channel_hw_addr(trace_dma)->transfer_count &
           DMA_CH0_TRANS_COUNT_COUNT_BITS;
}

static bool trace_begin(void) {
    if (trace_dma < 0) trace_dma = dma_claim_unused_channel(false);
    if (trace_dma < 0) return false;
    dma_channel_config c = dma_channel_get_default_config(trace_dma);
    channel_config_set_read_increment(&c, false);
    channel_config_set_write_increment(&c, true);
    channel_config_set_dreq(&c, DREQ_ADC);
    channel_config_set_transfer_data_size(&c, DMA_SIZE_16);
    channel_config_set_ring(&c, true, TRACE_RING_BITS);
    dma_channel_set_config(trace_dma, &c, false);
    dma_channel_set_read_addr(trace_dma, &adc_hw->fifo, false);
    dma_channel_set_write_addr(trace_dma, trace_buf, false);
    dma_channel_set_transfer_count(
        trace_dma, dma_encode_transfer_count(TRACE_COUNT_INIT), false);
    adc_run(false);
    adc_fifo_drain();
    adc_fifo_setup(true, true, 1, false, false);
    trace_consumed = 0;
    trace_t0 = 0;
    trace_sample_ns = 0;
    trace_valid = false;   // no stale window between two injections
    trace_overflow = false;
    trace_t_start = time_us_64();
    dma_channel_start(trace_dma);
    adc_run(true);
    trace_ok = true;
    return true;
}

// Called in the timed section at the t0 edge.  One register read costs well
// under an ADC sample (2 us).
static void trace_mark_t0(void) {
    if (trace_ok) trace_t0 = TRACE_COUNT_INIT - trace_remaining();
}

static void trace_end(void) {
    if (!trace_ok) return;
    uint32_t rem = trace_remaining();   // snapshot before stopping
    adc_run(false);
    busy_wait_us_32(2);
    uint32_t rem2 = trace_remaining();
    if (rem2 < rem) rem = rem2;
    trace_overflow = (adc_hw->fcs & ADC_FCS_OVER_BITS) != 0;
    dma_channel_abort(trace_dma);
    adc_fifo_setup(false, false, 0, false, false);
    adc_fifo_drain();
    trace_consumed = TRACE_COUNT_INIT - rem;
    uint64_t elapsed = time_us_64() - trace_t_start;
    trace_sample_ns = trace_consumed
        ? (uint32_t)(elapsed * 1000u / trace_consumed) : 0;
    trace_valid = trace_consumed > 0;
    trace_ok = false;
}

// ------------------------------------------------------------- injection
// `k <pre_us> [post_us]`: inject for pre_us, then (post_us>0) release PEX_RST
// and keep injecting for post_us so the lowered rail covers the fuse sense
// window after the release, then stop.  With post_us=0 the reset is left
// untouched (depth or fall-time measurement) and t0 is the injection start:
// the capture then holds 3 ms of baseline before the edge and 12 ms of ramp
// after it.  premeas/postmeas are the realised widths.
static void cmd_fb_inject(char *line) {
    long pre = 0, post = 0;
    int got = sscanf(line + 1, "%ld %ld", &pre, &post);
    if (got < 1) {
        printf("err usage k <pre_us> [post_us]\n");
        return;
    }
    if (pre < 0) pre = 0;
    if (pre > FB_INJ_MAX_US) pre = FB_INJ_MAX_US;
    if (post < 0) post = 0;
    if (post > FB_INJ_MAX_US) post = FB_INJ_MAX_US;

    // Only capture when t0 cannot fall out of the ring (about 32 ms): the
    // ring is covered pre -> t0 -> TRACE_TAIL.
    bool tracing = trace_begin();
    if (!tracing) trace_valid = false;  // no stale capture
    if (post == 0) trace_mark_t0();     // t0 = injection start
    uint64_t t_start = time_us_64();
    fb_inj_set(true);
    busy_wait_us_32((uint32_t)pre);
    uint64_t t_pre_end = time_us_64();
    if (post > 0) {
        rst_release();
        trace_mark_t0();                 // t0 = PEX_RST release
        busy_wait_us_32((uint32_t)post);
    }
    fb_inj_set(false);
    uint64_t t_end = time_us_64();
    uint32_t premeas = (uint32_t)(t_pre_end - t_start);
    uint32_t postmeas = (uint32_t)(t_end - t_pre_end);
    if (tracing) {
        busy_wait_us_32(TRACE_TAIL_US);  // fill the post-t0 window
        trace_end();
    }
    printf("fb inj done pre=%ld post=%ld premeas=%lu postmeas=%lu rst=%s trace=%s t0=%s\n",
           pre, post, (unsigned long)premeas, (unsigned long)postmeas,
           rst_held ? "held" : "hz",
           (tracing && trace_valid) ? "ok" : "off",
           post > 0 ? "rel" : "injstart");
    printf("ok\n");
}

// `m <delay_us> <hold_us>`: release PEX_RST first, then inject for hold_us
// after delay_us.  t0 is the release; the falling edge lands at t0+delay.
static void cmd_rst_then_inject(char *line) {
    long delay = 0, hold = 0;
    if (sscanf(line + 1, "%ld %ld", &delay, &hold) != 2) {
        printf("err usage m <delay_us> <hold_us>\n");
        return;
    }
    if (delay < 0) delay = 0;
    if (delay > FB_INJ_MAX_US) delay = FB_INJ_MAX_US;
    if (hold < 0) hold = 0;
    if (hold > FB_INJ_MAX_US) hold = FB_INJ_MAX_US;

    bool tracing = trace_begin();
    if (!tracing) trace_valid = false;
    rst_release();
    trace_mark_t0();
    busy_wait_us_32((uint32_t)delay);
    fb_inj_set(true);
    busy_wait_us_32((uint32_t)hold);
    fb_inj_set(false);
    if (tracing) {
        busy_wait_us_32(TRACE_TAIL_US);
        trace_end();
    }
    printf("rst-inj done delay=%ld hold=%ld rst=%s trace=%s\n",
           delay, hold, rst_held ? "held" : "hz",
           (tracing && trace_valid) ? "ok" : "off");
    printf("ok\n");
}

// ------------------------------------------------------------- commands
static void cmd_status(void) {
    uint32_t mv = last_adc * 3300u / 4095u;
    printf("fb injector clk=%luMHz adc=%lu mv=%lu rst=%s trace=%s\n",
           (unsigned long)(clock_get_hz(clk_sys) / 1000000u),
           (unsigned long)last_adc, (unsigned long)mv,
           rst_held ? "low" : "hz", trace_valid ? "valid" : "none");
    printf("ok\n");
}

static void cmd_adc(void) {
    uint32_t n = 0;
    uint32_t c = adc_avg_ms(100, &n);
    printf("adc avg=%lu n=%lu mv=%lu\n",
           (unsigned long)c, (unsigned long)n,
           (unsigned long)(c * 3300u / 4095u));
    printf("ok\n");
}

static void cmd_hold(void) {
    rst_low();
    printf("rst low\nok\n");
}

static void cmd_release(void) {
    rst_release();
    printf("rst high-z\nok\n");
}

static void cmd_pulse(void) {
    rst_low();
    sleep_ms(100);
    rst_release();
    printf("rst pulse 100ms\nok\n");
}

static void cmd_trace(void) {
    if (!trace_valid) {
        printf("err no-capture (run 'k' or 'm' first)\n");
        return;
    }
    // Absolute index k is stored at trace_buf[k & TRACE_MASK].  Clamp the
    // requested window to what the ring still holds and to t0 +/- the
    // pre/post margins, so only written samples are printed.
    uint32_t oldest = trace_consumed > TRACE_SAMPLES
        ? trace_consumed - TRACE_SAMPLES : 0;
    uint32_t newest = trace_consumed - 1u;
    if (trace_t0 < oldest || trace_t0 > newest) {
        printf("err capture-window-lost (t0=%lu oldest=%lu newest=%lu)\n",
               (unsigned long)trace_t0, (unsigned long)oldest,
               (unsigned long)newest);
        return;
    }
    uint32_t first = trace_t0 > TRACE_PRE ? trace_t0 - TRACE_PRE : 0;
    if (first < oldest) first = oldest;
    uint32_t last = trace_t0 + TRACE_POST;
    if (last > newest) last = newest;
    if (last < first) {
        printf("err capture-window-lost (t0=%lu oldest=%lu newest=%lu)\n",
               (unsigned long)trace_t0, (unsigned long)oldest,
               (unsigned long)newest);
        return;
    }
    uint32_t n = last - first + 1u;
    printf("trace n=%lu first=%lu t0=%lu ns_per=%lu over=%u ring=%lu\n",
           (unsigned long)n, (unsigned long)first, (unsigned long)trace_t0,
           (unsigned long)trace_sample_ns, trace_overflow ? 1u : 0u,
           (unsigned long)TRACE_SAMPLES);
    for (uint32_t k = 0; k < n; k += 8u) {
        for (uint32_t j = 0; j < 8u && k + j < n; j++) {
            uint32_t idx = (first + k + j) & TRACE_MASK;
            printf("%s%03X", j ? " " : "", (unsigned)(trace_buf[idx] & 0xFFFu));
        }
        printf("\n");
    }
    printf("ok\n");
}

static void cmd_bootsel(void) {
    printf("reboot to BOOTSEL\nok\n");
    sleep_ms(50);
    reset_usb_boot(0, 0);
}

static void dispatch(char *line) {
    switch (line[0]) {
    case 'v': cmd_status(); break;
    case 's': cmd_adc(); break;
    case 'j': cmd_hold(); break;
    case 'J': cmd_release(); break;
    case 'r': cmd_pulse(); break;
    case 'k': cmd_fb_inject(line); break;
    case 'm': cmd_rst_then_inject(line); break;
    case 'y': cmd_trace(); break;
    case 'b': cmd_bootsel(); break;
    default:  printf("err unknown\n"); break;
    }
}

int main(void) {
    card_ctl_init();
    fb_inj_init();
    adc_setup();
    last_adc = adc_avg_ms(10, NULL);

    stdio_init_all();
    printf("\nfb injector 90hx clk=%luMHz\n",
           (unsigned long)(clock_get_hz(clk_sys) / 1000000u));
    printf("commands: v s j J r k m y b\n");

    char line[64];
    int len = 0;
    while (true) {
        int ch = getchar_timeout_us(0);
        if (ch == PICO_ERROR_TIMEOUT) {
            sleep_us(200);
            continue;
        }
        if (ch == '\r' || ch == '\n') {
            if (len) {
                line[len] = 0;
                dispatch(line);
                len = 0;
            }
            continue;
        }
        if (ch >= 32 && ch < 127) {
            if (len < (int)sizeof(line) - 1) {
                line[len++] = (char)ch;
            } else {
                len = 0;
                printf("err line-too-long\n");
            }
        }
    }
}
