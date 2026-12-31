/*
 * Tenth scan board core: the galvo + laser state machine, portable C99, no dynamic allocation.
 *
 * UNTESTED ON HARDWARE. This file is the C twin of src/xeroform/machine/scanmcu.py (the Python reference model).
 * tests/test_machine_scanfw.py compiles it with gcc -std=c99 -Wall -Wextra -Werror and checks that it gives the
 * same output as the model, tick for tick, for the same message stream. It has never run on a Teensy, never moved a
 * mirror and never switched a laser. See README.md in this folder for what still needs an oscilloscope and a card.
 *
 * One call to scan_tick() = one galvo sample (SCAN_TICK_HZ = 100 kHz). Commands (scan_cmd_*) are applied between
 * ticks, in arrival order. The laser output is the segment's power only when ALL of these hold: armed for this
 * layer, interlock_ok, bed_ready, the layer passed its CRC and bounds checks, the state is RUNNING, the segment is
 * a MARK, and power <= max_power. Otherwise it is 0 in the same tick. Rules: see scanmcu.py's module docstring.
 *
 * MIT licence, like the rest of this repository. Written from the documented behaviour in the shared spec; no code
 * from Klipper (GPLv3), OPAL (GPLv2) or GalvOS (GPLv3) is used.
 */
#ifndef TENTH_SCAN_CORE_H
#define TENTH_SCAN_CORE_H

#include <stdint.h>

#define SCAN_TICK_HZ 100000u

/* Segments one layer may hold. 12 bytes each: 32768 x 12 = 384 KiB, which fits the Teensy 4.1's 512 KiB RAM2
 * (DMAMEM). A larger layer is refused at layer_begin (SCAN_REFUSE_TOO_BIG), before any segment is stored.
 * A PSRAM build could raise this; it must then match ScanController(max_segments=...). */
#ifndef SCAN_MAX_SEGMENTS
#define SCAN_MAX_SEGMENTS 32768u
#endif

/* Largest mirror code change per tick a segment may ask for (both axes). Must match galvo.MAX_STEP_PER_TICK. */
#ifndef SCAN_MAX_STEP
#define SCAN_MAX_STEP 64u
#endif

#define SCAN_CENTER_CODE 32768u

/* The board's own limits on scan_config. A value outside them is refused (SCAN_REFUSE_CONFIG) and the old values
 * stay, so no host bug can switch a guard off by asking for 2^32-1. Not overridable on purpose. Must match
 * galvo.WATCHDOG_MIN_TICKS .. galvo.DWELL_MOVE_MAX (tests/test_machine_scanfw.py compares them). */
#define SCAN_WATCHDOG_MIN_TICKS 100u    /* 1 ms: no USB host can feed a shorter one */
#define SCAN_WATCHDOG_MAX_TICKS 100000u /* 1 s */
#define SCAN_DWELL_LIMIT_MIN_TICKS 1u
#define SCAN_DWELL_LIMIT_MAX_TICKS 1000u /* 10 ms */
#define SCAN_DWELL_MOVE_MIN 8u           /* codes: the floor of the "real movement" distance */
#define SCAN_DWELL_MOVE_MAX 4096u        /* codes; keeps dx*dx + dy*dy below 2^25 in the guard */

/* seg.kind */
enum { SCAN_JUMP = 0, SCAN_MARK = 1, SCAN_DWELL = 2 };

/* layer_state.state (commands.LayerState) */
enum {
    SCAN_EMPTY = 0,
    SCAN_LOADING = 1,
    SCAN_LOADED = 2,
    SCAN_RUNNING = 3,
    SCAN_PAUSED = 4,
    SCAN_DONE = 5,
    SCAN_ABORTED = 6
};

