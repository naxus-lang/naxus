// Test the private Native unit without linking any C string implementation.
#include "../../runtime/naxus_string.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>

extern void *text_open(void);
extern void text_close(void *);
extern NaxusString *text_create(void *, size_t);
extern NaxusString *text_duplicate(void *, const NaxusString *);
extern NaxusString *text_join(void *, const NaxusString *, const NaxusString *);
extern NaxusString *text_take(NaxusString **);
extern void text_release(void *, NaxusString *);
extern NaxusString *text_cut(const NaxusString *, int64_t, int64_t);
extern NaxusString *text_borrowed_cut(const NaxusString *, int64_t, int64_t);
typedef NaxusString *(*Cut)(const NaxusString *, int64_t, int64_t);

extern int64_t text_count(const NaxusString *, size_t *);
extern int64_t text_offset(void *, const NaxusString *, size_t *, int64_t);
extern int64_t text_index(void *, const NaxusString *, size_t *, int64_t);
extern int64_t text_point(void *, const NaxusString *, size_t *, int64_t);

static void positions(void) {
    size_t cursor[3] = {0}, empty[3] = {0};
    NaxusString zero = {NULL, 0};
    assert(text_count(NULL, empty) == 0 && !empty[0]);
    assert(text_count(&zero, empty) == 0 && empty[0] == 1);
    assert(text_offset(NULL, &zero, empty, 0) == 0);
    assert(text_index(NULL, &zero, empty, 1) == -1);
    assert(text_point(NULL, &zero, empty, 0) == -1);
    // Resume after ASCII blocks, including an unaligned view and a NUL.
    // The last scalar is either complete or truncated at the view boundary.
    char prefix[1 + 257 + 4];
    for (size_t n = 1; n <= 257; ++n) {
        memset(prefix + 1, 'a', n);
        prefix[1] = 0;
        memcpy(prefix + 1 + n, "𐐀", 4);
        for (size_t tail = 0; tail <= 4; ++tail) {
            NaxusString part = {prefix + 1, n + tail};
            int64_t count = (int64_t)n + (tail == 4 ? 1 : (int64_t)tail);
            size_t cache[3] = {0, 1, 1};
            assert(text_count(&part, NULL) == count);
            assert(text_count(&part, cache) == count);
            assert(text_count(&part, cache) == count);
            assert(cache[0] == (size_t)count + 1 && cache[1] == 1 && cache[2] == 1);
        }
    }
    // A word scan must resume after a valid scalar. The stray continuation
    // after the ASCII run and every byte of a truncated final scalar count.
    char resumed[1 + 4 + 257 + 1 + 3];
    memcpy(resumed + 1, "𐐀", 4);
    for (size_t n = 0; n <= 257; ++n) {
        memset(resumed + 5, 'x', n);
        memcpy(resumed + 5 + n, "\x80日", 4);
        for (size_t tail = 0; tail <= 3; ++tail) {
            NaxusString part = {resumed + 1, 5 + n + tail};
            int64_t count = 2 + (int64_t)n + (tail == 3 ? 1 : (int64_t)tail);
            size_t cache[3] = {0, 1, 4};
            assert(text_count(&part, NULL) == count);
            assert(text_count(&part, cache) == count);
            assert(text_count(&part, cache) == count);
            assert(cache[0] == (size_t)count + 1 && cache[1] == 1 && cache[2] == 4);
        }
    }
    const char data[] = "A\0日𐐀\xff�";
    NaxusString s = {data, sizeof data - 1};
    const int64_t offsets[] = {0, 1, 2, 5, 9, 10, 13};
    const int64_t points[] = {'A', 0, 0x65e5, 0x10400, 0xfffd, 0xfffd, -1};
    assert(text_count(&s, cursor) == 6 && cursor[0] == 7);
    assert(text_count(&s, cursor) == 6 && text_count(&s, NULL) == 6);
    for (int from = 0; from <= 6; ++from) {
        for (int to = 0; to <= 6; ++to) {
            assert(text_offset(NULL, &s, cursor, from) == offsets[from]);
            assert(text_index(NULL, &s, cursor, offsets[to]) == to);
            assert(cursor[0] == 7 && cursor[1] == to && cursor[2] == offsets[to]);
            assert(text_point(NULL, &s, cursor, from) == points[from]);
            assert(cursor[1] == from && cursor[2] == offsets[from]);
            assert(text_offset(NULL, &s, NULL, to) == offsets[to]);
            assert(text_index(NULL, &s, NULL, offsets[to]) == to);
            assert(text_point(NULL, &s, NULL, to) == points[to]);
        }
        const int64_t invalid[] = {-1, 3, 4, 6, 7, 8, 11, 12, 14, INT64_MAX};
        for (unsigned i = 0; i < sizeof invalid / sizeof *invalid; ++i)
            assert(text_index(NULL, &s, cursor, invalid[i]) == -1);
        assert(text_offset(NULL, &s, cursor, 7) == -1);
        assert(text_offset(NULL, &s, cursor, -1) == -1);
        assert(text_point(NULL, &s, cursor, INT64_MAX) == -1);
        assert(cursor[0] == 7 && cursor[1] == from && cursor[2] == offsets[from]);
    }

    char run[135];
    memset(run, 'x', sizeof run);
    memcpy(run, "𐐀", 4);
    NaxusString mixed = {run, sizeof run};
    size_t local[3] = {0};
    for (int back = 63; back <= 65; ++back) {
        assert(text_offset(NULL, &mixed, local, 132) == 135);
        assert(text_offset(NULL, &mixed, local, 132 - back) == 135 - back);
        assert(text_index(NULL, &mixed, local, 135) == 132);
        assert(text_index(NULL, &mixed, local, 135 - back) == 132 - back);
    }
}

