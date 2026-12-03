// PWMVID injector for CMP 90HX (GA102) MSVDD + uP9512P, Raspberry Pi Pico 2.
//
// Wiring: docs/90hx-msvdd-pwmvid-injector.md
//         (schematic docs/img/90hx-msvdd-pwmvid-injector.svg).
//   GP2  -> 1k/1.2k divider -> 100R -> R568 pin2 (U503 pin39,
//           PS_MSVDD_PWMVID_IN).  3.3 V PWM becomes 1.8 V at the pad.
//   GP22 -> PEX_RST*      (drive low only, then high-Z; never drive high)
//   GP26 <- TP513 (MSVDD_SENSE_GPU) via 1k
//
// Boot states, selected by the flash slot:
//   calib  (no valid slot): GP2 = 30 % duty, PEX_RST held low.  The card is
//          held in reset while the rail is calibrated; `J` releases it so
//          `record-v0` can capture the stock rail before R568 is removed.
//   normal (valid slot):    GP2 = stock_ccr, PEX_RST high-Z.
//   `p` holds reset and returns to 30 % for a new calibration; `e` erases the
//   slot and does the same.
//
// The rail is defined before stdio_init_all(): the card's VRM may enable
// while USB is still enumerating, so the PWM pin must never sit at 0 % by
// default.  See docs/90hx-msvdd-pwmvid-injector.md.
//
// Serial protocol (USB CDC, line oriented; every command ends with "ok" or
// "err <reason>"):
//   v                             status line
//   d <ccr>                       set duty (CCR_MIN..CCR_MAX)
//   s                             ADC average over 100 ms
//   c <target_counts>             servo to the stock ADC target
//   p / e                         prepare calibration / erase stock slot + prepare
//   j / J                         hold / release PEX_RST
//   r                             PEX_RST low pulse, 100 ms
//   g <dip> [pw gap pulses delay post]   one glitch attempt, t=0 = PEX_RST release
//   w                             persist current CCR as stock_ccr
//   y                             dump the last glitch ADC capture (t=0 aligned)
//   b                             reboot into BOOTSEL
//
// Timing: t = 0 is the PEX_RST release edge.  The dip train starts at
// -delay_us; each pulse is pw_us low and gap_us high.  A duty step writes the
// PWM compare level immediately, so its edge lands within the current or next
// period (<= 1.48 us at 675.7 kHz); pw/gap below ~5 us are not representable
// and are floored.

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
#define CCR_MIN      2u
#define CCR_MAX      (PWM_WRAP - 2u)  // 219
#define BOOT_DUTY_PCT 30u

#define STOCK_SLOT_OFFSET (PICO_FLASH_SIZE_BYTES - FLASH_SECTOR_SIZE)
#define STOCK_MAGIC       0x31544948u  // "HIT1"
#define STOCK_VERSION     1u

typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t ccr;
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
    if (c > CCR_MAX) c = CCR_MAX;
    return (uint16_t)c;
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