/* fault.code. Below 16: hard faults (laser off, layer aborted, latched). 16 and up: refusals of one command. */
#define SCAN_FAULT_WATCHDOG 1
#define SCAN_FAULT_DWELL 2
#define SCAN_FAULT_ESTOP 3
#define SCAN_REFUSE_STATE 16
#define SCAN_REFUSE_CRC 17
#define SCAN_REFUSE_SEGMENT 18
#define SCAN_REFUSE_TOO_BIG 19
#define SCAN_REFUSE_COUNT 20
#define SCAN_REFUSE_CONFIG 21
#define SCAN_REFUSE_LATCHED 22
#define SCAN_REFUSE_PROTOCOL 23

typedef struct {
    uint32_t ticks;
    uint16_t x, y, power;
    uint8_t kind;
} scan_seg_t;

/* What the board sends the host. clock = board clock when it happened. */
enum { SCAN_EV_CLOCK = 1, SCAN_EV_LAYER_STATE = 2, SCAN_EV_FAULT = 3 };
typedef struct {
    uint8_t type;
    uint32_t clock;
    uint32_t a, b, c; /* CLOCK: a=clock. LAYER_STATE: a=layer b=state c=done. FAULT: a=code b=clock. */
} scan_event_t;

typedef void (*scan_emit_fn)(void *ctx, const scan_event_t *ev);

typedef struct {
    uint16_t x, y;   /* mirror DAC codes, 0..65535 */
    uint16_t laser;  /* permille, 0..1000; 0 means the laser enable output is low */
} scan_output_t;

typedef struct {
    uint32_t clock;
    uint8_t interlock_ok, bed_ready;
    uint8_t configured;
    uint16_t max_power;
    uint32_t watchdog_ticks, dwell_limit;
    uint16_t dwell_move; /* codes */
    uint8_t latched, estop;
    uint8_t state;
    uint32_t layer, expect, crc_expect, crc, nsegs;
    uint8_t armed, start_pending;
    uint8_t discard; /* dropping the rest of a refused layer's seg / layer_commit silently */
    uint32_t start_clock;
    uint32_t cur, k;
    uint16_t sx, sy, x, y, laser;
    uint32_t still;               /* dwell count: lit ticks near the anchor; 0 = laser off (the rest is then unused) */
    uint16_t ax, ay, px, py;      /* dwell anchor and the anchor before it */
    uint8_t has_prev;
    uint32_t last_hb, skipped;
    scan_emit_fn emit;
    void *emit_ctx;
    scan_seg_t segs[SCAN_MAX_SEGMENTS];
} scan_t;

void scan_init(scan_t *s, scan_emit_fn emit, void *ctx);
void scan_set_inputs(scan_t *s, int interlock_ok, int bed_ready);

void scan_cmd_get_clock(scan_t *s);
void scan_cmd_heartbeat(scan_t *s, uint32_t clock);
void scan_cmd_emergency_stop(scan_t *s);
void scan_cmd_config(scan_t *s, uint32_t max_power, uint32_t watchdog_ticks, uint32_t dwell_limit_ticks,
                     uint32_t dwell_move);
void scan_cmd_layer_begin(scan_t *s, uint32_t layer, uint32_t segments, uint32_t crc);
void scan_cmd_seg(scan_t *s, uint32_t kind, uint32_t x, uint32_t y, uint32_t ticks, uint32_t power);
void scan_cmd_layer_commit(scan_t *s, uint32_t layer);
void scan_cmd_arm(scan_t *s, uint32_t layer);
void scan_cmd_disarm(scan_t *s);
void scan_cmd_layer_start(scan_t *s, uint32_t layer, uint32_t clock);
void scan_cmd_abort(scan_t *s);
/* A payload that didn't decode: fault(SCAN_REFUSE_PROTOCOL), nothing else changes. */
void scan_cmd_refuse_protocol(scan_t *s);

/* One tick at s->clock: sets *out, then advances the clock. Safe to call from a timer interrupt. */
void scan_tick(scan_t *s, scan_output_t *out);

/* CRC-32 (IEEE, as zlib.crc32): crc = scan_crc32(crc, data, n), starting from 0. */
uint32_t scan_crc32(uint32_t crc, const uint8_t *data, uint32_t n);

#endif
