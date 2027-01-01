#include <stdio.h>
#include <stdint.h>

#ifndef NX_STRING_COUNT
#define NX_STRING_COUNT(field, amount) ((void)0)
#endif

#include <stdlib.h>
#include <string.h>

#include "naxus_text_search.h"

// Emit the single out-of-line definition for both archive members.
extern int nx_text_matches_at(const NaxusString *, size_t, const NaxusString *);

// Keep the original single-source link contract for manual clang users.
#ifndef NX_CORE_ONLY
#include "naxus_console.c"
#endif

#ifdef NX_SPLIT_TEXT
// Development archive. The runtime owns only the thread-local
// context slot. The checked storage unit chooses the layout and lifetimes.
extern void *text_open(void);
extern void text_close(void *);
extern NaxusString *text_create(void *, size_t);
extern NaxusString *text_duplicate(void *, const NaxusString *);
extern void text_release(void *, NaxusString *);
extern NaxusString *text_join(void *, const NaxusString *, const NaxusString *);
#ifndef NX_STANDARD_CURSOR
extern uint64_t text_ascii(void *, const NaxusString *, size_t);
#endif

static _Thread_local void *scratch;
void nx_text_scratch_open(void) {
    if (!scratch) scratch = text_open();
}
void nx_text_scratch_close(void) {
    text_close(scratch);
    scratch = NULL;
}
static NaxusString *allocate_string(size_t len) {
    return text_create(scratch, len);
}
NaxusString *naxus_string_dup(const NaxusString *s) {
    return text_duplicate(scratch, s);
}
void naxus_string_free(NaxusString *s) {
    text_release(scratch, s);
}
#else
#ifdef __APPLE__
// Only the single-threaded compiler CLI opts in. Its workers are processes.
// Views and ordinary owned strings never carry a reference count. Keep
// metadata in bounded scratch storage so probing any other pointer
// (including a literal, foreign view or a fallback allocation) is safe.
typedef struct {
    size_t refs;
    NaxusString value;
} NxSharedText;
// Large assembly buffers keep their own allocations. A bounded side table
// lets a returned module cross method boundaries without another full copy.
// Overflow of either storage class falls back to ordinary string ownership.
enum { NX_TEXT_LIMIT = 1 << 18, NX_TEXT_CAPACITY = 32 << 20, NX_TEXT_LARGE = 16 };
typedef struct {
    NaxusString *value;
    size_t refs;
} NxLargeText;
typedef struct {
    NxLargeText large[NX_TEXT_LARGE];
    NxSharedText *bins[19];
    // One extra reference per populated slot, released with the arena.
    NxSharedText *small[256];
    const NaxusString *indexed;
    size_t ascii;
    size_t used;
    unsigned char data[];
} NxTextScratch;
static _Thread_local NxTextScratch *scratch;

void nx_text_scratch_open(void) {
    if (!scratch) scratch = calloc(1, sizeof(*scratch) + NX_TEXT_CAPACITY);
}

void nx_text_scratch_close(void) {
    free(scratch);
    scratch = NULL;
}

static NxSharedText *shared_text(const NaxusString *s) {
    if (!scratch || (uintptr_t)s - (uintptr_t)scratch->data >= NX_TEXT_CAPACITY)
        return NULL;
    return (NxSharedText *)((unsigned char *)s - offsetof(NxSharedText, value));
}

static NxLargeText *large_slot(const NaxusString *value) {
    for (size_t i = 0; i < NX_TEXT_LARGE; i++) {
        if (scratch->large[i].value == value) return &scratch->large[i];
    }
    return NULL;
}

static unsigned text_bin(size_t len) {
    // Round up header, bytes and NUL to the next power of two.
    return 64u - __builtin_clzll(sizeof(NxSharedText) + len);
}

static NaxusString *scratch_string(size_t len) {
    if (!scratch || len > NX_TEXT_LIMIT - sizeof(NxSharedText) - 1) return NULL;
    unsigned bin = text_bin(len);
    NxSharedText *item = scratch->bins[bin];
    if (item) {
        scratch->bins[bin] = (NxSharedText *)item->value.data;
    } else {
        size_t bytes = (size_t)1 << bin;
        if (bytes > NX_TEXT_CAPACITY - scratch->used) return NULL;
        item = (NxSharedText *)(scratch->data + scratch->used);
        scratch->used += bytes;
    }
    item->refs = 1;
    return &item->value;
}
#endif

