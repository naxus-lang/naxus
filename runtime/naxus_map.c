#include <stdlib.h>
#include <string.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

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
    void (*drop_value)(void *);
} MapInst;

typedef struct MapEntry {
    void *inst;
    char *key_data;
    unsigned long key_len;
    MapValKind kind;
    char *str_data;
    unsigned long str_len;
    double point_x;
    double point_y;
    long long int_val;
    double f64_val;
    char bool_val;
    void *ptr_val;
    struct MapEntry *next;
} MapEntry;

static MapEntry *map_head = NULL;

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
        free(entry->str_data);
        entry->str_data = NULL;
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
    MapEntry **link = &map_head;
    while (*link != NULL) {
        MapEntry *entry = *link;
        if (entry->inst != inst) {
            link = &entry->next;
            continue;
        }
        *link = entry->next;
        release_value(inst, entry);
        free(entry->key_data);
        free(entry);
    }
    free(inst);
}

static MapEntry *find_entry(void *inst, const NaxusString *key) {
    if (key == NULL) {
        return NULL;
    }
    for (MapEntry *e = map_head; e != NULL; e = e->next) {
        if (e->inst == inst && naxus_str_eq(key, e->key_data, e->key_len)) {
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
        if (e->kind != MAP_VAL_STRING) {
            release_value(inst, e);
            e->kind = MAP_VAL_STRING;
        }
        char *new_val = copy_bytes(val->data, val->len);
        if (new_val == NULL) {
            return 1.0;
        }
        free(e->str_data);
        e->str_data = new_val;
        e->str_len = val->len;
        return 0.0;
    }
    e = (MapEntry *)calloc(1, sizeof(MapEntry));
    if (e == NULL) {
        return 1.0;
    }
    e->inst = inst;
    e->key_data = copy_bytes(key->data, key->len);
    e->str_data = copy_bytes(val->data, val->len);
    if (e->key_data == NULL || e->str_data == NULL) {
        free(e->key_data);
        free(e->str_data);
        free(e);
        return 1.0;
    }
    e->key_len = key->len;
    e->str_len = val->len;
    e->kind = MAP_VAL_STRING;
    e->next = map_head;
    map_head = e;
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
    e = (MapEntry *)calloc(1, sizeof(MapEntry));
    if (e == NULL) {
        return 1.0;
    }
    e->inst = inst;
    e->key_data = copy_bytes(key->data, key->len);
    if (e->key_data == NULL) {
        free(e);
        return 1.0;
    }
    e->key_len = key->len;
    e->kind = MAP_VAL_INT;
    e->int_val = val;
    e->next = map_head;
    map_head = e;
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
    static NaxusString view;
    view.data = e->str_data;
    view.len = e->str_len;
    (void)inst;
    return &view;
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
    e = (MapEntry *)calloc(1, sizeof(MapEntry));
    if (e == NULL) {
        return 1.0;
    }
    e->inst = inst;
    e->key_data = copy_bytes(key->data, key->len);
    if (e->key_data == NULL) {
        free(e);
        return 1.0;
    }
    e->key_len = key->len;
    e->kind = MAP_VAL_POINT;
    e->point_x = p->x;
    e->point_y = p->y;
    e->next = map_head;
    map_head = e;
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
    e = (MapEntry *)calloc(1, sizeof(MapEntry));
    if (e == NULL) {
        return NULL;
    }
    e->inst = inst;
    e->key_data = copy_bytes(key->data, key->len);
    if (e->key_data == NULL) {
        free(e);
        return NULL;
    }
    e->key_len = key->len;
    e->next = map_head;
    map_head = e;
    return e;
}

long long naxus_map_size(void *inst) {
    long long n = 0;
    for (MapEntry *e = map_head; e != NULL; e = e->next) {
        if (e->inst == inst) {
            n++;
        }
    }
    return n;
}

int naxus_map_has(void *inst, const NaxusString *key) {
    return find_entry(inst, key) != NULL;
}

static int remove_entry(void *inst, const NaxusString *key, MapEntry **out) {
    MapEntry **link = &map_head;
    while (*link != NULL) {
        MapEntry *e = *link;
        if (e->inst == inst && naxus_str_eq(key, e->key_data, e->key_len)) {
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
            free(e);
        }
        return NULL;
    }
    char *data = e->str_data;
    if (len != NULL) {
        *len = e->str_len;
    }
    free(e->key_data);
    free(e);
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
    free(e);
    return ptr;
}

int naxus_map_take_int(void *inst, const NaxusString *key, long long *out) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_INT) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            free(e);
        }
        return 0;
    }
    *out = e->int_val;
    free(e->key_data);
    free(e);
    return 1;
}

int naxus_map_take_f64(void *inst, const NaxusString *key, double *out) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_F64) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            free(e);
        }
        return 0;
    }
    *out = e->f64_val;
    free(e->key_data);
    free(e);
    return 1;
}

int naxus_map_take_bool(void *inst, const NaxusString *key, char *out) {
    MapEntry *e = NULL;
    if (!remove_entry(inst, key, &e) || e->kind != MAP_VAL_BOOL) {
        if (e != NULL) {
            release_value(inst, e);
            free(e->key_data);
            free(e);
        }
        return 0;
    }
    *out = e->bool_val;
    free(e->key_data);
    free(e);
    return 1;
}