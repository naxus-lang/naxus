#include "naxus_memory.h"
#include <stdlib.h>
#include <string.h>

#include "naxus_string.h"

typedef struct NaxusPoint {
    double x;
    double y;
} NaxusPoint;

typedef enum MapValKind {
    MAP_VAL_STRING,
    MAP_VAL_POINT,
    MAP_VAL_INT,
    MAP_VAL_F64,
    MAP_VAL_BOOL,
    MAP_VAL_PTR,
} MapValKind;

typedef struct MapInst {
    struct MapEntry *head;
    NxRegion *region;
    void (*drop_value)(void *);
} MapInst;

typedef struct MapEntry {
    char *key_data;
    unsigned long key_len;
    MapValKind kind;
    NaxusString str;
    double point_x;
    double point_y;
    long long int_val;
    double f64_val;
    char bool_val;
    void *ptr_val;
    struct MapEntry *next;
} MapEntry;


static int naxus_str_eq(const NaxusString *a, const char *key_data, unsigned long key_len) {
    if (a == NULL || a->data == NULL) {
        return key_len == 0;
    }
    if (a->len != key_len) {
        return 0;
    }
    return memcmp(a->data, key_data, key_len) == 0;
}

static char *copy_bytes(const char *data, unsigned long len) {
    if (len == SIZE_MAX || (len && !data)) return NULL;
    char *p = (char *)malloc(len + 1);
    if (p == NULL) {
        return NULL;
    }
    if (len > 0 && data != NULL) {
        memcpy(p, data, len);
    }
    p[len] = '\0';
    return p;
}

void *naxus_map_in(NxRegion *region, void (*drop)(void *)) {
    MapInst *map = nx_zero(region, sizeof(*map));
    if (map) {
        map->region = region;
        map->drop_value = drop;
    }
    return map;
}

void *naxus_map_new(void) {
    return calloc(1, sizeof(MapInst));
}

void *naxus_map_new_with_drop(void (*drop_value)(void *)) {
    MapInst *map = calloc(1, sizeof(MapInst));
    if (map != NULL) {
        map->drop_value = drop_value;
    }
    return map;
}

static void release_value(void *inst, MapEntry *entry) {
    MapInst *map = inst;
    if (entry->kind == MAP_VAL_STRING) {
        free((void *)entry->str.data);
        entry->str.data = NULL;
    } else if (entry->kind == MAP_VAL_PTR && entry->ptr_val != NULL) {
        if (map != NULL && map->drop_value != NULL) {
            map->drop_value(entry->ptr_val);
        }
        free(entry->ptr_val);
        entry->ptr_val = NULL;
    }
}

void naxus_map_free(void *inst) {
    if (inst == NULL) return;
    MapEntry **link = &((MapInst *)inst)->head;
    while (*link != NULL) {
        MapEntry *entry = *link;
        *link = entry->next;
        release_value(inst, entry);
        free(entry->key_data);
        nx_release(((MapInst *)inst)->region, entry);
    }
    nx_release(((MapInst *)inst)->region, inst);
}

static MapEntry *find_entry(void *inst, const NaxusString *key) {
    if (inst == NULL) return NULL;
    if (key == NULL) {
        return NULL;
    }
    for (MapEntry *e = ((MapInst *)inst)->head; e != NULL; e = e->next) {
        if (naxus_str_eq(key, e->key_data, e->key_len)) {
            return e;
        }
    }
    return NULL;
}

double naxus_map_set_string(void *inst, const NaxusString *key, const NaxusString *val) {
    if (inst == NULL || key == NULL || val == NULL) {
        return 1.0;
    }
    MapEntry *e = find_entry(inst, key);
    if (e != NULL) {
        // The input may alias the current value. Commit only after all
        // fallible work, even when replacing a different payload kind.
        char *new_val = copy_bytes(val->data, val->len);
        if (new_val == NULL) return 1.0;
        if (e->kind == MAP_VAL_STRING) free((void *)e->str.data);
        else release_value(inst, e);
        e->kind = MAP_VAL_STRING;
        e->str.data = new_val;
        e->str.len = val->len;
        return 0.0;
    }
    e = nx_zero(((MapInst *)inst)->region, sizeof(MapEntry));
    if (e == NULL) {
        return 1.0;
    }
    e->key_data = copy_bytes(key->data, key->len);
    e->str.data = copy_bytes(val->data, val->len);
    if (e->key_data == NULL || e->str.data == NULL) {
        free(e->key_data);
        free((void *)e->str.data);
        nx_release(((MapInst *)inst)->region, e);
        return 1.0;
    }
    e->key_len = key->len;
    e->str.len = val->len;
    e->kind = MAP_VAL_STRING;
    e->next = ((MapInst *)inst)->head;
    ((MapInst *)inst)->head = e;
    return 0.0;
}

