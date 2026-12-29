// A separate core archive member lets ld omit the operation even in
// Debug. Source-only SDKs and earlier drivers can still include it.
#include "naxus_text_search.h"

long long naxus_string_starts_with(const NaxusString *s, const NaxusString *needle) {
    if (!s || !needle) return 0;
    if (!needle->len) return 1;
    if (!s->len) return 0;
    if ((unsigned char)needle->data[0] < 0x80 && needle->data[0] != s->data[0]) return 0;
    return nx_text_matches_at(s, 0, needle);
}
