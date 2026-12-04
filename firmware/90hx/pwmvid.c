// PWMVID injector for CMP 90HX (GA102) MSVDD + uP9512P, Raspberry Pi Pico 2.
//
// Wiring: docs/90hx-msvdd-glitch.md
//         (schematic docs/img/90hx-msvdd-glitch.svg).
//   GP2  -> 1k/1.2k divider -> 100R -> R568 pin2 (U503 pin39,
//           PS_MSVDD_PWMVID_IN).  3.3 V PWM becomes 1.8 V at the pad.
//   GP22 -> PEX_RST*      (drive low only, then high-Z; never drive high)
//   GP26 <- TP513 (MSVDD_SENSE_GPU) via 1k
//
// One firmware serves both reference networks, selected at build time:
//   REF_NET=stock   R570 fitted:      V = 0.301 + 0.998 * D
//   REF_NET=direct  R570 bridged:     V = 1.59 * D
// The flash slot records the network that wrote it; a slot from the other
// build is rejected and the Pico boots in calib with PEX_RST held.
//
// Boot states, selected by the flash slot:
//   calib  (no valid slot): PEX_RST held low, then GP2 = 45 % duty (CCR 100,
//          just under the stock point).  The card stays in reset while the
//          rail is calibrated; `J` releases it so `record-v0` can capture the
//          stock rail before R568 is removed.
//   normal (valid slot):    GP2 = stock_ccr, PEX_RST high-Z.
//   `p` holds reset and returns to 45 % for a new calibration; `e` erases the
//   slot and does the same.
//
// The rail is defined before stdio_init_all(): the card's VRM may enable
// while USB is still enumerating, so the PWM pin must never sit at a wrong
// duty.  See docs/90hx-msvdd-glitch.md.
//
// Serial protocol (USB CDC, line oriented; every command ends with "ok" or
// "err <reason>"):
//   v                             status line
//   d <ccr>                       set duty (CCR_MIN..ccr_limit)
//   s                             ADC average over 100 ms
//   c <target_counts>             servo to the stock ADC target
//   p / e                         prepare calibration / erase stock slot + prepare
//   j / J                         hold / release PEX_RST
//   r                             PEX_RST low pulse, 100 ms
//   g <post_us> <t_us>:<ccr> ...  one glitch attempt, 1..8 steps, t=0 = PEX_RST release
//   w                             persist current CCR as stock_ccr (>= STOCK_FLOOR)
//   y                             dump the last glitch ADC capture (t=0 aligned)
//   b                             reboot into BOOTSEL
//
// Timing: t = 0 is the PEX_RST release edge.  Reset is asserted at
// min(-1000 us, t_first - 100 us), each step writes its CCR at its t_us, and
// the release happens at t = 0.  The restore level (stock_ccr, or the level at
// command time when no slot exists) is written at t_last + post_us and again
// after the loop, so no step list can leave the rail low while the GPU runs.
// A duty step writes the PWM compare level immediately, so its edge lands
// within the current or next period (<= 1.48 us at 675.7 kHz).

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "pico/stdlib.h"
#include "hardware/adc.h"
#include "hardware/clocks.h"
#include "hardware/dma.h"
#include "hardware/flash.h"
#include "hardware/pwm.h"
#include "hardware/sync.h"
#include "pico/bootrom.h"

#include "board.h"

#define PWM_WRAP     221u             // 150 MHz / 222 = 675.7 kHz
#define CCR_ABS_MAX   150u            // about 1.0 V (stock net) / 1.07 V (direct)
#define BOOT_DUTY_PCT 45u             // calibration start: CCR 100, just under stock
#ifndef REF_NET_DIRECT
#define REF_NET_DIRECT 0
#endif
#define STOCK_FLOOR 70u               // `w` refuses a stock below this in both networks
#if REF_NET_DIRECT
#define CCR_MIN 28u                   // steady floor, about 0.20 V at 1.59 V/D
#define DIP_MIN 20u                   // lowest level allowed inside a `g` step list
#define STEP_MAX 50u                  // largest drop between two `g` levels (about 0.36 V)
#define STEP_DWELL 80u                // shortest spacing between two `g` level drops
#else
#define CCR_MIN 2u
#define DIP_MIN 2u
#define STEP_MAX 0u
#define STEP_DWELL 0u
#endif

