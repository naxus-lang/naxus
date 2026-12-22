// Synchronous connections are request-local. The async web adapter delegates
// lease admission, cancellation, transaction pinning and reset to the SDK pool.
#include "naxus_application.h"
#include <errno.h>
#include <libpq-fe.h>
#include <stdio.h>
#ifdef NX_WEB_POOL
extern PGresult *nxpq_run(const char *, const char *, int64_t);
extern double nxpq_begin(void), nxpq_commit(void), nxpq_rollback(void);
#else
static void disconnect(void *p) { PQfinish(p); }
// Match QueryDb.readerAllowed before the first query on each reader lease.
static int reader_allowed(PGconn *db) {
    const char *encoding = PQparameterStatus(db, "client_encoding");
    const char *role = PQparameterStatus(db, "is_superuser");
    if (!encoding || strcmp(encoding, "UTF8") || !role || strcmp(role, "off")) return 0;
    PGresult *r = PQexec(db, "SET default_transaction_read_only = on");
    int ok = r && PQresultStatus(r) == PGRES_COMMAND_OK;
    PQclear(r);
    if (!ok) return 0;
    r = PQexec(db, "SELECT count(*) FROM pg_catalog.pg_class"
                   " WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p','v','m','f')"
                   " AND (pg_catalog.has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE')"
                   " OR pg_catalog.has_any_column_privilege(oid,'INSERT,UPDATE'))");
    ok = r && PQresultStatus(r) == PGRES_TUPLES_OK && PQntuples(r) == 1 &&
         !strcmp(PQgetvalue(r, 0, 0), "0");
    PQclear(r);
    return ok;
}
static PGconn *connection(Context *c, int reader) {
    if (!c->connections[reader]) {
        PGconn *db = PQconnectdb(c->settings[reader] ? c->settings[reader] : "");
        c->connections[reader] = nx_app_keep(c, db, disconnect);
        if (PQstatus(db) != CONNECTION_OK || (reader && !reader_allowed(db))) nx_app_abort(c);
    }
    return c->connections[reader];
}
#endif

static void clear(void *ptr) { PQclear(ptr); }
static PGresult *query(Context *c, int reader, const char *sql, const char *param) {
#ifdef NX_WEB_POOL
    (void)reader;
    PGresult *r = nxpq_run(sql, param, !!param);
#else
    PGconn *db = connection(c, reader);
    PGresult *r = param ? PQexecParams(db, sql, 1, NULL, &param, NULL, NULL, 0) : PQexec(db, sql);
#endif
    nx_app_keep(c, r, clear);
    if (PQresultStatus(r) != PGRES_TUPLES_OK && PQresultStatus(r) != PGRES_COMMAND_OK)
        nx_app_abort(c);
    return r;
}

Word nx_app_settings(Context *c, Word info, Word reader) {
    c->settings[!!reader] = bytes(info);
    return 0;
}
static void rollback(void *ptr) {
    Context *c = ptr;
    c->transaction = 0;
#ifdef NX_WEB_POOL
    nxpq_rollback();
#else
    PGresult *r = PQexec(c->connections[0], "ROLLBACK");
    if (r) PQclear(r);
#endif
}
Word nx_app_begin(Context *c) {
    if (c->transaction) nx_app_abort(c);
#ifdef NX_WEB_POOL
    if (nxpq_begin() != 0) nx_app_abort(c);
#else
    query(c, 0, "BEGIN", NULL);
#endif
    c->transaction = 1;
    c->rollback = rollback;
    return 0;
}
Word nx_app_end(Context *c, Word failed) {
    if (!c->transaction) return 0;
    if (failed) rollback(c);
    else {
#ifdef NX_WEB_POOL
        c->transaction = 0;
        if (nxpq_commit() != 0) nx_app_abort(c);
#else
        PGresult *r = query(c, 0, "COMMIT", NULL);
        if (strcmp(PQcmdStatus(r), "COMMIT")) nx_app_abort(c);
        c->transaction = 0;
#endif
    }
    return 0;
}

Word nx_app_sql(Context *c, Word sql, Word param, Word reader) {
    PGresult *r = query(c, reader, bytes(sql), param ? bytes(param) : NULL);
    if (!PQntuples(r) || !PQnfields(r) || PQgetisnull(r, 0, 0)) return real(-1);
    return real(strtod(PQgetvalue(r, 0, 0), NULL));
}
Word nx_app_count(Context *c, Word name) {
    const char *s = bytes(name);
    size_t n = text(name)->len;
    if (!n || n > 1024 || strlen(s) != n) nx_app_abort(c);
    char *sql = nx_app_alloc(c, n * 2 + 32);
    strcpy(sql, "SELECT count(*) FROM \"");
    char *p = sql + strlen(sql);
    while (*s) {
        if (*s == '"') *p++ = '"';
        *p++ = *s++;
    }
    *p = '"';
    PGresult *r = query(c, 1, sql, NULL);
    if (PQntuples(r) != 1) nx_app_abort(c);
    return real(strtod(PQgetvalue(r, 0, 0), NULL));
}
Word nx_app_select(Context *c, Word sql, Word param, Word reader, Word schema, Word count) {
    PGresult *r = query(c, reader, bytes(sql), param ? bytes(param) : NULL);
    Field *fields = (Field *)schema;
    Word list = nx_app_rows(c);
    if (PQnfields(r) != (int)count) nx_app_abort(c);
    for (int i = 0; i < PQntuples(r); i++) {
        Word *row = calloc(count, sizeof *row);
        nx_app_push(c, list, row);
        for (int j = 0; j < (int)count; j++) {
            if (PQgetisnull(r, i, j)) nx_app_abort(c);
            char *s = PQgetvalue(r, i, j), *end;
            if (fields[j].kind == 0) row[j] = nx_app_string(c, s);
            else if (fields[j].kind == 1) {
                errno = 0;
                row[j] = strtoll(s, &end, 10);
                if (end == s || *end || errno) nx_app_abort(c);
            } else nx_app_abort(c);
        }
    }
    return list;
}
