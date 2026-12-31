/*
 * Tenth scan board core. UNTESTED ON HARDWARE: see scan_core.h. Mirrors src/xeroform/machine/scanmcu.py line for
 * line; when one changes, change the other and run tests/test_machine_scanfw.py.
 */
#include "scan_core.h"

#include <string.h>

static void emit(scan_t *s, uint8_t type, uint32_t a, uint32_t b, uint32_t c)
{
    scan_event_t ev;
    if (!s->emit)
        return;
    ev.type = type;
    ev.clock = s->clock;
    ev.a = a;
    ev.b = b;
    ev.c = c;
    s->emit(s->emit_ctx, &ev);
}

static void report(scan_t *s) { emit(s, SCAN_EV_LAYER_STATE, s->layer, s->state, s->cur); }

static void set_state(scan_t *s, uint8_t state)
{
    s->state = state;
    report(s);
}

static int has_layer(const scan_t *s)
{
    return s->state == SCAN_LOADING || s->state == SCAN_LOADED || s->state == SCAN_RUNNING ||
           s->state == SCAN_PAUSED;
}

static void fault(scan_t *s, uint8_t code)
{
    s->laser = 0;
    s->armed = 0;
    s->start_pending = 0;
    s->latched = code;
    if (code == SCAN_FAULT_ESTOP)
        s->estop = 1;
    emit(s, SCAN_EV_FAULT, code, s->clock, 0);
    if (has_layer(s))
        set_state(s, SCAN_ABORTED);
}

static void refuse(scan_t *s, uint8_t code) { emit(s, SCAN_EV_FAULT, code, s->clock, 0); }

static void refuse_load(scan_t *s, uint8_t code)
{
    refuse(s, code);
    s->discard = 1;
    s->nsegs = 0;
    s->armed = 0;
    s->start_pending = 0;
    s->cur = 0;
    set_state(s, SCAN_EMPTY);
}

/* a + round_half_away((b - a) * k / t), exact; k <= t. 64-bit: |b - a| * k * 2 < 2^49. */
static uint16_t interp(uint16_t a, uint16_t b, uint32_t k, uint32_t t)
{
    uint64_t ad = (b >= a) ? (uint64_t)(b - a) : (uint64_t)(a - b);
    uint64_t q = (ad * (uint64_t)k * 2u + t) / (2u * (uint64_t)t);
    return (uint16_t)((b >= a) ? (uint32_t)a + (uint32_t)q : (uint32_t)a - (uint32_t)q);
}

/* wrap-safe now >= when, for clocks less than 2^31 apart */
static int due(uint32_t now, uint32_t when) { return (uint32_t)(now - when) < 0x80000000u; }

uint32_t scan_crc32(uint32_t crc, const uint8_t *data, uint32_t n)
{
    uint32_t reg = ~crc;
    uint32_t i;
    int bit;
    for (i = 0; i < n; i++) {
        reg ^= data[i];
        for (bit = 0; bit < 8; bit++)
            reg = (reg >> 1) ^ (0xEDB88320u & (0u - (reg & 1u)));
    }
    return ~reg;
}

void scan_init(scan_t *s, scan_emit_fn emit_fn, void *ctx)
{
    /* clears the segment buffer too; on a Teensy call once at boot, before the timer starts */
    memset(s, 0, sizeof(*s));
    s->sx = s->sy = s->x = s->y = (uint16_t)SCAN_CENTER_CODE;
    s->state = SCAN_EMPTY;
    s->emit = emit_fn;
    s->emit_ctx = ctx;
}

void scan_set_inputs(scan_t *s, int interlock_ok, int bed_ready)
{
    s->interlock_ok = interlock_ok ? 1 : 0;
    s->bed_ready = bed_ready ? 1 : 0;
}

void scan_cmd_get_clock(scan_t *s) { emit(s, SCAN_EV_CLOCK, s->clock, 0, 0); }

void scan_cmd_heartbeat(scan_t *s, uint32_t clock)
{
    (void)clock; /* the host's idea of our clock; only the arrival time counts */
    s->last_hb = s->clock;
}

void scan_cmd_emergency_stop(scan_t *s) { fault(s, SCAN_FAULT_ESTOP); }

void scan_cmd_config(scan_t *s, uint32_t max_power, uint32_t watchdog_ticks, uint32_t dwell_limit_ticks,
                     uint32_t dwell_move)
{
    if (s->estop) {
        refuse(s, SCAN_REFUSE_LATCHED);
        return;
    }
    if (s->armed || s->state == SCAN_RUNNING || s->state == SCAN_PAUSED) {
        refuse(s, SCAN_REFUSE_STATE);
        return;
    }
    if (max_power > 1000u || watchdog_ticks < SCAN_WATCHDOG_MIN_TICKS || watchdog_ticks > SCAN_WATCHDOG_MAX_TICKS ||
        dwell_limit_ticks < SCAN_DWELL_LIMIT_MIN_TICKS || dwell_limit_ticks > SCAN_DWELL_LIMIT_MAX_TICKS ||
        dwell_move < SCAN_DWELL_MOVE_MIN || dwell_move > SCAN_DWELL_MOVE_MAX) {
        refuse(s, SCAN_REFUSE_CONFIG); /* out of the board's own limits: refused, the old values stay */
        return;
    }
    s->max_power = (uint16_t)max_power;
    s->watchdog_ticks = watchdog_ticks;
    s->dwell_limit = dwell_limit_ticks;
    s->dwell_move = (uint16_t)dwell_move;
    s->configured = 1;
    s->latched = 0;
}