#define STOCK_SLOT_OFFSET (PICO_FLASH_SIZE_BYTES - FLASH_SECTOR_SIZE)
#define STOCK_MAGIC       0x31544948u  // "HIT1"
#define STOCK_VERSION     2u

typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t ccr;
    uint16_t net;      // REF_NET_DIRECT that wrote the slot
    uint32_t sum;
} stock_slot_t;

typedef enum { ACT_CCR, ACT_RST_LOW, ACT_RST_REL } act_t;
typedef struct {
    int32_t t_us;
    act_t act;
    uint16_t arg;
} gstep_t;

static uint pwm_slice, pwm_chan;
static uint16_t cur_ccr = CCR_MIN;
static uint16_t stock_ccr;
static bool stock_valid;
static bool calib_mode;
static bool rst_held;
static uint32_t last_adc;

static void print_duty(void) {
    uint32_t n = cur_ccr * 10000u / (PWM_WRAP + 1u);
    printf("ccr=%u duty=%lu.%02lu%%", cur_ccr,
           (unsigned long)(n / 100u), (unsigned long)(n % 100u));
}

static uint16_t pct_to_ccr(uint32_t pct) {
    uint32_t c = (pct * (PWM_WRAP + 1u) + 50u) / 100u;
    if (c < CCR_MIN) c = CCR_MIN;
    if (c > CCR_ABS_MAX) c = CCR_ABS_MAX;
    return (uint16_t)c;
}

// Highest CCR any command may use.  With a slot, 15 % above the recorded stock
// point so a stale value cannot overdrive the rail; before that, the absolute
// cap.  The network-specific floor lives in CCR_MIN/DIP_MIN, not here.
static uint16_t ccr_limit(void) {
    if (!stock_valid) return CCR_ABS_MAX;
    uint32_t lim = (uint32_t)stock_ccr + stock_ccr * 15u / 100u;
    return lim > CCR_ABS_MAX ? CCR_ABS_MAX : (uint16_t)lim;
}

// --------------------------------------------------------------- actuation
static void pwm_out_init(uint16_t ccr) {
    gpio_set_function(PIN_PWMVID_OUT, GPIO_FUNC_PWM);
    pwm_slice = pwm_gpio_to_slice_num(PIN_PWMVID_OUT);
    pwm_chan = pwm_gpio_to_channel(PIN_PWMVID_OUT);
    pwm_set_clkdiv_int_frac(pwm_slice, 1, 0);  // 150 MHz / 222 = 675.7 kHz
    pwm_set_wrap(pwm_slice, PWM_WRAP);
    pwm_set_chan_level(pwm_slice, pwm_chan, ccr);
    pwm_set_enabled(pwm_slice, true);
    cur_ccr = ccr;
}

// Raw level write for the timed `g` steps: a dip may sit below the steady
// floor (down to DIP_MIN), never below it.
static void pwm_write(uint16_t ccr) {
    if (ccr < DIP_MIN) ccr = DIP_MIN;
    if (ccr > CCR_ABS_MAX) ccr = CCR_ABS_MAX;
    pwm_set_chan_level(pwm_slice, pwm_chan, ccr);
    cur_ccr = ccr;
}

static void pwm_set(uint16_t ccr) {
    if (ccr < CCR_MIN) ccr = CCR_MIN;
    if (ccr > CCR_ABS_MAX) ccr = CCR_ABS_MAX;
    pwm_write(ccr);
}

// PEX_RST_BUF* carries an external pull-up; drive low, release to high-Z.
// Never drive high: the net is a 1.8 V push-pull reset.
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

static void pulse_low(uint32_t ms) {
    rst_low();
    sleep_ms(ms);
    rst_release();
}

