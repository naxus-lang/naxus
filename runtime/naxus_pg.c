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
        char one[2] = {*p, '\0'};
        if (!json_append_raw(buf, len, cap, one)) {
            return 0;
        }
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

/* Same opaque PGconn as naxus_pg_connect / naxus_pg_scalar / naxus_pg_close.
 * The caller owns the returned JSON buffer. */
char *naxus_pg_ds_query_json(PGconn *conn, const NaxusString *sql) {
    if (conn == NULL || sql == NULL || sql->data == NULL) {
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