#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <libpq-fe.h>

typedef struct NaxusString {
    const char *data;
    unsigned long len;
} NaxusString;

typedef struct NaxusPgConnection {
    PGconn *conn;
} NaxusPgConnection;

typedef struct NaxusPgDsState {
    void *owner;
    NaxusPgConnection *connection;
    int ds_open;
    int txn_depth;
} NaxusPgDsState;

#define NAXUS_PG_DS_MAX_SLOTS 8
static NaxusPgDsState g_ds_slots[NAXUS_PG_DS_MAX_SLOTS];

static NaxusPgDsState *ds_find(void *owner) {
    if (owner == NULL) {
        return NULL;
    }
    for (int i = 0; i < NAXUS_PG_DS_MAX_SLOTS; i++) {
        if (g_ds_slots[i].owner == owner) {
            return &g_ds_slots[i];
        }
    }
    return NULL;
}

static NaxusPgDsState *ds_alloc(void *owner) {
    NaxusPgDsState *existing = ds_find(owner);
    if (existing != NULL) {
        return existing;
    }
    for (int i = 0; i < NAXUS_PG_DS_MAX_SLOTS; i++) {
        if (g_ds_slots[i].owner == NULL) {
            g_ds_slots[i].owner = owner;
            g_ds_slots[i].connection = NULL;
            g_ds_slots[i].ds_open = 0;
            g_ds_slots[i].txn_depth = 0;
            return &g_ds_slots[i];
        }
    }
    return NULL;
}

static PGconn *ds_pgconn(NaxusPgDsState *st) {
    if (st == NULL || st->connection == NULL || st->connection->conn == NULL) {
        return NULL;
    }
    return st->connection->conn;
}

