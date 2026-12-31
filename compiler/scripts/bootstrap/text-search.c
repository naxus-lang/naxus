// Use the same borrowed inputs as text-readers.c with the installed SDK objects.
#include "../../runtime/naxus_string.h"
#include <assert.h>

typedef const NaxusString *View;
extern long long reference_length(View, size_t *);
extern long long naxus_string_length(View, size_t *);
extern double reference_equal(View, View);
extern double naxus_string_eq(View, View);
extern long long reference_index_of(View, View);
extern long long naxus_string_index_of(View, View);
extern long long reference_ends_with(View, View);
extern long long naxus_string_ends_with(View, View);

int verify_views(View text, View key) {
    size_t ref[3] = {0, 1, 1}, saved[3] = {0, 1, 1};
    long long expected = reference_length(text, ref);
    if (naxus_string_length(text, NULL) != expected) return 4;
    if (naxus_string_length(text, saved) != expected || saved[0] != ref[0]) return 5;
    if (naxus_string_length(text, saved) != expected || saved[1] != 1 || saved[2] != 1) return 6;
    if (reference_ends_with(text, key) != naxus_string_ends_with(text, key)) return 1;
    if (reference_index_of(text, key) != naxus_string_index_of(text, key)) return 2;
    if (reference_equal(text, key) != naxus_string_eq(text, key)) return 3;
    return 0;
}

static void check_equal(View left, View right, double expected) {
    assert(reference_equal(left, right) == expected);
    assert(naxus_string_eq(left, right) == expected);
    assert(naxus_string_eq(right, left) == expected);
}

int main(void) {
    const NaxusString empty = {NULL, 0};
    const NaxusString missing = {NULL, 1};
    check_equal(NULL, NULL, 0);
    check_equal(NULL, &empty, 0);
    check_equal(&empty, &(NaxusString){"", 0}, 1);
    check_equal(&missing, &missing, 0);
    check_equal(&missing, &(NaxusString){"a", 1}, 0);
    check_equal(&(NaxusString){"a\0b", 3}, &(NaxusString){"a\0c", 3}, 0);
    check_equal(&(NaxusString){"\xff", 1}, &(NaxusString){"�", 3}, 0);
    // Every byte matters, even within an unaligned, unterminated range.
    char a[66] = {0}, b[68] = {0};
    NaxusString left = {a + 1, 65}, right = {b + 3, 65};
    for (size_t len = 1; len <= 65; ++len) {
        left.len = right.len = len;
        check_equal(&left, &right, 1);
        for (size_t offset = 0; offset < len; ++offset) {
            b[3 + offset] = 1;
            check_equal(&left, &right, 0);
            b[3 + offset] = 0;
        }
    }
    assert(!naxus_string_ends_with(NULL, &empty));
    assert(!naxus_string_ends_with(&empty, NULL));
    assert(!naxus_string_ends_with(NULL, NULL));
    assert(naxus_string_ends_with(&empty, &empty) == 1);
    assert(naxus_string_index_of(NULL, &empty) == -1);
    assert(naxus_string_index_of(&empty, NULL) == -1);
    assert(naxus_string_index_of(NULL, NULL) == -1);
    assert(naxus_string_index_of(&empty, &empty) == 0);
    return 0;
}
