#include "naxus_string.h"
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

// Record byte strings and render disjoint groups on worker threads.
typedef struct {
    size_t first, end, size;
    NaxusString result;
} NxTextGroup;

typedef struct {
    char *bytes;
    size_t used, capacity;
    NxTextGroup *groups;
    size_t count, allocated, cursor;
    size_t separator, terminator;
    int opened, failed, rendered;
} NxTextBatch;

static _Thread_local NxTextBatch batch;

static void text_reset(void) {
    NxTextBatch *b = &batch;
    for (size_t i = 0; i < b->count; ++i) free((void *)b->groups[i].result.data);
    free(b->groups);
    free(b->bytes);
    *b = (NxTextBatch){0};
}

// Copy even pooled strings before returning to Naxus. Offsets survive
// growth of the backing store. Fragments may include embedded zero bytes.
static int text_pair(NxTextBatch *b, const NaxusString *a, const NaxusString *z, int formatted) {
    if (!b->count || a->len > UINT32_MAX || z->len > UINT32_MAX) return b->failed = 1;
    uint32_t lengths[] = {(uint32_t)a->len, (uint32_t)z->len, (uint32_t)formatted};
    size_t len = a->len + z->len, required = sizeof lengths + len;
    NxTextGroup *g = &b->groups[b->count - 1];
    size_t output = len + (formatted ? b->separator + b->terminator : 0);
    if (output >= SIZE_MAX - g->size || required > SIZE_MAX/2 - b->used) return b->failed = 1;
    if (b->used + required > b->capacity) {
        size_t capacity = (b->used + required) * 2;
        char *p = realloc(b->bytes, capacity);
        if (!p) return b->failed = 1;
        b->bytes = p;
        b->capacity = capacity;
    }
    char *dst = b->bytes + b->used;
    memcpy(dst, lengths, sizeof lengths);
    if (a->len) memcpy(dst + sizeof lengths, a->data, a->len);
    if (z->len) memcpy(dst + sizeof lengths + a->len, z->data, z->len);
    b->used += required;
    g->end = b->used;
    g->size += output;
    return 0;
}

static int text_group(NxTextBatch *b) {
    if (b->count == b->allocated) {
        if (b->allocated >= SIZE_MAX / sizeof(NxTextGroup) / 2) return b->failed = 1;
        size_t capacity = b->allocated ? b->allocated * 2 : 64;
        NxTextGroup *p = realloc(b->groups, capacity * sizeof(*p));
        if (!p) return b->failed = 1;
        b->groups = p;
        b->allocated = capacity;
    }
    b->groups[b->count++] = (NxTextGroup){.first=b->used, .end=b->used};
    return 0;
}

typedef struct { NxTextBatch *batch; size_t start, stride; } NxTextWorker;

static void *text_render(void *ctx) {
    const NxTextWorker *w = ctx;
    const NxTextBatch *b = w->batch;
    for (size_t i = w->start; i < b->count; i += w->stride) {
        NxTextGroup *g = &b->groups[i];
        char *out = malloc(g->size + 1);
        if (!out) break;
        char *p = out;
        for (size_t pos = g->first; pos < g->end;) {
            uint32_t fields[3];
            memcpy(fields, b->bytes + pos, sizeof fields);
            pos += sizeof fields;
            memcpy(p, b->bytes + pos, fields[0]); p += fields[0]; pos += fields[0];
            if (fields[2]) { memcpy(p, b->bytes, b->separator); p += b->separator; }
            memcpy(p, b->bytes + pos, fields[1]); p += fields[1]; pos += fields[1];
            if (fields[2]) { memcpy(p, b->bytes + b->separator, b->terminator); p += b->terminator; }
        }
        *p = 0;
        g->result = (NaxusString){out, g->size};
    }
    return NULL;
}

static int text_run(NxTextBatch *b, size_t limit) {
    // The caller owns stripe zero. If a thread cannot start, its stripe
    // is still disjoint and can be rendered synchronously.
    size_t n = b->count < limit ? b->count : limit;
    NxTextWorker jobs[64];
    pthread_t threads[63];
    size_t launched = 0;
    for (size_t i = 0; i < n; ++i) jobs[i] = (NxTextWorker){b, i, n};
    for (size_t i = 1; i < n; ++i) {
        if (pthread_create(&threads[launched], NULL, text_render, &jobs[i])) text_render(&jobs[i]);
        else ++launched;
    }
    if (n) text_render(&jobs[0]);
    for (size_t i = 0; i < launched; ++i) pthread_join(threads[i], NULL);
    for (size_t i = 0; i < b->count; ++i) if (!b->groups[i].result.data) return b->failed = 1;
    b->rendered = 1;
    return 0;
}


__attribute__((destructor)) static void release_batch(void) { text_reset(); }

int64_t nx_sys_batch_open(const NaxusString *a, const NaxusString *z) {
    NxTextBatch *b = &batch;
    text_reset();
    if (a->len > UINT32_MAX || z->len > UINT32_MAX) return 1;
    b->used = a->len + z->len;
    b->capacity = b->used + 4096;
    b->bytes = malloc(b->capacity);
    if (!b->bytes) return 1;
    if (a->len) memcpy(b->bytes, a->data, a->len);
    if (z->len) memcpy(b->bytes + a->len, z->data, z->len);
    b->separator = a->len;
    b->terminator = z->len;
    b->opened = 1;
    return 0;
}

static int writable(void) {
    return batch.opened && !batch.failed && !batch.rendered;
}

int64_t nx_sys_batch_group(void) {
    return writable() ? text_group(&batch) : 1;
}

int64_t nx_sys_batch_put(const NaxusString *left, const NaxusString *right, int64_t formatted) {
    return writable() ? text_pair(&batch, left, right, formatted != 0) : 1;
}

int64_t nx_sys_batch_render(int64_t workers) {
    if (!writable() || workers < 1 || workers > 64) return 1;
    return text_run(&batch, (size_t)workers);
}

const NaxusString *nx_sys_batch_next(void) {
    static const NaxusString empty = {"", 0};
    if (!batch.rendered || batch.cursor >= batch.count) return &empty;
    return &batch.groups[batch.cursor++].result;
}

int64_t nx_sys_batch_clear(void) {
    text_reset();
    return 0;
}
