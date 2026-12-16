#include <ctype.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct NaxusJsonValue NaxusJsonValue;

typedef enum {
    NX_JSON_NULL = 0,
    NX_JSON_STRING,
    NX_JSON_NUMBER,
    NX_JSON_BOOL,
    NX_JSON_OBJECT,
    NX_JSON_ARRAY,
} NaxusJsonKind;

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

extern int naxus_list_string_push_cstr(void *list, const char *cstr);
extern int naxus_list_int_push(void *list, long long value);
extern double naxus_map_set_string(void *inst, const NaxusString *key, const NaxusString *val);
extern double naxus_map_set_int(void *inst, const NaxusString *key, long long val);

struct NaxusJsonValue {
    NaxusJsonKind kind;
    union {
        char *str;
        int boolean;
        struct {
            char **keys;
            NaxusJsonValue **values;
            size_t len;
        } obj;
        struct {
            NaxusJsonValue **values;
            size_t len;
        } arr;
    } as;
};

static const char *skip_ws(const char *p) {
    while (*p && isspace((unsigned char)*p)) {
        p++;
    }
    return p;
}

static NaxusJsonValue *json_new(void) {
    NaxusJsonValue *v = (NaxusJsonValue *)calloc(1, sizeof(NaxusJsonValue));
    return v;
}

static void json_free(NaxusJsonValue *v) {
    if (v == NULL) {
        return;
    }
    switch (v->kind) {
    case NX_JSON_STRING:
    case NX_JSON_NUMBER:
        free(v->as.str);
        break;
    case NX_JSON_OBJECT:
        for (size_t i = 0; i < v->as.obj.len; i++) {
            free(v->as.obj.keys[i]);
            json_free(v->as.obj.values[i]);
        }
        free(v->as.obj.keys);
        free(v->as.obj.values);
        break;
    case NX_JSON_ARRAY:
        for (size_t i = 0; i < v->as.arr.len; i++) {
            json_free(v->as.arr.values[i]);
        }
        free(v->as.arr.values);
        break;
    default:
        break;
    }
    free(v);
}

static int parse_string(const char **inp, char **out) {
    const char *p = *inp;
    if (*p != '"') {
        return 0;
    }
    p++;
    size_t cap = 32;
    size_t len = 0;
    char *buf = (char *)malloc(cap);
    if (buf == NULL) {
        return 0;
    }
    while (*p && *p != '"') {
        char c = *p++;
        if (c == '\\') {
            c = *p++;
            if (c == 'u') {
                unsigned code = 0;
                for (int j = 0; j < 4; ++j) {
                    unsigned char digit = (unsigned char)*p;
                    if (!isxdigit(digit)) { free(buf); return 0; }
                    code = code * 16 + (isdigit(digit) ? digit - '0' : tolower(digit) - 'a' + 10);
                    p++;
                }
                if (code == 0 || (code >= 0xd800 && code <= 0xdfff)) { free(buf); return 0; }
                if (len + 4 >= cap) {
                    cap *= 2;
                    char *next = realloc(buf, cap);
                    if (!next) { free(buf); return 0; }
                    buf = next;
                }
                if (code >= 2048) buf[len++] = 0xe0 | (code >> 12);
                if (code >= 128) {
                    buf[len++] = (code >= 2048 ? 0x80 : 0xc0) | ((code >> 6) & 63);
                    c = 0x80 | (code & 63);
                } else c = (char)code;
            } else {
                switch (c) {
                case 'n': c = '\n'; break;
                case 'r': c = '\r'; break;
                case 't': c = '\t'; break;
                case 'f': c = '\f'; break;
                case 'b': c = '\b'; break;
                case '"': case '\\': case '/': break;
                default: free(buf); return 0;
                }
            }
        }
        if (len + 1 >= cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (nb == NULL) {
                free(buf);
                return 0;
            }
            buf = nb;
        }
        buf[len++] = c;
    }
    if (*p != '"') {
        free(buf);
        return 0;
    }
    p++;
    buf[len] = '\0';
    *out = buf;
    *inp = p;
    return 1;
}