void scan_cmd_layer_begin(scan_t *s, uint32_t layer, uint32_t segments, uint32_t crc)
{
    if (s->state == SCAN_RUNNING || s->state == SCAN_PAUSED) {
        s->discard = 1; /* its segments follow: one refusal is enough */
        refuse(s, SCAN_REFUSE_STATE);
        return;
    }
    if (segments == 0u || segments > SCAN_MAX_SEGMENTS) {
        s->layer = layer;
        refuse_load(s, segments == 0u ? SCAN_REFUSE_COUNT : SCAN_REFUSE_TOO_BIG);
        return;
    }
    s->layer = layer;
    s->expect = segments;
    s->crc_expect = crc;
    s->crc = 0;
    s->nsegs = 0;
    s->armed = 0;
    s->start_pending = 0;
    s->discard = 0;
    s->cur = 0;
    s->k = 0;
    set_state(s, SCAN_LOADING);
}

void scan_cmd_seg(scan_t *s, uint32_t kind, uint32_t x, uint32_t y, uint32_t ticks, uint32_t power)
{
    int ok;
    uint8_t packed[11];
    scan_seg_t *g;
    if (s->state != SCAN_LOADING) {
        if (!s->discard)
            refuse(s, SCAN_REFUSE_STATE);
        return;
    }
    if (s->nsegs >= s->expect) {
        refuse_load(s, SCAN_REFUSE_COUNT);
        return;
    }
    ok = kind <= SCAN_DWELL && x <= 65535u && y <= 65535u && ticks >= 1u && power <= 1000u && power <= s->max_power;
    ok = ok && (kind == SCAN_MARK || power == 0u);
    if (ok && s->nsegs == 0u) {
        ok = kind == SCAN_JUMP; /* the first move starts from wherever the mirrors are */
    } else if (ok) {
        const scan_seg_t *p = &s->segs[s->nsegs - 1u];
        if (kind == SCAN_DWELL) {
            ok = x == p->x && y == p->y;
        } else {
            uint64_t lim = (uint64_t)SCAN_MAX_STEP * ticks;
            uint32_t dx = x >= p->x ? x - p->x : p->x - x;
            uint32_t dy = y >= p->y ? y - p->y : p->y - y;
            ok = dx <= lim && dy <= lim;
        }
    }
    if (!ok) {
        refuse_load(s, SCAN_REFUSE_SEGMENT);
        return;
    }
    g = &s->segs[s->nsegs++];
    g->kind = (uint8_t)kind;
    g->x = (uint16_t)x;
    g->y = (uint16_t)y;
    g->ticks = ticks;
    g->power = (uint16_t)power;
    /* packed as galvo.SEGMENT_FORMAT "<BHHIH" */
    packed[0] = (uint8_t)kind;
    packed[1] = (uint8_t)x;
    packed[2] = (uint8_t)(x >> 8);
    packed[3] = (uint8_t)y;
    packed[4] = (uint8_t)(y >> 8);
    packed[5] = (uint8_t)ticks;
    packed[6] = (uint8_t)(ticks >> 8);
    packed[7] = (uint8_t)(ticks >> 16);
    packed[8] = (uint8_t)(ticks >> 24);
    packed[9] = (uint8_t)power;
    packed[10] = (uint8_t)(power >> 8);
    s->crc = scan_crc32(s->crc, packed, sizeof(packed));
}

void scan_cmd_layer_commit(scan_t *s, uint32_t layer)
{
    if (s->state != SCAN_LOADING) {
        if (s->discard)
            s->discard = 0; /* end of the refused layer's stream */
        else
            refuse(s, SCAN_REFUSE_STATE);
        return;
    }
    if (layer != s->layer || s->nsegs != s->expect) {
        refuse_load(s, SCAN_REFUSE_COUNT);
        return;
    }
    if (s->crc != s->crc_expect) {
        refuse_load(s, SCAN_REFUSE_CRC);
        return;
    }
    set_state(s, SCAN_LOADED);
}

static uint8_t start_checks(const scan_t *s, uint32_t layer)
{
    if (s->estop || s->latched)
        return SCAN_REFUSE_LATCHED;
    if (!s->configured)
        return SCAN_REFUSE_CONFIG;
    if (s->state != SCAN_LOADED && s->state != SCAN_PAUSED)
        return SCAN_REFUSE_STATE;
    if (layer != s->layer)
        return SCAN_REFUSE_COUNT;
    return 0;
}

