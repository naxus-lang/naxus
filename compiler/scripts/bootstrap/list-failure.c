// No private runtime headers beyond the allocator contract. Observe an
// unsuccessful first insertion through a retry with a different layout.
#include "naxus_memory.h"
#include <assert.h>
#include <string.h>

extern void *naxus_list_ptr_in(NxRegion *, size_t, size_t, size_t);
extern int naxus_list_value_push(void *, const void *, size_t, size_t);
extern void *naxus_list_ptr_get(void *, long long);
extern long long naxus_list_ptr_len(void *);
extern void naxus_list_ptr_free(void *, void (*)(void *));

#define SCALAR(kind) \
    extern void *naxus_list_##kind##_in(NxRegion *, size_t, size_t, size_t); \
    extern int naxus_list_##kind##_reserve(void *, size_t); \
    extern long long naxus_list_##kind##_len(void *); \
    extern void naxus_list_##kind##_free(void *)
SCALAR(int);
SCALAR(bool);
SCALAR(f64);

static _Alignas(64) unsigned char storage[2][128];
static int calls;

#ifdef NX_CHECK_SCALAR_FREE
// Count calls before the allocation tracker discards free(NULL).
extern void record_free(void *);
static unsigned releases;
void tracked_free(void *p) {
    ++releases;
    record_free(p);
}
static void check_drop(void (*drop)(void *), void *p, unsigned expected) {
    releases = 0;
    drop(p);
    assert(releases == expected);
}
#else
#define check_drop(drop, p, expected) (drop)(p)
#endif

static void *provide(void *ctx, size_t bytes, size_t align) {
    (void)ctx;
    assert(bytes <= sizeof(storage[0]) && align <= 64);
    ++calls;
    if (calls == 2) return NULL;
    assert(calls == 1 || calls == 3);
    return storage[calls == 3];
}

// A zero-capacity list still belongs to its region. The failed first
// reservation must leave an empty header that can be retried in place.
static void empty_scalar(void *(*create)(NxRegion *, size_t, size_t, size_t),
                         int (*reserve)(void *, size_t), long long (*length)(void *),
                         void (*drop)(void *)) {
    NxRegion region = {.allocate = provide};
    calls = 0;
    memset(storage, 0xa5, sizeof(storage));
    void *p = create(&region, 0, 0, 0);
    assert(p && calls == 1 && length(p) == 0);
    assert(reserve(p, 1) == 0 && calls == 2 && length(p) == 0);
    assert(reserve(p, 1) == 1 && calls == 3 && length(p) == 0);
    check_drop(drop, p, 0);
    check_drop(drop, NULL, 0);
    p = create(NULL, 0, 0, 0);
    assert(p && length(p) == 0);
    check_drop(drop, p, 1);
    p = create(NULL, 32, 0, 0);
    assert(p && length(p) == 0);
    check_drop(drop, p, 2);
}

int main(void) {
    empty_scalar(naxus_list_int_in, naxus_list_int_reserve, naxus_list_int_len, naxus_list_int_free);
    empty_scalar(naxus_list_bool_in, naxus_list_bool_reserve, naxus_list_bool_len, naxus_list_bool_free);
    empty_scalar(naxus_list_f64_in, naxus_list_f64_reserve, naxus_list_f64_len, naxus_list_f64_free);
    calls = 0;
    NxRegion region = {.allocate = provide};
    void *values = naxus_list_ptr_in(&region, 0, 0, 0);
    int32_t first = 9;
    int64_t retry = INT64_C(9007199254740993);
    assert(values && !naxus_list_value_push(values, &first, 4, 4));
    assert(calls == 2 && !naxus_list_ptr_len(values));
    assert(!naxus_list_ptr_get(values, 0));
    if (!naxus_list_value_push(values, &retry, 8, 8)) return 1;
    assert(calls == 3 && naxus_list_ptr_len(values) == 1);
    assert(*(int64_t *)naxus_list_ptr_get(values, 0) == retry);
    naxus_list_ptr_free(values, NULL);
}
