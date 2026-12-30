#include "naxus_memory.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct NaxusListString {
    char **items;
    size_t len;
    size_t cap;
    NxRegion *region;
} NaxusListString;

typedef struct NaxusListInt {
    long long *items;
    size_t len;
    size_t cap;
    NxRegion *region;
} NaxusListInt;

// Development SDKs link these operations from separate ListStorage members.
#ifndef NAXUS_STANDARD_LIST_ROWS
static void *grow_items(NxRegion *region, void *items, size_t *cap, size_t item_size) {
    if (*cap > SIZE_MAX / item_size / 2) {
        return NULL;
    }
    size_t next = *cap == 0 ? 8 : *cap * 2;
    void *grown;
    if (region) {
        grown = nx_storage(region, next * item_size, 8);
        if (grown && items) memcpy(grown, items, *cap * item_size);
    } else {
        grown = realloc(items, next * item_size);
    }
    if (grown != NULL) {
        *cap = next;
    }
    return grown;
}

// Every entry points to its first data byte. A two-byte aligned allocation
// starts with either the ordinary C string, or a length and one padding
// byte followed by a string that contains an embedded NUL. The latter
// data address is odd. Keep the table, count and region ABI unchanged.
static size_t text_prefix(const char *data) {
    return ((uintptr_t)data & 1) ? sizeof(size_t) + 1 : 0;
}

static size_t text_length(const char *data) {
    size_t prefix = text_prefix(data), size;
    if (!prefix) return strlen(data);
    memcpy(&size, data - prefix, sizeof(size));
    return size;
}

static void release_text(NxRegion *region, char *data) {
    if (data) nx_release(region, data - text_prefix(data));
}

static char *copy_text(NxRegion *region, const char *data, size_t size, size_t prefix) {
    if (size >= SIZE_MAX - prefix) return NULL;
    char *raw = nx_storage(region, prefix + size + 1, 2);
    if (!raw) return NULL;
    if (prefix) memcpy(raw, &size, sizeof(size));
    char *copy = raw + prefix;
    if (size) memcpy(copy, data, size);
    copy[size] = 0;
    return copy;
}

static char *copy_view(NxRegion *region, const char *data, size_t size) {
    if (size == SIZE_MAX) return NULL;
    size_t prefix = size && memchr(data, 0, size) ? sizeof(size_t) + 1 : 0;
    return copy_text(region, data, size, prefix);
}

void *naxus_list_string_in(NxRegion *region, size_t capacity, size_t stride, size_t align) {
    NaxusListString *l;
    size_t width = sizeof(*l->items);
    if (capacity > SIZE_MAX / width) return NULL;
    l = nx_zero(region, sizeof(*l));
    if (!l) return NULL;
    l->region = region;
    (void)stride;
    (void)align;
    if (capacity) {
        l->items = nx_storage(region, capacity * width, 8);
        if (!l->items) { nx_release(region, l); return NULL; }
    }
    l->cap = capacity;
    return l;
}

void *naxus_list_string_new(void) {
    return calloc(1, sizeof(NaxusListString));
}

void naxus_list_string_free(void *list) {
    NaxusListString *l = list;
    if (l == NULL) {
        return;
    }
    for (size_t i = 0; i < l->len; i++) {
        release_text(l->region, l->items[i]);
    }
    nx_release(l->region, l->items);
    nx_release(l->region, l);
}

static int append_text(NaxusListString *l, char *owned) {
    if (owned == NULL) {
        return 0;
    }
    if (l->len == l->cap) {
        char **ni = grow_items(l->region, l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            release_text(l->region, owned);
            return 0;
        }
        l->items = ni;
    }
    l->items[l->len++] = owned;
    return 1;
}

int naxus_list_string_push_cstr(void *list, const char *data) {
    NaxusListString *l = list;
    if (!l) return 0;
    return append_text(l, copy_text(l->region, data, data ? strlen(data) : 0, 0));
}

long long naxus_list_string_len(void *list) {
    NaxusListString *l = (NaxusListString *)list;
    if (l == NULL) {
        return 0;
    }
    return (long long)l->len;
}

const char *naxus_list_string_get_cstr(void *list, long long index) {
    NaxusListString *l = (NaxusListString *)list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return "";
    }
    return l->items[(size_t)index];
}