// Literal and borrowed views have the same ABI but are never freed.
static NaxusString *allocate_string(size_t len) {
    if (len > (size_t)-1 - sizeof(NaxusString) - 1) return NULL;
    NaxusString *out = NULL;
#ifdef __APPLE__
    out = scratch_string(len);
#endif
    if (!out) out = malloc(sizeof(*out) + len + 1);
    if (!out) return NULL;
#ifdef __APPLE__
    if (len >= NX_TEXT_LIMIT && scratch) {
        NxLargeText *slot = large_slot(NULL);
        if (slot) *slot = (NxLargeText){out, 1};
    }
#endif
    char *buf = (char *)(out + 1);
    buf[len] = 0;
    out->data = buf;
    out->len = len;
    return out;
}
#endif

static NaxusString *copy_string(const char *data, size_t len) {
    NaxusString *out = allocate_string(len);
    if (out && len) memcpy(out + 1, data, len);
    NX_STRING_COUNT(copied, len);
    return out;
}

NaxusString *naxus_string_from_cstr(const char *s) {
    return copy_string(s, s ? strlen(s) : 0);
}

// Copies a malloc'd C string into one Naxus string, then frees the source.
// The compiler does not infer this from an extern return type.
NaxusString *naxus_string_from_owned_cstr(char *s) {
    if (s == NULL) return NULL;
    NaxusString *out = naxus_string_from_cstr(s);
    free(s);
    return out;
}

#ifndef NX_SPLIT_TEXT
NaxusString *naxus_string_dup(const NaxusString *s) {
    if (s == NULL) return NULL;
#ifdef __APPLE__
    NxSharedText *item = shared_text(s);
    if (s->len >= NX_TEXT_LIMIT && scratch) {
        NxLargeText *slot = large_slot(s);
        if (slot && slot->refs < SIZE_MAX) {
            slot->refs++;
            return slot->value;
        }
    }
    if (item && item->refs < SIZE_MAX) {
        item->refs++;
        return &item->value;
    }
    // A borrowed view may expire immediately. Keep only owned copies of
    // short, recurring spellings, and always compare the complete bytes.
    if (!item && scratch && s->data && s->len <= 31) {
        unsigned key = s->len * 37;
        if (s->len) key += (unsigned char)s->data[0] * 11 + (unsigned char)s->data[s->len-1];
        NxSharedText **slot = &scratch->small[key % 256];
        NxSharedText *hit = *slot;
        if (hit && hit->value.len == s->len && hit->refs < SIZE_MAX &&
            !memcmp(hit->value.data, s->data, s->len)) {
            hit->refs++;
            return &hit->value;
        }
        NaxusString *copy = copy_string(s->data, s->len);
        NxSharedText *owned = copy ? shared_text(copy) : NULL;
        if (!hit && owned) {
            owned->refs++;
            *slot = owned;
        }
        return copy;
    }
#endif
    return copy_string(s->data, s->data ? s->len : 0);
}

void naxus_string_free(NaxusString *s) {
    if (!s) return;
#ifdef __APPLE__
    NxSharedText *item = shared_text(s);
    if (s->len >= NX_TEXT_LIMIT && scratch) {
        NxLargeText *slot = large_slot(s);
        if (slot) {
            if (--slot->refs) return;
            slot->value = NULL;
        }
    }
    if (item) {
        if (--item->refs == 0) {
            if (scratch->indexed == s) scratch->indexed = NULL;
            unsigned bin = text_bin(s->len);
            s->data = (const char *)scratch->bins[bin];
            scratch->bins[bin] = item;
        }
        return;
    }
#endif
    free(s);
}
#endif

#if !defined(NX_SPLIT_TEXT) && !defined(NX_STANDARD_EQUAL)
double naxus_string_eq(const NaxusString *a, const NaxusString *b) {
    if (a == NULL || b == NULL) {
        return 0.0;
    }
  if (a->len != b->len) {
        return 0.0;
    }
    if (a->len == 0) {
        return 1.0;
    }
    if (a->data == NULL || b->data == NULL) {
        return 0.0;
    }
    return memcmp(a->data, b->data, a->len) == 0 ? 1.0 : 0.0;
}
#endif

// Three words of caller storage: cached length + 1, scalar index, byte offset.
// Invalid input consumes one byte and yields the replacement character.
// Check only complete, in-bounds words. memcpy also permits unaligned slices.
static size_t ascii_run(const char *data, size_t limit) {
    size_t i = 0;
    while (limit - i >= sizeof(uint64_t)) {
        uint64_t word;
        memcpy(&word, data + i, sizeof(word));
        if (word & UINT64_C(0x8080808080808080)) break;
        i += sizeof(word);
    }
    while (i < limit && (unsigned char)data[i] < 0x80) ++i;
    NX_STRING_COUNT(scanned, i);
    return i;
}

