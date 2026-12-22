// Exercise byte sequences that cannot appear in a UTF-8 source file.
#include <assert.h>
#include "../runtime/naxus_rt.c"

#define TEXT(s) ((NaxusString){s, sizeof(s) - 1})

int main(void) {
    // Unaligned ASCII runs, a scalar spanning several bytes, and token
    // lookahead. Compare both directions against independent byte offsets.
    unsigned char storage[160];
    memset(storage, 'x', sizeof storage);
    memcpy(storage + 66, "\xf0\x90\x90\x80", 4);
    NaxusString run = {(const char *)storage + 1, sizeof storage - 1};
    size_t seek[3] = {0};
    assert(naxus_valid_utf8(run.data, run.len));
    assert(naxus_string_length(&run, seek) == 156);
    for (int i = 156; i >= 0; --i) {
        int byte = i > 65 ? i + 3 : i;
        assert(naxus_string_byte_offset(&run, i, seek) == byte);
        assert(naxus_string_scalar_index(&run, byte, seek) == i);
    }
    assert(naxus_string_byte_offset(&run, 130, seek) == 133);
    assert(naxus_string_scalar_index(&run, 67, seek) == -1);
    assert(seek[1] == 130 && seek[2] == 133);
    assert(naxus_string_byte_offset(&run, 65, seek) == 65);
    assert(naxus_string_byte_offset(&run, 157, seek) == -1);
    storage[159] = 0xff;
    assert(!naxus_valid_utf8(run.data, run.len));
    assert(naxus_string_code_point_at(&run, 155, NULL) == 0xfffd);

    NaxusString mixed = TEXT("A\0é日𐐀");
    size_t cursor[3] = {0};
    long long offsets[] = {0, 1, 2, 4, 7, 11};
    long long scalars[] = {65, 0, 233, 26085, 66560, -1};
    assert(naxus_string_length(&mixed, cursor) == 5);
    for (int round = 0; round < 2; round++) {
        for (int i = 0; i <= 5; i++) {
            int k = round ? 5 - i : i;
            assert(naxus_string_byte_offset(&mixed, k, cursor) == offsets[k]);
            assert(naxus_string_scalar_index(&mixed, offsets[k], cursor) == k);
            assert(naxus_string_code_point_at(&mixed, k, cursor) == scalars[k]);
        }
    }
    for (int i = 0; i <= 11; i++) {
        long long k = naxus_string_scalar_index(&mixed, i, cursor);
        if (i == 3 || i == 5 || i == 6 || (i > 7 && i < 11)) assert(k == -1);
        else assert(k >= 0 && offsets[k] == i);
    }
    assert(naxus_string_index_of(&mixed, &TEXT("\0é")) == 1);
    assert(naxus_string_index_of(&mixed, &TEXT("é日")) == 2);
    assert(naxus_string_ends_with(&mixed, &TEXT("日𐐀")));
    assert(naxus_string_starts_with(&mixed, &TEXT("A\0")));
    NaxusString *sub = naxus_string_substring(&mixed, 1, 3, NULL);
    assert(naxus_string_eq(sub, &TEXT("\0é")));
    naxus_string_free(sub);
    assert(!naxus_string_substring(&mixed, 0, INT64_MAX, NULL));
    assert(naxus_string_scalar_index(&mixed, INT64_MIN, NULL) == -1);
    assert(naxus_string_code_point_at(&mixed, INT64_MAX, NULL) == -1);

    // Isolated continuation byte, overlong encoding, surrogate and truncation.
    NaxusString bad = TEXT("\x80\xc0\xaf日\xed\xa0\x80\xf0\x90");
    NaxusString normalized = TEXT("���日�����");
    assert(naxus_string_length(&bad, NULL) == 9);
    assert(naxus_string_code_point_at(&bad, 0, NULL) == 0xfffd);
    assert(naxus_string_byte_offset(&bad, 4, NULL) == 6);
    assert(naxus_string_scalar_index(&bad, 5, NULL) == -1);
    assert(naxus_string_index_of(&bad, &TEXT("�日�")) == 2);
    assert(naxus_string_starts_with(&normalized, &bad));
    assert(naxus_string_ends_with(&bad, &normalized));
    assert(naxus_string_ends_with(&TEXT("日\x80"), &TEXT("日�")));
    assert(!naxus_string_ends_with(&TEXT("日\x80"), &TEXT("日")));
    assert(naxus_string_ends_with(&TEXT("𐐀"), &TEXT("𐐀")));
    assert(!naxus_string_ends_with(&TEXT(""), &TEXT("𐐀")));
    sub = naxus_string_substring(&bad, 0, 9, NULL);
    assert(naxus_string_eq(sub, &normalized));
    naxus_string_free(sub);
    sub = naxus_string_char_at(&bad, 8, NULL);
    assert(naxus_string_eq(sub, &TEXT("�")));
    naxus_string_free(sub);
    char repeated[65536];
    memset(repeated, 'a', sizeof repeated);
    NaxusString haystack = {repeated, sizeof repeated - 1};
    repeated[sizeof repeated - 1] = 'b';
    NaxusString needle = {repeated + 32768, 32768};
    assert(naxus_string_index_of(&haystack, &needle) == -1);
    haystack.len++;
    assert(naxus_string_index_of(&haystack, &needle) == 32768);
    return 0;
}