void *naxus_pg_connect(const NaxusString *conninfo) {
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

double naxus_pg_close(void *conn) {
    if (conn != NULL) {
        PQfinish((PGconn *)conn);
    }
    return 0.0;
}

double naxus_pg_scalar(void *conn, const NaxusString *sql) {
    if (conn == NULL || sql == NULL || sql->data == NULL) {
        return -1.0;
    }
    PGresult *res = PQexec((PGconn *)conn, sql->data);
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

NaxusPgConnection *naxus_pg_connection_open(const NaxusString *conninfo) {
    void *raw = naxus_pg_connect(conninfo);
    if (raw == NULL) {
        return NULL;
    }
    NaxusPgConnection *out = (NaxusPgConnection *)malloc(sizeof(NaxusPgConnection));
    if (out == NULL) {
        naxus_pg_close(raw);
        return NULL;
    }
    out->conn = (PGconn *)raw;
    return out;
}

double naxus_pg_connection_scalar(NaxusPgConnection *c, const NaxusString *sql) {
    if (c == NULL || c->conn == NULL) {
        return -1.0;
    }
    return naxus_pg_scalar(c->conn, sql);
}

double naxus_pg_connection_close(NaxusPgConnection *c) {
    if (c == NULL) {
        return -1.0;
    }
    if (c->conn != NULL) {
        PQfinish(c->conn);
        c->conn = NULL;
    }
    free(c);
    return 0.0;
}

double naxus_pg_ds_open(void *owner, const NaxusString *conninfo) {
    NaxusPgDsState *st = ds_alloc(owner);
    if (st == NULL) {
        return -1.0;
    }
    if (st->ds_open) {
        return 0.0;
    }
    NaxusPgConnection *c = naxus_pg_connection_open(conninfo);
    if (c == NULL) {
        return -1.0;
    }
    st->connection = c;
    st->ds_open = 1;
    st->txn_depth = 0;
    return 0.0;
}

double naxus_pg_ds_close(void *owner) {
    NaxusPgDsState *st = ds_find(owner);
    if (st == NULL) {
        return -1.0;
    }
    if (st->txn_depth > 0) {
        PGconn *conn = ds_pgconn(st);
        if (conn != NULL) {
            pg_exec_status(conn, "ROLLBACK");
        }
        st->txn_depth = 0;
    }
    if (st->connection != NULL) {
        naxus_pg_connection_close(st->connection);
        st->connection = NULL;
    }
    st->ds_open = 0;
    st->owner = NULL;
    return 0.0;
}

void *naxus_pg_query_begin(void *owner, void *table) {
    (void)table;
    return owner;
}

/* PgQuery.many() の .nx 正本。from→select→many のチェインはコンパイラが専用 IR を出す。 */
void *naxus_pg_query_many(void *query) {
    (void)query;
    return NULL;
}

double naxus_pg_ds_select(void *owner, const NaxusString *sql) {
    NaxusPgDsState *st = ds_find(owner);
    PGconn *conn = ds_pgconn(st);
    if (st == NULL || !st->ds_open || conn == NULL) {
        return -1.0;
    }
    return naxus_pg_scalar(conn, sql);
}

static int json_append_raw(char **buf, size_t *len, size_t *cap, const char *s) {
    if (s == NULL) {
        s = "";
    }
    size_t slen = strlen(s);
    if (slen == 0) {
        return 1;
    }
    if (*len + slen + 1 > *cap) {
        size_t nc = *cap == 0 ? 256 : *cap * 2;
        while (*len + slen + 1 > nc) {
            nc *= 2;
        }
        char *nb = (char *)realloc(*buf, nc);
        if (nb == NULL) {
            return 0;
        }
        *buf = nb;
        *cap = nc;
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
    for (const char *p = s; *p; p++) {
        char chunk[3];
        const char *out = p;
        size_t out_len = 1;
        if (*p == '"' || *p == '\\') {
            chunk[0] = '\\';
            chunk[1] = *p;
            chunk[2] = '\0';
            out = chunk;
            out_len = 2;
        }
        if (*len + out_len + 1 > *cap) {
            size_t nc = *cap == 0 ? 256 : *cap * 2;
            while (*len + out_len + 1 > nc) {
                nc *= 2;
            }
            char *nb = (char *)realloc(*buf, nc);
            if (nb == NULL) {
                return 0;
            }
            *buf = nb;
            *cap = nc;
        }
        memcpy(*buf + *len, out, out_len);
        *len += out_len;
        (*buf)[*len] = '\0';
    }
    return json_append_raw(buf, len, cap, "\"");
}

static int pq_value_is_int(const char *v) {
    if (v == NULL || *v == '\0') {
        return 0;
    }
    char *end = NULL;
    strtol(v, &end, 10);
    return end != v && *end == '\0';
}

char *naxus_pg_ds_query_json(void *owner, const NaxusString *sql) {
    NaxusPgDsState *st = ds_find(owner);
    PGconn *conn = ds_pgconn(st);
    if (st == NULL || !st->ds_open || conn == NULL || sql == NULL || sql->data == NULL) {
        return NULL;
    }
    PGresult *res = PQexec(conn, sql->data);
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
            if (pq_value_is_int(val)) {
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

double naxus_pg_ds_begin_request_txn(void *owner) {
    NaxusPgDsState *st = ds_find(owner);
    PGconn *conn = ds_pgconn(st);
    if (st == NULL || !st->ds_open || conn == NULL) {
        return -1.0;
    }
    if (st->txn_depth > 0) {
        return -2.0;
    }
    if (pg_exec_status(conn, "BEGIN") != 0.0) {
        return -1.0;
    }
    st->txn_depth = 1;
    return 0.0;
}

double naxus_pg_ds_end_request_txn(void *owner, double commit_flag) {
    NaxusPgDsState *st = ds_find(owner);
    PGconn *conn = ds_pgconn(st);
    if (st == NULL || !st->ds_open || conn == NULL) {
        return -1.0;
    }
    if (st->txn_depth == 0) {
        return -1.0;
    }
    const char *sql = (commit_flag != 0.0) ? "COMMIT" : "ROLLBACK";
    double rc = pg_exec_status(conn, sql);
    st->txn_depth = 0;
    return rc;
}