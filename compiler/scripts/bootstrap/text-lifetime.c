// Test the public ownership contract independently of the storage strategy.
#include "../../runtime/naxus_string.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>

extern NaxusString *naxus_string_dup(const NaxusString *);
extern double naxus_string_eq(const NaxusString *, const NaxusString *);
extern long long naxus_string_bytes(const NaxusString *);
extern NaxusString *naxus_string_char_at(const NaxusString *, long long, size_t *);
extern NaxusString *naxus_string_substring(const NaxusString *, long long, long long, size_t *);
extern NaxusString *naxus_string_concat(const NaxusString *, const NaxusString *);
extern void naxus_string_free(NaxusString *);
#ifdef NX_SPLIT_TEXT
extern long long naxus_string_length(const NaxusString *, size_t *);
extern long long naxus_string_scalar_index(const NaxusString *, long long, size_t *);
extern long long naxus_string_code_point_at(const NaxusString *, long long, size_t *);
extern int64_t text_count(const NaxusString *, size_t *);
extern int64_t text_offset(void *, const NaxusString *, size_t *, int64_t);
extern int64_t text_index(void *, const NaxusString *, size_t *, int64_t);
extern int64_t text_point(void *, const NaxusString *, size_t *, int64_t);
#endif
extern long long naxus_string_byte_offset(const NaxusString *, long long, size_t *);
#ifdef __APPLE__
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>
extern void nx_text_scratch_open(void);
extern void nx_text_scratch_close(void);
#endif

#ifdef NX_SPLIT_TEXT
#ifdef __APPLE__
static void check_step(const NaxusString *view, int64_t k, size_t *old, size_t *current) {
    int64_t offset = naxus_string_byte_offset(view, k, old);
    assert(text_offset(NULL, view, current, k) == offset);
    assert(!memcmp(old, current, 3 * sizeof *old));
    assert(text_offset(NULL, view, NULL, k) == offset);
    int64_t index = naxus_string_scalar_index(view, k, old);
    assert(text_index(NULL, view, current, k) == index);
    assert(!memcmp(old, current, 3 * sizeof *old));
    assert(text_index(NULL, view, NULL, k) == index);
    int64_t point = naxus_string_code_point_at(view, k, old);
    assert(text_point(NULL, view, current, k) == point);
    assert(!memcmp(old, current, 3 * sizeof *old));
    assert(text_point(NULL, view, NULL, k) == point);
}

// Check reads at both page edges, with and without a cursor. Alternate
// between the ends so a failed seek is followed by a jump or a rewind.
static void check_edges(const char *data, size_t len) {
    NaxusString view = {data, len};
    size_t old[3] = {0}, current[3] = {0};
    assert(naxus_string_length(&view, old) == text_count(&view, current));
    assert(!memcmp(old, current, sizeof old));
    const int64_t edges[] = {INT64_MIN, -1, 0, 7, 8, 15, 16, 31, 32, 63, 64, 65,
                             127, 128, 129, (int64_t)len, (int64_t)len + 1, INT64_MAX};
    for (size_t i = 0; i < sizeof edges / sizeof *edges; ++i)
        check_step(&view, edges[i], old, current);
    for (size_t i = 0; i <= len; ++i) {
        size_t k = i % 2 ? len - i / 2 : i / 2;
        check_step(&view, (int64_t)k, old, current);
    }
}