void *naxus_list_int_in(NxRegion *region, size_t capacity, size_t stride, size_t align) {
    NaxusListInt *l;
    size_t width = sizeof(*l->items);
    if (capacity > SIZE_MAX / width) return NULL;
    l = nx_zero(region, sizeof(*l));
    if (!l) return NULL;
    l->region = region;
    (void)stride;
    (void)align;
    if (capacity) {
        l->items = nx_storage(region, capacity * width, 8);
        if (!l->items) { nx_release(region, l); return NULL; }
    }
    l->cap = capacity;
    return l;
}

void *naxus_list_int_new(void) {
    return calloc(1, sizeof(NaxusListInt));
}

void naxus_list_int_free(void *list) {
    NaxusListInt *l = list;
    if (l != NULL) {
        nx_release(l->region, l->items);
        nx_release(l->region, l);
    }
}

// Keep allocation and copying off the common append path.
#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
static int grow_int_push(NaxusListInt *l, long long value) {
    long long *items = grow_items(l->region, l->items, &l->cap, sizeof(*items));
    if (!items) return 0;
    l->items = items;
    items[l->len++] = value;
    return 1;
}

int naxus_list_int_push(void *list, long long value) {
    NaxusListInt *l = list;
    if (!l) return 0;
    if (l->len == l->cap) return grow_int_push(l, value);
    l->items[l->len++] = value;
    return 1;
}

long long naxus_list_int_len(void *list) {
    NaxusListInt *l = (NaxusListInt *)list;
    if (l == NULL) {
        return 0;
    }
    return (long long)l->len;
}

long long naxus_list_int_get(void *list, long long index) {
    NaxusListInt *l = (NaxusListInt *)list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 0;
    }
    return l->items[(size_t)index];
}
#endif

typedef struct NaxusListPtr {
    void **items;
    size_t len;
    size_t cap;
    NxRegion *region;
    size_t alignment;
    size_t stride; /* zero for individually owned rows, including decoded JSON */
    unsigned char *data;
} NaxusListPtr;

#if UINTPTR_MAX == UINT64_MAX
// The self-hosted LLVM emitter uses these offsets for packed value lists.
_Static_assert(offsetof(NaxusListPtr, len) == 8 &&
               offsetof(NaxusListPtr, cap) == 16 &&
               offsetof(NaxusListPtr, alignment) == 32 &&
               offsetof(NaxusListPtr, stride) == 40 &&
               offsetof(NaxusListPtr, data) == 48, "value list ABI");
#endif

// Validate once when establishing the row layout, then compare both fields.
static int valid_row_layout(size_t stride, size_t align) {
    return stride && nx_valid_alignment(align) && !(stride & (align - 1));
}

#ifndef NAXUS_STANDARD_LIST_ROWS
void *naxus_list_ptr_in(NxRegion *region, size_t capacity, size_t stride, size_t align) {
    NaxusListPtr *l;
    if (stride && !valid_row_layout(stride, align)) return NULL;
    size_t width = stride ? stride : sizeof(*l->items);
    if (capacity > SIZE_MAX / width) return NULL;
    l = nx_zero(region, sizeof(*l));
    if (!l) return NULL;
    l->region = region;
    l->stride = stride;
    l->alignment = align;
    if (capacity) {
        if (stride) l->data = nx_storage(region, capacity * width, align);
        else l->items = nx_storage(region, capacity * width, 8);
        if (!l->data && !l->items) { nx_release(region, l); return NULL; }
    }
    l->cap = capacity;
    return l;
}

void *naxus_list_ptr_new(void) {
    return calloc(1, sizeof(NaxusListPtr));
}

void naxus_list_ptr_free(void *list, void (*drop_fields)(void *)) {
    NaxusListPtr *l = list;
    if (l == NULL) {
        return;
    }
    if (l->stride) {
        nx_release(l->region, l->data);
        nx_release(l->region, l);
        return;
    }
    for (size_t i = 0; i < l->len; i++) {
        void *row = l->items[i];
        if (row != NULL && drop_fields != NULL) {
            drop_fields(row);
        }
        free(row);
    }
    nx_release(l->region, l->items);
    nx_release(l->region, l);
}

