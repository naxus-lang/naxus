// Fail every allocation, including the root with its initial slots and the
// first move out of it. Force all subsequent reallocations to move as well.
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
static unsigned calls, fail, live, moves;
typedef union {
    max_align_t alignment;
    size_t bytes;
} Allocation;

static void release(void *ptr) {
    if (!ptr) return;
    assert(live);
    --live;
    free((Allocation *)ptr - 1);
}

static void *move_array(void *old, size_t size) {
    if (++calls == fail) return NULL;
    assert(size <= SIZE_MAX - sizeof(Allocation));
    Allocation *next = malloc(sizeof(*next) + size);
    assert(next);
    ++live;
    next->bytes = size;
    if (old) {
        size_t previous = ((Allocation *)old - 1)->bytes;
        assert(previous && previous < size);
        memcpy(next + 1, old, previous);
        release(old);
        ++moves;
    }
    return next + 1;
}
#define malloc(n) move_array(NULL, n)
#define realloc move_array
#define free release
#include "../runtime/naxus_json.c"

static void check(const char *input, unsigned buffers, unsigned tokens) {
    const unsigned count = buffers + tokens;
    for (fail = 1; fail <= count + 1; ++fail) {
        moves = calls = 0;
        NaxusJsonValue *v = naxus_json_parse_value(input);
        assert((v != NULL) == (fail == count + 1));
        assert(calls == (v ? count : fail));
        // The first external buffer uses malloc. Later grows use realloc.
        if (v) assert(moves == (buffers > 1 ? buffers - 2 : 0));
        if (v && *input == '[') {
            assert(!strcmp(naxus_json_value_as_cstr(naxus_json_array_at(v, 0)), "1234567"));
            assert(!strcmp(naxus_json_value_as_cstr(naxus_json_array_at(v, 1)), "12345678"));
            assert(!strcmp(naxus_json_number_token(naxus_json_array_at(v, 2)), "9007199254740993"));
            assert(!strcmp(naxus_json_number_token(naxus_json_array_at(v, 3)), "-1e+2"));
            assert(!strcmp(naxus_json_value_as_cstr(naxus_json_array_at(v, 4)), "a\nb"));
        } else if (v) {
            assert(object_get(v, "a")->as.boolean);
            assert(!object_get(v, "b")->as.boolean);
        }
        naxus_json_free(v);
        assert(live == 0);
    }
}

int main(void) {
    check("{\"a\":true,\"b\":false}", 1, 0);
    check("{\"a\":true,\"long-key\":9007199254740993,\"d\":2,\"e\":3,\"f\":4,\"g\":5,"
          "\"h\":6,\"i\":7,\"b\":false}", 4, 2);
    check("[\"1234567\",\"12345678\",9007199254740993,-1e+2,\"a\\nb\"]", 4, 3);
}
