#include "track-alloc.h"
#undef malloc
#undef calloc
#undef aligned_alloc
#undef realloc
#undef free
#include <stdio.h>
#include <stdint.h>
LiveCounter live;

// Only test builds opt into the side table. Timed runs use unmodified libc.
#ifdef NX_ALLOC_PROFILE
typedef struct Record {
    void *ptr;
    size_t bytes;
    struct Record *next;
} Record;
static Record *table[4096];
static size_t attempts, calls, total, current, peak;
static int fail(void) {
    const char *at = getenv("NX_FAIL_AT");
    ++attempts;
    return at && attempts == strtoull(at, NULL, 10);
}
static Record **find(void *ptr) {
    Record **slot = &table[((uintptr_t)ptr >> 4) % 4096];
    while (*slot && (*slot)->ptr != ptr) slot = &(*slot)->next;
    return slot;
}
static void forget(Record **slot) {
    Record *r = *slot;
    if (!r) abort();
    *slot = r->next;
    current -= r->bytes;
    free(r);
}
#else
static int fail(void) { return 0; }
#endif

static void *record(void *p, size_t n) {
    if (!p) return NULL;
#ifdef NX_ALLOC_PROFILE
    Record **slot = find(p);
    if (*slot) abort();
    Record *r = malloc(sizeof(*r));
    if (!r) abort();
    *r = (Record){p, n, NULL};
    *slot = r;
    ++calls;
    total += n;
    current += n;
    if (peak < current) peak = current;
#else
    (void)n;
#endif
    ++live;
    return p;
}
void *tracked_aligned_alloc(size_t align, size_t n) {
    return fail() ? NULL : record(aligned_alloc(align, n), n);
}
void *tracked_malloc(size_t n) { return fail() ? NULL : record(malloc(n), n); }
void *tracked_calloc(size_t n, size_t s) {
    return fail() ? NULL : record(calloc(n, s), n*s);
}
void tracked_free(void *p) {
    if (!p) return;
#ifdef NX_ALLOC_PROFILE
    forget(find(p));
#endif
    --live;
    free(p);
}
void *tracked_realloc(void *p, size_t n) {
    if (!p) return tracked_malloc(n);
    if (!n) { tracked_free(p); return NULL; }
    if (fail()) return NULL;
#ifdef NX_ALLOC_PROFILE
    Record **slot = find(p);
#endif
    void *next = realloc(p, n);
    if (!next) return NULL;
#ifdef NX_ALLOC_PROFILE
    forget(slot);
#endif
    --live;
    return record(next, n);
}
__attribute__((destructor)) static void check(void) {
#ifdef NX_ALLOC_PROFILE
    fprintf(stderr, "allocations=%zu bytes=%zu peak=%zu remaining=%zu ", calls, total, peak, current);
#endif
    fprintf(stderr, "live=%d\n", live);
}