// Retain the original digits until the destination type is known.
static char *parse_number(const char **inp) {
    const char *p = *inp;
    if (*p == '-') ++p;
    if (!isdigit((unsigned char)*p)) return NULL;
    if (*p == '0') ++p;
    else while (isdigit((unsigned char)*p)) ++p;
    if (*p == '.') {
        ++p;
        if (!isdigit((unsigned char)*p)) return NULL;
        while (isdigit((unsigned char)*p)) ++p;
    }
    if (*p == 'E' || *p == 'e') {
        ++p;
        if (*p == '-' || *p == '+') ++p;
        if (!isdigit((unsigned char)*p)) return NULL;
        while (isdigit((unsigned char)*p)) ++p;
    }
    size_t len = p-*inp;
    char *raw = malloc(len+1);
    if (!raw) return NULL;
    memcpy(raw,*inp,len);
    raw[len] = '\0';
    *inp = p;
    return raw;
}

static NaxusJsonValue *parse_value(const char **inp);

static NaxusJsonValue *parse_array(const char **inp) {
    const char *p = skip_ws(*inp);
    if (*p != '[') {
        return NULL;
    }
    p++;
    NaxusJsonValue *arr = json_new();
    if (arr == NULL) {
        return NULL;
    }
    arr->kind = NX_JSON_ARRAY;
    p = skip_ws(p);
    if (*p == ']') {
        *inp = p + 1;
        return arr;
    }
    for (;;) {
        NaxusJsonValue *el = parse_value(&p);
        if (el == NULL) {
            json_free(arr);
            return NULL;
        }
        size_t n = arr->as.arr.len;
        NaxusJsonValue **vals =
            n < SIZE_MAX / sizeof(NaxusJsonValue *) ? realloc(arr->as.arr.values, (n + 1) * sizeof(NaxusJsonValue *)) : NULL;
        if (vals == NULL) {
            json_free(el);
            json_free(arr);
            return NULL;
        }
        arr->as.arr.values = vals;
        arr->as.arr.values[n] = el;
        arr->as.arr.len = n + 1;
        p = skip_ws(p);
        if (*p == ',') {
            p++;
            continue;
        }
        if (*p == ']') {
            *inp = p + 1;
            return arr;
        }
        json_free(arr);
        return NULL;
    }
}

static NaxusJsonValue *parse_object(const char **inp) {
    const char *p = skip_ws(*inp);
    if (*p != '{') {
        return NULL;
    }
    p++;
    NaxusJsonValue *obj = json_new();
    if (obj == NULL) {
        return NULL;
    }
    obj->kind = NX_JSON_OBJECT;
    p = skip_ws(p);
    if (*p == '}') {
        *inp = p + 1;
        return obj;
    }
    for (;;) {
        p = skip_ws(p);
        char *key = NULL;
        if (!parse_string(&p, &key)) {
            json_free(obj);
            return NULL;
        }
        p = skip_ws(p);
        if (*p != ':') {
            free(key);
            json_free(obj);
            return NULL;
        }
        p++;
        NaxusJsonValue *val = parse_value(&p);
        if (val == NULL) {
            free(key);
            json_free(obj);
            return NULL;
        }
        size_t n = obj->as.obj.len;
        // Publish each successful resize immediately. The length changes only
        // once both arrays own their new slot, so cleanup sees a valid prefix.
        char **keys = n < SIZE_MAX / sizeof(*keys)
            ? realloc(obj->as.obj.keys, (n + 1) * sizeof(*keys)) : NULL;
        if (keys) obj->as.obj.keys = keys;
        NaxusJsonValue **vals =
            keys ? realloc(obj->as.obj.values, (n + 1) * sizeof(*vals)) : NULL;
        if (keys == NULL || vals == NULL) {
            free(key);
            json_free(val);
            json_free(obj);
            return NULL;
        }
        obj->as.obj.values = vals;
        obj->as.obj.keys[n] = key;
        obj->as.obj.values[n] = val;
        obj->as.obj.len = n + 1;
        p = skip_ws(p);
        if (*p == ',') {
            p++;
            continue;
        }
        if (*p == '}') {
            *inp = p + 1;
            return obj;
        }
        json_free(obj);
        return NULL;
    }
}

