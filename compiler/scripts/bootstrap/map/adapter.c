// Private LP64 test binding to the stateless module. No table or cell
// layout here: the only aggregates at this boundary are ABI values.
#include "naxus_memory.h"
#include "naxus_string.h"

typedef int64_t Word;
typedef struct { double x, y; } Pair;
typedef struct { Word lo, hi; } Payload;
typedef struct { _Bool raised; void *object; Word code; int32_t cause; _Bool handled; } Failure;
_Static_assert(sizeof(Word) == sizeof(void *) && sizeof(unsigned long) == 8, "LP64");
_Static_assert(sizeof(Payload) == sizeof(NaxusString) && sizeof(Pair) == 16, "pair ABI");
#define BIND(ret, name, types, ...) \
    extern ret impl_##name(void *, __VA_ARGS__, Failure *) \
        __asm__("_" NX_MAP_PREFIX "MapStore." #name "$" types)
#define CALL(name, ...) impl_##name(NULL, __VA_ARGS__, &(Failure){0})
BIND(Word, create, ".i64.i64", Word, Word);
BIND(Word, size, ".i64", Word);
BIND(Word, locate, ".i64.i64.i64.int", Word, Word, Word, int32_t);
BIND(Word, write, ".i64.i64.i64.i64.i64.i64", Word, Word, Word, Word, Word, Word);
BIND(Word, match, ".i64.i64.i64.i64", Word, Word, Word, Word);
BIND(int32_t, take, ".i64.i64.i64.i64.i64", Word, Word, Word, Word, Word);
BIND(Word, duplicate, ".i64.i64", Word, Word);
BIND(int32_t, destroy, ".i64", Word);

Word nx_raw_read(Word base, int32_t offset) {
    Word value;
    memcpy(&value, (char *)base + offset, sizeof value);
    return value;
}
void nx_raw_write(Word base, int32_t offset, Word value) {
    memcpy((char *)base + offset, &value, sizeof value);
}
Word nx_raw_zero(Word region, int32_t size) { return (Word)nx_zero((NxRegion *)region, size); }
void nx_raw_release(Word region, Word address) { nx_release((NxRegion *)region, (void *)address); }
Word nx_raw_duplicate(Word address, Word len) {
    if (len < 0 || (len && !address)) return 0;
    char *bytes = malloc((size_t)len + 1);
    if (!bytes) return 0;
    if (len) memcpy(bytes, (const void *)address, len);
    bytes[len] = 0;
    return (Word)bytes;
}
int32_t nx_raw_equal(Word a, Word b, Word len) {
    return !len || !memcmp((const void *)a, (const void *)b, len);
}
void nx_raw_drop(Word fn, Word value) {
    if (fn) ((void (*)(void *))fn)((void *)value);
}
Word nx_raw_clone(Word fn, Word value) {
    return fn ? (Word)((void *(*)(void *))fn)((void *)value) : 0;
}

#define INPUT (Word)m, (Word)key->data, (Word)key->len
void *naxus_map_in(NxRegion *region, void (*drop)(void *)) {
    return (void *)CALL(create, (Word)region, (Word)drop);
}
void *naxus_map_new(void) { return naxus_map_in(NULL, NULL); }
void *naxus_map_new_with_drop(void (*drop)(void *)) { return naxus_map_in(NULL, drop); }
void naxus_map_free(void *m) { CALL(destroy, (Word)m); }
void *naxus_map_clone(void *m, void *(*clone)(void *)) {
    return (void *)CALL(duplicate, (Word)m, (Word)clone);
}
long long naxus_map_size(void *m) { return CALL(size, (Word)m); }
int naxus_map_has(void *m, const NaxusString *key) {
    return key && CALL(locate, INPUT, 0) != 0;
}
double naxus_map_set_string(void *m, const NaxusString *key, const NaxusString *s) {
    return key && s ? CALL(write, INPUT, 0, (Word)s->data, (Word)s->len) : 1;
}
const NaxusString *naxus_map_get_string(void *m, const NaxusString *key) {
    return key ? (const NaxusString *)CALL(match, INPUT, 0) : NULL;
}
char *naxus_map_take_string(void *m, const NaxusString *key, unsigned long *len) {
    Payload p;
    if (!key || !CALL(take, INPUT, 0, (Word)&p)) return NULL;
    if (len) *len = p.hi;
    return (char *)p.lo;
}
void *naxus_map_set_ptr(void *m, const NaxusString *key, void *ptr) {
    return key ? (void *)CALL(write, INPUT, 5, (Word)ptr, 0) : ptr;
}
void *naxus_map_get_ptr(void *m, const NaxusString *key) {
    Word p = key ? CALL(match, INPUT, 5) : 0;
    return p ? (void *)nx_raw_read(p, 0) : NULL;
}
void *naxus_map_take_ptr(void *m, const NaxusString *key) {
    Payload p;
    return key && CALL(take, INPUT, 5, (Word)&p) ? (void *)p.lo : NULL;
}
double naxus_map_set_point(void *m, const NaxusString *key, const Pair *value) {
    if (!key || !value) return 1;
    Payload p;
    memcpy(&p, value, sizeof p);
    return CALL(write, INPUT, 1, p.lo, p.hi);
}
double naxus_map_get_point_into(void *m, const NaxusString *key, Pair *value) {
    if (!value) return 1;
    Word p = key ? CALL(match, INPUT, 1) : 0;
    if (p) memcpy(value, (void *)p, sizeof *value);
    else *value = (Pair){0};
    return p ? 0 : 1;
}

#define SCALAR(name, type, tag) \
double naxus_map_set_##name(void *m, const NaxusString *key, type value) { \
    Word bits = 0; \
    memcpy(&bits, &value, sizeof value); \
    return key ? CALL(write, INPUT, tag, bits, 0) : 1; \
} \
int naxus_map_try_get_##name(void *m, const NaxusString *key, type *value) { \
    Word p = key ? CALL(match, INPUT, tag) : 0; \
    if (p) memcpy(value, (void *)p, sizeof *value); \
    return p != 0; \
} \
int naxus_map_take_##name(void *m, const NaxusString *key, type *value) { \
    Payload p; \
    if (!key || !CALL(take, INPUT, tag, (Word)&p)) return 0; \
    memcpy(value, &p.lo, sizeof *value); \
    return 1; \
}
SCALAR(int, long long, 2)
SCALAR(f64, double, 3)
SCALAR(bool, char, 4)
long long naxus_map_get_int(void *m, const NaxusString *key) {
    long long value = 0;
    naxus_map_try_get_int(m, key, &value);
    return value;
}
