#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <libpq-fe.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

PGconn *naxus_pg_connect(const NaxusString *conninfo) {
    if (conninfo == NULL || conninfo->data == NULL) {
        return NULL;
    }
    PGconn *conn = PQconnectdb(conninfo->data);
    if (conn == NULL) {
        return NULL;
    }
    if (PQstatus(conn) != CONNECTION_OK) {
        PQfinish(conn);
        return NULL;
    }
    return conn;
}

double naxus_pg_close(PGconn *conn) {
    if (conn != NULL) {
        PQfinish(conn);
    }
    return 0.0;
}

double naxus_pg_scalar(PGconn *conn, const NaxusString *sql) {
    if (conn == NULL || sql == NULL || sql->data == NULL) {
        return -1.0;
    }
    PGresult *res = PQexec(conn, sql->data);
    if (res == NULL) {
        return -1.0;
    }
    ExecStatusType st = PQresultStatus(res);
    if (st != PGRES_TUPLES_OK) {
        PQclear(res);
        return -1.0;
    }
    if (PQntuples(res) < 1 || PQnfields(res) < 1) {
        PQclear(res);
        return -1.0;
    }
    const char *val = PQgetvalue(res, 0, 0);
    if (val == NULL) {
        PQclear(res);
        return -1.0;
    }
    char *end = NULL;
    double out = strtod(val, &end);
    if (end == val) {
        PQclear(res);
        return -1.0;
    }
    PQclear(res);
    return out;
}

static double pg_exec_status(PGconn *conn, const char *sql) {
    if (conn == NULL || sql == NULL) {
        return -1.0;
    }
    PGresult *res = PQexec(conn, sql);
    if (res == NULL) {
        return -1.0;
    }
    ExecStatusType st = PQresultStatus(res);
    PQclear(res);
    if (st == PGRES_COMMAND_OK || st == PGRES_TUPLES_OK) {
        return 0.0;
    }
    return -1.0;
}

/* Compatibility symbols for the legacy scalar API use the same libpq handle. */
PGconn *naxus_pg_connection_open(const NaxusString *conninfo) {
    return naxus_pg_connect(conninfo);
}

double naxus_pg_connection_scalar(PGconn *conn, const NaxusString *sql) {
    return naxus_pg_scalar(conn, sql);
}

double naxus_pg_connection_close(PGconn *conn) {
    return conn == NULL ? -1.0 : naxus_pg_close(conn);
}

static int json_append_raw(char **buf, size_t *len, size_t *cap, const char *s) {
    if (s == NULL) {
        s = "";
    }
    size_t slen = strlen(s);
    if (slen == 0) {
        return 1;
    }
    while (*len + slen + 1 > *cap) {
        size_t new_cap = (*cap == 0) ? 256 : (*cap * 2);
        char *next = (char *)realloc(*buf, new_cap);
        if (next == NULL) {
            return 0;
        }
        *buf = next;
        *cap = new_cap;
    }
    memcpy(*buf + *len, s, slen);
    *len += slen;
    (*buf)[*len] = '\0';
    return 1;
}

static int json_append_json_string(char **buf, size_t *len, size_t *cap, const char *s) {
    if (!json_append_raw(buf, len, cap, "\"")) {
        return 0;
    }
    if (s == NULL) {
        s = "";
    }
    for (const char *p = s; *p != '\0'; p++) {
        if (*p == '"' || *p == '\\') {
            if (!json_append_raw(buf, len, cap, "\\")) {
                return 0;
            }
        }
        if ((unsigned char)*p < 32) {
            char escape[7];
            snprintf(escape, sizeof escape, "\\u%04x", (unsigned char)*p);
            if (!json_append_raw(buf, len, cap, escape)) return 0;
            continue;
        }
        char one[2] = {*p, '\0'};
        if (!json_append_raw(buf, len, cap, one)) {
            return 0;
        }
    }
    return json_append_raw(buf, len, cap, "\"");
}