static NaxusJsonValue *parse_value(const char **inp) {
    const char *p = skip_ws(*inp);
    if (*p == '"') {
        NaxusJsonValue *v = json_new();
        if (v == NULL) {
            return NULL;
        }
        v->kind = NX_JSON_STRING;
        if (!parse_string(&p, &v->as.str)) {
            json_free(v);
            return NULL;
        }
        *inp = p;
        return v;
    }
    if (strncmp(p, "null", 4) == 0) {
        *inp = p + 4;
        NaxusJsonValue *v = json_new();
        if (v == NULL) {
            return NULL;
        }
        v->kind = NX_JSON_NULL;
        return v;
    }
    if (strncmp(p, "true", 4) == 0) {
        *inp = p + 4;
        NaxusJsonValue *v = json_new();
        v->kind = NX_JSON_BOOL;
        v->as.boolean = 1;
        return v;
    }
    if (strncmp(p, "false", 5) == 0) {
        *inp = p + 5;
        NaxusJsonValue *v = json_new();
        v->kind = NX_JSON_BOOL;
        v->as.boolean = 0;
        return v;
    }
    if (*p == '{') {
        NaxusJsonValue *o = parse_object(inp);
        return o;
    }
    if (*p == '[') {
        NaxusJsonValue *a = parse_array(inp);
        return a;
    }
    if (*p == '-' || isdigit((unsigned char)*p)) {
        NaxusJsonValue *v = json_new();
        if (!v) return NULL;
        v->kind = NX_JSON_NUMBER;
        v->as.str = parse_number(&p);
        if (!v->as.str) { json_free(v); return NULL; }
        *inp = p;
        return v;
    }
    return NULL;
}

NaxusJsonValue *naxus_json_parse(const char *text) {
    if (text == NULL) {
        return NULL;
    }
    const char *p = skip_ws(text);
    NaxusJsonValue *v = parse_value(&p);
    if (v == NULL) {
        return NULL;
    }
    p = skip_ws(p);
    if (*p != '\0') {
        json_free(v);
        return NULL;
    }
    if (v->kind != NX_JSON_OBJECT) {
        json_free(v);
        return NULL;
    }
    return v;
}

NaxusJsonValue *naxus_json_parse_value(const char *text) {
    if (text == NULL) {
        return NULL;
    }
    const char *p = skip_ws(text);
    NaxusJsonValue *v = parse_value(&p);
    if (v == NULL) {
        return NULL;
    }
    p = skip_ws(p);
    if (*p != '\0') {
        json_free(v);
        return NULL;
    }
    return v;
}

void naxus_json_free(NaxusJsonValue *v) {
    json_free(v);
}

static const NaxusJsonValue *object_get(const NaxusJsonValue *obj, const char *key) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT || key == NULL) {
        return NULL;
    }
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        if (strcmp(obj->as.obj.keys[i], key) == 0) {
            return obj->as.obj.values[i];
        }
    }
    return NULL;
}

int naxus_json_object_unknown_key(
    const NaxusJsonValue *obj,
    const char *const *allowed,
    size_t allowed_len) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT) {
        return 1;
    }
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        const char *k = obj->as.obj.keys[i];
        int ok = 0;
        for (size_t j = 0; j < allowed_len; j++) {
            if (strcmp(k, allowed[j]) == 0) {
                ok = 1;
                break;
            }
        }
        if (!ok) {
            return 1;
        }
    }
    return 0;
}

/* 0 = missing/null (nullable), 1 = ok, -1 = error */
static int atom_for_field(
    const NaxusJsonValue *obj,
    const char *key,
    int nullable,
    const NaxusJsonValue **out) {
    const NaxusJsonValue *v = object_get(obj, key);
    if (v == NULL) {
        if (nullable) {
            *out = NULL;
            return 0;
        }
        return -1;
    }
    if (v->kind == NX_JSON_NULL) {
        if (nullable) {
            *out = NULL;
            return 0;
        }
        return -1;
    }
    *out = v;
    return 1;
}

int naxus_json_value_kind(const NaxusJsonValue *v) {
    if (v == NULL) {
        return NX_JSON_NULL;
    }
    return (int)v->kind;
}

extern NaxusString *naxus_decimal_parse(const NaxusString *s);

NaxusString *naxus_json_decimal(const NaxusJsonValue *v) {
    if (!v || (v->kind != NX_JSON_STRING && v->kind != NX_JSON_NUMBER)) return NULL;
    NaxusString raw = {v->as.str,strlen(v->as.str)};
    return naxus_decimal_parse(&raw);
}

