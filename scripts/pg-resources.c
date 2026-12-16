// Isolated test instrumentation. Observe acquisitions in the generated module.
#include <assert.h>
#include <libpq-fe.h>
static int connections, results, quotes;

PGconn *check_PQconnectdb(const char *s) {
    PGconn *p = PQconnectdb(s);
    connections += p != NULL;
    return p;
}
void check_PQfinish(PGconn *p) {
    assert(p && connections > 0);
    --connections;
    PQfinish(p);
}
PGresult *check_PQexec(PGconn *p, const char *s) {
    PGresult *r = PQexec(p, s);
    results += r != NULL;
    return r;
}
PGresult *check_PQexecParams(PGconn *p, const char *s, int n, const Oid *types,
                             const char *const *values, const int *lengths,
                             const int *formats, int format) {
    PGresult *r = PQexecParams(p, s, n, types, values, lengths, formats, format);
    results += r != NULL;
    return r;
}
void check_PQclear(PGresult *r) {
    assert(r && results > 0);
    --results;
    PQclear(r);
}
char *check_PQescapeIdentifier(PGconn *p, const char *name, size_t len) {
    char *q = PQescapeIdentifier(p, name, len);
    quotes += q != NULL;
    return q;
}
void check_PQfreemem(void *q) {
    assert(q && quotes > 0);
    --quotes;
    PQfreemem(q);
}
__attribute__((destructor)) static void check_resources(void) {
    assert(!connections && !results && !quotes);
}