// The caller owns the returned buffer. Keep numeric text as text.
static char *result_json(PGresult *res) {
    if (res == NULL) {
        return NULL;
    }
    if (PQresultStatus(res) != PGRES_TUPLES_OK) {
        PQclear(res);
        return NULL;
    }
    char *buf = NULL;
    size_t len = 0;
    size_t cap = 0;
    if (!json_append_raw(&buf, &len, &cap, "[")) {
        PQclear(res);
        free(buf);
        return NULL;
    }
    int nrows = PQntuples(res);
    int ncols = PQnfields(res);
    for (int r = 0; r < nrows; r++) {
        if (r > 0) {
            if (!json_append_raw(&buf, &len, &cap, ",")) {
                PQclear(res);
                free(buf);
                return NULL;
            }
        }
        if (!json_append_raw(&buf, &len, &cap, "{")) {
            PQclear(res);
            free(buf);
            return NULL;
        }
        for (int c = 0; c < ncols; c++) {
            if (c > 0) {
                if (!json_append_raw(&buf, &len, &cap, ",")) {
                    PQclear(res);
                    free(buf);
                    return NULL;
                }
            }
            const char *fname = PQfname(res, c);
            const char *val = PQgetvalue(res, r, c);
            if (!json_append_json_string(&buf, &len, &cap, fname) ||
                !json_append_raw(&buf, &len, &cap, ":")) {
                PQclear(res);
                free(buf);
                return NULL;
            }
            Oid type = PQftype(res, c);
            if (type == 20 || type == 21 || type == 23) { // int8, int2, int4
                if (!json_append_raw(&buf, &len, &cap, val)) {
                    PQclear(res);
                    free(buf);
                    return NULL;
                }
            } else {
                if (!json_append_json_string(&buf, &len, &cap, val)) {
                    PQclear(res);
                    free(buf);
                    return NULL;
                }
            }
        }
        if (!json_append_raw(&buf, &len, &cap, "}")) {
            PQclear(res);
            free(buf);
            return NULL;
        }
    }
    if (!json_append_raw(&buf, &len, &cap, "]")) {
        PQclear(res);
        free(buf);
        return NULL;
    }
    PQclear(res);
    return buf;
}

char *naxus_pg_ds_query_json(PGconn *conn, const NaxusString *sql) {
    return conn && sql && sql->data ? result_json(PQexec(conn, sql->data)) : NULL;
}

// A single parameter can carry an entire typed command as JSON.
char *naxus_pg_bound_rows(PGconn *conn, const NaxusString *sql, const NaxusString *value) {
    if (!conn || !sql || !sql->data || !value || !value->data ||
        memchr(value->data, 0, value->len)) return NULL;
    const char *values[] = {value->data};
    return result_json(PQexecParams(conn, sql->data, 1, NULL, values, NULL, NULL, 0));
}

double naxus_pg_execute(PGconn *conn, const NaxusString *sql) {
    if (!conn || !sql || !sql->data) return -1;
    PGresult *res = PQexecParams(conn, sql->data, 0, NULL, NULL, NULL, NULL, 0);
    if (!res) return -1;
    double result = PQresultStatus(res) == PGRES_COMMAND_OK ? 0 : -1;
    PQclear(res);
    return result;
}

double naxus_pg_ds_begin_request_txn(PGconn *conn) {
    if (conn == NULL) {
        return -1.0;
    }
    if (PQtransactionStatus(conn) != PQTRANS_IDLE) {
        return -2.0;
    }
    return pg_exec_status(conn, "BEGIN");
}

double naxus_pg_ds_end_request_txn(PGconn *conn, double commit_flag) {
    if (conn == NULL) {
        return -1.0;
    }
    PGTransactionStatusType status = PQtransactionStatus(conn);
    if (status != PQTRANS_INTRANS && status != PQTRANS_INERROR) {
        return -1.0;
    }
    if (status == PQTRANS_INERROR) {
        double result = pg_exec_status(conn, "ROLLBACK");
        return commit_flag != 0.0 ? -1.0 : result;
    }
    const char *sql = (commit_flag != 0.0) ? "COMMIT" : "ROLLBACK";
    return pg_exec_status(conn, sql);
}

/* A separate login is required. Table grants are managed by the database owner.
 * Default all transactions on this connection to read-only, including implicit
 * transactions. Never fall back to the writer on a connection error. */