static void check(NaxusString *s, const char *expected, size_t n) {
    assert(s && s->data == (const char *)(s + 1));
    assert(s->len == n && !memcmp(s->data, expected, n) && !s->data[n]);
}

static int scratch(void) {
    void *arena = text_open();
    if (!arena) return 1;
    int failed = 1;
    char data[] = "abc";
    NaxusString input = {data, 3};
    NaxusString *first = text_duplicate(arena, &input);
    NaxusString *again = text_duplicate(arena, &input);
    assert(first == again);
    data[1] = 'd';
    NaxusString *collision = text_duplicate(arena, &input);
    check(first, "abc", 3);
    check(collision, "adc", 3);
    text_release(arena, first);
    text_release(arena, again);
    text_release(arena, collision);

    NaxusString *pair = text_join(arena, &input, &input);
    assert(pair == collision);
    NaxusString *alias = text_duplicate(arena, pair);
    assert(pair == alias);
    text_release(arena, pair);
    check(alias, "adcadc", 6);
    text_release(arena, alias);
    assert(live == 1);

    // Slots 0..15 share their allocations. Overflow gets an independent
    // copy. Closing the context releases its pinned spellings in one go.
    NaxusString *large[17] = {0};
    for (int i = 0; i < 17; i++) {
        large[i] = text_create(arena, 262144);
        if (!large[i]) goto release;
        memset((void *)large[i]->data, i, large[i]->len);
        assert(text_offset(arena, large[i], NULL, 128) == 128);
        assert(text_index(arena, large[i], NULL, 129) == 129);
        NaxusString *other = text_duplicate(arena, large[i]);
        if (!other) goto release;
        assert((i < 16) == (large[i] == other));
        check(other, large[i]->data, 262144);
        text_release(arena, other);
    }
    failed = 0;
release:
    for (int i = 0; i < 17; i++) text_release(arena, large[i]);
    assert(live == 1);
    text_close(arena);
    assert(!live);
    return failed;
}

