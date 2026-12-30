// Test the public ownership contract independently of the storage strategy.
#include "../../runtime/naxus_string.h"
#include <assert.h>
#include <string.h>

extern NaxusString *naxus_string_dup(const NaxusString *);
extern NaxusString *naxus_string_char_at(const NaxusString *, long long, size_t *);
extern NaxusString *naxus_string_substring(const NaxusString *, long long, long long, size_t *);
extern NaxusString *naxus_string_concat(const NaxusString *, const NaxusString *);
extern void naxus_string_free(NaxusString *);
#ifdef __APPLE__
extern void nx_text_scratch_open(void);
extern void nx_text_scratch_close(void);
#endif

static void bytes(const NaxusString *s, const char *expected, size_t n) {
    assert(s && s->len == n && !memcmp(s->data, expected, n));
    assert(s->data[n] == 0);
}

static void expire(void) {
    char data[] = "a\0日𐐀\xffz";
    NaxusString view = {data, sizeof(data) - 1};
    NaxusString *first = naxus_string_dup(&view);
    NaxusString *second = naxus_string_dup(first);
    NaxusString *part = naxus_string_substring(&view, 1, 5, NULL);
    NaxusString *scalar = naxus_string_char_at(&view, 3, NULL);
    // Same length and edge bytes, distinct content in the small-string cache.
    data[1] = '!';
    NaxusString *other = naxus_string_dup(&view);
    memset(data, 'x', sizeof(data));
    naxus_string_free(first);
    bytes(second, "a\0日𐐀\xffz", 11);
    bytes(other, "a!日𐐀\xffz", 11);
    naxus_string_free(other);
    naxus_string_free(second);
    bytes(part, "\0日𐐀�", 11);
    bytes(scalar, "𐐀", 4);
    NaxusString *joined = naxus_string_concat(part, scalar);
    naxus_string_free(part);
    naxus_string_free(scalar);
    bytes(joined, "\0日𐐀�𐐀", 15);
    naxus_string_free(joined);
}

static void retain(size_t n) {
    char *source = malloc(n + 1);
    assert(source);
    memset(source, 'x', n);
    NaxusString view = {source, n};
    NaxusString *owner = naxus_string_dup(&view);
    NaxusString *copy = naxus_string_dup(owner);
    free(source);
    naxus_string_free(owner);
    NaxusString *empty = naxus_string_substring(copy, 0, 0, NULL);
    bytes(empty, "", 0);
    naxus_string_free(empty);
    assert(copy && copy->len == n && copy->data[n] == 0);
    for (size_t i = 0; i < n; ++i) assert(copy->data[i] == 'x');
    naxus_string_free(copy);
}

static void exercise(void) {
    expire();
    retain(0);
    retain(31);
    retain(32);
    retain(262143);
    retain(262144);
}

int main(void) {
    if (getenv("NX_FAIL_AT")) {
        char data[] = "\xff";
        const NaxusString input = {data, sizeof(data) - 1};
        assert(!naxus_string_substring(&input, 0, 1, NULL));
        assert(!live && data[0] == (char)0xff);
        return 0;
    }
    exercise();
    assert(!live);
#ifdef __APPLE__
    nx_text_scratch_open();
    exercise();
    exercise();
    nx_text_scratch_close();
    assert(!live);
#endif
    return 0;
}