#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
static int grow_ptr_push(NaxusListPtr *l, void *ptr) {
    void **items = grow_items(l->region, l->items, &l->cap, sizeof(*items));
    if (!items) return 0;
    l->items = items;
    items[l->len++] = ptr;
    return 1;
}

/* Ownership of ptr transfers to the list only on success (1). */
int naxus_list_ptr_try_push(void *list, void *ptr) {
    NaxusListPtr *l = list;
    if (!l || l->stride) return 0;
    if (l->len == l->cap) return grow_ptr_push(l, ptr);
    l->items[l->len++] = ptr;
    return 1;
}

int naxus_list_ptr_push(void *list, void *ptr) {
    return naxus_list_ptr_try_push(list, ptr);
}

// Copy the source before retiring any storage: row may be inside l->data.
int naxus_list_value_push(void *list, const void *row, size_t size, size_t align) {
    NaxusListPtr *l = list;
    if (!l) return 0;
    if (!l->stride) {
        if (!valid_row_layout(size, align)) return 0;
        int boxed = l->cap != 0;
#ifdef NAXUS_BOXED_ROWS
        boxed = 1;
#endif
        if (boxed) {
            void *copy = nx_storage(NULL, size, align);
            if (!copy) return 0;
            memcpy(copy, row, size);
            if (naxus_list_ptr_try_push(l, copy)) return 1;
            free(copy);
            return 0;
        }
    } else if (size != l->stride || align != l->alignment) {
        return 0;
    }
    if (l->len == l->cap) {
        if (l->cap > SIZE_MAX / size / 2 || size > SIZE_MAX / 8) return 0;
        size_t cap = l->cap ? l->cap * 2 : 8;
        unsigned char *next = nx_storage(l->region, cap * size, align);
        if (!next) return 0;
        if (l->len) memcpy(next, l->data, l->len * size);
        memcpy(next + l->len * size, row, size);
        nx_release(l->region, l->data);
        // Commit the first row's layout together with its storage.
        l->stride = size;
        l->alignment = align;
        l->cap = cap;
        l->data = next;
    } else {
        memcpy(l->data + l->len * size, row, size);
    }
    ++l->len;
    return 1;
}

// A row taken out of a region must have independent storage.
static void *owned_row(NaxusListPtr *l, size_t i) {
    if (!l->stride) return l->items[i];
    void *row = nx_storage(NULL, l->stride, l->alignment);
    if (!row) return NULL;
    return memcpy(row, l->data + i * l->stride, l->stride);
}

long long naxus_list_ptr_len(void *list) {
    NaxusListPtr *l = (NaxusListPtr *)list;
    if (l == NULL) {
        return 0;
    }
    return (long long)l->len;
}

void *naxus_list_ptr_get(void *list, long long index) {
    NaxusListPtr *l = (NaxusListPtr *)list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return NULL;
    }
    if (l->stride) return l->data + (size_t)index * l->stride;
    return l->items[(size_t)index];
}
#endif

#ifndef NAXUS_STANDARD_LIST_ROWS
typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

extern void *naxus_string_dup(const NaxusString *);

int naxus_list_string_get(void *list, long long index, NaxusString *out) {
    NaxusListString *l = list;
    if (!l || (size_t)index >= l->len) return 0;
    out->data = l->items[index];
    out->len = text_length(out->data);
    return 1;
}

static int text_equal(const char *item, const NaxusString *val) {
    size_t n = text_length(item);
    size_t size = val && val->data ? val->len : 0;
    return size == n && (!n || !memcmp(item, val->data, n));
}

int naxus_list_string_push(void *list, const NaxusString *val) {
    NaxusListString *l = list;
    if (!l) return 0;
    const char *data = val ? val->data : NULL;
    return append_text(l, copy_view(l->region, data, data ? val->len : 0));
}

int naxus_list_string_remove(void *list, const NaxusString *val) {
    NaxusListString *l = list;
    size_t i;
    if (l == NULL) {
        return 0;
    }
    for (i = 0; i < l->len; i++) {
        if (!text_equal(l->items[i], val)) {
            continue;
        }
        release_text(l->region, l->items[i]);
        memmove(&l->items[i], &l->items[i + 1], (l->len - i - 1) * sizeof(*l->items));
        l->len--;
        return 1;
    }
    return 0;
}