void scan_cmd_arm(scan_t *s, uint32_t layer)
{
    uint8_t code = start_checks(s, layer);
    if (code) {
        refuse(s, code);
        return;
    }
    s->armed = 1;
}

void scan_cmd_disarm(scan_t *s) { s->armed = 0; }

void scan_cmd_layer_start(scan_t *s, uint32_t layer, uint32_t clock)
{
    uint8_t code = start_checks(s, layer);
    if (code) {
        refuse(s, code);
        return;
    }
    s->start_pending = 1;
    s->start_clock = clock;
}

void scan_cmd_abort(scan_t *s)
{
    s->laser = 0;
    s->armed = 0;
    s->start_pending = 0;
    if (has_layer(s))
        set_state(s, SCAN_ABORTED);
}

void scan_cmd_refuse_protocol(scan_t *s) { refuse(s, SCAN_REFUSE_PROTOCOL); }

/* |(x, y) - (cx, cy)| >= m, exactly, without a square root or a division. m <= SCAN_DWELL_MOVE_MAX (4096), so
 * past the early-out both differences are below 4096 and the squares fit easily in 32 bits. */
static int far_from(uint16_t x, uint16_t y, uint16_t cx, uint16_t cy, uint32_t m)
{
    uint32_t dx = x >= cx ? (uint32_t)(x - cx) : (uint32_t)(cx - x);
    uint32_t dy = y >= cy ? (uint32_t)(y - cy) : (uint32_t)(cy - y);
    if (dx >= m || dy >= m)
        return 1;
    return dx * dx + dy * dy >= m * m;
}

/* One lit tick through the dwell guard (scanmcu.py's module docstring). Returns 1 when the count is over the limit.
 * Interrupt-safe: no division, no loop, fixed memory (six small values in scan_t). */
static int dwell_step(scan_t *s, uint16_t x, uint16_t y)
{
    if (s->still == 0u) {
        s->ax = x;
        s->ay = y;
        s->still = 1u;
        s->has_prev = 0;
    } else if (far_from(x, y, s->ax, s->ay, s->dwell_move)) {
        if (s->has_prev && !far_from(x, y, s->px, s->py, s->dwell_move))
            s->still++; /* back near the anchor before: not progress */
        else
            s->still = 1u;
        s->px = s->ax;
        s->py = s->ay;
        s->has_prev = 1;
        s->ax = x;
        s->ay = y;
    } else {
        s->still++;
    }
    return s->still > s->dwell_limit;
}

static void resume(scan_t *s)
{
    uint32_t j = s->cur;
    while (j < s->nsegs && s->segs[j].kind != SCAN_JUMP)
        j++;
    s->skipped += j - s->cur;
    s->cur = j;
    s->k = 0;
    s->sx = s->x;
    s->sy = s->y;
    s->still = 0;
    if (j == s->nsegs) {
        s->armed = 0;
        set_state(s, SCAN_DONE);
    } else {
        set_state(s, SCAN_RUNNING);
    }
}

void scan_tick(scan_t *s, scan_output_t *out)
{
    uint16_t laser = 0;
    int gates;
    if ((s->armed || s->state == SCAN_RUNNING || s->state == SCAN_PAUSED) && s->configured) {
        if ((uint32_t)(s->clock - s->last_hb) > s->watchdog_ticks)
            fault(s, SCAN_FAULT_WATCHDOG);
    }
    gates = s->interlock_ok && s->bed_ready;
    if (s->start_pending && (s->state == SCAN_LOADED || s->state == SCAN_PAUSED) && due(s->clock, s->start_clock)) {
        s->start_pending = 0;
        if (!gates) {
            report(s); /* start dropped: an input is off */
        } else if (s->state == SCAN_LOADED) {
            s->cur = 0;
            s->k = 0;
            s->sx = s->x;
            s->sy = s->y;
            s->still = 0;
            set_state(s, SCAN_RUNNING);
        } else {
            resume(s);
        }
    }
    if (s->state == SCAN_RUNNING) {
        if (!gates) {
            set_state(s, SCAN_PAUSED);
        } else {
            const scan_seg_t *g = &s->segs[s->cur];
            uint16_t nx, ny;
            s->k++;
            nx = interp(s->sx, g->x, s->k, g->ticks);
            ny = interp(s->sy, g->y, s->k, g->ticks);
            if (g->kind == SCAN_MARK && s->armed && g->power <= s->max_power)
                laser = g->power;
            s->x = nx;
            s->y = ny;
            if (laser && dwell_step(s, nx, ny)) {
                laser = 0;
                s->still = 0;
                fault(s, SCAN_FAULT_DWELL);
            } else if (s->k == g->ticks) {
                s->cur++;
                s->k = 0;
                s->sx = s->x;
                s->sy = s->y;
                if (s->cur == s->nsegs) {
                    s->armed = 0;
                    set_state(s, SCAN_DONE);
                }
            }
        }
    }
    if (!laser)
        s->still = 0;
    s->laser = laser;
    out->x = s->x;
    out->y = s->y;
    out->laser = laser;
    s->clock++;
}