// ---------------------------------------------------------------- ADC
static void adc_setup(void) {
    adc_init();
    adc_gpio_init(PIN_MSVDD_ADC);
    adc_select_input(MSVDD_ADC_CH);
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

// ------------------------------------------------------- stock calibration
// A slot is usable only in the build of the network that wrote it: the two
// networks map the same CCR to different rails.  Any older slot fails on
// version, and the Pico boots in calib with PEX_RST held.
static void stock_load(void) {
    const stock_slot_t *s = (const stock_slot_t *)(XIP_BASE + STOCK_SLOT_OFFSET);
    stock_valid = false;
    if (s->magic == STOCK_MAGIC && s->version == STOCK_VERSION &&
        s->net == REF_NET_DIRECT &&
        s->ccr >= CCR_MIN && s->ccr <= CCR_ABS_MAX &&
        s->sum == s->magic + s->version + s->net + s->ccr) {
        stock_ccr = s->ccr;
        stock_valid = true;
    }
}

// Read the slot back through XIP.  flash_range_erase/program flush the XIP
// cache before returning, so these reads see what flash holds now.
static bool stock_written_ok(uint16_t ccr) {
    const stock_slot_t *s = (const stock_slot_t *)(XIP_BASE + STOCK_SLOT_OFFSET);
    return s->magic == STOCK_MAGIC && s->version == STOCK_VERSION &&
           s->ccr == ccr && s->net == REF_NET_DIRECT &&
           s->sum == (uint32_t)(STOCK_MAGIC + STOCK_VERSION +
                                REF_NET_DIRECT + ccr);
}

static bool stock_erased_ok(void) {
    const uint8_t *p = (const uint8_t *)(XIP_BASE + STOCK_SLOT_OFFSET);
    for (size_t i = 0; i < sizeof(stock_slot_t); i++)
        if (p[i] != 0xFFu) return false;
    return true;
}

static bool stock_save(uint16_t ccr) {
    uint8_t page[FLASH_PAGE_SIZE];
    memset(page, 0, sizeof page);
    stock_slot_t s = { STOCK_MAGIC, STOCK_VERSION, ccr, REF_NET_DIRECT,
                       STOCK_MAGIC + STOCK_VERSION + REF_NET_DIRECT + ccr };
    memcpy(page, &s, sizeof s);
    uint32_t ints = save_and_disable_interrupts();
    flash_range_erase(STOCK_SLOT_OFFSET, FLASH_SECTOR_SIZE);
    flash_range_program(STOCK_SLOT_OFFSET, page, FLASH_PAGE_SIZE);
    restore_interrupts(ints);
    return stock_written_ok(ccr);
}

static bool stock_erase(void) {
    uint32_t ints = save_and_disable_interrupts();
    flash_range_erase(STOCK_SLOT_OFFSET, FLASH_SECTOR_SIZE);
    restore_interrupts(ints);
    return stock_erased_ok();
}

// ------------------------------------------------------- glitch trace
// Free-running ADC into a 32 KiB DMA ring, best effort: if no DMA channel or
// the capture cannot start, `g` still runs and reports trace=off.  Absolute
// sample index k lives at trace_buf[k & TRACE_MASK]; `y` prints the window
// around t0 (PEX_RST release) using those absolute indices, so an unwrapped
// buffer never mixes in uninitialised samples.
#define TRACE_RING_BITS   15   // DMA ring size is 2^15 bytes
#define TRACE_SAMPLES     (1u << (TRACE_RING_BITS - 1))  // 16384 halfwords
#define TRACE_MASK        (TRACE_SAMPLES - 1u)
#define TRACE_COUNT_INIT  0x0FFFFFFFu
#define TRACE_PRE         1500u   // 3 ms before t0 at 2 us/sample
#define TRACE_POST        6000u   // 12 ms after t0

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
    trace_valid = false;   // no stale window between g and y
    trace_overflow = false;
    trace_t_start = time_us_64();
    dma_channel_start(trace_dma);
    adc_run(true);
    trace_ok = true;
    return true;
}

// Called in the timed loop right after the PEX_RST release.  One register
// read costs well under an ADC sample (2 us).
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

