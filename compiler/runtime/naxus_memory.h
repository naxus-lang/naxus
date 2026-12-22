#ifndef NAXUS_MEMORY_H
#define NAXUS_MEMORY_H
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// A region owns all its storage until close. Individual value drops still run.
// A custom provider must preserve addresses, honor alignment, and return NULL
// without invalidating any earlier allocation on failure.
typedef struct NxRegion {
    void *context;
    void *(*allocate)(void *, size_t, size_t);
    void (*close)(void *);
} NxRegion;

static inline int nx_valid_alignment(size_t align) {
    return align && !(align & (align - 1)) && align <= 64;
}

static inline void *nx_storage(NxRegion *region, size_t size, size_t align) {
    if (!nx_valid_alignment(align)) return NULL;
    if (!size) size = 1;
    if (region) return region->allocate(region->context, size, align);
    if (align < 16) return malloc(size);
    if (size > SIZE_MAX - (align-1)) return NULL;
    return aligned_alloc(align, (size + align-1) & ~(align-1));
}

static inline void nx_release(NxRegion *region, void *data) {
    if (!region) free(data);
}

static inline void *nx_zero(NxRegion *region, size_t size) {
    if (!region) return calloc(1, size);
    void *p = nx_storage(region, size, _Alignof(max_align_t));
    return p ? memset(p, 0, size) : NULL;
}

NxRegion *naxus_frame_new(NxRegion *parent);
NxRegion *naxus_arena_new(size_t limit);
void *naxus_region_alloc(NxRegion *region, size_t size, size_t align);
void naxus_region_close(NxRegion *region);
#endif