int naxus_json_fill_list_decimal(const NaxusJsonValue *arr, void *list) {
    if (!arr || !list || arr->kind != NX_JSON_ARRAY) return -1;
    for (size_t i = 0; i < arr->as.arr.len; ++i) {
        NaxusString *val = naxus_json_decimal(arr->as.arr.values[i]);
        if (!val) return -1;
        int ok = naxus_list_string_push_cstr(list,val->data);
        free(val);
        if (!ok) return -1;
    }
    return 0;
}

int naxus_json_fill_map_decimal(const NaxusJsonValue *obj, void *map) {
    if (!obj || !map || obj->kind != NX_JSON_OBJECT) return -1;
    for (size_t i = 0; i < obj->as.obj.len; ++i) {
        const char *name = obj->as.obj.keys[i];
        NaxusString key = {name,strlen(name)};
        NaxusString *val = naxus_json_decimal(obj->as.obj.values[i]);
        if (!val) return -1;
        double status = naxus_map_set_string(map,&key,val);
        free(val);
        if (status != 0.0) return -1;
    }
    return 0;
}

double naxus_json_value_as_number(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_NUMBER) {
        return strtod(v->as.str, NULL);
    }
    return 0.0;
}

int naxus_json_value_as_bool(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_BOOL) {
        return v->as.boolean;
    }
    return 0;
}

const char *naxus_json_value_as_cstr(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_STRING && v->as.str != NULL) {
        return v->as.str;
    }
    return NULL;
}

const NaxusJsonValue *naxus_json_value_as_object(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_OBJECT) {
        return v;
    }
    return NULL;
}

const NaxusJsonValue *naxus_json_object_field(const NaxusJsonValue *obj, const char *key) {
    return object_get(obj, key);
}

const NaxusJsonValue *naxus_json_value_as_array(const NaxusJsonValue *v) {
    if (v != NULL && v->kind == NX_JSON_ARRAY) {
        return v;
    }
    return NULL;
}

long long naxus_json_array_len(const NaxusJsonValue *arr) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY) {
        return 0;
    }
    return (long long)arr->as.arr.len;
}

const NaxusJsonValue *naxus_json_array_at(const NaxusJsonValue *arr, long long index) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY || index < 0) {
        return NULL;
    }
    if ((size_t)index >= arr->as.arr.len) {
        return NULL;
    }
    return arr->as.arr.values[(size_t)index];
}

/* 0 = ok, -1 = 型不正 */
int naxus_json_fill_list_string(const NaxusJsonValue *arr, void *list) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY || list == NULL) {
        return -1;
    }
    for (size_t i = 0; i < arr->as.arr.len; i++) {
        const char *s = naxus_json_value_as_cstr(arr->as.arr.values[i]);
        if (s == NULL) {
            return -1;
        }
        if (!naxus_list_string_push_cstr(list, s)) return -1;
    }
    return 0;
}

static int json_number_to_i64(const NaxusJsonValue *v, long long *out) {
    if (v == NULL || v->kind != NX_JSON_NUMBER) {
        return 0;
    }
    double n = strtod(v->as.str, NULL);
    if (n < (double)LLONG_MIN || n > (double)LLONG_MAX) {
        return 0;
    }
    if (n != (double)(long long)n) {
        return 0;
    }
    *out = (long long)n;
    return 1;
}

int naxus_json_fill_list_int(const NaxusJsonValue *arr, void *list) {
    if (arr == NULL || arr->kind != NX_JSON_ARRAY || list == NULL) {
        return -1;
    }
    for (size_t i = 0; i < arr->as.arr.len; i++) {
        long long n;
        if (!json_number_to_i64(arr->as.arr.values[i], &n)) {
            return -1;
        }
        if (!naxus_list_int_push(list, n)) return -1;
    }
    return 0;
}

int naxus_json_fill_map_int(const NaxusJsonValue *obj, void *map_inst) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT || map_inst == NULL) {
        return -1;
    }
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        const char *key = obj->as.obj.keys[i];
        long long n;
        if (key == NULL || !json_number_to_i64(obj->as.obj.values[i], &n)) {
            return -1;
        }
        NaxusString k;
        k.data = key;
        k.len = strlen(key);
        if (naxus_map_set_int(map_inst, &k, n) != 0.0) {
            return -1;
        }
    }
    return 0;
}

