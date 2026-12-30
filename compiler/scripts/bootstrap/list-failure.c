// No private runtime headers beyond the allocator contract. Observe an
// unsuccessful first insertion through a retry with a different layout.
#include "naxus_memory.h"
#include <assert.h>

extern void *naxus_list_ptr_in(NxRegion *, size_t, size_t, size_t);
extern int naxus_list_value_push(void *, const void *, size_t, size_t);
extern void *naxus_list_ptr_get(void *, long long);
extern long long naxus_list_ptr_len(void *);
extern void naxus_list_ptr_free(void *, void (*)(void *));

static _Alignas(64) unsigned char storage[2][128];
static int calls;

static void *provide(void *ctx, size_t bytes, size_t align) {
    (void)ctx;
    assert(bytes <= sizeof(storage[0]) && align <= 64);
    ++calls;
    if (calls == 2) return NULL;
    assert(calls == 1 || calls == 3);
    return storage[calls == 3];
}

int main(void) {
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
