/*
 * Tenth scan board: Teensy 4.1 main. UNTESTED AND NEVER COMPILED. Nothing in this repository builds it, and it has
 * never run on a Teensy, a DAC, a galvo or a laser. It is a starting point to bring up on the bench with the laser
 * UNPLUGGED and an oscilloscope on the DAC outputs and the laser enable line (see README.md, "Bring-up").
 *
 * Build (Teensyduino 1.59+ or PlatformIO "teensy41"): put this file and scan_core.c, scan_proto.c, scan_link.c,
 * scan_board.c and their headers in one sketch folder. Do NOT add host_harness.c or host_sim.c (PC only).
 *
 * What runs where:
 *   - IntervalTimer at 10 us (100 kHz, the XY2-100 sample rate) calls on_tick(): sample the two sense inputs,
 *     force the laser off at once if either is low, write the DAC and laser outputs computed last tick, then let
 *     scan_core compute the next tick. Mirrors and laser therefore always change together, one tick after compute.
 *   - loop(): USB bytes in -> link -> message layer -> scan_core (timer masked while a payload runs),
 *     scan_core events -> link -> USB bytes out, the "laser busy" line to the Octopus.
 * IntervalTimer: https://pjrc.com/teensy/td_timing_IntervalTimer.html (float microseconds, priority 0 = highest).
 * DAC8552: https://www.ti.com/lit/gpn/dac8552 (24-bit SPI word, data on SCLK falling edge, up to 30 MHz at
 * VDD 3.6-5.5 V, VIH 2.4 V at VDD 5 V so the Teensy's 3.3 V logic drives it directly, VOUT = VREF * D / 65536).
 */
#include <Arduino.h>
#include <SPI.h>

extern "C" {
#include "scan_board.h"
}

/* ---- pin map (Teensy 4.1). All inputs are 3.3 V only: the Teensy 4.1 is NOT 5 V tolerant. ---------------------- */
static const int PIN_DAC_SYNC = 10;  /* DAC8552 SYNC (active low). SPI: MOSI 11 -> DIN, SCK 13 -> SCLK */
static const int PIN_LASER_PWM = 2;  /* laser driver PWM / TTL power input (FlexPWM) */
static const int PIN_LASER_EN = 3;   /* laser enable, HIGH = may emit. 10k pull-down on the board: reset = off */
static const int PIN_INTERLOCK = 4;  /* HIGH = door closed and e-stop released (optocoupler from the 24 V chain) */
static const int PIN_BED_READY = 5;  /* HIGH = Octopus says the roller is parked (optocoupler) */
static const int PIN_BUSY = 6;       /* to Octopus: HIGH while a layer is RUNNING */
static const int PIN_GALVO_FAULT = 7; /* optional: galvo driver fault output. Read but not acted on yet (open item) */
static const int PIN_LED = 9;        /* status LED (pin 13 is SPI SCK on the Teensy 4.1) */

/* Laser PWM: 25 kHz, 12 bits. Check the laser driver's maximum modulation frequency before raising it. */
static const float LASER_PWM_HZ = 25000.0f;
static const int LASER_PWM_BITS = 12;

/* DAC8552 command bytes (DB23..DB16): LDB(21) LDA(20) buffer select(18) power-down(17,16). */
static const uint8_t DAC_WRITE_A = 0x00; /* load buffer A only */
static const uint8_t DAC_WRITE_B_LOAD_AB = 0x34; /* load buffer B, then update both outputs together */
static SPISettings dac_spi(30000000, MSBFIRST, SPI_MODE1);

/* The board state is ~400 KiB (the segment buffer): keep it in RAM2 (DMAMEM, 512 KiB) so RAM1 stays free. */
DMAMEM static scan_board_t board;
static IntervalTimer tick_timer;
static volatile scan_output_t next_out = {SCAN_CENTER_CODE, SCAN_CENTER_CODE, 0};
static volatile uint16_t pwm_now = 0xffff;
static volatile uint32_t isr_count;

static void lock(int on)
{
    if (on)
        noInterrupts();
    else
        interrupts();
}

static void usb_write(void *ctx, const uint8_t *data, size_t n)
{
    (void)ctx;
    Serial.write(data, n);
}