double naxus_map_set_int(void *inst, const NaxusString *key, long long val) {
    if (inst == NULL || key == NULL) {
        return 1.0;
    }
    MapEntry *e = find_entry(inst, key);
    if (e != NULL) {
        if (e->kind != MAP_VAL_INT) {
            release_value(inst, e);
        }
        e->kind = MAP_VAL_INT;
        e->int_val = val;
        return 0.0;
    }
    e = nx_zero(((MapInst *)inst)->region, sizeof(MapEntry));
    if (e == NULL) {
        return 1.0;
    }
    e->key_data = copy_bytes(key->data, key->len);
    if (e->key_data == NULL) {
        nx_release(((MapInst *)inst)->region, e);
        return 1.0;
    }
    e->key_len = key->len;
    e->kind = MAP_VAL_INT;
    e->int_val = val;
    e->next = ((MapInst *)inst)->head;
    ((MapInst *)inst)->head = e;
    return 0.0;
}

long long naxus_map_get_int(void *inst, const NaxusString *key) {
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_INT) {
        return 0;
    }
    (void)inst;
    return e->int_val;
}

const NaxusString *naxus_map_get_string(void *inst, const NaxusString *key) {
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_STRING) {
        return NULL;
    }
    return &e->str;
}

double naxus_map_set_point(void *inst, const NaxusString *key, const NaxusPoint *p) {
    if (inst == NULL || key == NULL || p == NULL) {
        return 1.0;
    }
    MapEntry *e = find_entry(inst, key);
    if (e != NULL) {
        if (e->kind != MAP_VAL_POINT) {
            release_value(inst, e);
        }
        e->kind = MAP_VAL_POINT;
        e->point_x = p->x;
        e->point_y = p->y;
        return 0.0;
    }
    e = nx_zero(((MapInst *)inst)->region, sizeof(MapEntry));
    if (e == NULL) {
        return 1.0;
    }
    e->key_data = copy_bytes(key->data, key->len);
    if (e->key_data == NULL) {
        nx_release(((MapInst *)inst)->region, e);
        return 1.0;
    }
    e->key_len = key->len;
    e->kind = MAP_VAL_POINT;
    e->point_x = p->x;
    e->point_y = p->y;
    e->next = ((MapInst *)inst)->head;
    ((MapInst *)inst)->head = e;
    return 0.0;
}

double naxus_map_get_point_into(void *inst, const NaxusString *key, NaxusPoint *dest) {
    if (dest == NULL) {
        return 1.0;
    }
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_POINT) {
        dest->x = 0.0;
        dest->y = 0.0;
        return 1.0;
    }
    dest->x = e->point_x;
    dest->y = e->point_y;
    (void)inst;
    return 0.0;
}

static MapEntry *ensure_entry(void *inst, const NaxusString *key) {
    MapEntry *e = find_entry(inst, key);
    if (e != NULL) {
        return e;
    }
    e = nx_zero(((MapInst *)inst)->region, sizeof(MapEntry));
    if (e == NULL) {
        return NULL;
    }
    e->key_data = copy_bytes(key->data, key->len);
    if (e->key_data == NULL) {
        nx_release(((MapInst *)inst)->region, e);
        return NULL;
    }
    e->key_len = key->len;
    e->next = ((MapInst *)inst)->head;
    ((MapInst *)inst)->head = e;
    return e;
}

long long naxus_map_size(void *inst) {
    if (inst == NULL) return 0;
    long long n = 0;
    for (MapEntry *e = ((MapInst *)inst)->head; e != NULL; e = e->next) {
        n++;
    }
    return n;
}

int naxus_map_has(void *inst, const NaxusString *key) {
    return find_entry(inst, key) != NULL;
}

static int remove_entry(void *inst, const NaxusString *key, MapEntry **out) {
    if (inst == NULL || key == NULL) return 0;
    MapEntry **link = &((MapInst *)inst)->head;
    while (*link != NULL) {
        MapEntry *e = *link;
        if (naxus_str_eq(key, e->key_data, e->key_len)) {
            *link = e->next;
            *out = e;
            return 1;
        }
        link = &e->next;
    }
    return 0;
}

char *naxus_map_take_string(void *inst, const NaxusString *key, unsigned long *len) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_STRING) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            nx_release(((MapInst *)inst)->region, e);
        }
        return NULL;
    }
    char *data = (char *)e->str.data;
    if (len != NULL) {
        *len = e->str.len;
    }
    free(e->key_data);
    nx_release(((MapInst *)inst)->region, e);
    return data;
}

int naxus_map_try_get_int(void *inst, const NaxusString *key, long long *out) {
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_INT) {
        return 0;
    }
    *out = e->int_val;
    return 1;
}

