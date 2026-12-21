// Exercise the compiler's opt-in string storage with the real runtime.
#include <assert.h>
#include <pthread.h>
#include "../../runtime/naxus_rt.c"

static void *ordinary_worker(void *unused) {
    (void)unused;
    NaxusString *s = naxus_string_from_cstr("worker");
    NaxusString *copy = naxus_string_dup(s);
    assert(s && copy && s != copy && !shared_text(s));
    naxus_string_free(s);
    naxus_string_free(copy);
    return NULL;
}

int main(void) {
    const NaxusString literal = {"abc", 3};
    NaxusString *prior = naxus_string_dup(&literal);
    assert(prior && !shared_text(prior));
    nx_text_scratch_open();
    nx_text_scratch_open();
    NaxusString *a = naxus_string_dup(prior);
    naxus_string_free(prior);
    assert(a && shared_text(a) && a != &literal);
    NaxusString *b = naxus_string_dup(a);
    assert(b == a);
    naxus_string_free(a);
    NaxusString *other = naxus_string_from_cstr("xyz");
    assert(other != b && !strcmp(b->data, "abc"));
    naxus_string_free(b);
    NaxusString *again = naxus_string_dup(&literal);
    assert(again == a && !strcmp(again->data, "abc"));
    naxus_string_free(again);
    naxus_string_free(other);

    // Borrowed views can change or disappear between two calls. A hash
    // collision never aliases distinct bytes, including embedded zeros.
    char chars[] = "aXa";
    NaxusString view = {chars, 3};
    NaxusString *x = naxus_string_dup(&view);
    chars[1] = 0;
    NaxusString *y = naxus_string_dup(&view);
    assert(x != y && !memcmp(x->data, "aXa", 3) && !memcmp(y->data, chars, 3));
    naxus_string_free(x);
    naxus_string_free(y);

    // Reuse the very same arena block for a non-ASCII string. A stale
    // ASCII prefix would return the wrong byte offset or omit a character.
    char text[200];
    memset(text, 'x', sizeof(text));
    NaxusString *ascii = copy_string(text, sizeof(text));
    assert(naxus_string_byte_offset(ascii, 160, NULL) == 160);
    naxus_string_free(ascii);
    memcpy(text + 128, "語", 3);
    NaxusString *unicode = copy_string(text, sizeof(text));
    assert(unicode == ascii);
    assert(naxus_string_byte_offset(unicode, 160, NULL) == 162);
    assert(naxus_string_scalar_index(unicode, 129, NULL) == -1);
    size_t cursor[3] = {0};
    NaxusString *part = naxus_string_substring(unicode, 100, 160, cursor);
    assert(part && part->len == 62 && !memcmp(part->data, text + 100, 62));
    assert(cursor[1] == 160 && cursor[2] == 162);
    assert(!naxus_string_substring(unicode, 160, 199, cursor));
    naxus_string_free(part);
    naxus_string_free(unicode);

    pthread_t thread;
    assert(!pthread_create(&thread, NULL, ordinary_worker, NULL));
    assert(!pthread_join(thread, NULL));
    for (size_t size = 1; size <= NX_TEXT_LIMIT; size *= 2) {
        for (size_t i = 0; i < 3; i++) {
            size_t n = size + i - 1;
            NaxusString *s = allocate_string(n);
            assert(s && s->len == n && !s->data[n]);
            memset(s + 1, 'x', n);
            naxus_string_free(s);
        }
    }
    assert(!allocate_string(SIZE_MAX));
    // Keep enough live values to exhaust the scratch area and force fallback.
    NaxusString *items[NX_TEXT_CAPACITY / NX_TEXT_LIMIT + 1];
    size_t count = sizeof(items) / sizeof(items[0]);
    for (size_t i = 0; i < count; i++) {
        items[i] = allocate_string(NX_TEXT_LIMIT / 2);
        assert(items[i]);
    }
    assert(!shared_text(items[count - 1]));
    for (size_t i = 0; i < count; i++) naxus_string_free(items[i]);
    NaxusString *modules[NX_TEXT_LARGE + 1];
    for (size_t i = 0; i <= NX_TEXT_LARGE; i++) {
        modules[i] = allocate_string(NX_TEXT_LIMIT);
        assert(modules[i]);
        memset(modules[i] + 1, 'a', NX_TEXT_LIMIT);
        NaxusString *alias = naxus_string_dup(modules[i]);
        assert(alias && (alias == modules[i]) == (i < NX_TEXT_LARGE));
        naxus_string_free(modules[i]);
        assert(alias->data[0] == 'a' && alias->data[NX_TEXT_LIMIT - 1] == 'a');
        modules[i] = alias;
    }
    for (size_t i = 0; i <= NX_TEXT_LARGE; i++) naxus_string_free(modules[i]);
    for (size_t i = 0; i < NX_TEXT_LARGE; i++) assert(!scratch->large[i].value);
    nx_text_scratch_close();
    ordinary_worker(NULL);
}