static inline void dac_write(uint16_t x, uint16_t y)
{
    SPI.beginTransaction(dac_spi);
    digitalWriteFast(PIN_DAC_SYNC, LOW);
    SPI.transfer(DAC_WRITE_A);
    SPI.transfer16(x);
    digitalWriteFast(PIN_DAC_SYNC, HIGH);
    digitalWriteFast(PIN_DAC_SYNC, LOW);
    SPI.transfer(DAC_WRITE_B_LOAD_AB);
    SPI.transfer16(y);
    digitalWriteFast(PIN_DAC_SYNC, HIGH);
    SPI.endTransaction();
}

static inline void laser_set(uint16_t permille)
{
    if (permille == 0) {
        digitalWriteFast(PIN_LASER_EN, LOW); /* enable first, so off is never late */
    }
    if (permille != pwm_now) {
        analogWrite(PIN_LASER_PWM, (int)((uint32_t)permille * ((1u << LASER_PWM_BITS) - 1u) / 1000u));
        pwm_now = permille;
    }
    if (permille) {
        digitalWriteFast(PIN_LASER_EN, HIGH);
    }
}

static void on_tick()
{
    scan_output_t out;
    int interlock = digitalReadFast(PIN_INTERLOCK);
    int bed = digitalReadFast(PIN_BED_READY);
    uint16_t laser = next_out.laser;
    if (!interlock || !bed) {
        digitalWriteFast(PIN_LASER_EN, LOW); /* before anything else */
        laser = 0;
    }
    dac_write(next_out.x, next_out.y);
    laser_set(laser);
    scan_board_tick(&board, interlock, bed, &out); /* the core also gates on both inputs, this same tick */
    next_out.x = out.x;
    next_out.y = out.y;
    next_out.laser = out.laser;
    isr_count++;
}

void setup()
{
    /* outputs safe before anything else */
    pinMode(PIN_LASER_EN, OUTPUT);
    digitalWriteFast(PIN_LASER_EN, LOW);
    pinMode(PIN_BUSY, OUTPUT);
    digitalWriteFast(PIN_BUSY, LOW);
    pinMode(PIN_LASER_PWM, OUTPUT);
    analogWriteFrequency(PIN_LASER_PWM, LASER_PWM_HZ);
    analogWriteResolution(LASER_PWM_BITS);
    analogWrite(PIN_LASER_PWM, 0);
    pinMode(PIN_DAC_SYNC, OUTPUT);
    digitalWriteFast(PIN_DAC_SYNC, HIGH);
    pinMode(PIN_INTERLOCK, INPUT_PULLDOWN); /* a cut wire reads as "not OK" */
    pinMode(PIN_BED_READY, INPUT_PULLDOWN);
    pinMode(PIN_GALVO_FAULT, INPUT_PULLUP);
    pinMode(PIN_LED, OUTPUT);
    SPI.begin();
    dac_write(SCAN_CENTER_CODE, SCAN_CENTER_CODE);
    Serial.begin(0); /* USB: the baud rate is ignored */
    scan_board_init(&board, usb_write, 0, lock);
    tick_timer.priority(0);
    tick_timer.begin(on_tick, 10.0f); /* 10 us = 100 kHz */
    /* TODO before any laser test: enable a hardware watchdog (WDOG1 or RTWDT, ~10 ms) and kick it from loop() only
     * when isr_count has moved, so a hung loop OR a hung timer resets the board; reset leaves PIN_LASER_EN low. */
}

void loop()
{
    static uint8_t buf[512];
    static uint32_t last_isr, last_isr_ms;
    uint32_t now = millis();
    int n = Serial.available();
    if (n > 0) {
        if (n > (int)sizeof(buf))
            n = sizeof(buf);
        n = Serial.readBytes((char *)buf, n);
        scan_board_rx(&board, buf, (size_t)n, now); /* payloads run with the timer masked (lock) */
    }
    /* Not masked: the timer only writes the event ring, which is safe with one reader (scan_board.h), and USB
     * writes must not run with interrupts off. */
    scan_board_poll(&board, now);
    digitalWriteFast(PIN_BUSY, board.core.state == SCAN_RUNNING ? HIGH : LOW);
    digitalWriteFast(PIN_LED, (now / 250) & 1);
    if (isr_count != last_isr) {
        last_isr = isr_count;
        last_isr_ms = now;
    } else if (now - last_isr_ms > 2) {
        /* no tick for 2 ms: the timer stopped. Never expected; the hardware watchdog (TODO above) is the real fix */
        digitalWriteFast(PIN_LASER_EN, LOW);
    }
}
