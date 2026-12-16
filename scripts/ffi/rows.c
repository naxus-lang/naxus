#include <libpq-fe.h>
#include <stddef.h>
_Static_assert(sizeof(int)==4 && sizeof(Oid)==4 && sizeof(size_t)==8, "LP64 libpq");
#define STATUS(T) _Static_assert(sizeof(T)==4 && (T)-1>0, #T)
STATUS(ExecStatusType);
STATUS(ConnStatusType);
STATUS(PGTransactionStatusType);

// Offline fixture only. No connection or SQL execution.
PGresult *fixture_rows(void) {
    PGresult *r = PQmakeEmptyPGresult(NULL, PGRES_TUPLES_OK);
    PGresAttDesc a = {.name="title", .typid=25, .typlen=-1};
    if (r && (!PQsetResultAttrs(r,1,&a) || !PQsetvalue(r,0,0,NULL,-1) ||
              !PQsetvalue(r,1,0,"",0) || !PQsetvalue(r,2,0,"記事",6))) {
        PQclear(r);
        return NULL;
    }
    return r;
}
