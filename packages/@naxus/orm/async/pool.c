// One application pool. The mutex only protects admission and idle slots.
// Each in-flight libpq operation has exclusive access to one connection.
#include "../../../../runtime/naxus_web.h"
#include <errno.h>
#include <fcntl.h>
#include <libpq-fe.h>
#include <pg_config.h>
#include <poll.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
typedef struct {
  PGconn *db;
  int failed;
} Lease;
// A waiter lives on its request stack. Only the owner removes it, while
// holding the pool lock. Only a multi-worker server needs a pipe to signal
// the front of the FIFO. A local waiter is always suspended before notification.
typedef struct Waiter {
  struct Waiter *next, *prev;
  struct Client *local;
  int pipe[2], notified;
} Waiter;
typedef struct {
  PGconn *db;
  int resetting;
} Slot;
static PGresult *drain(PGconn *db, int finish, int64_t end);
enum { MaxNotifications = 16 };
static struct {
  Waiter *first, *last;
  int notifications[MaxNotifications][2], cached;
  pthread_mutex_t lock;
  Slot *idle;
  char *info;
  int n, total, waiting, limit, pending, timeout;
} pool = {.lock = PTHREAD_MUTEX_INITIALIZER};
static int waitfor(int fd, short events, int64_t until, int finish) {
  int64_t ms = until - nx_web_now();
  if (ms <= 0)
    return 0;
  if (nx_web_active() && !(finish && nx_web_cancelled()))
    return nx_web_wait(fd, events, until) == 0;
  struct pollfd f = {fd, events, 0};
  int rc = poll(&f, 1, (int)ms);
  return rc >= 0 || errno == EINTR;
}
static PGconn *connect_one(int64_t end) {
  PGconn *db = PQconnectStart(pool.info);
  if (!db)
    return NULL;
  for (;;) {
    PostgresPollingStatusType r = PQconnectPoll(db);
    if (r == PGRES_POLLING_OK && PQsetnonblocking(db, 1) == 0)
      return db;
    if ((r != PGRES_POLLING_READING && r != PGRES_POLLING_WRITING) ||
        PQsocket(db) < 0 ||
        !waitfor(PQsocket(db), r == PGRES_POLLING_READING ? POLLIN : POLLOUT,
                 end, 0))
      break;
  }
  PQfinish(db);
  return NULL;
}
double nxpq_close(void) {
  if (pool.total != pool.n || pool.waiting)
    return -1;
  while (pool.cached) {
    int *pair = pool.notifications[--pool.cached];
    close(pair[0]);
    close(pair[1]);
  }
  while (pool.n)
    PQfinish(pool.idle[--pool.n].db);
  free(pool.idle);
  pool.idle = NULL;
  free(pool.info);
  pool.info = NULL;
  pool.total = 0;
  return 0;
}
double nxpq_open(const char *info, int64_t limit, int64_t pending,
                 int64_t timeout) {
  if (pool.idle || !info || limit < 1 || limit > 4096 || pending < 0 ||
      pending > 1000000 || timeout < 1 || timeout > 600000)
    return -1;
  pool.limit = limit;
  pool.pending = pending;
  pool.timeout = timeout;
  pool.info = strdup(info);
  pool.idle = calloc(limit, sizeof(Slot));
  if (!pool.info || !pool.idle ||
      !(pool.idle[0].db = connect_one(nx_web_now() + timeout))) {
    nxpq_close();
    return -1;
  }
  pool.total = pool.n = 1;
  return 0;
}
static int available(void) { return pool.n || pool.total < pool.limit; }
static void notify_first(void) {
  Waiter *w = pool.first;
  if (w && !w->notified && available()) {
    if (w->local) {
      nx_web_wake_local(w->local);
      w->notified = 1;
      return;
    }
    ssize_t n;
    do {
      n = write(w->pipe[1], "x", 1);
    } while (n < 0 && errno == EINTR);
    w->notified = n == 1;
  }
}
static void remove_waiter(Waiter *w) {
  if (w->prev)
    w->prev->next = w->next;
  else
    pool.first = w->next;
  if (w->next)
    w->next->prev = w->prev;
  else
    pool.last = w->prev;
  pool.waiting--;
  if (w->local)
    return;
  // Reuse only empty pipes. On cancellation the notification may still
  // be unread, even if this request never got a chance to take the lease.
  if (pool.cached < MaxNotifications) {
    char byte;
    if (!w->notified || read(w->pipe[0], &byte, 1) == 1) {
      memcpy(pool.notifications[pool.cached++], w->pipe, sizeof w->pipe);
      return;
    }
  }
  close(w->pipe[0]);
  close(w->pipe[1]);
}
static void release(PGconn *db, int reusable) {
  if (!reusable && db)
    PQfinish(db);
  pthread_mutex_lock(&pool.lock);
  if (reusable)
    pool.idle[pool.n++] = (Slot){db, 1};
  else
    pool.total--;
  notify_first();
  pthread_mutex_unlock(&pool.lock);
}
static PGconn *acquire(void) {
  if (!pool.idle || nx_web_cancelled())
    return NULL;
  int64_t end = nx_web_now() + pool.timeout;
  Waiter waiter = {0};
  pthread_mutex_lock(&pool.lock);
  if (pool.first || !available()) {
    if (pool.waiting >= pool.pending)
      goto reject;
    waiter.local = nx_web_local_waiter();
    if (waiter.local) {
      waiter.pipe[0] = -1; // poll only the peer and deadline until woken.
    } else if (pool.cached) {
      memcpy(waiter.pipe, pool.notifications[--pool.cached],
             sizeof waiter.pipe);
    } else {
      if (pipe(waiter.pipe))
        goto reject;
      fcntl(waiter.pipe[0], F_SETFD, FD_CLOEXEC);
      fcntl(waiter.pipe[1], F_SETFD, FD_CLOEXEC);
    }
    waiter.prev = pool.last;
    if (pool.last)
      pool.last->next = &waiter;
    else
      pool.first = &waiter;
    pool.last = &waiter;
    pool.waiting++;
    do {
      pthread_mutex_unlock(&pool.lock);
      int ready = waitfor(waiter.pipe[0], POLLIN, end, 0);
      pthread_mutex_lock(&pool.lock);
      if (!ready || nx_web_cancelled() || nx_web_now() >= end) {
        remove_waiter(&waiter);
        notify_first();
        goto reject;
      }
    } while (pool.first != &waiter || !available());
    remove_waiter(&waiter);
  }
  Slot slot = pool.n ? pool.idle[--pool.n] : (Slot){0};
  PGconn *db = slot.db;
  if (!db)
    pool.total++;
  notify_first();
  pthread_mutex_unlock(&pool.lock);
  // The last borrower already sent the reset. Drain and validate it before
  // any new SQL can run. A failed reset can only lead to a fresh connection.
  if (slot.resetting) {
    PGresult *r = PQconsumeInput(db) ? drain(db, 0, end) : NULL;
    int clean = r && PQresultStatus(r) == PGRES_COMMAND_OK &&
                PQtransactionStatus(db) == PQTRANS_IDLE &&
                PQstatus(db) == CONNECTION_OK;
    PQclear(r);
    if (!clean) {
      PQfinish(db);
      db = NULL;
    }
  }
  if (!db &&
      (nx_web_cancelled() || nx_web_now() >= end || !(db = connect_one(end)))) {
    release(NULL, 0);
    nx_web_fail(503);
  }
  return db;
reject:
  pthread_mutex_unlock(&pool.lock);
  nx_web_fail(503);
  return NULL;
}
// An interrupted query never returns to the pool. Bound the cancellation
// handshake, including when the request itself may no longer suspend.
static void cancel(PGconn *db) {
#if PG_VERSION_NUM >= 170000
  PGcancelConn *c = PQcancelCreate(db);
  if (!c)
    return;
  int64_t end = nx_web_now() + 100;
  if (PQcancelStart(c)) {
    for (;;) {
      PostgresPollingStatusType r = PQcancelPoll(c);
      if ((r != PGRES_POLLING_READING && r != PGRES_POLLING_WRITING) ||
          PQcancelSocket(c) < 0 ||
          !waitfor(PQcancelSocket(c),
                   r == PGRES_POLLING_READING ? POLLIN : POLLOUT, end, 1))
        break;
    }
  }
  PQcancelFinish(c);
#else
  (void)db;
#endif
}
static PGresult *drain(PGconn *db, int finish, int64_t end) {
  PGresult *result = NULL;
  int error = 0;
  for (;;) {
    int flush = PQflush(db);
    if (flush < 0)
      break;
    if (!flush && !PQisBusy(db)) {
      PGresult *r = PQgetResult(db);
      if (!r)
        return result;
      if (PQresultStatus(r) == PGRES_FATAL_ERROR && !result) {
        PQclear(r);
        error = 1;
        continue;
      }
      if (error) {
        PQclear(r);
        break;
      }
      if (result || (PQresultStatus(r) != PGRES_TUPLES_OK &&
                     PQresultStatus(r) != PGRES_COMMAND_OK)) {
        PQclear(r);
        break;
      }
      result = r;
      continue;
    }
    if (!waitfor(PQsocket(db), POLLIN | (flush ? POLLOUT : 0), end, finish)) {
      if (finish && nx_web_cancelled() && nx_web_now() < end)
        continue;
      if (!finish)
        cancel(db);
      break;
    }
    if (!PQconsumeInput(db))
      break;
  }
  PQclear(result);
  return NULL;
}
static int command(PGconn *db, const char *sql, int finish) {
  if (!db || (!finish && nx_web_cancelled()) || !PQsendQuery(db, sql))
    return 0;
  PGresult *r = drain(db, finish, nx_web_now() + (finish ? 2000 : 30000));
  if (!r)
    return 0;
  int ok = PQresultStatus(r) == PGRES_COMMAND_OK &&
           (!finish || !strcmp(PQcmdStatus(r), sql));
  PQclear(r);
  return ok;
}
static void give_back(PGconn *db, int ok) {
  // Only this fixed command uses the simple protocol on return. Never
  // pipeline two user operations or lend a session before the reset succeeds.
  release(db, ok && PQtransactionStatus(db) == PQTRANS_IDLE &&
                  PQsendQuery(db, "DISCARD ALL") && PQflush(db) == 0);
}
static void abandon(void *value) {
  Lease *tx = value;
  release(tx->db, 0);
  free(tx);
}
static void **slot(void) { return nx_web_resource(1, abandon); }
PGresult *nxpq_run(const char *sql, const char *param, int64_t bind) {
  if (!sql || nx_web_cancelled())
    return NULL;
  void **s = slot();
  Lease *tx = s ? *s : NULL;
  if (tx && tx->failed)
    return NULL;
  PGconn *db = tx ? tx->db : acquire();
  if (!db)
    return NULL;
  PGresult *r = NULL;
  if (!nx_web_cancelled() &&
      PQsendQueryParams(db, sql, bind ? 1 : 0, NULL, bind ? &param : NULL, NULL,
                        NULL, 0))
    r = drain(db, 0, nx_web_now() + 30000);
  if (r && PQtransactionStatus(db) != (tx ? PQTRANS_INTRANS : PQTRANS_IDLE)) {
    PQclear(r);
    r = NULL;
  }
  if (tx) {
    if (!r)
      tx->failed = 1;
  } else
    give_back(db, r != NULL);
  return r;
}
double nxpq_begin(void) {
  void **s = slot();
  if (!s || *s)
    return -1;
  Lease *tx = calloc(1, sizeof(*tx));
  if (!tx)
    return -1;
  tx->db = acquire();
  if (!tx->db) {
    free(tx);
    return -1;
  }
  if (!command(tx->db, "BEGIN", 0)) {
    abandon(tx);
    return -1;
  }
  *s = tx;
  return 0;
}
static double end_transaction(int commit) {
  void **s = slot();
  if (!s || !*s)
    return -1;
  Lease *tx = *s;
  *s = NULL;
  int failed = tx->failed || nx_web_peer_closed();
  int ok = (!tx->failed || PQtransactionStatus(tx->db) == PQTRANS_INERROR) &&
           command(tx->db, commit && !failed ? "COMMIT" : "ROLLBACK", 1);
  give_back(tx->db, ok);
  free(tx);
  return ok && !(failed && commit) ? 0 : -1;
}
double nxpq_commit(void) { return end_transaction(1); }
double nxpq_rollback(void) { return end_transaction(0); }