static int slices(Cut cut) {
    char data[] = "a\0日𐐀\xffz";
    NaxusString source = {data, sizeof data - 1};
    NaxusString *part = cut(&source, 1, 5);
    if (!part) return 1;
    memset(data, 0, sizeof data);
    check(part, "\0日𐐀�", 11);
    text_release(NULL, part);
    assert(!live);
    return 0;
}

static void capacities(void) {
    void *arena = text_open();
    assert(arena);
    const size_t overhead = sizeof(NaxusString) + sizeof(size_t);
    for (size_t cap = 32; cap <= 262144; cap *= 2) {
        const size_t n = cap - overhead - 1;
        NaxusString *last = text_create(arena, n);
        assert(last && last->len == n && !last->data[n]);
        memset((void *)last->data, 'x', n);
        NaxusString *next = text_create(arena, n + 1);
        assert(next && next != last && next->len == n + 1 && !next->data[n + 1]);
        memset((void *)next->data, 'y', n + 1);
        assert(last->data[n - 1] == 'x' && !last->data[n]);
        uintptr_t saved = (uintptr_t)last;
        text_release(arena, last);
        text_release(arena, next);
        NaxusString *reused = text_create(arena, n);
        assert((uintptr_t)reused == saved);
        text_release(arena, reused);
    }
    text_close(arena);
    assert(!live);
}

