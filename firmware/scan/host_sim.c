/*
 * PC-only shim so tests can drive a whole scan board (core + messages + link) from Python with ctypes.
 * Not part of the Teensy build. Build: gcc -std=c99 -shared -fPIC scan_*.c host_sim.c -o libscanboard.so
 */
#include <string.h>

#include "scan_board.h"

static scan_board_t board;
static uint8_t out_buf[1u << 16];
static size_t out_len;
static uint32_t out_lost;

static void on_write(void *ctx, const uint8_t *data, size_t n)
{
    (void)ctx;
    if (out_len + n > sizeof(out_buf)) {
        out_lost += (uint32_t)n;
        return;
    }
    memcpy(out_buf + out_len, data, n);
    out_len += n;
}

void sim_init(void)
{
    out_len = 0;
    out_lost = 0;
    scan_board_init(&board, on_write, 0, 0);
}

void sim_rx(const uint8_t *data, size_t n, uint32_t now_ms) { scan_board_rx(&board, data, n, now_ms); }

void sim_poll(uint32_t now_ms) { scan_board_poll(&board, now_ms); }

/* runs n ticks with fixed inputs; writes 3 u16 per tick (x, y, laser) to out */
void sim_ticks(uint32_t n, int interlock_ok, int bed_ready, uint16_t *out)
{
    uint32_t i;
    for (i = 0; i < n; i++) {
        scan_output_t o;
        scan_board_tick(&board, interlock_ok, bed_ready, &o);
        out[3 * i] = o.x;
        out[3 * i + 1] = o.y;
        out[3 * i + 2] = o.laser;
    }
}

size_t sim_take(uint8_t *buf, size_t cap)
{
    size_t n = out_len < cap ? out_len : cap;
    memcpy(buf, out_buf, n);
    memmove(out_buf, out_buf + n, out_len - n);
    out_len -= n;
    return n;
}

/* 0 clock, 1 state, 2 cur, 3 link good, 4 link bad, 5 link retransmits, 6 acks sent, 7 events lost,
 * 8 messages dropped by the link queue, 9 output bytes lost, 10 skipped, 11 SYNCs obeyed, 12 SYNC repeats answered,
 * 13 control blocks ignored, 14 link next_seq, 15 link rx_expected */
uint32_t sim_stat(int which)
{
    switch (which) {
    case 0:
        return board.core.clock;
    case 1:
        return board.core.state;
    case 2:
        return board.core.cur;
    case 3:
        return board.link.good;
    case 4:
        return board.link.bad;
    case 5:
        return board.link.retransmits;
    case 6:
        return board.link.acks_sent;
    case 7:
        return board.ev_lost;
    case 8:
        return board.link.dropped_msgs;
    case 9:
        return out_lost;
    case 10:
        return board.core.skipped;
    case 11:
        return board.link.syncs_obeyed;
    case 12:
        return board.link.syncs_repeated;
    case 13:
        return board.link.bad_control;
    case 14:
        return board.link.next_seq;
    case 15:
        return board.link.rx_expected;
    default:
        return 0;
    }
}