// ------------------------------------------------------------- commands
static void cmd_status(void) {
    uint32_t mv = last_adc * 3300u / 4095u;
    printf("pwmvid clk=%luMHz mode=%s wrap=%u ",
           (unsigned long)(clock_get_hz(clk_sys) / 1000000u),
           calib_mode ? "calib" : "normal", PWM_WRAP);
    print_duty();
    printf(" adc=%lu mv=%lu stock=%u flash=%s net=%s lim=%u rst=%s\n",
           (unsigned long)last_adc, (unsigned long)mv,
           stock_ccr, stock_valid ? "valid" : "none",
           REF_NET_DIRECT ? "direct" : "stock", ccr_limit(),
           rst_held ? "low" : "hz");
    printf("ok\n");
}

static void cmd_duty(char *line) {
    char *end = NULL;
    long v = strtol(line + 1, &end, 10);
    if (end == line + 1) { printf("err usage d <ccr>\n"); return; }
    if (v < (long)CCR_MIN || v > (long)ccr_limit()) {
        printf("err ccr-range %u..%u\n", CCR_MIN, ccr_limit());
        return;
    }
    pwm_set((uint16_t)v);
    printf("duty ");
    print_duty();
    printf("\nok\n");
}

static void cmd_adc(void) {
    uint32_t n = 0;
    uint32_t c = adc_avg_ms(100, &n);
    printf("adc avg=%lu n=%lu mv=%lu\n",
           (unsigned long)c, (unsigned long)n,
           (unsigned long)(c * 3300u / 4095u));
    printf("ok\n");
}

// Servo to a recorded stock ADC target.  Calibration starts at 45 %, just
// under the stock point, so a fresh calibration normally moves up; an idle
// recheck may need a small move down (lower duty is the safe direction).  The
// first step must move the ADC in the commanded direction: before PGOOD the
// uP9512P ignores PWMVID and the rail sits at its boot divider, so stepping
// blind would jump when PGOOD rises.  The ceiling is ccr_limit(), the floor
// CCR_MIN, both network-specific.
static void cmd_servo(char *line) {
    char *end = NULL;
    long target = strtol(line + 1, &end, 10);
    if (end == line + 1 || target < 0 || target > 4095) {
        printf("err usage c <target_counts 0..4095>\n");
        return;
    }

    uint16_t lim = ccr_limit();
    uint32_t before = adc_avg_ms(100, NULL);
    uint16_t start = cur_ccr;
    long gap = target - (long)before;
    if (labs(gap) <= 2) {
        printf("servo follow delta=0\n");
        printf("servo done ccr=%u adc=%lu target=%ld status=OK\n",
               start, (unsigned long)before, target);
        printf("ok\n");
        return;
    }

    int dir = gap > 0 ? 1 : -1;
    if ((dir > 0 && start >= lim) || (dir < 0 && start <= CCR_MIN)) {
        printf("servo done ccr=%u adc=%lu target=%ld status=CCR_LIMIT\n",
               start, (unsigned long)before, target);
        printf("ok\n");
        return;
    }

    pwm_set((uint16_t)(start + dir));
    uint32_t after = adc_avg_ms(100, NULL);
    long delta = (long)after - (long)before;
    if (delta * dir < 2) {
        pwm_set(start);
        printf("servo status=NOT_FOLLOWING ccr=%u adc=%lu target=%ld\n",
               start, (unsigned long)before, target);
        printf("err not-following\n");
        return;
    }
    printf("servo follow delta=%ld dir=%d\n", delta, dir);

    const char *status = "OK";
    uint16_t prev_ccr = start;
    uint32_t prev_adc = before;
    uint32_t adc = after;
    while (true) {
        if (getchar_timeout_us(0) != PICO_ERROR_TIMEOUT) {
            status = "ABORTED";
            break;
        }
        if ((long)adc >= target - 2 && (long)adc <= target + 2) break;
        if (dir > 0 && (long)adc > target + 25) {
            status = "OVERSHOOT";
            break;
        }
        if ((dir > 0 && (long)adc > target) ||
            (dir < 0 && (long)adc < target)) break;  // crossed; choose below
        if ((dir > 0 && cur_ccr >= lim) ||
            (dir < 0 && cur_ccr <= CCR_MIN)) break;
        prev_ccr = cur_ccr;
        prev_adc = adc;
        pwm_set((uint16_t)(cur_ccr + dir));
        adc = adc_avg_ms(100, NULL);
        printf("servo step ");
        print_duty();
        printf(" adc=%lu\n", (unsigned long)adc);
    }
    if (strcmp(status, "OVERSHOOT") == 0) {
        // The guard fires when a step jumped past target+25; return to the
        // step before the jump even if that sample is farther from target.
        pwm_set(prev_ccr);
        adc = prev_adc;
    } else if (labs((long)prev_adc - target) < labs((long)adc - target)) {
        pwm_set(prev_ccr);
        adc = prev_adc;
        if (strcmp(status, "OK") == 0) status = "CLOSEST_BACK";
    }
    if (strcmp(status, "OK") == 0 && dir > 0 && cur_ccr >= lim &&
        (long)adc < target - 2)
        status = "CCR_LIMIT";
    if (strcmp(status, "OK") == 0 && dir < 0 && cur_ccr <= CCR_MIN &&
        (long)adc > target + 2)
        status = "CCR_LIMIT";
    printf("servo done ccr=%u adc=%lu target=%ld status=%s\n",
           cur_ccr, (unsigned long)adc, target, status);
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
    pulse_low(100);
    printf("rst pulse 100ms\nok\n");
}

