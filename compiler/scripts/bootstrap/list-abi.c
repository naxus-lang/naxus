// Independent LP64 ABI oracle. Do not include either List implementation.
#include "naxus_memory.h"
#include <assert.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <signal.h>

typedef struct {
    void *items;
    size_t length, capacity;
    NxRegion *region;
    size_t alignment, stride;
    void *data;
} Rows;
typedef struct { const char *data; size_t size; } Text;
typedef long long Wide;
typedef void *(*Clone)(void *);

#define COMMON(type) \
    extern void *naxus_list_##type##_new(void); \
    extern void *naxus_list_##type##_in(NxRegion *, size_t, size_t, size_t); \
    extern Wide naxus_list_##type##_len(void *); \
    extern void *naxus_list_##type##_clone(void *, Clone)
COMMON(ptr);
COMMON(string);
COMMON(int);
COMMON(bool);
COMMON(f64);
#define SCALAR(type, value) \
    extern void naxus_list_##type##_free(void *); \
    extern int naxus_list_##type##_reserve(void *, size_t); \
    extern int naxus_list_##type##_push(void *, value); \
    extern int naxus_list_##type##_remove(void *, value); \
    extern int naxus_list_##type##_set(void *, Wide, value)
SCALAR(int, Wide);
SCALAR(bool, char);
SCALAR(f64, double);
SCALAR(string, const Text *);
extern Wide naxus_list_int_get(void *, Wide);
extern int naxus_list_bool_get(void *, Wide, char *);
extern int naxus_list_f64_get(void *, Wide, double *);
extern int naxus_list_int_pop(void *, Wide *);
extern int naxus_list_bool_pop(void *, char *);
extern int naxus_list_f64_pop(void *, double *);
extern int naxus_list_string_push_cstr(void *, const char *);
extern const char *naxus_list_string_get_cstr(void *, Wide);
extern Text *naxus_list_string_pop(void *);
extern void naxus_string_free(void *);
extern void *naxus_list_ptr_get(void *, Wide);
extern void *naxus_list_ptr_pop(void *);
extern void *naxus_list_ptr_take_at(void *, Wide);
extern void *naxus_list_ptr_replace(void *, Wide, void *);
extern void naxus_list_ptr_free(void *, void (*)(void *));
extern int naxus_list_ptr_try_push(void *, void *);
extern int naxus_list_ptr_push(void *, void *);
extern int naxus_list_value_push(void *, const void *, size_t, size_t);
extern int naxus_list_ptr_reserve(void *, size_t, size_t, size_t);
extern int naxus_list_boxed_reserve(void *, size_t);

static void empty(void) {
    void *a = naxus_list_int_new();
    void *b = naxus_list_bool_new();
    void *c = naxus_list_f64_new();
    void *s = naxus_list_string_new();
    assert(a && b && c && s);
    Wide x = 5;
    char y = 2;
    double z = 1.5;
    assert(!naxus_list_int_pop(a, &x) && x == 5);
    assert(!naxus_list_bool_pop(b, &y) && y == 2);
    assert(!naxus_list_f64_pop(c, &z) && z == 1.5);
    assert(!naxus_list_string_pop(s));
    assert(!naxus_list_int_remove(NULL, 0));
    assert(!naxus_list_bool_remove(b, 0));
    assert(!naxus_list_f64_remove(c, 0));
    assert(!naxus_list_string_remove(s, NULL));
    assert(!naxus_list_int_in(NULL, SIZE_MAX, 0, 0));
    assert(!naxus_list_ptr_in(NULL, SIZE_MAX, 8, 8));
    assert(!naxus_list_bool_get(b, 0, &y) && y == 2);
    assert(!naxus_list_f64_get(c, -1, &z) && z == 1.5);
    assert(!naxus_list_string_clone(NULL, NULL));
    naxus_list_int_free(a);
    naxus_list_bool_free(b);
    naxus_list_f64_free(c);
    naxus_list_string_free(s);
    naxus_list_string_free(NULL);
    naxus_list_ptr_free(NULL, NULL);
}

