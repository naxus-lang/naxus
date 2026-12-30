// Bounded UTF-8 records for stdin. Distinguish an empty record from EOF
// and from a truncated or oversized record. The delimiter is consumed.
#include "naxus_string.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static _Thread_local int state;
static _Thread_local size_t size;
int64_t nx_sys_streams_size(void) { return state == 1 ? (int64_t)size : 0; }
static _Thread_local char *buffer;
static _Thread_local size_t capacity;
__attribute__((destructor)) static void close_input(void) { free(buffer); }

const NaxusString *nx_sys_streams_input(int64_t delimiter, int64_t limit) {
    static const NaxusString empty = {"", 0};
    static _Thread_local NaxusString result;
    state = -1;
    if (delimiter < 0 || delimiter > 127 || limit < 0 || limit > 16 * 1024 * 1024) return &empty;
    size_t n = 0;
    if ((size_t)limit + 1 > capacity) {
        char *next = realloc(buffer, (size_t)limit + 1);
        if (!next) return &empty;
        buffer = next;
        capacity = (size_t)limit + 1;
    }
    for (;;) {
        int c = getchar();
        if (c == EOF) {
            if (!n && feof(stdin)) state = 0;
            return &empty;
        }
        if (c == delimiter) break;
        if (n >= (size_t)limit) return &empty;
        buffer[n++] = (char)c;
    }
    if (!naxus_valid_utf8(buffer, n)) return &empty;
    buffer[n] = 0;
    size = n;
    state = 1;
    result = (NaxusString){buffer, n};
    return &result;
}

int64_t nx_sys_streams_status(void) { return state; }

int64_t nx_sys_streams_write(const NaxusString *data, int64_t channel) {
    if (channel != 1 && channel != 2) return 1;
    return fwrite(data->data, 1, data->len, channel == 1 ? stdout : stderr) != data->len;
}

int64_t nx_sys_streams_flush(int64_t channel) {
    if (channel != 1 && channel != 2) return 1;
    return fflush(channel == 1 ? stdout : stderr) != 0;
}

const NaxusString *nx_sys_streams_ascii(int64_t code) {
    static const NaxusString empty = {"", 0};
    static _Thread_local char byte[2];
    static _Thread_local NaxusString result;
    if (code < 0 || code > 127) return &empty;
    byte[0] = (char)code;
    result = (NaxusString){byte, 1};
    return &result;
}
