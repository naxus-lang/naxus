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

void naxus_list_string_push_cstr(void *list, const char *cstr) {
    NaxusListString *l = (NaxusListString *)list;
    if (l == NULL) {
        return;
    }
    char *owned = copy_cstr(cstr);
    if (owned == NULL) {
        return;
    }
    if (l->len + 1 > l->cap) {
        size_t nc = l->cap == 0 ? 8 : l->cap * 2;
        char **ni = (char **)realloc(l->items, nc * sizeof(char *));
        if (ni == NULL) {
            free(owned);
            return;
        }
        l->items = ni;
        l->cap = nc;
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

void naxus_list_int_push(void *list, long long value) {
    NaxusListInt *l = (NaxusListInt *)list;
    if (l == NULL) {
        return;
    }
    if (l->len + 1 > l->cap) {
        size_t nc = l->cap == 0 ? 8 : l->cap * 2;
        long long *ni = (long long *)realloc(l->items, nc * sizeof(long long));
        if (ni == NULL) {
            return;
        }
        l->items = ni;
        l->cap = nc;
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

void naxus_list_ptr_push(void *list, void *ptr) {
    NaxusListPtr *l = (NaxusListPtr *)list;
    if (l == NULL) {
        return;
    }
    if (l->len + 1 > l->cap) {
        size_t nc = l->cap == 0 ? 8 : l->cap * 2;
        void **ni = (void **)realloc(l->items, nc * sizeof(void *));
        if (ni == NULL) {
            return;
        }
        l->items = ni;
        l->cap = nc;
    }
    l->items[l->len++] = ptr;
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