static size_t scalar_width(const unsigned char *s, size_t n) {
    NX_STRING_COUNT(scanned, 1);
    if (!n || s[0] < 0x80) return 1;
    if (s[0] < 0xc2 || s[0] > 0xf4) return 0;
    size_t w = s[0] < 0xe0 ? 2 : s[0] < 0xf0 ? 3 : 4;
    if (n < w) return 0;
    for (size_t i = 1; i < w; i++) if ((s[i] & 0xc0) != 0x80) return 0;
    if ((s[0] == 0xe0 && s[1] < 0xa0) || (s[0] == 0xed && s[1] >= 0xa0) ||
        (s[0] == 0xf0 && s[1] < 0x90) || (s[0] == 0xf4 && s[1] >= 0x90)) return 0;
    return w;
}

int naxus_valid_utf8(const char *data, size_t len) {
    for (size_t i = 0; i < len;) {
        i += ascii_run(data + i, len - i);
        if (i == len) break;
        size_t width = scalar_width((const unsigned char *)data + i, len - i);
        if (!width) return 0;
        i += width;
    }
    return 1;
}

#if !defined(NX_SPLIT_TEXT) && !defined(NX_STANDARD_BYTES)
long long naxus_string_bytes(const NaxusString *s) {
    return s ? (long long)s->len : 0;
}
#endif

#ifndef NX_STANDARD_LENGTH
long long naxus_string_length(const NaxusString *s, size_t *cursor) {
    if (!s) return 0;
    if (cursor && cursor[0]) return (long long)(cursor[0] - 1);
    size_t count = 0;
    for (size_t i = 0; i < s->len; count++) {
        size_t ascii = ascii_run(s->data + i, s->len - i);
        count += ascii;
        i += ascii;
        if (i == s->len) break;
        size_t w = scalar_width((const unsigned char *)s->data + i, s->len - i);
        i += w ? w : 1;
    }
    if (cursor) cursor[0] = count + 1;
    return (long long)count;
}
#endif

// All offsets below refer to the original bytes. Invalid bytes each stand for
// one replacement scalar, even if several occur consecutively.
unsigned nx_text_next_scalar(const NaxusString *s, size_t *offset) {
    const unsigned char *p = (const unsigned char *)s->data + *offset;
    size_t w = scalar_width(p, s->len - *offset);
    *offset += w ? w : 1;
    if (!w) return 0xfffd;
    if (w == 1) return p[0];
    unsigned cp = p[0] & (0x7f >> w);
    for (size_t i = 1; i < w; i++) cp = (cp << 6) | (p[i] & 0x3f);
    return cp;
}

#ifdef NX_STANDARD_CURSOR
extern NaxusString *text_range(void *, const NaxusString *, size_t *, long long, long long);
extern NaxusString *text_char(void *, const NaxusString *, size_t *, long long);
extern long long text_offset(void *, const NaxusString *, size_t *, long long);
extern long long text_index(void *, const NaxusString *, size_t *, long long);
extern long long text_point(void *, const NaxusString *, size_t *, long long);

long long naxus_string_byte_offset(const NaxusString *s, long long index, size_t *cursor) {
    return text_offset(cursor ? NULL : scratch, s, cursor, index);
}

long long naxus_string_scalar_index(const NaxusString *s, long long offset, size_t *cursor) {
    return text_index(cursor ? NULL : scratch, s, cursor, offset);
}

