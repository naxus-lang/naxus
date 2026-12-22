#pragma once
#include "naxus_string.h"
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
typedef struct { double status; Text *body, *type; } Response;
typedef struct Allocation Allocation;
typedef struct {
    Allocation *owned;
    const Request *request;
    Response *response;
    jmp_buf failure;
    const char *settings[2];
    void *connections[2];
    int valid, transaction;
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
Word nx_app_invoke(const Request *, Response *);
extern Text *naxus_string_dup(const Text *);
extern Text *naxus_string_from_cstr(const char *);
extern void naxus_string_free(void *);
extern void *naxus_list_ptr_get(void *, long long);
extern long long naxus_list_ptr_len(void *);
extern void naxus_map_free(void *);
extern const Text *naxus_map_get_string(void *, const Text *);