static Rows header(void *list) {
    Rows result;
    memcpy(&result, list, sizeof(result));
    assert(result.length <= result.capacity);
    return result;
}

static void packed(size_t width, size_t align) {
    void *p = naxus_list_ptr_new();
    assert(p && !naxus_list_ptr_len(p) && !header(p).capacity);
    assert(!naxus_list_ptr_get(p, -1) && !naxus_list_ptr_take_at(p, 0));
    assert(!naxus_list_ptr_pop(p) && !naxus_list_ptr_get(p, LLONG_MAX));
    assert(!naxus_list_value_push(p, NULL, 0, align));
    assert(!naxus_list_value_push(p, NULL, SIZE_MAX, 1));
    assert(!header(p).stride && !header(p).alignment);
    _Alignas(64) unsigned char bytes[128];
    size_t cap = 8;
    for (size_t i = 0; i < 130; ++i) {
        memset(bytes, i, width);
        if (i == cap) cap *= 2;
        assert(naxus_list_value_push(p, bytes, width, align));
        Rows state = header(p);
        assert(state.stride == width && state.alignment == align);
        assert(!state.items && state.capacity == cap && state.length == i + 1);
        assert(naxus_list_ptr_len(p) == (Wide)i + 1);
        for (size_t k = 0; k <= i; ++k) {
            unsigned char *v = naxus_list_ptr_get(p, k);
            assert(v == (unsigned char *)state.data + width * k);
            assert((uintptr_t)v % align == 0 && v[0] == k && v[width-1] == k);
        }
        assert(!naxus_list_ptr_get(p, i + 1));
    }
    void *old = header(p).data;
    assert(naxus_list_ptr_reserve(p, 3, width, align) == 1 && header(p).data == old);
    assert(naxus_list_ptr_reserve(p, cap, width, 3) == -1);
    assert(!naxus_list_ptr_push(p, bytes));
    assert(naxus_list_ptr_reserve(p, 300, width, align) == 1);
    assert(header(p).capacity == 300 && header(p).length == 130);
    void *copy = naxus_list_ptr_clone(p, NULL);
    assert(copy && header(copy).data != header(p).data);
    Rows cloned = header(copy);
    assert(!cloned.region && cloned.capacity == 256 && cloned.length == 130);
    assert(cloned.stride == width && cloned.alignment == align);
    assert((uintptr_t)cloned.data % align == 0);
    assert(!memcmp(cloned.data, header(p).data, width * cloned.length));
    void *replacement = nx_storage(NULL, width, align);
    assert(replacement);
    memset(replacement, 183, width);
    void *prior = naxus_list_ptr_replace(p, 2, replacement);
    assert(prior && *(unsigned char *)prior == 2);
    free(prior);
    void *moved = naxus_list_ptr_take_at(p, 2);
    assert(moved && *(unsigned char *)moved == 183);
    assert(*(unsigned char *)naxus_list_ptr_get(p, 2) == 3);
    assert(*(unsigned char *)naxus_list_ptr_get(copy, 2) == 2);
    void *last = naxus_list_ptr_pop(p);
    assert(last && *(unsigned char *)last == 129 && header(p).length == 128);
    naxus_list_ptr_free(p, NULL);
    naxus_list_ptr_free(copy, NULL);
    assert(*(unsigned char *)moved == 183 && *(unsigned char *)last == 129);
    free(moved);
    free(last);
}

static int drops, clones;
static void drop(void *item) {
    assert(*(int *)item > 0);
    ++drops;
}
static void *box(int value) {
    int *p = malloc(sizeof(*p));
    assert(p);
    *p = value;
    return p;
}
static void *duplicate(void *item) {
    ++clones;
    return box(*(int *)item);
}

