/*
 * Tenth scan board link layer. UNTESTED ON HARDWARE: see scan_link.h. Written from protocol.py's documented rules
 * and Klipper's Protocol.html; no Klipper code.
 */
#include "scan_link.h"

#include <string.h>

#define SYNC 0x7e
#define SEQ_HIGH 0x10
#define SEQ_MASK 0x0f

uint16_t scan_crc16(const uint8_t *data, size_t n)
{
    uint16_t crc = 0xffff;
    size_t i;
    int b;
    for (i = 0; i < n; i++) {
        crc ^= data[i];
        for (b = 0; b < 8; b++)
            crc = (crc & 1u) ? (uint16_t)((crc >> 1) ^ 0x8408u) : (uint16_t)(crc >> 1);
    }
    return crc;
}

size_t scan_link_frame(uint8_t seq, const uint8_t *payload, size_t payload_len, uint8_t *out)
{
    uint16_t crc;
    if (payload_len > SCAN_LINK_PAYLOAD_MAX)
        return 0;
    out[0] = (uint8_t)(payload_len + 5);
    out[1] = (uint8_t)(SEQ_HIGH | (seq & SEQ_MASK));
    if (payload_len)
        memcpy(out + 2, payload, payload_len);
    crc = scan_crc16(out, payload_len + 2);
    out[payload_len + 2] = (uint8_t)(crc >> 8);
    out[payload_len + 3] = (uint8_t)crc;
    out[payload_len + 4] = SYNC;
    return payload_len + 5;
}

void scan_link_init(scan_link_t *l, scan_link_write_fn write, void *write_ctx, scan_link_deliver_fn deliver,
                    void *deliver_ctx)
{
    memset(l, 0, sizeof(*l));
    l->rto_ms = SCAN_LINK_RTO_MS;
    l->write = write;
    l->write_ctx = write_ctx;
    l->deliver = deliver;
    l->deliver_ctx = deliver_ctx;
}

static int time_due(uint32_t now, uint32_t when) { return (uint32_t)(now - when) < 0x80000000u; }

static void send_ack(scan_link_t *l)
{
    uint8_t b[5];
    size_t n = scan_link_frame((uint8_t)l->rx_expected, 0, 0, b);
    l->write(l->write_ctx, b, n);
    l->acks_sent++;
}

static void retransmit(scan_link_t *l)
{
    uint8_t i;
    for (i = 0; i < l->in_count; i++) {
        const scan_link_sent_t *s = &l->inflight[(l->in_head + i) % SCAN_LINK_WINDOW];
        if (i == 0) {
            uint8_t sync = SYNC;
            l->write(l->write_ctx, &sync, 1);
        }
        l->write(l->write_ctx, s->block, s->len);
    }
    l->retransmits += l->in_count;
}

static void on_ack(scan_link_t *l, uint8_t seq4)
{
    uint32_t base = l->in_count ? l->inflight[l->in_head].seq : l->next_seq;
    uint32_t advance = (uint32_t)(seq4 - base) & SEQ_MASK;
    if (advance > l->in_count)
        return; /* acks something never sent: stale or damaged, ignore */
    if (advance == 0) {
        if (l->in_count && (!l->fast_valid || l->fast_base != base)) {
            l->fast_valid = 1;
            l->fast_base = base;
            retransmit(l);
            l->deadline_ms = l->now_ms + l->rto_ms;
            l->has_deadline = 1;
        }
        return;
    }
    l->in_head = (uint8_t)((l->in_head + advance) % SCAN_LINK_WINDOW);
    l->in_count = (uint8_t)(l->in_count - advance);
    l->rto_ms = SCAN_LINK_RTO_MS;
    l->fast_valid = 0;
    l->has_deadline = l->in_count != 0;
    l->deadline_ms = l->now_ms + l->rto_ms;
}

static void flush(scan_link_t *l)
{
    while (l->q_len && l->in_count < SCAN_LINK_WINDOW) {
        uint8_t payload[SCAN_LINK_PAYLOAD_MAX];
        size_t plen = 0, used = 0;
        scan_link_sent_t *s;
        while (used < l->q_len && plen + l->q[used] <= SCAN_LINK_PAYLOAD_MAX) {
            memcpy(payload + plen, &l->q[used + 1], l->q[used]);
            plen += l->q[used];
            used += 1u + l->q[used];
        }
        memmove(l->q, l->q + used, l->q_len - used);
        l->q_len -= used;
        if (!l->in_count) {
            l->deadline_ms = l->now_ms + l->rto_ms;
            l->has_deadline = 1;
        }
        s = &l->inflight[(l->in_head + l->in_count) % SCAN_LINK_WINDOW];
        s->seq = l->next_seq;
        s->len = (uint8_t)scan_link_frame((uint8_t)l->next_seq, payload, plen, s->block);
        l->in_count++;
        l->next_seq++;
        l->write(l->write_ctx, s->block, s->len);
    }
}

int scan_link_send(scan_link_t *l, const uint8_t *msg, size_t n)
{
    if (n == 0 || n > SCAN_LINK_PAYLOAD_MAX || l->q_len + 1u + n > SCAN_LINK_QUEUE_BYTES) {
        l->dropped_msgs++;
        return 0;
    }
    l->q[l->q_len] = (uint8_t)n;
    memcpy(&l->q[l->q_len + 1], msg, n);
    l->q_len += 1u + n;
    return 1;
}