static void guarded_cursors(void) {
    long page = sysconf(_SC_PAGESIZE);
    assert(page >= 257);
    char *base = mmap(NULL, 3 * page, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(base != MAP_FAILED);
    char *buf = base + page;
    assert(!mprotect(buf, page, PROT_READ | PROT_WRITE));
    // NUL, valid scalars, overlong encodings, surrogate and out-of-range
    // encodings, and a literal U+FFFD. The page edge can truncate any one.
    const char sample[] = "A\0𐐀日\xff\xc0\x80\xe0\x80\x80\xed\xa0\x80\xf4\x90\x80\x80�";
    for (long i = 0; i < page; ++i) buf[i] = sample[i % (sizeof sample - 1)];
    for (size_t n = 0; n <= 257; ++n) {
        check_edges(buf, n);
        check_edges(buf + page - n, n);
    }
    memset(buf, 'A', page);
    for (size_t n = 1; n <= 257; ++n) {
        char *end = buf + page - n;
        size_t head = n < sizeof sample - 1 ? n : sizeof sample - 1;
        memcpy(end, sample, head);
        check_edges(end, n);
        memset(end, 'A', head);
    }
    assert(!munmap(base, 3 * page));
}
#endif

// Compare both the return value and the state left for the next operation.
// Vary each byte of one scalar, including malformed leads and continuations.
static void cursor_parity(void) {
    for (int at = 0; at < 4; ++at) {
        for (int byte = 0; byte < 256; ++byte) {
            char data[] = "A\0𐐀\xff�日";
            data[2 + at] = (char)byte;
            NaxusString s = {data, sizeof data - 1};
            size_t old[3] = {0}, current[3] = {0};
            assert(naxus_string_length(&s, old) == text_count(&s, current));
            assert(!memcmp(old, current, sizeof old));
            for (int64_t i = -1; i <= (int64_t)s.len + 1; ++i) {
                int64_t reverse = (int64_t)s.len - i;
                assert(naxus_string_byte_offset(&s, i, old) == text_offset(NULL, &s, current, i));
                assert(!memcmp(old, current, sizeof old));
                assert(naxus_string_scalar_index(&s, reverse, old) == text_index(NULL, &s, current, reverse));
                assert(!memcmp(old, current, sizeof old));
                assert(naxus_string_code_point_at(&s, i, old) == text_point(NULL, &s, current, i));
                assert(!memcmp(old, current, sizeof old));
            }
        }
    }
}
#endif

static void bytes(const NaxusString *s, const char *expected, size_t n) {
    assert(s && s->len == n && !memcmp(s->data, expected, n));
    assert(s->data[n] == 0);
}

static void saved_slice(void) {
    char input[] = "𐐀0123456789abcdef日\xff";
    NaxusString view = {input, sizeof(input) - 1};
    size_t cursor[3] = {0};
    NaxusString *range = naxus_string_substring(&view, 1, 18, cursor);
    bytes(range, "0123456789abcdef日", 19);
    assert(cursor[1] == 18 && cursor[2] == 23);
    naxus_string_free(range);
    assert(!naxus_string_substring(&view, 17, 20, cursor));
    assert(cursor[1] == 17 && cursor[2] == 20);
    NaxusString *last = naxus_string_char_at(&view, 18, cursor);
    bytes(last, "�", 3);
    assert(cursor[1] == 18 && cursor[2] == 23);
    naxus_string_free(last);
    NaxusString *end = naxus_string_substring(&view, 19, 19, cursor);
    bytes(end, "", 0);
    naxus_string_free(end);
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

static void counted_bytes(void) {
    // No spare terminator. A trailing NUL counts as one scalar and
    // becomes an interior byte when a second view is appended.
    char raw[] = {'A', 'A', 0};
    char right[] = {'B', 0, 'C'};
    NaxusString left = {raw, sizeof raw}, tail = {right, sizeof right};
    NaxusString prefix = {"AA", 2};
    NaxusString *copy = naxus_string_dup(&left);
    NaxusString *whole = naxus_string_concat(&left, &tail);
    memset(raw, 'x', sizeof raw);
    memset(right, 'y', sizeof right);
    bytes(copy, "AA\0", 3);
    assert(naxus_string_eq(copy, &prefix) == 0);
    bytes(whole, "AA\0B\0C", 6);
    NaxusString *zero = naxus_string_char_at(copy, 2, NULL);
    NaxusString *slice = naxus_string_substring(whole, 2, 6, NULL);
    naxus_string_free(copy);
    naxus_string_free(whole);
    bytes(zero, "\0", 1);
    bytes(slice, "\0B\0C", 4);
    naxus_string_free(zero);
    naxus_string_free(slice);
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
    NaxusString empty = { NULL, 0 }, blank = { "", 0 }, missing = { NULL, 1 };
    NaxusString a = { "a\0\xff", 3 }, b = { "a\0\x80", 3 }, copy = { "a\0\xff!", 3 };
    assert(naxus_string_bytes(NULL) == 0 && naxus_string_bytes(&empty) == 0);
    assert(naxus_string_bytes(&a) == 3 && naxus_string_bytes(&missing) == 1);
    assert(naxus_string_eq(NULL, NULL) == 0 && naxus_string_eq(NULL, &empty) == 0);
    assert(naxus_string_eq(&empty, NULL) == 0 && naxus_string_eq(&empty, &blank) == 1);
    assert(naxus_string_eq(&missing, &missing) == 0 && naxus_string_eq(&a, &empty) == 0);
    assert(naxus_string_eq(&a, &b) == 0 && naxus_string_eq(&a, &copy) == 1);
    expire();
    counted_bytes();
    retain(0);
    retain(31);
    retain(32);
    retain(262143);
    retain(262144);
}

#ifdef __APPLE__
static void *borrow_on_worker(void *ptr) {
    // This thread owns a separate arena. It may copy a foreign view but
    // must never share its counter or close its caller's context.
    nx_text_scratch_open();
    const NaxusString *view = ptr;
    NaxusString *copy = naxus_string_dup(view);
    assert(copy != view);
    bytes(copy, view->data, view->len);
    naxus_string_free(copy);
    nx_text_scratch_close();
    return NULL;
}

// Keep a short borrowed view unaligned and change one byte at a time.
// Interior mutations collide in the spelling cache but must never alias.
static void short_views(void) {
    char raw[32];
    char *data = raw + 1;
    for (size_t len = 0; len <= 31; ++len) {
        memset(data, 'a', len);
        NaxusString view = {data, len};
        NaxusString *original = naxus_string_dup(&view);
        bytes(original, data, len);
        for (size_t i = 0; i < len; ++i) {
            data[i] = 0;
            NaxusString *different = naxus_string_dup(&view);
            bytes(different, data, len);
            assert(original->data[i] == 'a');
            naxus_string_free(different);
            data[i] = 'a';
        }
        naxus_string_free(original);
    }
}

static void cached_prefix(void) {
    char input[256];
    memset(input, 'a', sizeof input);
    NaxusString view = {input, sizeof input};
    NaxusString *ascii = naxus_string_dup(&view);
    assert(ascii && naxus_string_byte_offset(ascii, 128, NULL) == 128);
    pthread_t thread;
    assert(!pthread_create(&thread, NULL, borrow_on_worker, ascii));
    assert(!pthread_join(thread, NULL));
    bytes(ascii, input, sizeof input);
    uintptr_t address = (uintptr_t)ascii;
    naxus_string_free(ascii);
    memcpy(input + 7, "𐐀", 4);
    NaxusString *mixed = naxus_string_dup(&view);
    assert(mixed && (uintptr_t)mixed == address);
    assert(naxus_string_byte_offset(mixed, 128, NULL) == 131);
    naxus_string_free(mixed);
}
#endif

int main(void) {
    if (getenv("NX_FAIL_AT")) {
        char data[] = "\xff";
        const NaxusString input = {data, sizeof(data) - 1};
        assert(!naxus_string_substring(&input, 0, 1, NULL));
        assert(!live && data[0] == (char)0xff);
        return 0;
    }
#ifdef NX_SPLIT_TEXT
    saved_slice();
    cursor_parity();
#ifdef __APPLE__
    guarded_cursors();
#endif
#endif
    exercise();
    assert(!live);
#ifdef __APPLE__
    nx_text_scratch_open();
    cached_prefix();
    short_views();
    exercise();
    exercise();
    nx_text_scratch_close();
    assert(!live);
#endif
    return 0;
}