// Move an exactly full buffer. Cover both sides of the small byte copies,
// including the same byte count obtained from different element counts.
static void relocate(void) {
    static const size_t widths[] = {1, 2, 3, 4, 5, 7, 8, 9, 12, 16, 32, 64};
    unsigned char data[64];
    for (size_t k = 0; k < sizeof(widths) / sizeof(*widths); ++k) {
        size_t width = widths[k], align = width & -width;
        for (size_t count = 0; count <= 9; ++count) {
            void *p = naxus_list_ptr_in(NULL, count, width, align);
            assert(p);
            for (size_t i = 0; i < count; ++i) {
                for (size_t j = 0; j < width; ++j) data[j] = 13 * i + j;
                assert(naxus_list_value_push(p, data, width, align));
            }
            Rows before = header(p);
            assert(naxus_list_ptr_reserve(p, count, width, align) == 1);
            assert(naxus_list_ptr_reserve(p, count + 1, width, align * 2) == -1);
            if (width > 1) assert(naxus_list_ptr_reserve(p, SIZE_MAX / width + 1, width, align) == -1);
            assert(header(p).data == before.data && header(p).capacity == count);
            assert(naxus_list_ptr_reserve(p, count + 1, width, align) == 1);
            Rows after = header(p);
            assert(after.length == count && after.capacity == count + 1);
            assert(after.stride == width && after.alignment == align);
            assert(after.data && (uintptr_t)after.data % align == 0);
            for (size_t i = 0; i < count; ++i) {
                unsigned char *row = naxus_list_ptr_get(p, i);
                for (size_t j = 0; j < width; ++j) assert(row[j] == 13 * i + j);
            }
            naxus_list_ptr_free(p, NULL);
        }
    }
    assert(!naxus_list_ptr_try_push(NULL, NULL));
    for (size_t count = 1; count <= 17; ++count) {
        void *p = naxus_list_ptr_in(NULL, count, 0, 0);
        void *owned[18];
        for (size_t i = 0; i <= count; ++i) {
            owned[i] = box((int)i + 1);
            assert(naxus_list_ptr_try_push(p, owned[i]));
            assert(header(p).length == i + 1);
            assert(header(p).capacity == (i < count ? count : count * 2));
            for (size_t j = 0; j <= i; ++j) assert(naxus_list_ptr_get(p, j) == owned[j]);
        }
        naxus_list_ptr_free(p, NULL);
    }
}

static void boxed(void) {
    void *p = naxus_list_ptr_in(NULL, 1, 0, 0);
    void *first = box(1);
    assert(naxus_list_ptr_try_push(p, first));
    for (int k = 2; k <= 19; ++k) assert(naxus_list_ptr_push(p, box(k)));
    assert(naxus_list_ptr_get(p, 0) == first);
    assert(naxus_list_boxed_reserve(p, SIZE_MAX) == -1);
    assert(naxus_list_boxed_reserve(p, 37) == 1);
    assert(naxus_list_ptr_reserve(p, 37, 8, 3) == -1);
    assert(!header(p).stride && header(p).capacity == 37);
    assert(naxus_list_ptr_reserve(p, 40, 4, 4) == 1);
    assert(!header(p).stride && header(p).capacity == 40);
    int extra = 20;
    assert(naxus_list_value_push(p, &extra, 4, 4));
    void *copy = naxus_list_ptr_clone(p, duplicate);
    assert(clones == 20 && naxus_list_ptr_get(copy, 0) != first);
    assert(naxus_list_ptr_replace(p, 0, box(21)) == first);
    drop(first);
    free(first);
    void *owned = naxus_list_ptr_take_at(p, 3);
    assert(*(int *)owned == 4 && *(int *)naxus_list_ptr_get(p, 3) == 5);
    naxus_list_ptr_free(p, drop);
    naxus_list_ptr_free(copy, drop);
    assert(drops == 40 && *(int *)owned == 4);
    drop(owned);
    free(owned);
}

// A region owns its allocations even after List destruction. All rows
// extracted by value and all heap clones must survive the region itself.
typedef struct {
    void *blocks[64];
    size_t used;
    int deny;
} Arena;

static void *allocate(void *ctx, size_t bytes, size_t alignment) {
    Arena *arena = ctx;
    if (arena->deny) return NULL;
    assert(arena->used < 64);
    void *block = nx_storage(NULL, bytes, alignment);
    assert(block && (uintptr_t)block % alignment == 0);
    arena->blocks[arena->used++] = block;
    return block;
}

