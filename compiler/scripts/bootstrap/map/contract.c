// Call the existing private ABI without including either map implementation.
// In particular, a null pointer, a zero scalar and a failed lookup differ.
#include "abi.h"
#include <sys/mman.h>
#include <unistd.h>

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

// A guard page also catches overreads in uninstrumented module code.
static void boundary(void *m) {
    size_t page = getpagesize();
    char *data = mmap(NULL, page * 2, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    assert(data != MAP_FAILED && !mprotect(data + page, page, PROT_NONE));
    for (int i = 1; i <= 40; ++i) data[page-i] = (char)(0x80 + i);
    for (int n = 0; n <= 40; ++n) {
        Text k = {data + page - n, n};
        assert(!naxus_map_set_int(m, &k, n));
        assert(naxus_map_has(m, &k));
        long long out = -1;
        assert(naxus_map_take_int(m, &k, &out) && out == n);
    }
    assert(!munmap(data, page * 2));
}

// Each nonempty slice ends at its allocation boundary. In particular,
// a short key cannot be read as an unaligned word past the last byte.
static void keys(void *m) {
    Text zero = {NULL, 0};
    assert(!naxus_map_set_int(m, &zero, 0) && naxus_map_has(m, &empty));
    for (unsigned long n = 1; n <= 17; ++n) {
        char *data = calloc(n + 1, 1);
        assert(data);
        Text k = {data + 1, n};
        assert(!naxus_map_set_int(m, &k, n));
        memset(data, 'x', n + 1);
        free(data);
    }
    assert(naxus_map_size(m) == 18);
    char zeros[17] = {0};
    for (unsigned long n = 0; n <= 17; ++n) {
        Text k = {zeros, n};
        long long value = -1;
        assert(naxus_map_take_int(m, &k, &value) && value == (long long)n);
    }
    // Identical ends, length and bucket. Even a long collision chain is
    // checked by content, survives copy, and permits non-head removals.
    char bytes[] = "abcd:unchanged.middle.efgh";
    Text k = {bytes, sizeof bytes - 1};
    for (int i = 0; i < 65; ++i) {
        bytes[4] = (char)i;
        assert(!naxus_map_set_int(m, &k, i));
    }
    void *copy = naxus_map_clone(m, NULL);
    assert(copy && naxus_map_size(copy) == 65);
    bytes[4] = 88;
    assert(!naxus_map_has(copy, &k));
    for (int i = 0; i < 65; ++i) {
        bytes[4] = (char)((i * 31) % 65);
        long long value = -1;
        assert(naxus_map_take_int(m, &k, &value) && value == bytes[4]);
        assert(!naxus_map_has(m, &k));
        assert(naxus_map_get_int(copy, &k) == value);
    }
    naxus_map_free(copy);
    assert(!naxus_map_size(m));
}

// Exercise every allocation of a reindex and of a multi-bucket clone.
// Check all committed values after a rejected insertion. A successful
// clone must keep the bytes alive after destruction of the original.
static void growth_failure(void) {
    void *m = naxus_map_new();
    if (!m) return;
    char bytes[] = "long-key-0";
    Text k = {bytes, 10};
    int count = 0;
    for (; count < 10; ++count) {
        bytes[9] = '0' + count;
        if (naxus_map_set_string(m, &k, &k)) {
            assert(!naxus_map_has(m, &k));
            break;
        }
    }
    void *copy = count == 10 ? naxus_map_clone(m, NULL) : NULL;
    assert(naxus_map_size(m) == count);
    for (int i = 0; i < count; ++i) {
        bytes[9] = '0' + i;
        const Text *v = naxus_map_get_string(m, &k);
        assert(v && v->len == 10 && !memcmp(v->data, bytes, 10));
    }
    naxus_map_free(m);
    if (copy) {
        assert(naxus_map_size(copy) == count);
        for (int i = 0; i < count; ++i) {
            bytes[9] = '0' + i;
            const Text *v = naxus_map_get_string(copy, &k);
            assert(v && v->len == 10 && !memcmp(v->data, bytes, 10));
        }
        naxus_map_free(copy);
    }
}

static void grow(void *m) {
    char b[32];
    assert(!naxus_map_set_string(m, &key, &other));
    const Text *borrow = naxus_map_get_string(m, &key);
    assert(borrow && borrow->len == 1);
    for (int pass = 0; pass < 4; pass++) {
        for (int i = 0; i < 513; i++) {
            Text k = {b, snprintf(b, sizeof b, "item/%d", i)};
            long long value = -9;
            if (!pass) assert(!naxus_map_set_int(m, &k, i));
            if (pass == 1 && i % 2 == 0) assert(naxus_map_take_int(m, &k, &value) && value == i);
            if (pass == 2 && i % 2 == 0) assert(!naxus_map_set_int(m, &k, -i));
            if (pass == 3) assert(naxus_map_try_get_int(m, &k, &value) && value == (i % 2 ? i : -i));
        }
        assert(naxus_map_size(m) == 1 + (pass == 1 ? 256 : 513));
        assert(naxus_map_get_string(m, &key) == borrow && borrow->data[0] == 'z');
    }
    char *value = naxus_map_take_string(m, &key, NULL);
    assert(value && value[0] == 'z');
    free(value);
    assert(naxus_map_size(m) == 513);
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
    if (argc > 1 && !strcmp(argv[1], "growth-failure")) { growth_failure(); return 0; }
    if (argc > 1) { failure(); return 0; }
    void *m = naxus_map_new();
    values(m);
    boundary(m);
    keys(m);
    grow(m);
    naxus_map_free(m);
    NxRegion *arena = naxus_arena_new(262144);
    assert(arena);
    m = naxus_map_in(arena, NULL);
    values(m);
    boundary(m);
    keys(m);
    grow(m);
    naxus_map_free(m);
    naxus_region_close(arena);
    owners();
    naxus_map_free(NULL);
    puts("ok");
}