long long naxus_string_code_point_at(const NaxusString *s, long long index, size_t *cursor) {
    return text_point(cursor ? NULL : scratch, s, cursor, index);
}
#else
// Seek a boundary (including the end) in one unit and return the other.
// An unsuccessful lookup leaves the last valid cursor untouched.
static long long seek_boundary(const NaxusString *s, long long target, int bytes, size_t *cursor) {
    if (!s || target < 0 || (size_t)target > s->len) return -1;
    size_t i = 0, off = 0, goal = (size_t)target;
#ifdef NX_SPLIT_TEXT
    if (!cursor && goal >= 128 && text_ascii(scratch, s, goal)) return target;
#elif defined(__APPLE__)
    // Method fields have no local cursor. Remember one immutable source
    // buffer's ASCII prefix only until its last reference is released.
    if (!cursor && goal >= 128 && shared_text(s)) {
        if (scratch->indexed != s) {
            scratch->indexed = s;
            scratch->ascii = ascii_run(s->data, s->len);
        }
        if (goal <= scratch->ascii) return target;
    }
#endif
    if (cursor && cursor[bytes ? 2 : 1] <= goal) {
        i = cursor[1];
        off = cursor[2];
    } else if (cursor) {
        // A lexer often peeks ahead and then reads the previous token. An
        // ASCII suffix can be rewound without guessing UTF-8 boundaries.
        size_t back = cursor[bytes ? 2 : 1] - goal;
        if (back <= 64 && back <= cursor[2] &&
            ascii_run(s->data + cursor[2] - back, back) == back) {
            i = cursor[1] - back;
            off = cursor[2] - back;
        }
    }
    while ((bytes ? off : i) < goal) {
        if (off == s->len) return -1;
        size_t remaining = goal - (bytes ? off : i);
        if (remaining >= 8) {
            size_t n = remaining < s->len - off ? remaining : s->len - off;
            size_t ascii = ascii_run(s->data + off, n);
            i += ascii;
            off += ascii;
            if (ascii == remaining) break;
            if (off == s->len) return -1;
        }
        size_t w = scalar_width((const unsigned char *)s->data + off, s->len - off);
        off += w ? w : 1;
        i++;
    }
    if (bytes && off != goal) return -1;
    if (cursor) { cursor[1] = i; cursor[2] = off; }
    return (long long)(bytes ? i : off);
}

long long naxus_string_byte_offset(const NaxusString *s, long long index, size_t *cursor) {
    return seek_boundary(s, index, 0, cursor);
}

long long naxus_string_scalar_index(const NaxusString *s, long long offset, size_t *cursor) {
    return seek_boundary(s, offset, 1, cursor);
}

long long naxus_string_code_point_at(const NaxusString *s, long long index, size_t *cursor) {
    long long pos = seek_boundary(s, index, 0, cursor);
    if (pos < 0 || (size_t)pos == s->len) return -1;
    size_t off = (size_t)pos;
    return nx_text_next_scalar(s, &off);
}

#endif

NaxusString *naxus_string_char_at(const NaxusString *s, long long index, size_t *cursor) {
    NX_STRING_COUNT(char_at, 1);
#ifdef NX_STANDARD_CURSOR
    return text_char(scratch, s, cursor, index);
#else
    long long pos = seek_boundary(s, index, 0, cursor);
    if (pos < 0 || (size_t)pos == s->len) return copy_string("", 0);
    const char *p = s->data + pos;
    size_t w = scalar_width((const unsigned char *)p, s->len - pos);
    return w ? copy_string(p, w) : copy_string("\xef\xbf\xbd", 3);
#endif
}

// NULL means that no owned result was produced. The caller checks the
// requested range on this cold path to distinguish allocation failure.
NaxusString *naxus_string_substring(const NaxusString *s, long long start, long long end, size_t *cursor) {
#ifdef NX_STANDARD_CURSOR
    return text_range(scratch, s, cursor, start, end);
#else
    if (!s || start < 0 || end < start || (size_t)end > s->len) return NULL;
    long long pos = seek_boundary(s, start, 0, cursor);
    if (pos < 0) return NULL;
    size_t first = (size_t)pos, off = first, invalid = 0;
    long long i = start;
    if (end - start >= 8) {
        size_t n = (size_t)(end - start);
        if (n > s->len - off) return NULL;
        size_t prefix = ascii_run(s->data + off, n);
        i += (long long)prefix;
        off += prefix;
    }
    for (; i < end; i++) {
        if (off == s->len) return NULL;
        size_t w = scalar_width((const unsigned char *)s->data + off, s->len - off);
        if (!w) invalid++;
        off += w ? w : 1;
    }
    if (cursor) { cursor[1] = (size_t)end; cursor[2] = off; }
    size_t n = off - first;
    if (!invalid) return copy_string(n ? s->data + first : "", n);
    // Only malformed input needs a second pass to expand replacement scalars.
    if (invalid > ((size_t)-1 - n) / 2) return NULL;
    NaxusString *out = allocate_string(n + invalid * 2);
    if (!out) return NULL;
    char *dst = (char *)(out + 1);
    for (size_t i = first; i < off;) {
        size_t w = scalar_width((const unsigned char *)s->data + i, off - i);
        if (w) { memcpy(dst, s->data + i, w); dst += w; i += w; }
        else { memcpy(dst, "\xef\xbf\xbd", 3); dst += 3; i++; }
    }
    return out;
#endif
}

