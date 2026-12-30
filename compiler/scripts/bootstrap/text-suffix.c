// Use the same borrowed inputs as text-readers.c with the actual SDK object.
#include "../../runtime/naxus_string.h"
#include <assert.h>

typedef const NaxusString *View;
extern long long reference_ends_with(View, View);
extern long long naxus_string_ends_with(View, View);

int verify_views(View text, View key) {
    return reference_ends_with(text, key) != naxus_string_ends_with(text, key);
}

int main(void) {
    const NaxusString empty = {NULL, 0};
    assert(!naxus_string_ends_with(NULL, &empty));
    assert(!naxus_string_ends_with(&empty, NULL));
    assert(!naxus_string_ends_with(NULL, NULL));
    assert(naxus_string_ends_with(&empty, &empty) == 1);
    return 0;
}
