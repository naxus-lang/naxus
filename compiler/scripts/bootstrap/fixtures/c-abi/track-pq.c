// Interpose only the generated calls, leaving libpq's internals untouched.
#include <libpq-fe.h>
#include <stdio.h>

void tracked_clear(PGresult *result) {
    fprintf(stderr, "clear\n");
    PQclear(result);
}