// Reserving the pointer table does not transfer ownership of a failed
// append. A retry must keep the same row and destroy it exactly once.
static int next_row;
static void ordered_drop(void *item) {
    assert(*(int *)item == next_row++);
}

static void boxed_region(void) {
    Arena arena = {0};
    NxRegion region = {.context = &arena, .allocate = allocate};
    void *p = naxus_list_ptr_in(&region, 1, 0, 16);
    assert(p);
    next_row = 1;
    for (int i = 1; i <= 65; ++i) {
        int *item = box(i);
        Rows before = header(p);
        arena.deny = 1;
        if (before.length == before.capacity) {
            assert(!naxus_list_ptr_try_push(p, item));
            assert(!naxus_list_ptr_push(p, item));
            Rows after = header(p);
            assert(after.items == before.items && after.length == before.length);
            assert(after.capacity == before.capacity && *item == i);
            arena.deny = 0;
        }
        assert(naxus_list_ptr_push(p, item));
        assert(header(p).length == (size_t)i && naxus_list_ptr_get(p, i - 1) == item);
        assert(next_row == 1);
    }
    int before_clones = clones;
    void *copy = naxus_list_ptr_clone(p, duplicate);
    Rows cloned = header(copy);
    assert(!cloned.region && cloned.length == 65 && cloned.capacity == 128);
    assert(!cloned.alignment && !cloned.stride && !cloned.data);
    assert(clones == before_clones + 65);
    assert(naxus_list_ptr_try_push(p, NULL));
    naxus_list_ptr_free(p, ordered_drop);
    assert(next_row == 66 && arena.used == 9);
    for (size_t i = 0; i < arena.used; ++i) free(arena.blocks[i]);
    // The clone and its rows outlive the source region.
    next_row = 1;
    naxus_list_ptr_free(copy, ordered_drop);
    assert(next_row == 66);
}

static void region_lifetime(void) {
    Arena arena = {0};
    NxRegion region = {.context = &arena, .allocate = allocate};
    void *words = naxus_list_string_in(&region, 1, 0, 0);
    void *rows = naxus_list_ptr_in(&region, 1, 32, 32);
    assert(words && rows);
    unsigned char row[32] = {7};
    assert(naxus_list_value_push(rows, row, 32, 32));
    void *first = naxus_list_ptr_get(rows, 0);
    arena.deny = 1;
    assert(!naxus_list_ptr_reserve(rows, 17, 32, 32));
    assert(!naxus_list_value_push(rows, first, 32, 32));
    assert(header(rows).capacity == 1 && header(rows).data == first);
    arena.deny = 0;
    for (int i = 0; i < 17; ++i) {
        assert(naxus_list_value_push(rows, naxus_list_ptr_get(rows, i), 32, 32));
        assert(naxus_list_string_push_cstr(words, "abc"));
    }
    assert(header(rows).region == &region && header(rows).capacity == 32);
    assert(header(rows).data != first && *(unsigned char *)first == 7);
    void *detached = naxus_list_ptr_take_at(rows, 6);
    void *copy = naxus_list_string_clone(words, NULL);
    naxus_list_string_free(words);
    naxus_list_ptr_free(rows, NULL);
    for (size_t i = 0; i < arena.used; ++i) free(arena.blocks[i]);
    assert(detached && (uintptr_t)detached % 32 == 0 && *(unsigned char *)detached == 7);
    assert(naxus_list_string_len(copy) == 17 && !strcmp(naxus_list_string_get_cstr(copy, 16), "abc"));
    free(detached);
    naxus_list_string_free(copy);
}

