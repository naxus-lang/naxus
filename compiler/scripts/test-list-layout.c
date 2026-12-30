// Exercise the C boundary, including layouts the compiler never emits.
#include <assert.h>
#include "../runtime/naxus_list.c"

static void *deny(void *ctx, size_t bytes, size_t align) {
    (void)ctx;
    (void)bytes;
    (void)align;
    return NULL;
}

int main(void) {
    uint64_t row = 42;
    NaxusListPtr *rows = naxus_list_ptr_new();
    assert(rows);
    const size_t invalid[][2] = {{8, 0}, {6, 3}, {12, 8}, {128, 128}};
    for (size_t i = 0; i < sizeof(invalid) / sizeof(*invalid); ++i) {
        size_t size = invalid[i][0], align = invalid[i][1];
        assert(!naxus_list_ptr_in(NULL, 1, size, align));
        assert(naxus_list_ptr_reserve(rows, 1, size, align) == -1);
        assert(!naxus_list_value_push(rows, &row, size, align));
    }
    assert(naxus_list_ptr_reserve(rows, 1, 8, 8) == 1);
    assert(naxus_list_value_push(rows, &row, 8, 8));
    assert(!naxus_list_value_push(rows, &row, 8, 4));
    assert(!naxus_list_value_push(rows, &row, 4, 8));
    assert(naxus_list_ptr_reserve(rows, 2, 0, 0) == -1);
    assert(naxus_list_ptr_reserve(rows, 1, 8, 4) == -1);
    assert(naxus_list_ptr_len(rows) == 1);
    assert(naxus_list_value_push(rows, naxus_list_ptr_get(rows, 0), 8, 8));
    assert(*(uint64_t *)naxus_list_ptr_get(rows, 1) == row);
    naxus_list_ptr_free(rows, NULL);

    rows = naxus_list_ptr_in(NULL, 0, 8, 8);
    assert(rows && !naxus_list_value_push(rows, &row, 8, 4));
    assert(naxus_list_value_push(rows, &row, 8, 8));
    naxus_list_ptr_free(rows, NULL);

    NxRegion region = {.allocate = deny};
    NaxusListPtr pending = {.region = &region};
    assert(!naxus_list_value_push(&pending, &row, 8, 8));
    assert(!pending.len && !pending.cap && !pending.stride && !pending.alignment && !pending.data);
    assert(!naxus_list_value_push(&pending, &row, SIZE_MAX, 1));
    assert(!pending.len && !pending.cap && !pending.stride && !pending.alignment && !pending.data);
    long long first = 17;
    NaxusListInt ints = {.items = &first, .len = 1, .cap = 1, .region = &region};
    assert(!naxus_list_int_push(&ints, 18));
    assert(ints.len == 1 && ints.cap == 1 && ints.items == &first && first == 17);
}
