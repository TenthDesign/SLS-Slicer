/* Tenth scan board glue. UNTESTED ON HARDWARE: see scan_board.h. */
#include "scan_board.h"

static scan_board_lock_fn board_lock;

static void on_event(void *ctx, const scan_event_t *ev)
{
    scan_board_t *b = (scan_board_t *)ctx;
    uint32_t head = b->ev_head;
    if (head - b->ev_tail >= SCAN_BOARD_EVENTS) {
        b->ev_lost++;
        return;
    }
    b->ev[head % SCAN_BOARD_EVENTS] = *ev;
    b->ev_head = head + 1u;
}

static void on_payload(void *ctx, const uint8_t *payload, size_t n)
{
    scan_board_t *b = (scan_board_t *)ctx;
    if (board_lock)
        board_lock(1);
    scan_proto_dispatch(&b->core, payload, n);
    if (board_lock)
        board_lock(0);
}

void scan_board_init(scan_board_t *b, scan_link_write_fn write, void *write_ctx, scan_board_lock_fn lock)
{
    board_lock = lock;
    scan_init(&b->core, on_event, b);
    scan_link_init(&b->link, write, write_ctx, on_payload, b);
    b->ev_head = b->ev_tail = 0;
    b->ev_lost = 0;
}

void scan_board_rx(scan_board_t *b, const uint8_t *data, size_t n, uint32_t now_ms)
{
    scan_link_receive(&b->link, data, n, now_ms);
}

void scan_board_poll(scan_board_t *b, uint32_t now_ms)
{
    while (b->ev_tail != b->ev_head) {
        uint8_t msg[16];
        size_t n = scan_proto_encode_event(&b->ev[b->ev_tail % SCAN_BOARD_EVENTS], msg);
        b->ev_tail++;
        scan_link_send(&b->link, msg, n);
    }
    scan_link_poll(&b->link, now_ms);
}

void scan_board_tick(scan_board_t *b, int interlock_ok, int bed_ready, scan_output_t *out)
{
    scan_set_inputs(&b->core, interlock_ok, bed_ready);
    scan_tick(&b->core, out);
}