static void cmd_persist(void) {
    if (cur_ccr < CCR_MIN || cur_ccr > CCR_ABS_MAX) {
        printf("err stock-out-of-range %u..%u\n", CCR_MIN, CCR_ABS_MAX);
        return;
    }
    if (cur_ccr < STOCK_FLOOR) {
        printf("err stock-too-low %u..%u\n", STOCK_FLOOR, CCR_ABS_MAX);
        return;
    }
    if (!stock_save(cur_ccr)) {
        // Slot did not read back as programmed: stay in the current mode and
        // leave PEX_RST untouched.
        printf("err stock-write-failed\n");
        return;
    }
    stock_ccr = cur_ccr;
    stock_valid = true;
    calib_mode = false;
    if (rst_held) rst_release();
    printf("stock ccr=%u net=%s saved rst=hz\nok\n",
           stock_ccr, REF_NET_DIRECT ? "direct" : "stock");
}

// Explicit calibration entry: reset first, then drop to the 45 % starting
// point (CCR 100).  Used after V0 has been recorded and R568 has been removed.
static void cmd_prepare(void) {
    rst_low();
    pwm_set(pct_to_ccr(BOOT_DUTY_PCT));
    calib_mode = true;
    printf("calib prepared ");
    print_duty();
    printf(" rst=low\nok\n");
}

// Erase the stock slot and verify it, then enter calibration.  A UF2 reflash
// does not reliably clear the last flash sector, so this is the supported way
// back.  A failed erase leaves the mode and PEX_RST as they were.
static void cmd_erase(void) {
    if (!stock_erase()) {
        printf("err stock-erase-failed\n");
        return;
    }
    rst_low();
    pwm_set(pct_to_ccr(BOOT_DUTY_PCT));
    calib_mode = true;
    stock_valid = false;
    stock_ccr = 0;
    printf("stock erased; calib prepared ");
    print_duty();
    printf(" rst=low\nok\n");
}

// One `<t_us>:<ccr>` token.  False on a malformed token; *p advances past it.
static bool parse_step(const char *s, long *t_us, long *ccr, const char **p) {
    char *end = NULL;
    long t = strtol(s, &end, 10);
    if (end == s || *end != ':') return false;
    const char *c = end + 1;
    long v = strtol(c, &end, 10);
    if (end == c || (*end != 0 && *end != ' ')) return false;
    *t_us = t;
    *ccr = v;
    *p = end;
    return true;
}