double naxus_map_set_f64(void *inst, const NaxusString *key, double val) {
    MapEntry *e;
    if (inst == NULL || key == NULL) {
        return 1.0;
    }
    e = ensure_entry(inst, key);
    if (e == NULL) {
        return 1.0;
    }
    if (e->kind != MAP_VAL_F64) {
        release_value(inst, e);
    }
    e->kind = MAP_VAL_F64;
    e->f64_val = val;
    return 0.0;
}

int naxus_map_try_get_f64(void *inst, const NaxusString *key, double *out) {
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_F64) {
        return 0;
    }
    *out = e->f64_val;
    return 1;
}

double naxus_map_set_bool(void *inst, const NaxusString *key, char val) {
    MapEntry *e;
    if (inst == NULL || key == NULL) {
        return 1.0;
    }
    e = ensure_entry(inst, key);
    if (e == NULL) {
        return 1.0;
    }
    if (e->kind != MAP_VAL_BOOL) {
        release_value(inst, e);
    }
    e->kind = MAP_VAL_BOOL;
    e->bool_val = val;
    return 0.0;
}

int naxus_map_try_get_bool(void *inst, const NaxusString *key, char *out) {
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_BOOL) {
        return 0;
    }
    *out = e->bool_val;
    return 1;
}

void *naxus_map_set_ptr(void *inst, const NaxusString *key, void *ptr) {
    MapEntry *e;
    void *old = NULL;
    if (inst == NULL || key == NULL) {
        return ptr;
    }
    e = ensure_entry(inst, key);
    if (e == NULL) {
        return ptr;
    }
    if (e->kind == MAP_VAL_PTR) {
        old = e->ptr_val;
    } else {
        release_value(inst, e);
    }
    e->kind = MAP_VAL_PTR;
    e->ptr_val = ptr;
    return old;
}

void *naxus_map_get_ptr(void *inst, const NaxusString *key) {
    MapEntry *e = find_entry(inst, key);
    if (e == NULL || e->kind != MAP_VAL_PTR) {
        return NULL;
    }
    return e->ptr_val;
}

void *naxus_map_take_ptr(void *inst, const NaxusString *key) {
    MapEntry *e = NULL;
    void *ptr;
    if (!remove_entry(inst, key, &e)) {
        return NULL;
    }
    ptr = e->kind == MAP_VAL_PTR ? e->ptr_val : NULL;
    if (e->kind != MAP_VAL_PTR) {
        release_value(inst, e);
    }
    free(e->key_data);
    nx_release(((MapInst *)inst)->region, e);
    return ptr;
}

int naxus_map_take_int(void *inst, const NaxusString *key, long long *out) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_INT) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            nx_release(((MapInst *)inst)->region, e);
        }
        return 0;
    }
    *out = e->int_val;
    free(e->key_data);
    nx_release(((MapInst *)inst)->region, e);
    return 1;
}

int naxus_map_take_f64(void *inst, const NaxusString *key, double *out) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_F64) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            nx_release(((MapInst *)inst)->region, e);
        }
        return 0;
    }
    *out = e->f64_val;
    free(e->key_data);
    nx_release(((MapInst *)inst)->region, e);
    return 1;
}

int naxus_map_take_bool(void *inst, const NaxusString *key, char *out) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_BOOL) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            nx_release(((MapInst *)inst)->region, e);
        }
        return 0;
    }
    *out = e->bool_val;
    free(e->key_data);
    nx_release(((MapInst *)inst)->region, e);
    return 1;
}
void *naxus_map_clone(void *inst, void *(*clone)(void *)) {
    MapInst *src = inst;
    if (!src) return NULL;
    MapInst *dst = naxus_map_new_with_drop(src->drop_value);
    if (!dst) return NULL;
    for (MapEntry *e = src->head; e; e = e->next) {
        MapEntry *copy = malloc(sizeof(*copy));
        if (!copy) goto fail;
        *copy = *e;
        copy->key_data = copy_bytes(e->key_data, e->key_len);
        if (!copy->key_data) {
            free(copy);
            goto fail;
        }
        if (e->kind == MAP_VAL_STRING) {
            copy->str.data = copy_bytes(e->str.data, e->str.len);
            if (!copy->str.data) goto partial;
        }
        if (e->kind == MAP_VAL_PTR && e->ptr_val) {
            copy->ptr_val = clone ? clone(e->ptr_val) : NULL;
            if (!copy->ptr_val) goto partial;
        }
        copy->next = dst->head;
        dst->head = copy;
        continue;
    partial:
        // Only the key belongs to this cell until its payload succeeds.
        free(copy->key_data);
        free(copy);
        goto fail;
    }
    return dst;
fail:
    naxus_map_free(dst);
    return NULL;
}