static void scalars(void) {
    void *a = naxus_list_int_in(NULL, 1, 0, 0);
    void *b = naxus_list_bool_in(NULL, 1, 0, 0);
    void *f = naxus_list_f64_in(NULL, 1, 0, 0);
    assert(a && b && f && !naxus_list_int_get(a, -1));
    assert(naxus_list_int_reserve(a, SIZE_MAX) == -1);
    for (int i = 0; i < 33; ++i) {
        assert(naxus_list_int_push(a, i ? LLONG_MIN : LLONG_MAX));
        assert(naxus_list_bool_push(b, i % 2));
        assert(naxus_list_f64_push(f, i ? NAN : -0.0));
    }
    assert(naxus_list_int_reserve(a, 70) && naxus_list_bool_reserve(b, 70) && naxus_list_f64_reserve(f, 70));
    assert(naxus_list_int_remove(a, LLONG_MIN) && naxus_list_int_get(a, 0) == LLONG_MAX);
    assert(naxus_list_bool_remove(b, 1));
    assert(!naxus_list_f64_remove(f, NAN) && naxus_list_f64_remove(f, 0.0));
    assert(naxus_list_int_set(a, -1, 1) && naxus_list_bool_set(b, 32, 1));
    assert(!naxus_list_int_set(a, 31, 9007199254740993LL));
    assert(!naxus_list_bool_set(b, 31, 1) && !naxus_list_f64_set(f, 31, -1.25));
    void *ac = naxus_list_int_clone(a, NULL);
    void *bc = naxus_list_bool_clone(b, NULL);
    void *fc = naxus_list_f64_clone(f, NULL);
    Wide i; char j; double k;
    assert(naxus_list_int_pop(ac, &i) && i == 9007199254740993LL);
    assert(naxus_list_bool_get(bc, 1, &j) && !j);
    assert(naxus_list_bool_pop(bc, &j) && j);
    assert(naxus_list_f64_get(fc, 0, &k) && isnan(k));
    assert(naxus_list_f64_pop(fc, &k) && k == -1.25);
    assert(naxus_list_int_len(a) == 32 && naxus_list_bool_len(b) == 32 && naxus_list_f64_len(f) == 32);
    naxus_list_int_free(a); naxus_list_int_free(ac);
    naxus_list_bool_free(b); naxus_list_bool_free(bc);
    naxus_list_f64_free(f); naxus_list_f64_free(fc);
}

// Allocate exactly n slots so that reading a whole group past a short
// tail is visible to ASan. A second match distinguishes first from last.
static void scan(void) {
    const Wide needle = LLONG_MIN + 7;
    for (int n = 0; n <= 17; ++n) {
        for (int first = 0; first <= n; ++first) {
            Wide expected[17];
            void *xs = naxus_list_int_in(NULL, n, 0, 0);
            void *flags = naxus_list_bool_in(NULL, n, 0, 0);
            void *floats = naxus_list_f64_in(NULL, n, 0, 0);
            assert(xs && flags && floats);
            for (int i = 0; i < n; ++i) {
                expected[i] = i == first || i == first + 2 ? needle : i;
                assert(naxus_list_int_push(xs, expected[i]));
                assert(naxus_list_bool_push(flags, expected[i] == needle));
                assert(naxus_list_f64_push(floats, expected[i] == needle ? -0.0 : i + 1.0));
            }
            assert(naxus_list_int_remove(xs, needle) == (first < n));
            assert(naxus_list_bool_remove(flags, 1) == (first < n));
            assert(!naxus_list_f64_remove(floats, NAN));
            assert(naxus_list_f64_remove(floats, 0.0) == (first < n));
            int left = n - (first < n);
            assert(naxus_list_int_len(xs) == left);
            assert(naxus_list_bool_len(flags) == left);
            assert(naxus_list_f64_len(floats) == left);
            for (int i = 0; i < left; ++i) {
                Wide item = expected[i + (i >= first)];
                char flag;
                double f;
                assert(naxus_list_int_get(xs, i) == item);
                assert(naxus_list_bool_get(flags, i, &flag) && flag == (item == needle));
                assert(naxus_list_f64_get(floats, i, &f) && f == (item == needle ? 0.0 : item + 1.0));
            }
            naxus_list_int_free(xs);
            naxus_list_bool_free(flags);
            naxus_list_f64_free(floats);
        }
    }
}