// Legacy Rust and bootstrap compilers still link the original single file.
#ifndef NX_STANDARD_TEXT
#include "naxus_legacy_prefix.c"
#endif

#ifndef NX_STANDARD_SEARCH
// Step back at most four bytes. A candidate must end exactly at the old
// boundary, otherwise the last byte is a standalone replacement scalar.
static unsigned previous_scalar(const NaxusString *s, size_t *end) {
    size_t start = *end - 1;
    const unsigned char *p = (const unsigned char *)s->data;
    while (start && *end - start < 4 && (p[start] & 0xc0) == 0x80) start--;
    size_t off = start;
    unsigned cp = nx_text_next_scalar(s, &off);
    if (off != *end) {
        (*end)--;
        return 0xfffd;
    }
    *end = start;
    return cp;
}

long long naxus_string_ends_with(const NaxusString *s, const NaxusString *needle) {
    if (!s || !needle) return 0;
    size_t i = s->len, j = needle->len;
    while (j) {
        if (!i || previous_scalar(s, &i) != previous_scalar(needle, &j)) return 0;
    }
    return 1;
}

// Keep a rolling scalar hash over the candidate window. Compare every hash
// match to handle collisions. No decoding buffers or owned strings are needed.
long long naxus_string_index_of(const NaxusString *s, const NaxusString *needle) {
    if (!s || !needle) return -1;
    if (!needle->len) return 0;
    const uint64_t base = 1000003;
    uint64_t expected = 0, actual = 0, power = 1;
    size_t left = 0, right = 0, j = 0;
    while (j < needle->len) {
        if (right == s->len) return -1;
        if (j) power *= base;
        expected = expected * base + nx_text_next_scalar(needle, &j);
        actual = actual * base + nx_text_next_scalar(s, &right);
    }
    for (long long i = 0;; i++) {
        if (actual == expected && nx_text_matches_at(s, left, needle)) return i;
        if (right == s->len) return -1;
        actual -= power * nx_text_next_scalar(s, &left);
        actual = actual * base + nx_text_next_scalar(s, &right);
    }
}
#endif

NaxusString *naxus_string_concat(const NaxusString *a, const NaxusString *b) {
#ifdef NX_SPLIT_TEXT
    return text_join(scratch, a, b);
#else
    size_t n = a ? a->len : 0, m = b ? b->len : 0;
    if (n > (size_t)-1 - m) return NULL;
    NX_STRING_COUNT(concats, 1);
    NX_STRING_COUNT(concat_bytes, n + m);
    NaxusString *out = allocate_string(n + m);
    if (!out) return NULL;
    char *buf = (char *)(out + 1);
    if (n) memcpy(buf, a->data, n);
    if (m) memcpy(buf + n, b->data, m);
    return out;
#endif
}

#ifndef NX_CORE_ONLY
// Private storage for builders that know the final length. Fill the bytes
// before publishing the immutable string. Normal string drop applies.
uintptr_t nx_string_storage(size_t len) { return (uintptr_t)allocate_string(len); }

#ifndef NX_SPLIT_DECIMAL
#include "naxus_decimal.h"
#endif
#endif

// C ABI conversions. Owned strings and literal storage have a trailing zero.
const char *naxus_c_str(const NaxusString *s) {
    if (!s || !s->data || memchr(s->data, 0, s->len)) return NULL;
    return s->data;
}

NaxusString *naxus_c_copy(const char *bytes, int64_t len) {
    if (!bytes || len < 0) return NULL;
    return copy_string(bytes, (size_t)len);
}

#include <errno.h>
#include <math.h>

// Decimal ASCII span. Do not scan beyond the borrowed bytes or allocate a string.
int naxus_parse_int(const unsigned char *s, int64_t len, int64_t *out) {
    if (len <= 0) return 0;
    int negative = s[0] == '-';
    if (negative && len == 1) return 0;
    uint64_t limit = (uint64_t)INT64_MAX + negative, n = 0;
    for (int64_t i = negative; i < len; ++i) {
        unsigned digit = s[i] - '0';
        if (digit > 9 || n > (limit - digit) / 10) return 0;
        n = n * 10 + digit;
    }
    *out = n > INT64_MAX ? INT64_MIN : negative ? -(int64_t)n : (int64_t)n;
    return 1;
}

int naxus_parse_double(const char *s, double *out) {
    char *end;
    errno = 0;
    double value = strtod(s, &end);
    if (errno || end == s || *end || !isfinite(value)) return 0;
    *out = value;
    return 1;
}