static void pwm_set(uint16_t ccr) {
    if (ccr < CCR_MIN) ccr = CCR_MIN;
    if (ccr > CCR_MAX) ccr = CCR_MAX;
    pwm_set_chan_level(pwm_slice, pwm_chan, ccr);
    cur_ccr = ccr;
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
static void stock_load(void) {
    const stock_slot_t *s = (const stock_slot_t *)(XIP_BASE + STOCK_SLOT_OFFSET);
    stock_valid = false;
    if (s->magic == STOCK_MAGIC && s->version == STOCK_VERSION &&
        s->ccr >= CCR_MIN && s->ccr <= CCR_MAX &&
        s->sum == s->magic + s->version + s->ccr) {
        stock_ccr = s->ccr;
        stock_valid = true;
    }
}

// Read the slot back through XIP.  flash_range_erase/program flush the XIP
// cache before returning, so these reads see what flash holds now.
static bool stock_written_ok(uint16_t ccr) {
    const stock_slot_t *s = (const stock_slot_t *)(XIP_BASE + STOCK_SLOT_OFFSET);
    return s->magic == STOCK_MAGIC && s->version == STOCK_VERSION &&
           s->ccr == ccr &&
           s->sum == (uint32_t)(STOCK_MAGIC + STOCK_VERSION + ccr);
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
    stock_slot_t s = { STOCK_MAGIC, STOCK_VERSION, ccr,
                       STOCK_MAGIC + STOCK_VERSION + ccr };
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
    printf(" adc=%lu mv=%lu stock=%u flash=%s rst=%s\n",
           (unsigned long)last_adc, (unsigned long)mv,
           stock_ccr, stock_valid ? "valid" : "none",
           rst_held ? "low" : "hz");
    printf("ok\n");
}

static void cmd_duty(char *line) {
    char *end = NULL;
    long v = strtol(line + 1, &end, 10);
    if (end == line + 1) { printf("err usage d <ccr>\n"); return; }
    if (v < (long)CCR_MIN || v > (long)CCR_MAX) {
        printf("err ccr-range %u..%u\n", CCR_MIN, CCR_MAX);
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

// Servo to a recorded stock ADC target.  Initial calibration starts at 30 %,
// below the target, so its first move is up; an idle recheck may need a small
// move down (lower duty is the safe direction).  The first step must move the
// ADC: before PGOOD the uP9512P ignores PWMVID and the rail sits at its boot
// divider, so stepping blind would jump when PGOOD rises.
static void cmd_servo(char *line) {
    char *end = NULL;
    long target = strtol(line + 1, &end, 10);
    if (end == line + 1 || target < 0 || target > 4095) {
        printf("err usage c <target_counts 0..4095>\n");
        return;
    }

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
    if ((dir > 0 && start >= CCR_MAX) || (dir < 0 && start <= CCR_MIN)) {
        printf("servo done ccr=%u adc=%lu target=%ld status=CCR_LIMIT\n",
               start, (unsigned long)before, target);
        printf("ok\n");
        return;
    }

    pwm_set((uint16_t)(start + dir));
    uint32_t after = adc_avg_ms(100, NULL);
    long delta = (long)after - (long)before;
    if (labs(delta) < 2) {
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
        if ((dir > 0 && cur_ccr >= CCR_MAX) ||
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
    if (strcmp(status, "OK") == 0 && dir > 0 && cur_ccr >= CCR_MAX &&
        (long)adc < target - 2)
        status = "CCR_MAX";
    if (strcmp(status, "OK") == 0 && dir < 0 && cur_ccr <= CCR_MIN &&
        (long)adc > target + 2)
        status = "CCR_MIN";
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
    printf("stock ccr=%u saved rst=hz\nok\n", stock_ccr);
}

// Explicit calibration entry: reset first, then drop to the 30 % starting
// point.  Used after V0 has been recorded and R568 has been removed.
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

static void cmd_glitch(char *line) {
    int dip = 0, pw = 50, gap = 50, pulses = 3, delay = 117, post = 200;
    int got = sscanf(line + 1, "%d %d %d %d %d %d",
                     &dip, &pw, &gap, &pulses, &delay, &post);
    if (got < 1) {
        printf("err usage g <dip_ccr> [pw_us gap_us pulses delay_us post_us]\n");
        return;
    }
    if (dip < (int)CCR_MIN || dip > (int)CCR_MAX) {
        printf("err dip-range %u..%u\n", CCR_MIN, CCR_MAX);
        return;
    }
    if (pw < 5) pw = 5;
    if (gap < 5) gap = 5;
    if (pulses < 1) pulses = 1;
    if (pulses > 16) pulses = 16;
    if (delay < 0) delay = 0;
    if (delay > 5000) delay = 5000;
    if (post < 0) post = 0;
    if (post > 100000) post = 100000;

    uint16_t restore = cur_ccr;
    gstep_t st[40];
    int ns = 0;
    // Reset must be asserted before the first dip, or the card is dragged low
    // while still running.  The default delay keeps the fixed -1000 us edge;
    // a longer train moves it to -(delay + 100) so it still leads by 100 us.
    int32_t t_rst_low = delay <= 900 ? -1000 : -(int32_t)(delay + 100);
    st[ns++] = (gstep_t){ t_rst_low, ACT_RST_LOW, 0 };
    int32_t t = -(int32_t)delay;
    int32_t train_end = t;
    for (int p = 0; p < pulses && ns < 36; p++) {
        st[ns++] = (gstep_t){ t, ACT_CCR, (uint16_t)dip };
        train_end = t + pw;
        st[ns++] = (gstep_t){ train_end, ACT_CCR, restore };
        t += pw + gap;
    }
    st[ns++] = (gstep_t){ 0, ACT_RST_REL, 0 };
    st[ns++] = (gstep_t){ (train_end > 0 ? train_end : 0) + post,
                          ACT_CCR, restore };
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
    bool tracing = trace_begin();
    if (!tracing) trace_valid = false;  // no stale capture
    uint64_t t0 = time_us_64() - (uint64_t)(int64_t)st[0].t_us;
    for (int i = 0; i < ns; i++) {
        int64_t want = (int64_t)(t0 + (uint64_t)(int64_t)st[i].t_us);
        while ((int64_t)time_us_64() < want) tight_loop_contents();
        switch (st[i].act) {
        case ACT_CCR:      pwm_set(st[i].arg); break;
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
    printf("glitch done dip=%d pw=%d gap=%d pulses=%d delay=%d post=%d adc=%lu steps=%d trace=%s rst=%s\n",
           dip, pw, gap, pulses, delay, post, (unsigned long)adc, ns,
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

    // Define the rail before anything slow: USB enumeration must not delay
    // the PWM pin out of its safe duty.
    uint16_t boot = stock_valid ? stock_ccr : pct_to_ccr(BOOT_DUTY_PCT);
    pwm_out_init(boot);
    card_ctl_init();
    calib_mode = !stock_valid;
    if (calib_mode) rst_low();  // no slot: hold the card in reset until J
    adc_setup();
    last_adc = adc_avg_ms(10, NULL);

    stdio_init_all();
    printf("\npwmvid 90hx wrap=%u clk=%luMHz mode=%s stock=%u(%s)\n",
           PWM_WRAP, (unsigned long)(clock_get_hz(clk_sys) / 1000000u),
           calib_mode ? "calib" : "normal", stock_ccr,
           stock_valid ? "flash" : "none");
    printf("commands: v d s c p e j J r g w y b\n");
    if (calib_mode)
        printf("calib: PEX_RST low; 'J' releases for record-v0, 'p' re-arms\n");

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