int naxus_json_fill_map_string(const NaxusJsonValue *obj, void *map_inst) {
    if (obj == NULL || obj->kind != NX_JSON_OBJECT || map_inst == NULL) {
        return -1;
    }
    for (size_t i = 0; i < obj->as.obj.len; i++) {
        const char *key = obj->as.obj.keys[i];
        const char *val = naxus_json_value_as_cstr(obj->as.obj.values[i]);
        if (key == NULL || val == NULL) {
            return -1;
        }
        NaxusString k;
        NaxusString v;
        k.data = key;
        k.len = strlen(key);
        v.data = val;
        v.len = strlen(val);
        if (naxus_map_set_string(map_inst, &k, &v) != 0.0) {
            return -1;
        }
    }
    return 0;
}
// Offsets are computed by LLVM from the target layout. Encoding borrows rows.
#include <stdio.h>
#include <math.h>
typedef struct { const NaxusString *key; size_t offset; int kind; } JsonField;
typedef struct { char *data; size_t len, cap; } JsonWriter;
extern long long naxus_list_ptr_len(void *);
extern void *naxus_list_ptr_get(void *, long long);
extern NaxusString *naxus_string_from_owned_cstr(char *);

static void write_byte(JsonWriter *w, char byte) {
    if (w->len == w->cap) {
        if (w->cap > (size_t)-1 / 2) abort();
        w->cap = w->cap ? 2 * w->cap : 128;
        w->data = realloc(w->data, w->cap);
        if (!w->data) abort();
    }
    w->data[w->len++] = byte;
}

static void write_text(JsonWriter *w, const char *text) {
    while (*text) write_byte(w, *text++);
}

static void write_quoted(JsonWriter *w, const NaxusString *s) {
    write_byte(w, '"');
    for (size_t i = 0; s && i < s->len; ++i) {
        unsigned char ch = s->data[i];
        if (ch < 32) {
            char escape[7];
            snprintf(escape, sizeof escape, "\\u%04x", ch);
            write_text(w, escape);
        } else {
            if (ch == '"' || ch == '\\') write_byte(w, '\\');
            write_byte(w, ch);
        }
    }
    write_byte(w, '"');
}

NaxusString *naxus_json_encode(void *value, int list, const JsonField *fields, size_t n) {
    JsonWriter w = {0};
    long long len = list ? naxus_list_ptr_len(value) : 1;
    if (list) write_byte(&w, '[');
    for (long long i = 0; i < len; ++i) {
        if (i) write_byte(&w, ',');
        write_byte(&w, '{');
        const char *row = list ? naxus_list_ptr_get(value, i) : value;
        for (size_t j = 0; j < n; ++j) {
            const void *field = row + fields[j].offset;
            if (j) write_byte(&w, ',');
            write_quoted(&w, fields[j].key);
            write_byte(&w, ':');
            char number[64];
            switch (fields[j].kind) {
            case 0: write_quoted(&w, *(const NaxusString *const *)field); break;
            case 1:
                snprintf(number, sizeof number, "%lld", *(const long long *)field);
                write_text(&w, number);
                break;
            case 2: {
                double d = *(const double *)field;
                snprintf(number, sizeof number, "%.17g", d);
                write_text(&w, isfinite(d) ? number : "null");
                break;
            }
            case 3: write_text(&w, *(const unsigned char *)field ? "true" : "false"); break;
            default: abort();
            }
        }
        write_byte(&w, '}');
    }
    if (list) write_byte(&w, ']');
    write_byte(&w, 0);
    return naxus_string_from_owned_cstr(w.data);
}

NaxusString *naxus_json_quote(const NaxusString *s) {
    // At most six output bytes per byte, plus two quotes and the terminator.
    if (!s || s->len > (SIZE_MAX - 3) / 6) return NULL;
    size_t capacity = 6 * s->len + 3;
    JsonWriter w = {malloc(capacity), 0, capacity};
    if (!w.data) return NULL;
    write_quoted(&w, s);
    write_byte(&w, 0);
    return naxus_string_from_owned_cstr(w.data);
}