void *naxus_list_string_pop(void *list) {
    NaxusListString *l = list;
    char *item;
    void *owned;
    if (l == NULL || l->len == 0) {
        return NULL;
    }
    item = l->items[l->len-1];
    NaxusString view = {item, text_length(item)};
    owned = naxus_string_dup(&view);
    if (!owned) return NULL;
    --l->len;
    release_text(l->region, item);
    return owned;
}

int naxus_list_string_set(void *list, long long index, const NaxusString *val) {
    NaxusListString *l = list;
    char *owned;
    const char *data;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 1;
    }
    data = val != NULL && val->data != NULL ? val->data : "";
    owned = copy_view(l->region, data, val && val->data ? val->len : 0);
    if (owned == NULL) {
        return 1;
    }
    release_text(l->region, l->items[(size_t)index]);
    l->items[(size_t)index] = owned;
    return 0;
}

#endif

int naxus_list_int_remove(void *list, long long value) {
    NaxusListInt *l = list;
    size_t i;
    if (l == NULL) {
        return 0;
    }
    for (i = 0; i < l->len; i++) {
        if (l->items[i] != value) {
            continue;
        }
        memmove(&l->items[i], &l->items[i + 1], (l->len - i - 1) * sizeof(*l->items));
        l->len--;
        return 1;
    }
    return 0;
}

#ifndef NAXUS_STANDARD_LIST_ROWS
int naxus_list_int_pop(void *list, long long *out) {
    NaxusListInt *l = list;
    if (l == NULL || l->len == 0) {
        return 0;
    }
    *out = l->items[--l->len];
    return 1;
}

int naxus_list_int_set(void *list, long long index, long long value) {
    NaxusListInt *l = list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 1;
    }
    l->items[(size_t)index] = value;
    return 0;
}
#endif

typedef struct NaxusListF64 {
    double *items;
    size_t len;
    size_t cap;
    NxRegion *region;
} NaxusListF64;

#ifndef NAXUS_STANDARD_LIST_ROWS
void *naxus_list_f64_in(NxRegion *region, size_t capacity, size_t stride, size_t align) {
    NaxusListF64 *l;
    size_t width = sizeof(*l->items);
    if (capacity > SIZE_MAX / width) return NULL;
    l = nx_zero(region, sizeof(*l));
    if (!l) return NULL;
    l->region = region;
    (void)stride;
    (void)align;
    if (capacity) {
        l->items = nx_storage(region, capacity * width, 8);
        if (!l->items) { nx_release(region, l); return NULL; }
    }
    l->cap = capacity;
    return l;
}

void *naxus_list_f64_new(void) {
    return calloc(1, sizeof(NaxusListF64));
}

void naxus_list_f64_free(void *list) {
    NaxusListF64 *l = list;
    if (l != NULL) {
        nx_release(l->region, l->items);
        nx_release(l->region, l);
    }
}

static int f64_push(NaxusListF64 *l, double value) {
    if (l->len == l->cap) {
        double *ni = grow_items(l->region, l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            return 0;
        }
        l->items = ni;
    }
    l->items[l->len++] = value;
    return 1;
}

int naxus_list_f64_push(void *list, double value) {
    return list && f64_push(list, value);
}

long long naxus_list_f64_len(void *list) {
    NaxusListF64 *l = list;
    return l == NULL ? 0 : (long long)l->len;
}

int naxus_list_f64_get(void *list, long long index, double *out) {
    NaxusListF64 *l = list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 0;
    }
    *out = l->items[(size_t)index];
    return 1;
}

int naxus_list_f64_set(void *list, long long index, double value) {
    NaxusListF64 *l = list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 1;
    }
    l->items[(size_t)index] = value;
    return 0;
}
#endif

int naxus_list_f64_remove(void *list, double value) {
    NaxusListF64 *l = list;
    size_t i;
    if (l == NULL) {
        return 0;
    }
    for (i = 0; i < l->len; i++) {
        if (l->items[i] != value) {
            continue;
        }
        memmove(&l->items[i], &l->items[i + 1], (l->len - i - 1) * sizeof(*l->items));
        l->len--;
        return 1;
    }
    return 0;
}

#ifndef NAXUS_STANDARD_LIST_ROWS
int naxus_list_f64_pop(void *list, double *out) {
    NaxusListF64 *l = list;
    if (l == NULL || l->len == 0) {
        return 0;
    }
    *out = l->items[--l->len];
    return 1;
}
#endif