void scan_link_poll(scan_link_t *l, uint32_t now_ms)
{
    l->now_ms = now_ms;
    if (l->in_count && l->has_deadline && time_due(now_ms, l->deadline_ms)) {
        retransmit(l);
        l->rto_ms = l->rto_ms * 2u > SCAN_LINK_RTO_MAX_MS ? SCAN_LINK_RTO_MAX_MS : l->rto_ms * 2u;
        l->deadline_ms = now_ms + l->rto_ms;
        l->fast_valid = 0;
    }
    flush(l);
}

/* Back to sequence 0 both ways for a new session; the deframer's buffer and the counters stay. */
static void reset_sequences(scan_link_t *l)
{
    l->rx_expected = 0;
    l->q_len = 0; /* the old session's messages */
    l->in_head = 0;
    l->in_count = 0;
    l->next_seq = 0;
    l->rto_ms = SCAN_LINK_RTO_MS;
    l->has_deadline = 0;
    l->fast_valid = 0;
}

/* A control block (payload starts with 0x00). Returns 1 if the sequences were reset. */
static int on_control(scan_link_t *l, const uint8_t *payload, size_t n)
{
    uint8_t ack[SCAN_LINK_CONTROL_SIZE];
    uint8_t b[SCAN_LINK_CONTROL_SIZE + 5];
    size_t bn;
    int reset;
    if (n != SCAN_LINK_CONTROL_SIZE || payload[1] != SCAN_LINK_SYNC) {
        l->bad_control++; /* malformed, or a SYNC_ACK: this end never asks */
        return 0;
    }
    reset = !(l->obeyed_sync && !l->heard);
    if (reset) {
        reset_sequences(l);
        l->obeyed_sync = 1;
        l->syncs_obeyed++;
    } else {
        l->syncs_repeated++;
    }
    l->heard = 0;
    memcpy(ack, payload, SCAN_LINK_CONTROL_SIZE);
    ack[1] = SCAN_LINK_SYNC_ACK;
    bn = scan_link_frame(0, ack, sizeof(ack), b);
    l->write(l->write_ctx, b, bn);
    return reset;
}

/* Drop bytes up to and including the next sync byte; 0 if there was none (all dropped, resync on). */
static int drop_through_sync(scan_link_t *l)
{
    size_t i;
    for (i = 0; i < l->rx_len; i++) {
        if (l->rx[i] == SYNC) {
            memmove(l->rx, l->rx + i + 1, l->rx_len - i - 1);
            l->rx_len -= i + 1;
            return 1;
        }
    }
    l->rx_len = 0;
    l->resync = 1;
    return 0;
}

void scan_link_receive(scan_link_t *l, const uint8_t *data, size_t n, uint32_t now_ms)
{
    int ack_due = 0, nak_sent = 0;
    l->now_ms = now_ms;
    while (n) {
        size_t take;
        if (l->resync) {
            while (n && *data != SYNC) {
                data++;
                n--;
            }
            if (!n)
                break;
            data++;
            n--;
            l->resync = 0;
        }
        take = sizeof(l->rx) - l->rx_len;
        if (take > n)
            take = n;
        memcpy(l->rx + l->rx_len, data, take);
        l->rx_len += take;
        data += take;
        n -= take;
        while (l->rx_len >= 5) {
            size_t blen = l->rx[0];
            if (blen >= 5 && blen <= SCAN_LINK_BLOCK_MAX && (l->rx[1] & ~SEQ_MASK) == SEQ_HIGH) {
                if (l->rx_len < blen)
                    break; /* wait for the rest */
                if (l->rx[blen - 1] == SYNC &&
                    scan_crc16(l->rx, blen - 3) == (uint16_t)((l->rx[blen - 3] << 8) | l->rx[blen - 2])) {
                    uint8_t seq4 = l->rx[1] & SEQ_MASK;
                    l->good++;
                    if (blen > 5 && l->rx[2] == SCAN_LINK_CONTROL) {
                        if (ack_due) { /* the ack for the session that may be ending goes first */
                            send_ack(l);
                            ack_due = 0;
                        }
                        if (on_control(l, l->rx + 2, blen - 5))
                            nak_sent = 0;
                    } else if (blen == 5) {
                        l->heard = 1;
                        on_ack(l, seq4);
                    } else {
                        l->heard = 1;
                        if (seq4 == (l->rx_expected & SEQ_MASK)) {
                            l->rx_expected++;
                            l->deliver(l->deliver_ctx, l->rx + 2, blen - 5);
                            ack_due = 1;
                        } else {
                            if (ack_due) {
                                send_ack(l);
                                ack_due = 0;
                            }
                            if (!nak_sent) {
                                send_ack(l);
                                nak_sent = 1;
                            }
                        }
                    }
                    memmove(l->rx, l->rx + blen, l->rx_len - blen);
                    l->rx_len -= blen;
                    continue;
                }
            }
            l->bad++;
            if (!drop_through_sync(l))
                break;
        }
    }
    if (ack_due)
        send_ack(l);
    flush(l);
}
