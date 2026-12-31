/*
 * Tenth scan board message layer. UNTESTED ON HARDWARE: see scan_proto.h.
 * VLQ rules from https://www.klipper3d.org/Protocol.html (the range table), written fresh; no Klipper code.
 */
#include "scan_proto.h"

enum { SCAN_T_U8 = 1, SCAN_T_U16, SCAN_T_U32, SCAN_T_I16, SCAN_T_I32 };

typedef struct {
    uint8_t id;
    uint8_t n;
    uint8_t t[5];
} scan_msg_def_t;

/* Must equal commands.SCAN (ids and parameter types, in order). Checked by tests/test_machine_scanfw.py. */
static const scan_msg_def_t defs[] = {
    {SCAN_MSG_IDENTIFY, 0, {0}},
    {SCAN_MSG_GET_CLOCK, 0, {0}},
    {SCAN_MSG_HEARTBEAT, 1, {SCAN_T_U32}},
    {SCAN_MSG_EMERGENCY_STOP, 0, {0}},
    {SCAN_MSG_SCAN_CONFIG, 4, {SCAN_T_U16, SCAN_T_U32, SCAN_T_U32, SCAN_T_U16}},
    {SCAN_MSG_LAYER_BEGIN, 3, {SCAN_T_U32, SCAN_T_U32, SCAN_T_U32}},
    {SCAN_MSG_SEG, 5, {SCAN_T_U8, SCAN_T_U16, SCAN_T_U16, SCAN_T_U32, SCAN_T_U16}},
    {SCAN_MSG_LAYER_COMMIT, 1, {SCAN_T_U32}},
    {SCAN_MSG_ARM, 1, {SCAN_T_U32}},
    {SCAN_MSG_DISARM, 0, {0}},
    {SCAN_MSG_LAYER_START, 2, {SCAN_T_U32, SCAN_T_U32}},
    {SCAN_MSG_ABORT, 0, {0}},
    {SCAN_MSG_CLOCK, 1, {SCAN_T_U32}},
    {SCAN_MSG_LAYER_STATE, 3, {SCAN_T_U32, SCAN_T_U8, SCAN_T_U32}},
    {SCAN_MSG_FAULT, 2, {SCAN_T_U8, SCAN_T_U32}},
};
#define NDEFS (sizeof(defs) / sizeof(defs[0]))

size_t scan_vlq_decode(const uint8_t *buf, size_t len, int64_t *value)
{
    size_t used = 1;
    uint8_t c;
    int64_t v;
    if (len < 1)
        return 0;
    c = buf[0];
    v = c & 0x7f;
    if ((v & 0x60) == 0x60)
        v -= 0x80; /* the first digit spans -32..95 */
    while (c & 0x80) {
        if (used >= len || used == 5)
            return 0;
        c = buf[used++];
        v = v * 128 + (c & 0x7f);
    }
    *value = v;
    return used;
}

size_t scan_vlq_encode(int64_t v, uint8_t *out)
{
    size_t n, i;
    uint64_t u = (uint64_t)v;
    for (n = 1; n < 5; n++) {
        int64_t unit = (int64_t)1 << (7 * n - 2);
        if (v >= -unit && v <= 3 * unit - 1)
            break;
    }
    for (i = n; i-- > 0;) {
        out[i] = (uint8_t)(u & 0x7fu);
        if (i != n - 1)
            out[i] |= 0x80u;
        u >>= 7;
    }
    return n;
}

static int in_range(uint8_t t, int64_t v)
{
    switch (t) {
    case SCAN_T_U8:
        return v >= 0 && v <= 0xff;
    case SCAN_T_U16:
        return v >= 0 && v <= 0xffff;
    case SCAN_T_U32:
        return v >= 0 && v <= (int64_t)0xffffffffu;
    case SCAN_T_I16:
        return v >= -32768 && v <= 32767;
    case SCAN_T_I32:
        return v >= -(int64_t)2147483648u && v <= 2147483647;
    default:
        return 0;
    }
}

