#include <stdlib.h>
#include <string.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

typedef struct KvNode {
    char *key_data;
    unsigned long key_len;
    char *val_data;
    unsigned long val_len;
    struct KvNode *next;
} KvNode;

static KvNode *kv_head = NULL;

static NaxusString kv_empty = { "", 0 };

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

static KvNode *find_node(const NaxusString *key) {
    if (key == NULL) {
        return NULL;
    }
    for (KvNode *n = kv_head; n != NULL; n = n->next) {
        if (naxus_str_eq(key, n->key_data, n->key_len)) {
            return n;
        }
    }
    return NULL;
}

double naxus_kv_set(const NaxusString *key, const NaxusString *val) {
    if (key == NULL || val == NULL) {
        return 1.0;
    }
    KvNode *n = find_node(key);
    if (n != NULL) {
        char *new_val = copy_bytes(val->data, val->len);
        if (new_val == NULL) {
            return 1.0;
        }
        free(n->val_data);
        n->val_data = new_val;
        n->val_len = val->len;
        return 0.0;
    }
    n = (KvNode *)calloc(1, sizeof(KvNode));
    if (n == NULL) {
        return 1.0;
    }
    n->key_data = copy_bytes(key->data, key->len);
    n->val_data = copy_bytes(val->data, val->len);
    if (n->key_data == NULL || n->val_data == NULL) {
        free(n->key_data);
        free(n->val_data);
        free(n);
        return 1.0;
    }
    n->key_len = key->len;
    n->val_len = val->len;
    n->next = kv_head;
    kv_head = n;
    return 0.0;
}

const NaxusString *naxus_kv_get(const NaxusString *key) {
    KvNode *n = find_node(key);
    if (n == NULL) {
        return &kv_empty;
    }
    static NaxusString view;
    view.data = n->val_data;
    view.len = n->val_len;
    return &view;
}

double naxus_kv_del(const NaxusString *key) {
    KvNode **pp = &kv_head;
    while (*pp != NULL) {
        KvNode *n = *pp;
        if (naxus_str_eq(key, n->key_data, n->key_len)) {
            *pp = n->next;
            free(n->key_data);
            free(n->val_data);
            free(n);
            return 1.0;
        }
        pp = &n->next;
    }
    return 0.0;
}