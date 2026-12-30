#pragma once
#include "naxus_string.h"
#include "naxus_interrupt.h"
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct {
    int fd;
    char delimiter;
    size_t used, consumed, capacity;
    char *data;
} RecordInput;

static int record_write(int fd, const char *data, size_t size) {
    while (size && !nx_interrupt_pending) {
        ssize_t n = write(fd, data, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 1;
        size -= n;
        data += n;
    }
    return size != 0;
}

static int record_grow(RecordInput *s) {
    if (s->used < s->capacity) return 1;
    if (s->capacity >= 32u * 1024 * 1024) return 0;
    size_t size = s->capacity ? s->capacity * 2 : 8192;
    char *p = realloc(s->data, size);
    if (!p) return 0;
    s->capacity = size;
    s->data = p;
    return 1;
}
