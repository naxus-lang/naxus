// Use the same borrowed inputs as text-readers.c with the two SDK objects.
#include "../../runtime/naxus_string.h"
#include <assert.h>

typedef const NaxusString *View;
extern long long reference_index_of(View, View);
extern long long naxus_string_index_of(View, View);
extern long long reference_ends_with(View, View);
extern long long naxus_string_ends_with(View, View);

int verify_views(View text, View key) {
    if (reference_ends_with(text, key) != naxus_string_ends_with(text, key)) return 1;
    if (reference_index_of(text, key) != naxus_string_index_of(text, key)) return 2;
    return 0;
}

int main(void) {
    const NaxusString empty = {NULL, 0};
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