typedef struct NaxusListBool {
    char *items;
    size_t len;
    size_t cap;
    NxRegion *region;
} NaxusListBool;

#ifndef NAXUS_STANDARD_LIST_ROWS
void *naxus_list_bool_in(NxRegion *region, size_t capacity, size_t stride, size_t align) {
    NaxusListBool *l;
    size_t width = sizeof(*l->items);
    if (capacity > SIZE_MAX / width) return NULL;
    l = nx_zero(region, sizeof(*l));
    if (!l) return NULL;
    l->region = region;
    (void)stride;
    (void)align;
    if (capacity) {
        l->items = nx_storage(region, capacity * width, 8);
        if (!l->items) { nx_release(region, l); return NULL; }
    }
    l->cap = capacity;
    return l;
}

void *naxus_list_bool_new(void) {
    return calloc(1, sizeof(NaxusListBool));
}

void naxus_list_bool_free(void *list) {
    NaxusListBool *l = list;
    if (l != NULL) {
        nx_release(l->region, l->items);
        nx_release(l->region, l);
    }
}

int naxus_list_bool_push(void *list, char value) {
    NaxusListBool *l = list;
    if (l == NULL) {
        return 0;
    }
    if (l->len == l->cap) {
        char *ni = grow_items(l->region, l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            return 0;
        }
        l->items = ni;
    }
    l->items[l->len++] = value;
    return 1;
}

long long naxus_list_bool_len(void *list) {
    NaxusListBool *l = list;
    return l == NULL ? 0 : (long long)l->len;
}

int naxus_list_bool_get(void *list, long long index, char *out) {
    NaxusListBool *l = list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 0;
    }
    *out = l->items[(size_t)index];
    return 1;
}

int naxus_list_bool_set(void *list, long long index, char value) {
    NaxusListBool *l = list;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return 1;
    }
    l->items[(size_t)index] = value;
    return 0;
}
#endif

int naxus_list_bool_remove(void *list, char value) {
    NaxusListBool *l = list;
    size_t i;
    if (l == NULL) {
        return 0;
    }
    for (i = 0; i < l->len; i++) {
        if (l->items[i] != value) {
            continue;
        }
        memmove(&l->items[i], &l->items[i + 1], (l->len - i - 1) * sizeof(*l->items));
        l->len--;
        return 1;
    }
    return 0;
}

#ifndef NAXUS_STANDARD_LIST_ROWS
int naxus_list_bool_pop(void *list, char *out) {
    NaxusListBool *l = list;
    if (l == NULL || l->len == 0) {
        return 0;
    }
    *out = l->items[--l->len];
    return 1;
}

void *naxus_list_ptr_pop(void *list) {
    NaxusListPtr *l = list;
    if (l == NULL || l->len == 0) {
        return NULL;
    }
    void *row = owned_row(l, l->len - 1);
    if (row) --l->len;
    return row;
}

void *naxus_list_ptr_replace(void *list, long long index, void *ptr) {
    NaxusListPtr *l = list;
    void *old;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return NULL;
    }
    old = owned_row(l, (size_t)index);
    if (!old) { free(ptr); return NULL; }
    if (l->stride) {
        memcpy(l->data + (size_t)index * l->stride, ptr, l->stride);
        free(ptr);
        return old;
    }
    l->items[(size_t)index] = ptr;
    return old;
}

static void ptr_remove_at(NaxusListPtr *l, size_t index) {
    memmove(&l->items[index], &l->items[index + 1], (l->len - index - 1) * sizeof(*l->items));
    l->len--;
}

void *naxus_list_ptr_take_at(void *list, long long index) {
    NaxusListPtr *l = list;
    void *item;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return NULL;
    }
    item = owned_row(l, (size_t)index);
    if (!item) return NULL;
    if (l->stride) {
        unsigned char *p = l->data + (size_t)index * l->stride;
        memmove(p, p + l->stride, (--l->len - (size_t)index) * l->stride);
        return item;
    }
    ptr_remove_at(l, (size_t)index);
    return item;
}

static size_t clone_capacity(size_t length) {
    size_t count = length ? 8 : 0;
    while (count < length) {
        if (count > SIZE_MAX / 2) abort();
        count *= 2;
    }
    return count;
}