// `g <post_us> <t_us>:<ccr> [...]`: 1..8 timed CCR steps around the PEX_RST
// release.  t = 0 is the release; reset is asserted 100 us before the first
// step (at least 1000 us before t0).  On the direct build no two consecutive
// levels may drop more than STEP_MAX and a drop must follow the previous level
// change by at least STEP_DWELL (a single deep step, or two quick ones, latch
// OVP), and the restore level is written at t_last + post_us and again after
// the loop.  `w` refuses a stock below STOCK_FLOOR in both builds.
static void cmd_glitch(char *line) {
    char *end = NULL;
    long post = strtol(line + 1, &end, 10);
    const char *p = end;
    while (*p == ' ') p++;
    if (end == line + 1 || *p == 0) {
        printf("err usage g <post_us> <t_us>:<ccr> ...\n");
        return;
    }
    if (post < 0 || post > 100000) {
        printf("err post-range 0..100000\n");
        return;
    }

    int32_t t_in[8];
    long c_in[8];
    int n = 0;
    while (*p) {
        if (n >= 8) {
            printf("err steps-range 1..8\n");
            return;
        }
        long t = 0, c = 0;
        const char *e = NULL;
        if (!parse_step(p, &t, &c, &e)) {
            printf("err usage g <post_us> <t_us>:<ccr> ...\n");
            return;
        }
        t_in[n] = (int32_t)t;
        c_in[n] = c;
        n++;
        p = e;
        while (*p == ' ') p++;
    }
    if (n < 1) {
        printf("err steps-range 1..8\n");
        return;
    }
    uint16_t lim = ccr_limit();
    for (int i = 0; i < n; i++) {
        if (t_in[i] < -5000 || t_in[i] > 20000) {
            printf("err time-range -5000..20000\n");
            return;
        }
        if (c_in[i] < (long)DIP_MIN || c_in[i] > (long)lim) {
            printf("err step-range %u..%u\n", DIP_MIN, lim);
            return;
        }
        if (i && t_in[i] <= t_in[i - 1]) {
            printf("err step-order\n");
            return;
        }
    }

    uint16_t restore = stock_valid ? stock_ccr : cur_ccr;
#if REF_NET_DIRECT
    // The direct network's reference is one 16 us pole driven by the REFADJ
    // buffer, and the OVP comparator is ratio based (VFB > 155 % of EAP for
    // 5 us latches the part).  One deep drop outruns the loop; every drop
    // between consecutive levels is limited, and a drop must also wait for
    // the rail to settle at the previous level, otherwise two quick small
    // drops move the reference like one deep drop.  A deep dip needs a mid
    // step with a real dwell.
    {
        long prev = (long)cur_ccr;   // the level the rail is at right now
        int32_t prev_t = 0;
        bool have_prev = false;
        for (int i = 0; i < n; i++) {
            if (prev - c_in[i] > (long)STEP_MAX) {
                printf("err step-too-big drop=%ld max=%u\n",
                       prev - c_in[i], STEP_MAX);
                return;
            }
            if (have_prev && prev > c_in[i] &&
                t_in[i] - prev_t < (int32_t)STEP_DWELL) {
                printf("err step-dwell gap=%ld min=%u\n",
                       (long)(t_in[i] - prev_t), STEP_DWELL);
                return;
            }
            prev = c_in[i];
            prev_t = t_in[i];
            have_prev = true;
        }
    }
#endif
    int32_t t_first = t_in[0];
    int32_t t_last = t_in[n - 1];
    gstep_t st[12];
    int ns = 0;
    int32_t t_rst_low = t_first < -900 ? t_first - 100 : -1000;
    st[ns++] = (gstep_t){ t_rst_low, ACT_RST_LOW, 0 };
    for (int i = 0; i < n; i++)
        st[ns++] = (gstep_t){ t_in[i], ACT_CCR, (uint16_t)c_in[i] };
    st[ns++] = (gstep_t){ 0, ACT_RST_REL, 0 };
    st[ns++] = (gstep_t){ t_last + (int32_t)post, ACT_CCR, restore };
    // Stable insert: a step at t = 0 stays ahead of the release, and the
    // reset-low entry is the earliest by construction.
    for (int i = 1; i < ns; i++) {
        gstep_t k = st[i];
        int j = i - 1;
        while (j >= 0 && st[j].t_us > k.t_us) {
            st[j + 1] = st[j];
            j--;
        }
        st[j + 1] = k;
    }

    // In calib mode the card is intentionally held in reset.  `g` may still
    // run (bench capture), but it must not release PEX_RST: that would let the
    // GPU boot at the dip voltage.  Persist a stock CCR and reboot to normal
    // mode before using `g` on a live card.
    bool may_release = !calib_mode;
    bool tracing = trace_begin();       // starts just before the first entry
    if (!tracing) trace_valid = false;  // no stale capture
    uint64_t t0 = time_us_64() - (uint64_t)(int64_t)st[0].t_us;
    for (int i = 0; i < ns; i++) {
        int64_t want = (int64_t)(t0 + (uint64_t)(int64_t)st[i].t_us);
        while ((int64_t)time_us_64() < want) tight_loop_contents();
        switch (st[i].act) {
        case ACT_CCR:      pwm_write(st[i].arg); break;
        case ACT_RST_LOW:  rst_low(); break;
        case ACT_RST_REL:
            if (may_release) rst_release();
            trace_mark_t0();  // scheduled t=0 even when the release is skipped
            break;
        }
    }
    // Invariants: rail restored; reset released only outside calib mode.
    if (may_release) rst_release();
    pwm_set(restore);
    busy_wait_us_32(12000);  // cover the post-release window in the ring
    trace_end();
    uint32_t adc = adc_avg_ms(20, NULL);
    printf("glitch done steps=%d post=%ld first=%ld last=%ld restore=%u adc=%lu trace=%s rst=%s\n",
           n, post, (long)t_first, (long)t_last, restore, (unsigned long)adc,
           (tracing && trace_valid) ? "ok" : "off",
           may_release ? "hz" : "held");
    printf("ok\n");
}

