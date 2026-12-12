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