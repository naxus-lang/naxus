// Test inputs only. The implementation is called through the generated IR.
#include "../../runtime/naxus_string.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>

extern int64_t prefix_probe(const NaxusString *, const NaxusString *);
extern long long naxus_string_index_of(const NaxusString *, const NaxusString *);
#define VIEW(s) (&(NaxusString){(s), sizeof(s) - 1})

// Compare against another public operation on short views. Include each
// possible byte on both sides, and truncate every width of a shared scalar.
static void check_bytes(void) {
    char a[] = "A\xf0\x90\x90\x80", b[] = "A\xf0\x90\x90\x80";
    for (size_t n = 1; n < sizeof a; ++n) {
        NaxusString text = {a, sizeof a - 1}, key = {b, n};
        for (int x = 0; x < 256; ++x) {
            a[n - 1] = (char)x;
            for (int y = 0; y < 256; ++y) {
                b[n - 1] = (char)y;
                assert(prefix_probe(&text, &key) == (naxus_string_index_of(&text, &key) == 0));
            }
        }
        a[n - 1] = b[n - 1] = "A\xf0\x90\x90\x80"[n - 1];
    }
}

// A malformed byte can match three bytes on the other side. Exercise
// both offset directions and every limit on the second byte of a scalar.
static void check_boundaries(void) {
    char a[] = "\xffz\xf0\x90\x80\x80X";
    char b[] = "�z\xf0\x90\x80\x80X";
    NaxusString text = {a, sizeof a - 1}, key = {b, sizeof b - 1};
    for (int x = 128; x < 256; ++x) {
        a[2] = b[4] = (char)x;
        for (int y = 0; y < 256; ++y) {
            a[3] = b[5] = (char)y;
            // The other two bytes are continuations. A truncated key
            // can end here only if neither lead decodes a longer scalar.
            for (size_t n = 1; n <= 4; ++n) {
                NaxusString left = {a, 2 + n}, right = {b, 4 + n};
                assert(prefix_probe(&text, &right) == (naxus_string_index_of(&text, &right) == 0));
                assert(prefix_probe(&key, &left) == (naxus_string_index_of(&key, &left) == 0));
            }
        }
    }
}

__attribute__((constructor)) static void check_prefix(void) {
    int before = live;
    check_bytes();
    check_boundaries();
    assert(!prefix_probe(NULL, VIEW("")));
    assert(!prefix_probe(VIEW("x"), NULL));
    assert(prefix_probe(VIEW("A\0B"), VIEW("A\0")));
    assert(!prefix_probe(VIEW("A\0B"), VIEW("A\0C")));
    assert(prefix_probe(VIEW("A\x80\xc0\xaf日\xed\xa0\x80\xf0\x90"), VIEW("A���日�����")));
    assert(prefix_probe(VIEW("A���日�����"), VIEW("A\x80\xc0\xaf日\xed\xa0\x80\xf0\x90")));
    assert(prefix_probe(VIEW("\xff"), VIEW("\x80")));
    assert(!prefix_probe(VIEW("日"), VIEW("\xe6\x97")));
    assert(!prefix_probe(VIEW("\xf0\x90"), VIEW("�日")));
    assert(prefix_probe(VIEW("\xf0\x90"), VIEW("��")));
    assert(prefix_probe(VIEW("��a"), VIEW("\xef\xbf" "a")));
    assert(prefix_probe(VIEW("\xef\xbf" "a"), VIEW("��a")));
    assert(prefix_probe(VIEW("�"), VIEW("\xef")));
    assert(prefix_probe(VIEW("X\x80"), VIEW("X")));
    char a[65537], b[65536];
    memset(a, 'x', sizeof a);
    memset(b, 'x', sizeof b);
    NaxusString text = {a + 1, sizeof b}, key = {b, sizeof b};
    assert(prefix_probe(&text, &key));
    b[sizeof b - 1] = 'y';
    assert(!prefix_probe(&text, &key));
    // Crossing an ASCII run must leave the two cursors independent.
    memcpy(a + sizeof a - 3, "\xffzy", 3);
    memcpy(b + sizeof b - 3, "�", 3);
    assert(prefix_probe(&text, &key));
    assert(live == before);
}
