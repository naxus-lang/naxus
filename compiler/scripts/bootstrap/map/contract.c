// Call the existing private ABI without including either map implementation.
// In particular, a null pointer, a zero scalar and a failed lookup differ.
#include "abi.h"

static const Text key = {"k", 1}, other = {"z", 1}, empty = {"", 0};

static void values(void *m) {
    assert(m && !naxus_map_size(m) && !naxus_map_has(m, &empty));
    long long n = 77;
    assert(!naxus_map_try_get_int(m, &empty, &n) && n == 77);
    assert(!naxus_map_take_int(m, &empty, &n) && n == 77);
    assert(naxus_map_get_int(m, &empty) == 0);
    assert(!naxus_map_take_int(m, NULL, &n));
    assert(!naxus_map_get_string(m, &key) && !naxus_map_get_ptr(m, &key));
    assert(!naxus_map_set_int(m, &empty, 0));
    assert(naxus_map_try_get_int(m, &empty, &n) && !n);
    assert(naxus_map_has(m, &empty) && naxus_map_size(m) == 1);
    assert(!naxus_map_set_int(m, &empty, 9007199254740993LL));
    assert(naxus_map_take_int(m, &empty, &n) && n == 9007199254740993LL);
    assert(!naxus_map_has(m, &empty) && !naxus_map_size(m));
    assert(!naxus_map_set_int(m, &empty, INT32_MIN));
    assert(naxus_map_get_int(m, &empty) == INT32_MIN);
    assert(naxus_map_take_int(m, &empty, &n) && n == INT32_MIN);
    unsigned long len = 123;
    assert(!naxus_map_take_string(m, &key, &len) && len == 123);
    assert(!naxus_map_set_string(m, &empty, &empty));
    assert(naxus_map_get_string(m, &empty) && !naxus_map_get_string(m, &empty)->len);
    char *s = naxus_map_take_string(m, &empty, &len);
    assert(s && !*s && !len);
    free(s);
    char bytes[] = "a\0b", data[] = "日\0本";
    Text k = {bytes, 3}, v = {data, sizeof(data)-1}, original = {"a\0b", 3};
    assert(!naxus_map_set_string(m, &k, &v));
    bytes[2] = 'c';
    data[0] = 0;
    assert(!naxus_map_has(m, &k) && !naxus_map_get_string(m, &k));
    const Text *borrow = naxus_map_get_string(m, &original);
    assert(borrow && borrow->len == 7 && !memcmp(borrow->data, "日\0本", 7));
    assert(!naxus_map_set_string(m, &original, borrow));
    s = naxus_map_take_string(m, &original, &len);
    assert(s && len == 7 && !memcmp(s, "日\0本", 8));
    free(s);
    Pair pair = {1.5, -42}, out = {9, 9};
    assert(naxus_map_get_point_into(m, &key, &out) && !out.x && !out.y);
    assert(!naxus_map_set_point(m, &key, &pair));
    pair.x = 0;
    assert(!naxus_map_get_point_into(m, &key, &out) && out.x == 1.5 && out.y == -42);
    double f = 8;
    char b = 1;
    assert(!naxus_map_try_get_f64(m, &key, &f) && f == 8);
    assert(!naxus_map_set_f64(m, &key, -0.5));
    assert(naxus_map_try_get_f64(m, &key, &f) && f == -0.5);
    assert(naxus_map_take_f64(m, &key, &f) && f == -0.5);
    assert(!naxus_map_set_bool(m, &key, 0));
    assert(naxus_map_try_get_bool(m, &key, &b) && !b);
    assert(naxus_map_take_bool(m, &key, &b) && !b);
    assert(!naxus_map_size(m));
}

static void grow(void *m) {
    char b[32];
    for (int pass = 0; pass < 4; pass++) {
        for (int i = 0; i < 513; i++) {
            Text k = {b, snprintf(b, sizeof b, "item/%d", i)};
            long long value = -9;
            if (!pass) assert(!naxus_map_set_int(m, &k, i));
            if (pass == 1 && i % 2 == 0) assert(naxus_map_take_int(m, &k, &value) && value == i);
            if (pass == 2 && i % 2 == 0) assert(!naxus_map_set_int(m, &k, -i));
            if (pass == 3) assert(naxus_map_try_get_int(m, &k, &value) && value == (i % 2 ? i : -i));
        }
        assert(naxus_map_size(m) == (pass == 1 ? 256 : 513));
    }
}