static void strings(void) {
    void *p = naxus_list_string_in(NULL, 1, 0, 0);
    Text a = {"日本", 6}, b = {"tail", 4};
    assert(p && !*naxus_list_string_get_cstr(p, -1));
    assert(naxus_list_string_push(p, &a));
    const char *saved = naxus_list_string_get_cstr(p, 0);
    assert(naxus_list_string_push(p, &b));
    assert(naxus_list_string_push_cstr(p, saved));
    assert(naxus_list_string_reserve(p, 8) && !strcmp(saved, a.data));
    assert(naxus_list_string_push_cstr(p, NULL));
    assert(naxus_list_string_remove(p, NULL));
    assert(naxus_list_string_remove(p, &a) && naxus_list_string_len(p) == 2);
    assert(!strcmp(naxus_list_string_get_cstr(p, 0), "tail"));
    Text alias = {naxus_list_string_get_cstr(p, 1), 6};
    assert(!naxus_list_string_set(p, 1, &alias));
    void *copy = naxus_list_string_clone(p, NULL);
    naxus_list_string_free(p);
    Text *text = naxus_list_string_pop(copy);
    naxus_list_string_free(copy);
    assert(text && text->size == a.size && !memcmp(text->data, a.data, a.size));
    naxus_string_free(text);
}

// Inject a failure at each allocation, including the two allocations of
// string append, a self-borrowed row across growth, and detached storage.
static void failures(void) {
    void *rows = naxus_list_ptr_in(NULL, 1, 8, 8);
    if (!rows) return;
    void *strings = naxus_list_string_new();
    void *boxes = NULL;
    uint64_t value = 42;
    if (!strings) goto cleanup;
    assert(naxus_list_value_push(rows, &value, 8, 8));
    void *prior = naxus_list_ptr_get(rows, 0);
    if (!naxus_list_value_push(rows, prior, 8, 8)) {
        assert(header(rows).capacity == 1 && header(rows).length == 1);
        assert(naxus_list_ptr_get(rows, 0) == prior && *(uint64_t *)prior == 42);
        goto cleanup;
    }
    assert(*(uint64_t *)naxus_list_ptr_get(rows, 1) == 42);
    prior = naxus_list_ptr_get(rows, 0);
    if (!naxus_list_ptr_reserve(rows, 19, 8, 8)) {
        assert(header(rows).capacity == 2 && header(rows).length == 2);
        assert(naxus_list_ptr_get(rows, 0) == prior && *(uint64_t *)prior == value);
        goto cleanup;
    }
    assert(header(rows).capacity == 19 && naxus_list_ptr_len(rows) == 2);
    assert(*(uint64_t *)naxus_list_ptr_get(rows, 1) == value);
    if (!naxus_list_string_push_cstr(strings, "kept")) {
        assert(!naxus_list_string_len(strings));
        goto cleanup;
    }
    if (!naxus_list_string_reserve(strings, 16)) {
        assert(naxus_list_string_len(strings) == 1);
        goto cleanup;
    }
    Text next = {"changed", 7};
    if (naxus_list_string_set(strings, 0, &next)) {
        assert(!strcmp(naxus_list_string_get_cstr(strings, 0), "kept"));
        goto cleanup;
    }
    Text *pop = naxus_list_string_pop(strings);
    if (!pop) {
        assert(!strcmp(naxus_list_string_get_cstr(strings, 0), "changed"));
        goto cleanup;
    }
    naxus_string_free(pop);
    void *replacement = malloc(8);
    if (!replacement) goto cleanup;
    memcpy(replacement, &value, 8);
    void *owned = naxus_list_ptr_replace(rows, 0, replacement);
    if (!owned) { assert(header(rows).length == 2); goto cleanup; }
    free(owned);
    owned = naxus_list_ptr_take_at(rows, 0);
    if (!owned) { assert(header(rows).length == 2); goto cleanup; }
    free(owned);
    owned = naxus_list_ptr_pop(rows);
    if (!owned) { assert(header(rows).length == 1); goto cleanup; }
    free(owned);
    boxes = naxus_list_ptr_in(NULL, 1, 0, 0);
    if (!boxes) goto cleanup;
    if (!naxus_list_value_push(boxes, &value, 8, 8)) {
        assert(!header(boxes).length);
        goto cleanup;
    }
    void *borrow = naxus_list_ptr_get(boxes, 0);
    if (!naxus_list_value_push(boxes, borrow, 8, 8)) {
        assert(header(boxes).length == 1 && header(boxes).capacity == 1);
        assert(naxus_list_ptr_get(boxes, 0) == borrow && *(uint64_t *)borrow == value);
        goto cleanup;
    }
    assert(naxus_list_ptr_get(boxes, 1) != borrow);
    if (!naxus_list_ptr_reserve(boxes, 19, 8, 8)) {
        assert(header(boxes).capacity == 2 && header(boxes).length == 2);
        assert(naxus_list_ptr_get(boxes, 0) == borrow && *(uint64_t *)borrow == value);
        goto cleanup;
    }
    assert(header(boxes).capacity == 19 && naxus_list_ptr_len(boxes) == 2);
    assert(header(boxes).stride == 0 && naxus_list_ptr_get(boxes, 0) == borrow);
    // Exercise transfer directly, without the copy made by value_push.
    // A failed growth must leave the incoming allocation with its caller.
    naxus_list_ptr_free(boxes, NULL);
    boxes = naxus_list_ptr_in(NULL, 1, 0, 0);
    if (!boxes) goto cleanup;
    for (size_t i = 0; i < 2; ++i) {
        uint64_t *row = malloc(sizeof(*row));
        if (!row) goto cleanup;
        *row = value + i;
        if (!naxus_list_ptr_try_push(boxes, row)) {
            assert(i == 1 && *row == value + 1);
            assert(header(boxes).capacity == 1 && naxus_list_ptr_len(boxes) == 1);
            assert(naxus_list_ptr_get(boxes, 0) == borrow && *(uint64_t *)borrow == value);
            free(row);
            goto cleanup;
        }
        assert(naxus_list_ptr_get(boxes, i) == row);
        if (!i) borrow = row;
    }
    assert(header(boxes).capacity == 2 && naxus_list_ptr_len(boxes) == 2);
    assert(naxus_list_ptr_get(boxes, 0) == borrow);
    assert(!getenv("NX_FAIL_AT"));
cleanup:
    naxus_list_ptr_free(boxes, NULL);
    naxus_list_ptr_free(rows, NULL);
    naxus_list_string_free(strings);
}

