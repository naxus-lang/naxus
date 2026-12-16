#include "naxus_memory.h"

typedef struct Chunk {
    struct Chunk *previous;
    size_t used, capacity;
    unsigned char data[];
} Chunk;

typedef struct Arena {
    NxRegion region;
    Chunk *head;
    size_t limit;
    struct Arena *owner, *cached;
    Chunk *available;
} Arena;

static void *take(Chunk *chunk, size_t size, size_t align) {
    unsigned char *p = chunk->data + chunk->used;
    size_t padding = (-(uintptr_t)p) & (align - 1);
    size_t remaining = chunk->capacity - chunk->used;
    if (padding > remaining || size > remaining - padding) return NULL;
    chunk->used += padding + size;
    return p + padding;
}

static void *arena_allocate(void *context, size_t size, size_t align) {
    Arena *a = context;
    if (a->head) {
        void *p = take(a->head, size, align);
        if (p || a->limit) return p;
    }
    // A new frame reuses chunks only after every value in the previous
    // frame has been dropped. Outstanding frames own disjoint lists.
    Chunk **next = &a->available;
    while (*next) {
        Chunk *c = *next;
        void *p = take(c, size, align);
        if (p) {
            *next = c->previous;
            c->previous = a->head;
            a->head = c;
            return p;
        }
        next = &c->previous;
    }
    if (size > SIZE_MAX - (align - 1)) return NULL;
    size_t cap = size + align - 1;
    if (cap < 4096) cap = 4096;
    if (a->limit) cap = a->limit;
    if (cap > SIZE_MAX - sizeof(Chunk)) return NULL;
    Chunk *chunk = malloc(sizeof(Chunk) + cap);
    if (!chunk) return NULL;
    *chunk = (Chunk){a->head, 0, cap};
    a->head = chunk;
    return take(chunk, size, align);
}

static void arena_close(void *context) {
    Arena *a = context;
    if (a->cached) {
        a->cached->owner = NULL;
        arena_close(a->cached);
        a->cached = NULL;
    }
    while (a->available) {
        Chunk *c = a->available;
        a->available = c->previous;
        free(c);
    }
    if (a->owner && !a->owner->cached) {
        a->owner->cached = a;
        while (a->head) {
            Chunk *c = a->head;
            a->head = c->previous;
            c->used = 0;
            c->previous = a->available;
            a->available = c;
        }
        return;
    }
    while (a->head) {
        Chunk *c = a->head;
        a->head = c->previous;
        free(c);
    }
    free(a);
}

NxRegion *naxus_arena_new(size_t limit) {
    Arena *a = calloc(1, sizeof(*a));
    if (!a) return NULL;
    a->region = (NxRegion){a, arena_allocate, arena_close};
    a->limit = limit;
    return &a->region;
}

NxRegion *naxus_frame_new(NxRegion *parent) {
    if (parent->allocate != arena_allocate) return NULL;
    Arena *owner = parent->context;
    if (owner->limit) return NULL;
    if (owner->cached) {
        Arena *frame = owner->cached;
        owner->cached = NULL;
        return &frame->region;
    }
    NxRegion *region = naxus_arena_new(0);
    if (region) ((Arena *)region->context)->owner = owner;
    return region;
}

void *naxus_region_alloc(NxRegion *region, size_t size, size_t align) {
    return nx_storage(region, size, align);
}

void naxus_region_close(NxRegion *region) {
    if (region) region->close(region->context);
}

// High 39 bits are unique across pools and openings. Never wrap a ticket.
// The low 24 bits are a directly indexable slot. Zero is always invalid.
#include <stdatomic.h>
#define SLOT_BITS 24
#define SLOT_LIMIT (UINT64_C(1) << SLOT_BITS)
typedef struct {
    uint64_t ticket;
    size_t next;
} Slot;
typedef struct {
    NxRegion region;
    unsigned char *data;
    size_t capacity, width, first;
    Slot slots[];
} Pool;

static void pool_close(void *context) {
    Pool *p = context;
    free(p->data);
    free(p);
}

NxRegion *naxus_pool_new(size_t count, size_t width, size_t align) {
    if (!count || count > SLOT_LIMIT || !width || !align || width % align ||
        count > SIZE_MAX / width || count > (SIZE_MAX - sizeof(Pool)) / sizeof(Slot))
        return NULL;
    Pool *p = calloc(1, sizeof(Pool) + count * sizeof(Slot));
    if (!p) return NULL;
    p->data = nx_storage(NULL, count * width, align);
    if (!p->data) { free(p); return NULL; }
    p->region = (NxRegion){p, NULL, pool_close};
    p->capacity = count;
    p->width = width;
    for (size_t i = 0; i < count; ++i) p->slots[i].next = i + 1;
    return &p->region;
}

uint64_t naxus_pool_insert(Pool *p, const void *value) {
    static _Atomic uint64_t counter;
    if (p->first == p->capacity) return 0;
    uint64_t ticket = atomic_load_explicit(&counter, memory_order_relaxed);
    do {
        if (ticket >= (INT64_MAX >> SLOT_BITS)) return 0;
    } while (!atomic_compare_exchange_weak_explicit(&counter, &ticket, ticket+1,
                                                   memory_order_relaxed, memory_order_relaxed));
    size_t i = p->first;
    p->first = p->slots[i].next;
    p->slots[i].ticket = ticket + 1;
    memcpy(p->data + i * p->width, value, p->width);
    return ((ticket + 1) << SLOT_BITS) | i;
}

static Slot *lookup(Pool *p, uint64_t id) {
    size_t i = id & (SLOT_LIMIT - 1);
    uint64_t ticket = id >> SLOT_BITS;
    return ticket && i < p->capacity && p->slots[i].ticket == ticket ? &p->slots[i] : NULL;
}

int naxus_pool_has(Pool *p, uint64_t id) {
    return lookup(p, id) != NULL;
}

int naxus_pool_remove(Pool *p, uint64_t id) {
    Slot *s = lookup(p, id);
    if (!s) return 0;
    s->ticket = 0;
    s->next = p->first;
    p->first = (size_t)(s - p->slots);
    return 1;
}

int naxus_pool_get(Pool *p, uint64_t id, void *out) {
    Slot *s = lookup(p, id);
    if (!s) return 0;
    memcpy(out, p->data + (s - p->slots) * p->width, p->width);
    return 1;
}
