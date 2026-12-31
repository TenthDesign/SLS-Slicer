/*
 * Tenth scan board glue: core + message layer + link, with an event ring between the 100 kHz interrupt and the
 * main loop. UNTESTED ON HARDWARE. teensy_main.cpp only adds pins, the DAC, the timer and USB on top of this.
 *
 *   main loop:  bytes from USB -> scan_board_rx() -> link -> scan_proto_dispatch() -> scan_cmd_*()  (under LOCK)
 *               scan_board_poll() -> events from the ring -> scan_proto_encode_event() -> link -> USB
 *   interrupt:  scan_board_tick(interlock pin, bed pin) -> scan_tick() -> DAC x/y + laser outputs
 *
 * The core emits events from both places; the ring is written by one context at a time because command
 * processing runs with the timer interrupt masked (SCAN_BOARD_LOCK). Define SCAN_BOARD_LOCK / SCAN_BOARD_UNLOCK
 * before including this file on a real board (teensy_main.cpp uses noInterrupts() / interrupts()).
 */
#ifndef TENTH_SCAN_BOARD_H
#define TENTH_SCAN_BOARD_H

#include "scan_core.h"
#include "scan_link.h"
#include "scan_proto.h"

#ifndef SCAN_BOARD_EVENTS
#define SCAN_BOARD_EVENTS 128u /* power of two */
#endif

typedef struct {
    scan_t core;
    scan_link_t link;
    scan_event_t ev[SCAN_BOARD_EVENTS];
    volatile uint32_t ev_head, ev_tail;
    uint32_t ev_lost; /* events dropped because the ring was full (the host then misses a report) */
} scan_board_t;

typedef void (*scan_board_lock_fn)(int lock);

void scan_board_init(scan_board_t *b, scan_link_write_fn write, void *write_ctx, scan_board_lock_fn lock);
void scan_board_rx(scan_board_t *b, const uint8_t *data, size_t n, uint32_t now_ms);
void scan_board_poll(scan_board_t *b, uint32_t now_ms);
void scan_board_tick(scan_board_t *b, int interlock_ok, int bed_ready, scan_output_t *out);

#endif
