// Exercise the installed archive ABI, including JSON's borrowed inputs and
// the scratch allocator used during a compiler invocation.
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "naxus_string.h"

typedef struct NaxusJsonValue Value;
extern Value *naxus_json_parse_value(const char *);
extern void naxus_json_free(Value *);
extern NaxusString *naxus_json_decimal(const Value *);
extern int naxus_json_fill_list_decimal(const Value *, void *);
extern int naxus_json_fill_map_decimal(const Value *, void *);
extern void *naxus_list_string_new(void);
extern const char *naxus_list_string_get_cstr(void *, long long);
extern void naxus_list_string_free(void *);
extern void *naxus_map_new(void);
extern const NaxusString *naxus_map_get_string(void *, const NaxusString *);
extern void naxus_map_free(void *);
extern void naxus_string_free(NaxusString *);
extern NaxusString *naxus_decimal_from_int(uint64_t, int);
extern void nx_text_scratch_open(void);
extern void nx_text_scratch_close(void);

int main(void) {
    nx_text_scratch_open();
    NaxusString *max = naxus_decimal_from_int(UINT64_MAX, 0);
    assert(max && !strcmp(max->data, "18446744073709551615"));
    naxus_string_free(max);
    Value *bad = naxus_json_parse_value("1e2");
    assert(bad && !naxus_json_decimal(bad));
    naxus_json_free(bad);
    Value *array = naxus_json_parse_value("[9007199254740993,\"-001.2300\"]");
    Value *object = naxus_json_parse_value("{\"n\":-999999999999999999.0100}");
    void *list = naxus_list_string_new();
    void *map = naxus_map_new();
    assert(!naxus_json_fill_list_decimal(array, list));
    assert(!naxus_json_fill_map_decimal(object, map));
    naxus_json_free(array);
    naxus_json_free(object);
    nx_text_scratch_close();
    assert(!strcmp(naxus_list_string_get_cstr(list, 0), "9007199254740993"));
    assert(!strcmp(naxus_list_string_get_cstr(list, 1), "-1.23"));
    NaxusString key = {"n", 1};
    const NaxusString *v = naxus_map_get_string(map, &key);
    assert(v && !strcmp(v->data, "-999999999999999999.01"));
    naxus_list_string_free(list);
    naxus_map_free(map);
    return 0;
}