// Clone has no recoverable error channel. Observe its fatal allocation
// failure in a separate process, including whether it acquired a row.
#ifdef NX_ALLOC_PROFILE
static volatile sig_atomic_t copied;
static void clone_failed(int sig) {
    _Exit(sig == SIGABRT ? 70 + copied : 1);
}
static void *observe_clone(void *row) {
    static int dest;
    copied = 1;
    dest = *(int *)row;
    return &dest;
}
#endif

int main(int argc, char **argv) {
#ifdef NX_ALLOC_PROFILE
    if (argc == 2 && !strcmp(argv[1], "clone-failure")) {
        int value = 9;
        void *items[] = {&value};
        Rows src = {.items = items, .length = 1, .capacity = 1};
        if (signal(SIGABRT, clone_failed) == SIG_ERR) return 2;
        naxus_list_ptr_clone(&src, observe_clone);
        return 3;
    }
#endif
    if (argc == 2 && !strcmp(argv[1], "scan")) {
        scan();
        relocate();
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "inject")) {
        failures();
        return 0;
    }
    const size_t cases[][2] = {{1,1}, {4,4}, {8,8}, {12,4}, {32,16}, {64,32}, {128,64}};
    empty();
    for (size_t i = 0; i < sizeof(cases)/sizeof(*cases); ++i) packed(cases[i][0], cases[i][1]);
    boxed();
    boxed_region();
    region_lifetime();
    scalars();
    strings();
    puts("ok");
}