void *naxus_list_string_clone(void *list, void *(*clone)(void *)) {
    NaxusListString *src = list;
    if (!src) return NULL;
    NaxusListString *dst = naxus_list_string_in(NULL, clone_capacity(src->len), 0, 0);
    if (!dst) abort();
    (void)clone;
    for (size_t i = 0; i < src->len; i++) {
        const char *data = src->items[i];
        if (!append_text(dst, copy_text(NULL, data, text_length(data), text_prefix(data)))) {
            naxus_list_string_free(dst);
            abort();
        }
    }
    return dst;
}

// The direct C build keeps the same independent heap and capacity
// as a sequence of appends, without a partially copied prefix.
#define CLONE_SCALAR(kind, List) \
void *naxus_list_##kind##_clone(void *list, void *(*clone)(void *)) { \
    List *src = list; \
    if (!src) return NULL; \
    (void)clone; \
    List *dst = naxus_list_##kind##_in(NULL, clone_capacity(src->len), 0, 0); \
    if (!dst) abort(); \
    if (src->len) { \
        unsigned char *target = (unsigned char *)dst->items; \
        const unsigned char *source = (const unsigned char *)src->items; \
        size_t bytes = src->len * sizeof(*src->items); \
        while (bytes > 4096) { \
            memcpy(target, source, 4096); \
            target += 4096; source += 4096; bytes -= 4096; \
        } \
        memcpy(target, source, bytes); \
    } \
    dst->len = src->len; \
    return dst; \
}
CLONE_SCALAR(int, NaxusListInt)
CLONE_SCALAR(bool, NaxusListBool)
CLONE_SCALAR(f64, NaxusListF64)
#undef CLONE_SCALAR

void *naxus_list_ptr_clone(void *list, void *(*clone)(void *)) {
    NaxusListPtr *src = list;
    if (!src) return NULL;
    // Reserve before acquiring an owned row. The copier has no matching
    // destructor argument, so a later allocation could not be rolled back.
    const size_t length = src->len;
    const size_t count = clone_capacity(length);
    size_t stride = length ? src->stride : 0;
    NaxusListPtr *dst = naxus_list_ptr_in(NULL, count, stride, stride ? src->alignment : 0);
    if (!dst) abort();
    if (stride) {
        memcpy(dst->data, src->data, length * stride);
    } else {
        for (size_t i = 0; i < length; i++) dst->items[i] = clone(src->items[i]);
    }
    dst->len = length;
    return dst;
}
#endif

// reserve is a minimum total capacity. The old storage is published until
// allocation succeeds. A zero stride selects individually owned rows.
#define RESERVE_SCALAR(kind, List) \
int naxus_list_##kind##_reserve(List *l, size_t count) { \
    if (count <= l->cap) return 1; \
    if (count > SIZE_MAX / sizeof(*l->items)) return -1; \
    void *next = nx_storage(l->region, count * sizeof(*l->items), 8); \
    if (!next) return 0; \
    if (l->len) memcpy(next, l->items, l->len * sizeof(*l->items)); \
    nx_release(l->region, l->items); \
    l->items = next; \
    l->cap = count; \
    return 1; \
}
#ifndef NAXUS_STANDARD_LIST_ROWS
RESERVE_SCALAR(string, NaxusListString)
RESERVE_SCALAR(int, NaxusListInt)
RESERVE_SCALAR(bool, NaxusListBool)
RESERVE_SCALAR(f64, NaxusListF64)
#endif
RESERVE_SCALAR(boxed, NaxusListPtr)
#undef RESERVE_SCALAR

int naxus_list_ptr_reserve(NaxusListPtr *l, size_t count, size_t stride, size_t align) {
    if (stride && !valid_row_layout(stride, align)) return -1;
    if (l->stride && (stride != l->stride || align != l->alignment)) return -1;
    if (count <= l->cap) return 1;
    if (!stride || (l->cap && !l->stride)) return naxus_list_boxed_reserve(l, count);
    if (count > SIZE_MAX / stride) return -1;
    void *next = nx_storage(l->region, count * stride, align);
    if (!next) return 0;
    if (l->len) memcpy(next, l->data, l->len * stride);
    nx_release(l->region, l->data);
    l->data = next;
    l->cap = count;
    l->stride = stride;
    l->alignment = align;
    return 1;
}
