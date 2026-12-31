/*
 * Host test harness for the scan core: replays a script and records every tick. Runs on a PC, not on the Teensy.
 * Used by tests/test_machine_scanfw.py to check scan_core.c against the Python model (scanmcu.ScanController).
 *
 *   host_harness SCRIPT TICKS_OUT EVENTS_OUT
 *
 * SCRIPT is text, one event per line, sorted by tick (events at tick t apply before tick t runs, in file order):
 *   T <total_ticks>                     first line: how many ticks to run
 *   I <tick> <interlock_ok> <bed_ready> set the two sense inputs
 *   P <tick> <hex payload>              one block payload of SCAN messages (as commands.SCAN encodes them)
 * TICKS_OUT gets 6 bytes per tick, little endian: u16 x, u16 y, u16 laser permille.
 * EVENTS_OUT gets one line per board->host message: "<clock> <hex payload>", encoded by scan_proto.
 * stdout gets one summary line: "state <s> layer <l> cur <c> skipped <k> clock <t>".
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "scan_core.h"
#include "scan_proto.h"

static scan_t board; /* big (the segment buffer): static, never on the stack */

static void on_event(void *ctx, const scan_event_t *ev)
{
    FILE *f = (FILE *)ctx;
    uint8_t buf[32];
    size_t n = scan_proto_encode_event(ev, buf), i;
    fprintf(f, "%lu ", (unsigned long)ev->clock);
    for (i = 0; i < n; i++)
        fprintf(f, "%02x", buf[i]);
    fputc('\n', f);
}

static int hexval(int c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

typedef struct {
    char kind;
    unsigned long tick;
    int a, b;
    uint8_t payload[256];
    size_t len;
} event_t;

/* returns 1 with *e filled, 0 at end of file, -1 on a bad line */
static int read_event(FILE *f, event_t *e)
{
    char line[1024];
    char hex[600];
    size_t i, n;
    if (!fgets(line, sizeof(line), f))
        return 0;
    e->kind = line[0];
    if (e->kind == 'I') {
        return sscanf(line + 1, "%lu %d %d", &e->tick, &e->a, &e->b) == 3 ? 1 : -1;
    }
    if (e->kind == 'P') {
        if (sscanf(line + 1, "%lu %599s", &e->tick, hex) != 2)
            return -1;
        n = strlen(hex);
        if (n % 2 || n / 2 > sizeof(e->payload))
            return -1;
        for (i = 0; i < n / 2; i++) {
            int hi = hexval(hex[2 * i]), lo = hexval(hex[2 * i + 1]);
            if (hi < 0 || lo < 0)
                return -1;
            e->payload[i] = (uint8_t)(hi * 16 + lo);
        }
        e->len = n / 2;
        return 1;
    }
    return -1;
}

int main(int argc, char **argv)
{
    FILE *script, *ticks_out, *events_out;
    unsigned long total = 0, t;
    event_t ev;
    int have, rc = 0;
    char line[64];
    if (argc != 4) {
        fprintf(stderr, "usage: %s SCRIPT TICKS_OUT EVENTS_OUT\n", argv[0]);
        return 2;
    }
    script = fopen(argv[1], "r");
    ticks_out = fopen(argv[2], "wb");
    events_out = fopen(argv[3], "w");
    if (!script || !ticks_out || !events_out) {
        fprintf(stderr, "cannot open files\n");
        return 2;
    }
    if (!fgets(line, sizeof(line), script) || sscanf(line, "T %lu", &total) != 1) {
        fprintf(stderr, "first line must be T <ticks>\n");
        return 2;
    }
    scan_init(&board, on_event, events_out);
    have = read_event(script, &ev);
    for (t = 0; t < total; t++) {
        scan_output_t out;
        uint8_t rec[6];
        while (have == 1 && ev.tick <= t) {
            if (ev.kind == 'I')
                scan_set_inputs(&board, ev.a, ev.b);
            else
                scan_proto_dispatch(&board, ev.payload, ev.len);
            have = read_event(script, &ev);
        }
        if (have < 0) {
            fprintf(stderr, "bad script line before tick %lu\n", t);
            rc = 3;
            break;
        }
        scan_tick(&board, &out);
        rec[0] = (uint8_t)out.x;
        rec[1] = (uint8_t)(out.x >> 8);
        rec[2] = (uint8_t)out.y;
        rec[3] = (uint8_t)(out.y >> 8);
        rec[4] = (uint8_t)out.laser;
        rec[5] = (uint8_t)(out.laser >> 8);
        fwrite(rec, 1, sizeof(rec), ticks_out);
    }
    printf("state %u layer %lu cur %lu skipped %lu clock %lu\n", (unsigned)board.state, (unsigned long)board.layer,
           (unsigned long)board.cur, (unsigned long)board.skipped, (unsigned long)board.clock);
    fclose(script);
    fclose(ticks_out);
    fclose(events_out);
    return rc;
}
