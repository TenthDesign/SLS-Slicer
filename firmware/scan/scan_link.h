/*
 * Tenth scan board link layer: blocks, sequence numbers, acks and retransmission, board side.
 * UNTESTED ON HARDWARE. Follows the rules of xeroform.machine.protocol.Link (worker A), which follows Klipper's
 * documented block format (https://www.klipper3d.org/Protocol.html):
 *
 *   block = len | 0x10|seq | payload (0..59 bytes) | crc16 hi | crc16 lo | 0x7e
 *   crc16 = CCITT, LSB first, init 0xffff, no final xor (CRC-16/MCRF4XX), over len, seq and payload
 *
 * Both directions are reliable: a non-empty block carries the sender's own sequence, an empty block is an ack
 * carrying the receiver's next expected sequence, a repeated ack is a nak (one fast retransmit per stall), and a
 * timeout (25 ms, doubling to 5 s) resends every unacked block, the first one led by a sync byte. Window: 12 blocks.
 * Tested against the Python Link over a lossy, corrupting simulated pipe (tests/test_machine_scanfw.py).
 *
 * Restart (the host starting a new session, e.g. a second job, while this board stayed powered): a block whose
 * payload is 00 01 n n n n (SYNC, 4-byte nonce) resets both sequence numbers to 0 and drops what was still waiting
 * to go out (the old session's), whatever its seq byte says, and is answered 00 02 n n n n (SYNC_ACK, same nonce).
 * A SYNC that arrives with nothing else heard since the last one obeyed is a repeat (the host resends SYNC until it
 * hears back) and is only answered. Any other payload starting with 0x00 is ignored (no message has id 0). Same
 * rules as protocol.Link.restart; the board never starts one.
 */
#ifndef TENTH_SCAN_LINK_H
#define TENTH_SCAN_LINK_H

#include <stddef.h>
#include <stdint.h>

#define SCAN_LINK_BLOCK_MAX 64
#define SCAN_LINK_PAYLOAD_MAX 59
#define SCAN_LINK_WINDOW 12
#define SCAN_LINK_RTO_MS 25u
#define SCAN_LINK_RTO_MAX_MS 5000u
#define SCAN_LINK_QUEUE_BYTES 1024 /* outgoing messages waiting for a block */
#define SCAN_LINK_CONTROL 0x00u     /* first payload byte of a control block */
#define SCAN_LINK_SYNC 0x01u
#define SCAN_LINK_SYNC_ACK 0x02u
#define SCAN_LINK_CONTROL_SIZE 6u

typedef void (*scan_link_write_fn)(void *ctx, const uint8_t *data, size_t n);
typedef void (*scan_link_deliver_fn)(void *ctx, const uint8_t *payload, size_t n);

typedef struct {
    uint32_t seq;
    uint8_t len;
    uint8_t block[SCAN_LINK_BLOCK_MAX];
} scan_link_sent_t;

typedef struct {
    /* receive */
    uint8_t rx[2 * SCAN_LINK_BLOCK_MAX];
    size_t rx_len;
    uint8_t resync;
    uint32_t rx_expected;
    /* send */
    uint8_t q[SCAN_LINK_QUEUE_BYTES]; /* messages, each stored as <len><bytes> */
    size_t q_head, q_len;
    scan_link_sent_t inflight[SCAN_LINK_WINDOW];
    uint8_t in_head, in_count;
    uint32_t next_seq;
    uint32_t rto_ms, deadline_ms, now_ms;
    uint8_t has_deadline, fast_valid;
    uint32_t fast_base;
    /* restart */
    uint8_t obeyed_sync; /* a SYNC reset this link ... */
    uint8_t heard;       /* ... and a data or ack block came after it */
    /* counters */
    uint32_t good, bad, dropped_msgs, retransmits, acks_sent;
    uint32_t syncs_obeyed, syncs_repeated, bad_control;
    scan_link_write_fn write;
    void *write_ctx;
    scan_link_deliver_fn deliver;
    void *deliver_ctx;
} scan_link_t;

uint16_t scan_crc16(const uint8_t *data, size_t n);
/* Builds one block; returns its length (payload_len + 5), or 0 if the payload is too long. */
size_t scan_link_frame(uint8_t seq, const uint8_t *payload, size_t payload_len, uint8_t *out);

void scan_link_init(scan_link_t *l, scan_link_write_fn write, void *write_ctx, scan_link_deliver_fn deliver,
                    void *deliver_ctx);
/* Bytes from the host. Calls deliver() for each new in-order payload, then acks and flushes. */
void scan_link_receive(scan_link_t *l, const uint8_t *data, size_t n, uint32_t now_ms);
/* Queue one encoded message. Returns 0 if the queue is full (the message is dropped and counted). */
int scan_link_send(scan_link_t *l, const uint8_t *msg, size_t n);
/* Retransmit on timeout, then write new blocks while the window allows. Call every millisecond or so. */
void scan_link_poll(scan_link_t *l, uint32_t now_ms);

#endif