static const scan_msg_def_t *find_def(int64_t id)
{
    size_t i;
    for (i = 0; i < NDEFS; i++)
        if (defs[i].id == id)
            return &defs[i];
    return 0;
}

typedef struct {
    uint8_t id;
    uint32_t v[5];
} scan_msg_t;

int scan_proto_dispatch(scan_t *s, const uint8_t *payload, size_t len)
{
    scan_msg_t msgs[SCAN_MAX_PAYLOAD];
    size_t pos = 0, count = 0, i;
    if (len > SCAN_MAX_PAYLOAD)
        goto refuse;
    while (pos < len) {
        int64_t id, v;
        size_t used = scan_vlq_decode(payload + pos, len - pos, &id);
        const scan_msg_def_t *d;
        uint8_t p;
        if (!used)
            goto refuse;
        pos += used;
        d = find_def(id);
        if (!d)
            goto refuse;
        msgs[count].id = d->id;
        for (p = 0; p < d->n; p++) {
            used = scan_vlq_decode(payload + pos, len - pos, &v);
            if (!used || !in_range(d->t[p], v))
                goto refuse;
            pos += used;
            msgs[count].v[p] = (uint32_t)v;
        }
        count++;
    }
    for (i = 0; i < count; i++) {
        const uint32_t *v = msgs[i].v;
        switch (msgs[i].id) {
        case SCAN_MSG_GET_CLOCK:
            scan_cmd_get_clock(s);
            break;
        case SCAN_MSG_HEARTBEAT:
            scan_cmd_heartbeat(s, v[0]);
            break;
        case SCAN_MSG_EMERGENCY_STOP:
            scan_cmd_emergency_stop(s);
            break;
        case SCAN_MSG_SCAN_CONFIG:
            scan_cmd_config(s, v[0], v[1], v[2], v[3]);
            break;
        case SCAN_MSG_LAYER_BEGIN:
            scan_cmd_layer_begin(s, v[0], v[1], v[2]);
            break;
        case SCAN_MSG_SEG:
            scan_cmd_seg(s, v[0], v[1], v[2], v[3], v[4]);
            break;
        case SCAN_MSG_LAYER_COMMIT:
            scan_cmd_layer_commit(s, v[0]);
            break;
        case SCAN_MSG_ARM:
            scan_cmd_arm(s, v[0]);
            break;
        case SCAN_MSG_DISARM:
            scan_cmd_disarm(s);
            break;
        case SCAN_MSG_LAYER_START:
            scan_cmd_layer_start(s, v[0], v[1]);
            break;
        case SCAN_MSG_ABORT:
            scan_cmd_abort(s);
            break;
        default:
            break; /* identify (no reply defined yet) and board->host ids: ignored */
        }
    }
    return (int)count;
refuse:
    scan_cmd_refuse_protocol(s);
    return -1;
}

size_t scan_proto_encode_event(const scan_event_t *ev, uint8_t *out)
{
    size_t n = 0;
    switch (ev->type) {
    case SCAN_EV_CLOCK:
        n += scan_vlq_encode(SCAN_MSG_CLOCK, out + n);
        n += scan_vlq_encode(ev->a, out + n);
        break;
    case SCAN_EV_LAYER_STATE:
        n += scan_vlq_encode(SCAN_MSG_LAYER_STATE, out + n);
        n += scan_vlq_encode(ev->a, out + n);
        n += scan_vlq_encode(ev->b, out + n);
        n += scan_vlq_encode(ev->c, out + n);
        break;
    case SCAN_EV_FAULT:
        n += scan_vlq_encode(SCAN_MSG_FAULT, out + n);
        n += scan_vlq_encode(ev->a, out + n);
        n += scan_vlq_encode(ev->b, out + n);
        break;
    default:
        break;
    }
    return n;
}