PGconn *naxus_pg_connect_reader(const NaxusString *conninfo) {
    PGconn *conn = naxus_pg_connect(conninfo);
    if (!conn) return NULL;
    const char *superuser = PQparameterStatus(conn, "is_superuser");
    if (!superuser || strcmp(superuser, "off") != 0 ||
        pg_exec_status(conn, "SET default_transaction_read_only = on") != 0.0) {
        PQfinish(conn);
        return NULL;
    }
    // Reject a writer accidentally configured as the reader. Check the schema
    // served by this adapter, including privileges granted via role membership.
    const char check[] =
        "SELECT count(*) FROM pg_catalog.pg_class "
        "WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p','v','m','f') "
        "AND (pg_catalog.has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE') "
        "OR pg_catalog.has_any_column_privilege(oid,'INSERT,UPDATE'))";
    NaxusString statement = {check, sizeof(check) - 1};
    if (naxus_pg_scalar(conn, &statement) != 0.0) {
        PQfinish(conn);
        return NULL;
    }
    return conn;
}

/* The caller chooses a table, never a SQL fragment. */
static char *reader_statement(PGconn *conn, const NaxusString *table, const char *prefix) {
    if (!conn || !table || !table->data || !table->len ||
        memchr(table->data, '\0', table->len)) return NULL;
    char *name = PQescapeIdentifier(conn, table->data, table->len);
    if (!name) return NULL;
    size_t size = strlen(prefix) + strlen(name) + 1;
    char *sql = malloc(size);
    if (sql) snprintf(sql, size, "%s%s", prefix, name);
    PQfreemem(name);
    return sql;
}

double naxus_pg_count_rows(PGconn *conn, const NaxusString *table) {
    char *sql = reader_statement(conn, table, "SELECT count(*) FROM public.");
    if (!sql) return -1.0;
    NaxusString statement = {sql, strlen(sql)};
    double count = naxus_pg_scalar(conn, &statement);
    free(sql);
    return count;
}

/* The constant projection is "col1,col2:table". Quote each identifier
 * independently, even for callers that do not use the typed builder. */
static char *read_rows(PGconn *conn, const NaxusString *projection,
                       const NaxusString *field, const NaxusString *value) {
    if (!conn || !projection || !projection->data ||
        memchr(projection->data, '\0', projection->len)) return NULL;
    const char *start = projection->data;
    const char *end = start + projection->len;
    const char *sep = memchr(start, ':', projection->len);
    if (!sep || sep == start || sep + 1 == end) return NULL;

    char *prefix = NULL;
    char *rows = NULL;
    size_t len = 0, cap = 0;
    for (;;) {
        const char *next = memchr(start, ',', sep - start);
        if (!next) next = sep;
        if (next == start || !json_append_raw(&prefix, &len, &cap, len ? ", " : "SELECT ")) break;
        char *name = PQescapeIdentifier(conn, start, next - start);
        if (!name) break;
        int ok = json_append_raw(&prefix, &len, &cap, name);
        PQfreemem(name);
        if (!ok) break;
        if (next == sep) {
            if (!json_append_raw(&prefix, &len, &cap, " FROM public.")) break;
            NaxusString table = {sep + 1, end - sep - 1};
            char *sql = reader_statement(conn, &table, prefix);
            if (!sql) break;
            if (field && field->data && field->len && value) {
                char *column = PQescapeIdentifier(conn, field->data, field->len);
                if (column) {
                    size_t size = strlen(sql) + strlen(column) + 32;
                    char *filtered = malloc(size);
                    if (filtered) {
                        snprintf(filtered, size, "%s WHERE %s = $1", sql, column);
                        NaxusString statement = {filtered, strlen(filtered)};
                        rows = naxus_pg_bound_rows(conn, &statement, value);
                        free(filtered);
                    }
                    PQfreemem(column);
                }
            } else if (!field && !value) {
                NaxusString statement = {sql, strlen(sql)};
                rows = naxus_pg_ds_query_json(conn, &statement);
            }
            free(sql);
            break;
        }
        start = next + 1;
    }
    free(prefix);
    return rows;
}

char *naxus_pg_read_rows(PGconn *conn, const NaxusString *projection) {
    return read_rows(conn, projection, NULL, NULL);
}

char *naxus_pg_read_where(PGconn *conn, const NaxusString *projection,
                          const NaxusString *field, const NaxusString *value) {
    return read_rows(conn, projection, field, value);
}
