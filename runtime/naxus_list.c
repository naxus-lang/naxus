#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct NaxusListString {
    char **items;
    size_t len;
    size_t cap;
} NaxusListString;

typedef struct NaxusListInt {
    long long *items;
    size_t len;
    size_t cap;
} NaxusListInt;

static void *grow_items(void *items, size_t *cap, size_t item_size) {
    if (*cap > SIZE_MAX / item_size / 2) {
        return NULL;
    }
    size_t next = *cap == 0 ? 8 : *cap * 2;
    void *grown = realloc(items, next * item_size);
    if (grown != NULL) {
        *cap = next;
    }
    return grown;
}

static char *copy_cstr(const char *s) {
    if (s == NULL) {
        s = "";
    }
    size_t n = strlen(s);
    char *p = (char *)malloc(n + 1);
    if (p == NULL) {
        return NULL;
    }
    memcpy(p, s, n + 1);
    return p;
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
        free(l->items[i]);
    }
    free(l->items);
    free(l);
}

void naxus_list_string_push_cstr(void *list, const char *cstr) {
    NaxusListString *l = (NaxusListString *)list;
    if (l == NULL) {
        return;
    }
    char *owned = copy_cstr(cstr);
    if (owned == NULL) {
        return;
    }
    if (l->len == l->cap) {
        char **ni = grow_items(l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            free(owned);
            return;
        }
        l->items = ni;
    }
    l->items[l->len++] = owned;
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

void *naxus_list_int_new(void) {
    return calloc(1, sizeof(NaxusListInt));
}

void naxus_list_int_free(void *list) {
    NaxusListInt *l = list;
    if (l != NULL) {
        free(l->items);
        free(l);
    }
}

void naxus_list_int_push(void *list, long long value) {
    NaxusListInt *l = (NaxusListInt *)list;
    if (l == NULL) {
        return;
    }
    if (l->len == l->cap) {
        long long *ni = grow_items(l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            return;
        }
        l->items = ni;
    }
    l->items[l->len++] = value;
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

typedef struct NaxusListPtr {
    void **items;
    size_t len;
    size_t cap;
} NaxusListPtr;

void *naxus_list_ptr_new(void) {
    return calloc(1, sizeof(NaxusListPtr));
}

void naxus_list_ptr_free(void *list, void (*drop_fields)(void *)) {
    NaxusListPtr *l = list;
    if (l == NULL) {
        return;
    }
    for (size_t i = 0; i < l->len; i++) {
        void *row = l->items[i];
        if (row != NULL && drop_fields != NULL) {
            drop_fields(row);
        }
        free(row);
    }
    free(l->items);
    free(l);
}

/* Ownership of ptr transfers to the list only on success (1). */
int naxus_list_ptr_try_push(void *list, void *ptr) {
    NaxusListPtr *l = (NaxusListPtr *)list;
    if (l == NULL) {
        return 0;
    }
    if (l->len == l->cap) {
        void **ni = grow_items(l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            return 0;
        }
        l->items = ni;
    }
    l->items[l->len++] = ptr;
    return 1;
}

void naxus_list_ptr_push(void *list, void *ptr) {
    (void)naxus_list_ptr_try_push(list, ptr);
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
    return l->items[(size_t)index];
}

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

extern void *naxus_string_from_cstr(const char *s);

static int cstr_eq(const char *item, const NaxusString *val) {
    size_t n;
    if (item == NULL) {
        item = "";
    }
    n = strlen(item);
    if (val == NULL || val->data == NULL) {
        return n == 0;
    }
    if (n != val->len) {
        return 0;
    }
    return n == 0 || memcmp(item, val->data, n) == 0;
}

void naxus_list_string_push(void *list, const NaxusString *val) {
    const char *data = val != NULL && val->data != NULL ? val->data : "";
    naxus_list_string_push_cstr(list, data);
}

int naxus_list_string_remove(void *list, const NaxusString *val) {
    NaxusListString *l = list;
    size_t i;
    if (l == NULL) {
        return 0;
    }
    for (i = 0; i < l->len; i++) {
        if (!cstr_eq(l->items[i], val)) {
            continue;
        }
        free(l->items[i]);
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
    item = l->items[--l->len];
    owned = naxus_string_from_cstr(item);
    free(item);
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
    owned = copy_cstr(data);
    if (owned == NULL) {
        return 1;
    }
    free(l->items[(size_t)index]);
    l->items[(size_t)index] = owned;
    return 0;
}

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

typedef struct NaxusListF64 {
    double *items;
    size_t len;
    size_t cap;
} NaxusListF64;

void *naxus_list_f64_new(void) {
    return calloc(1, sizeof(NaxusListF64));
}

void naxus_list_f64_free(void *list) {
    NaxusListF64 *l = list;
    if (l != NULL) {
        free(l->items);
        free(l);
    }
}

static int f64_push(NaxusListF64 *l, double value) {
    if (l->len == l->cap) {
        double *ni = grow_items(l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            return 0;
        }
        l->items = ni;
    }
    l->items[l->len++] = value;
    return 1;
}

void naxus_list_f64_push(void *list, double value) {
    if (list != NULL) {
        (void)f64_push(list, value);
    }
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

int naxus_list_f64_pop(void *list, double *out) {
    NaxusListF64 *l = list;
    if (l == NULL || l->len == 0) {
        return 0;
    }
    *out = l->items[--l->len];
    return 1;
}

typedef struct NaxusListBool {
    char *items;
    size_t len;
    size_t cap;
} NaxusListBool;

void *naxus_list_bool_new(void) {
    return calloc(1, sizeof(NaxusListBool));
}

void naxus_list_bool_free(void *list) {
    NaxusListBool *l = list;
    if (l != NULL) {
        free(l->items);
        free(l);
    }
}

void naxus_list_bool_push(void *list, char value) {
    NaxusListBool *l = list;
    if (l == NULL) {
        return;
    }
    if (l->len == l->cap) {
        char *ni = grow_items(l->items, &l->cap, sizeof(*l->items));
        if (ni == NULL) {
            return;
        }
        l->items = ni;
    }
    l->items[l->len++] = value;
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
    return l->items[--l->len];
}

void *naxus_list_ptr_replace(void *list, long long index, void *ptr) {
    NaxusListPtr *l = list;
    void *old;
    if (l == NULL || index < 0 || (size_t)index >= l->len) {
        return NULL;
    }
    old = l->items[(size_t)index];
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
    item = l->items[(size_t)index];
    ptr_remove_at(l, (size_t)index);
    return item;
}
void *naxus_list_string_clone(void *list, void *(*clone)(void *)) {
    NaxusListString *src = list;
    if (!src) return NULL;
    NaxusListString *dst = naxus_list_string_new();
    if (!dst) abort();
    (void)clone;
    for (size_t i = 0; i < src->len; i++) {
        NaxusString s = {src->items[i], strlen(src->items[i])};
        naxus_list_string_push(dst, &s);
        if (dst->len != i + 1) abort();
    }
    return dst;
}

void *naxus_list_int_clone(void *list, void *(*clone)(void *)) {
    NaxusListInt *src = list;
    if (!src) return NULL;
    NaxusListInt *dst = naxus_list_int_new();
    if (!dst) abort();
    (void)clone;
    for (size_t i = 0; i < src->len; i++) {
        naxus_list_int_push(dst, src->items[i]);
        if (dst->len != i + 1) abort();
    }
    return dst;
}

void *naxus_list_bool_clone(void *list, void *(*clone)(void *)) {
    NaxusListBool *src = list;
    if (!src) return NULL;
    NaxusListBool *dst = naxus_list_bool_new();
    if (!dst) abort();
    (void)clone;
    for (size_t i = 0; i < src->len; i++) {
        naxus_list_bool_push(dst, src->items[i]);
        if (dst->len != i + 1) abort();
    }
    return dst;
}

void *naxus_list_f64_clone(void *list, void *(*clone)(void *)) {
    NaxusListF64 *src = list;
    if (!src) return NULL;
    NaxusListF64 *dst = naxus_list_f64_new();
    if (!dst) abort();
    (void)clone;
    for (size_t i = 0; i < src->len; i++) {
        naxus_list_f64_push(dst, src->items[i]);
        if (dst->len != i + 1) abort();
    }
    return dst;
}

void *naxus_list_ptr_clone(void *list, void *(*clone)(void *)) {
    NaxusListPtr *src = list;
    if (!src) return NULL;
    NaxusListPtr *dst = naxus_list_ptr_new();
    if (!dst) abort();
    for (size_t i = 0; i < src->len; i++) {
        naxus_list_ptr_push(dst, clone(src->items[i]));
        if (dst->len != i + 1) abort();
    }
    return dst;
}
