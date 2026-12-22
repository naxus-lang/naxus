// Force both possible partial failures, including realloc moving the key array.
#include <assert.h>
#include <stdlib.h>
#include <string.h>
static unsigned calls, fail;
static void *move_array(void *old, size_t size) {
    if (++calls == fail) return NULL;
    void *next = malloc(size);
    assert(next);
    if (old) {
        memcpy(next, old, size - sizeof(void *));
        free(old);
    }
    return next;
}
#define realloc move_array
#include "../runtime/naxus_json.c"
int main(void) {
    for (fail = 1; fail <= 5; ++fail) {
        calls = 0;
        NaxusJsonValue *v = naxus_json_parse_value("{\"a\":true,\"b\":false}");
        assert((v != NULL) == (fail == 5));
        naxus_json_free(v);
    }
}
