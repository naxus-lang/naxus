// Force each resize to move, including a failed grow after earlier moves.
// Each input below has one flat collection and only one resizable buffer.
#include <assert.h>
#include <stdlib.h>
#include <string.h>
static unsigned calls, fail;
static size_t previous;
static void *move_array(void *old, size_t size) {
    if (++calls == fail) return NULL;
    void *next = malloc(size);
    assert(next);
    if (old) {
        assert(previous && previous < size);
        memcpy(next, old, previous);
        free(old);
    }
    previous = size;
    return next;
}
#define realloc move_array
#include "../runtime/naxus_json.c"

static void check(const char *input, unsigned resizes) {
    for (fail = 1; fail <= resizes + 1; ++fail) {
        previous = calls = 0;
        NaxusJsonValue *v = naxus_json_parse_value(input);
        assert((v != NULL) == (fail == resizes + 1));
        assert(calls == (v ? resizes : fail));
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
    }
}

int main(void) {
    check("{\"a\":true,\"b\":false}", 1);
    check("{\"a\":true,\"long-key\":9007199254740993,\"d\":2,\"e\":3,\"f\":4,\"g\":5,"
          "\"h\":6,\"i\":7,\"b\":false}", 4);
    check("[\"1234567\",\"12345678\",9007199254740993,-1e+2,\"a\\nb\"]", 4);
}