static int drops;
static void drop(void *p) { assert(*(int *)p == 42); drops++; }
static void *box(void *p) {
    int *b = malloc(sizeof(int));
    if (b) *b = p ? *(int *)p : 42;
    return b;
}
static void owners(void) {
    void *m = naxus_map_new_with_drop(drop);
    void *a = box(NULL), *b = box(NULL);
    assert(!naxus_map_set_ptr(m, &key, a));
    assert(naxus_map_set_ptr(m, &key, b) == a && !drops);
    drop(a);
    free(a);
    assert(!naxus_map_set_string(m, &other, &key));
    void *copy = naxus_map_clone(m, box);
    assert(copy && naxus_map_get_ptr(copy, &key) != b);
    assert(naxus_map_get_string(copy, &other)->data != naxus_map_get_string(m, &other)->data);
    assert(naxus_map_take_ptr(m, &key) == b && drops == 1);
    naxus_map_free(m);
    drop(b);
    free(b);
    assert(*(int *)naxus_map_get_ptr(copy, &key) == 42);
    naxus_map_free(copy);
    assert(drops == 3);
    m = naxus_map_new_with_drop(drop);
    assert(!naxus_map_set_ptr(m, &key, NULL) && naxus_map_has(m, &key));
    copy = naxus_map_clone(m, NULL);
    assert(copy && naxus_map_has(copy, &key) && !naxus_map_get_ptr(copy, &key));
    naxus_map_free(copy);
    void *held = box(NULL);
    assert(!naxus_map_set_ptr(m, &key, held));
    assert(!naxus_map_clone(m, NULL) && naxus_map_get_ptr(m, &key) == held);
    naxus_map_free(m);
    assert(drops == 4);
}

// Each allocation is failed separately. The old dictionary must remain
// usable and all acquired storage, including partial clones, must unwind.
static void failure(void) {
    void *m = naxus_map_new_with_drop(drop);
    if (!m) return;
    if (!naxus_map_set_string(m, &key, &empty)) {
        double error = naxus_map_set_string(m, &key, &other);
        const Text *v = naxus_map_get_string(m, &key);
        assert(v && v->len == (error ? 0 : 1));
        void *owner = box(NULL);
        if (owner) {
            void *rejected = naxus_map_set_ptr(m, &other, owner);
            if (rejected) { assert(rejected == owner); drop(owner); free(owner); }
            else {
                if (naxus_map_set_string(m, &other, &key)) {
                    assert(naxus_map_get_ptr(m, &other) == owner && !drops);
                } else {
                    void *second = box(NULL);
                    if (second) assert(!naxus_map_set_ptr(m, &other, second));
                }
            }
        }
        void *copy = naxus_map_clone(m, box);
        if (copy) {
            assert(naxus_map_size(copy) == naxus_map_size(m));
            const Text *cloned = naxus_map_get_string(copy, &key);
            assert(cloned && cloned->data && cloned->len == v->len);
            if (naxus_map_get_ptr(m, &other)) assert(naxus_map_get_ptr(copy, &other));
            naxus_map_free(copy);
        }
        assert(naxus_map_get_string(m, &key) == v);
    } else { assert(!naxus_map_size(m)); }
    naxus_map_free(m);
}

int main(int argc, char **argv) {
    if (argc > 1) { failure(); return 0; }
    void *m = naxus_map_new();
    values(m);
    grow(m);
    naxus_map_free(m);
    NxRegion *arena = naxus_arena_new(262144);
    assert(arena);
    m = naxus_map_in(arena, NULL);
    values(m);
    grow(m);
    naxus_map_free(m);
    naxus_region_close(arena);
    owners();
    naxus_map_free(NULL);
    puts("ok");
}
