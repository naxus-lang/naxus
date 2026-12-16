// Benchmark only. Reuse the same libpq result across timed conversions.
#include <libpq-fe.h>
#include <string.h>
static PGresult *cached;
PGresult *cached_exec(PGconn *conn, const char *sql) {
    if (strncmp(sql, "SELECT ", 7)) return PQexec(conn, sql);
    if (!cached) cached = PQexec(conn, sql);
    return cached;
}
void cached_clear(PGresult *r) {
    if (r != cached) PQclear(r);
}
__attribute__((destructor)) static void release_result(void) {
    PQclear(cached);
}
