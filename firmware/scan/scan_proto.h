/*
 * Tenth scan board message layer: Klipper-style VLQ payloads (https://www.klipper3d.org/Protocol.html) to and from
 * scan_core. UNTESTED ON HARDWARE. Message ids and parameter types must equal xeroform.machine.commands.SCAN;
 * tests/test_machine_scanfw.py reads this header and the table in scan_proto.c and compares them.
 *
 * A payload is decoded whole before any message in it runs. If any part fails (unknown id, truncated number,
 * a value outside its type's range) nothing in it runs and the board answers fault(SCAN_REFUSE_PROTOCOL), exactly
 * like ScanController.feed().
 */
#ifndef TENTH_SCAN_PROTO_H
#define TENTH_SCAN_PROTO_H

#include <stddef.h>
#include <stdint.h>

#include "scan_core.h"

/* host -> board */
#define SCAN_MSG_IDENTIFY 1
#define SCAN_MSG_GET_CLOCK 2
#define SCAN_MSG_HEARTBEAT 3
#define SCAN_MSG_EMERGENCY_STOP 4
#define SCAN_MSG_SCAN_CONFIG 5
#define SCAN_MSG_LAYER_BEGIN 6
#define SCAN_MSG_SEG 7
#define SCAN_MSG_LAYER_COMMIT 8
#define SCAN_MSG_ARM 9
#define SCAN_MSG_DISARM 10
#define SCAN_MSG_LAYER_START 11
#define SCAN_MSG_ABORT 12
/* board -> host */
#define SCAN_MSG_CLOCK 13
#define SCAN_MSG_LAYER_STATE 14
#define SCAN_MSG_FAULT 15

#define SCAN_MAX_PAYLOAD 59 /* 64-byte block minus 5 bytes of header and trailer */

/* VLQ as Klipper documents it: big-endian base-128 digits, high bit = more follow, the first digit spans -32..95.
 * Decode returns the number of bytes used, or 0 if the buffer ends first or the number runs past 5 bytes. */
size_t scan_vlq_decode(const uint8_t *buf, size_t len, int64_t *value);
/* Encode v (-2^31 .. 2^32-1) in the shortest form; writes at most 5 bytes; returns bytes written. */
size_t scan_vlq_encode(int64_t v, uint8_t *out);

/* Decode and run every message in one payload. Returns the number of messages run, or -1 if refused. */
int scan_proto_dispatch(scan_t *s, const uint8_t *payload, size_t len);

/* Encode one board event as a SCAN message (clock / layer_state / fault). Returns bytes written (<= 16). */
size_t scan_proto_encode_event(const scan_event_t *ev, uint8_t *out);

#endif
