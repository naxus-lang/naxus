#pragma once
#include "naxus_http_reply.h"
#include <setjmp.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

// Native application boundary on LP64. Scalar slots carry a machine word,
// double bits or a borrowed address. No managed value outlives its request.
typedef uintptr_t Word;
typedef NaxusString Text;
typedef struct {
    const Text *method, *path, *query, *body;
    void *headers;
} Request;
typedef NxHttpResponse Response;
typedef struct Allocation Allocation;
typedef struct {
    Allocation *owned;
    const Request *request;
    Response *response;
    Word bare, redirect;
    jmp_buf failure;
    const char *settings[2];
    void *connections[2];
    int valid, transaction;
    const char *decode_error;
    const void *path_params, *captures;
    void *pairs;
    int ordered;
    void *subscriptions;
    void (*unsubscribe)(void *);
    void (*rollback)(void *);
} Context;

typedef struct { const Text *key; size_t offset; int kind; } Field;
static inline const Text *text(Word ptr) { return (const Text *)ptr; }
static inline const char *bytes(Word ptr) { return text(ptr)->data; }
static inline Word real(double d) { Word v; memcpy(&v, &d, 8); return v; }
static inline double number(Word w) { double v; memcpy(&v, &w, 8); return v; }
_Noreturn void nx_app_abort(Context *);
void *nx_app_keep(Context *, void *, void (*)(void *));
void *nx_app_alloc(Context *, size_t);
Word nx_app_string(Context *, const char *);
Word nx_app_rows(Context *);
void nx_app_push(Context *, Word, Word *);
Word nx_app_push_text(Context *, Word, Word);
Word nx_app_encode(Context *, Word, Word, Word, Word);
Word nx_app_push_record(Context *, Word, Word, Word, Word);
Word nx_app_replace_record(Context *, Word, Word, Word, Word, Word);
Word nx_app_copy_record(Context *, Word, Word, Word);
Word nx_app_encode_tree(Context *, Word, Word, Word);
Word nx_app_decode(Context *, Word, Word, Word);
Word nx_app_decode_tree(Context *, Word, Word, Word, Word, Word);
Word nx_app_decode_checked(Context *, Word, Word, Word, Word, Word);
Word nx_app_json_container(Context *, Word);
Word nx_app_decode_input(Context *, Word, Word, Word, Word);
Word nx_app_decode_input_rules(Context *, Word, Word, Word, Word, Word);
Word nx_app_decode_error(Context *);
Word nx_app_input_state(Context *, Word);
Word nx_app_path_param(Context *, Word);
Word nx_app_pairs_begin(Context *, Word, Word, Word);
Word nx_app_pair(Context *, Word, Word, Word, Word, Word, Word);
Word nx_app_query_values(Context *);
Word nx_app_path_begin(Context *);
Word nx_app_capture(Context *, Word, Word, Word, Word, Word, Word);
Word nx_app_path_commit(Context *);
Word nx_app_query_valid(Context *, Word);
Word nx_app_query_count(Context *, Word, Word);
Word nx_app_query_at(Context *, Word, Word, Word);
Word nx_app_query_int(Context *, Word, Word);
Word nx_app_query_status(Context *, Word, Word);
Word nx_app_at(Context *, Word, Word);
Word nx_app_length(Context *, Word);
Word nx_app_invoke(const Request *, Response *);
extern Text *naxus_string_dup(const Text *);
extern Text *naxus_string_from_cstr(const char *);
extern void naxus_string_free(void *);
extern void *naxus_list_ptr_get(void *, long long);
extern long long naxus_list_ptr_len(void *);
extern void naxus_map_free(void *);
extern const Text *naxus_map_get_string(void *, const Text *);