static void boundaries(Cut cut) {
    char data[8196];
    memset(data, 'a', sizeof data);
    memcpy(data + 4095, "𐐀", 4);
    NaxusString source = {data, sizeof data};
    assert(!cut(&source, -1, 1));
    assert(!cut(&source, 1, 0));
    assert(!cut(&source, 0, 8194));
    NaxusString *empty = cut(&source, 8193, 8193);
    check(empty, "", 0);
    text_release(NULL, empty);
    NaxusString *full = cut(&source, 0, 8193);
    check(full, data, sizeof data);
    text_release(NULL, full);
    NaxusString *ascii = cut(&source, 1, 4094);
    check(ascii, data + 1, 4093);
    text_release(NULL, ascii);
    // Exercise every possible first non-ASCII byte inside a wide load.
    // Check the complete range as well as both adjacent boundaries.
    for (size_t i = 0; i < 128; ++i) {
        char block[128];
        memset(block, 'x', sizeof block);
        block[i] = (char)0xff;
        NaxusString bytes = {block, sizeof block};
        char expanded[130];
        memset(expanded, 'x', sizeof expanded);
        memcpy(expanded + i, "�", 3);
        NaxusString *all = cut(&bytes, 0, sizeof block);
        check(all, expanded, sizeof expanded);
        text_release(NULL, all);
        NaxusString *before = cut(&bytes, 0, i);
        check(before, block, i);
        text_release(NULL, before);
        NaxusString *replacement = cut(&bytes, i, i + 1);
        check(replacement, "�", 3);
        text_release(NULL, replacement);
        NaxusString *after = cut(&bytes, i + 1, sizeof block);
        check(after, block + i + 1, sizeof block - i - 1);
        text_release(NULL, after);
    }
    // A four-byte scalar before the slice separates the starting byte
    // from the starting scalar. Check both sides of each word group,
    // then require expansion of a malformed byte at that boundary.
    char raw[72] = "𐐀";
    char expected[70];
    for (int n = 7; n <= 65; ++n) {
        memset(raw + 4, 'x', n);
        raw[4 + n] = (char)0xff;
        raw[5 + n] = 'z';
        NaxusString view = {raw, (size_t)n + 6};
        NaxusString *prefix = cut(&view, 1, 1 + n);
        check(prefix, raw + 4, n);
        text_release(NULL, prefix);
        memset(expected, 'x', n);
        memcpy(expected + n, "�z", 4);
        NaxusString *tail = cut(&view, 1, 3 + n);
        check(tail, expected, n + 4);
        text_release(NULL, tail);
        assert(!cut(&view, 1, 4 + n));
    }
    assert(!cut(&source, INT64_MIN, INT64_MAX));
    assert(!cut(&source, INT64_MAX, INT64_MAX));
    // The borrowed ABI must test for a missing data pointer before a
    // short byte load as well as before a complete word load.
    NaxusString missing = {NULL, 64};
    assert(!cut(&missing, 0, 1));
    assert(!cut(&missing, 0, 64));
    NaxusString blank = {NULL, 0};
    NaxusString *blank_copy = cut(&blank, 0, 0);
    check(blank_copy, "", 0);
    text_release(NULL, blank_copy);
    // The first replacement cannot start a bulk copy: a multibyte
    // scalar and a second replacement still follow. NUL is a byte.
    NaxusString mixed = {"xab\xff日\xff\0yz", 11};
    NaxusString *inside = cut(&mixed, 1, 9);
    check(inside, "ab�日�\0yz", 14);
    text_release(NULL, inside);
    // One byte remains inside the selected range, including a possible
    // NUL. The multibyte scalar after the end is outside that range.
    NaxusString tail_zero = {"a\xff\0日", 6};
    NaxusString *zero = cut(&tail_zero, 1, 3);
    check(zero, "�\0", 4);
    text_release(NULL, zero);
    // One remaining scalar need not fit in a single byte.
    NaxusString tail_pair = {"a\xff𐐀", 6};
    NaxusString *pair = cut(&tail_pair, 1, 3);
    check(pair, "�𐐀", 7);
    text_release(NULL, pair);
    NaxusString bad = {"x\xff\xfe" "日\0�\xc0z", 12};
    NaxusString *literal = cut(&bad, 5, 6);
    check(literal, "�", 3);
    text_release(NULL, literal);
    NaxusString *replaced = cut(&bad, 1, 8);
    check(replaced, "��日\0��z", 17);
    text_release(NULL, replaced);
    assert(!live);
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "positions")) { positions(); return 0; }
    if (argc == 2 && !strcmp(argv[1], "scratch")) return scratch();
    if (argc == 2 && !strcmp(argv[1], "slice")) return slices(text_cut);
    if (argc == 2 && !strcmp(argv[1], "borrowed")) return slices(text_borrowed_cut);
    if (argc == 2 && !strcmp(argv[1], "bounds")) {
        capacities();
        boundaries(text_cut);
        boundaries(text_borrowed_cut);
        return 0;
    }
    char borrowed[] = "A\0日𐐀\xff";
    NaxusString input = {borrowed, sizeof borrowed - 1};
    NaxusString huge = {"", SIZE_MAX};
    assert(!text_create(NULL, SIZE_MAX) && !text_duplicate(NULL, &huge));
    assert(!text_join(NULL, &huge, &input) && !text_duplicate(NULL, NULL));
    NaxusString *source = NULL, *copy = NULL, *joined = NULL, *moved = NULL, *empty = NULL;
    int failed = 1;
    source = text_duplicate(NULL, &input);
    if (!source) goto release;
    memset(borrowed, 'x', sizeof borrowed);
    check(source, "A\0日𐐀\xff", sizeof borrowed - 1);
    copy = text_duplicate(NULL, source);
    if (!copy) goto release;
    assert(copy != source);
    joined = text_join(NULL, source, copy);
    if (!joined) goto release;
    text_release(NULL, source);
    source = NULL;
    moved = text_take(&copy);
    assert(!copy && !text_take(&copy));
    check(moved, "A\0日𐐀\xff", sizeof borrowed - 1);
    check(joined, "A\0日𐐀\xff" "A\0日𐐀\xff", 2 * (sizeof borrowed - 1));
    empty = text_join(NULL, NULL, NULL);
    if (!empty) goto release;
    check(empty, "", 0);
    failed = 0;
release:
    text_release(NULL, source);
    text_release(NULL, copy);
    text_release(NULL, moved);
    text_release(NULL, joined);
    text_release(NULL, empty);
    assert(!live);
    return failed;
}