static void cmd_trace(void) {
    if (!trace_valid) {
        printf("err no-glitch-capture (run 'g' first)\n");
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
    case 'd': cmd_duty(line); break;
    case 's': cmd_adc(); break;
    case 'c': cmd_servo(line); break;
    case 'p': cmd_prepare(); break;
    case 'e': cmd_erase(); break;
    case 'j': cmd_hold(); break;
    case 'J': cmd_release(); break;
    case 'r': cmd_pulse(); break;
    case 'g': cmd_glitch(line); break;
    case 'w': cmd_persist(); break;
    case 'y': cmd_trace(); break;
    case 'b': cmd_bootsel(); break;
    default:  printf("err unknown\n"); break;
    }
}

int main(void) {
    stock_load();
    card_ctl_init();

    // Define the rail before anything slow: USB enumeration must not delay
    // the PWM pin out of its safe duty.  Without a slot the card is held in
    // reset first, then GP2 is driven to the 45 % calibration start; with a
    // slot the rail takes the recorded stock level and PEX_RST stays high-Z.
    calib_mode = !stock_valid;
    if (calib_mode) rst_low();  // no slot: hold the card in reset until J
    pwm_out_init(stock_valid ? stock_ccr : pct_to_ccr(BOOT_DUTY_PCT));
    adc_setup();
    last_adc = adc_avg_ms(10, NULL);

    stdio_init_all();
    printf("\npwmvid 90hx wrap=%u clk=%luMHz net=%s mode=%s stock=%u(%s)\n",
           PWM_WRAP, (unsigned long)(clock_get_hz(clk_sys) / 1000000u),
           REF_NET_DIRECT ? "direct" : "stock",
           calib_mode ? "calib" : "normal", stock_ccr,
           stock_valid ? "flash" : "none");
    printf("commands: v d s c p e j J r g w y b\n");
    if (calib_mode)
        printf("calib: PEX_RST low; 'J' releases for record-v0, 'p' re-arms\n");

    char line[96];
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