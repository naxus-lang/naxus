// Example external provider: a fixed buffer owned by the lexical binding.
#include "../runtime/naxus_memory.h"
#include <assert.h>

typedef struct {
    NxRegion region;
    size_t used;
    _Alignas(64) unsigned char storage[2048];
} Buffer;

static void *allocate(void *context, size_t size, size_t alignment) {
    Buffer *b = context;
    size_t start = (b->used + alignment - 1) & ~(alignment - 1);
    if (size > sizeof(b->storage) - start) return NULL;
    b->used = start + size;
    return b->storage + start;
}

static void close_buffer(void *context) {
    Buffer *b = context;
    assert(b->used > 0);
    free(b);
}

NxRegion *naxus_region_open_Buffer(size_t limit) {
    if (limit) return NULL;
    Buffer *b = aligned_alloc(64, sizeof(*b));
    if (!b) return NULL;
    b->region = (NxRegion){b, allocate, close_buffer};
    b->used = 0;
    return &b->region;
}
