// Exercise the same ABI as generated code, including stale registrations.
#define _DARWIN_C_SOURCE 1
#define _POSIX_C_SOURCE 200809L
#include <pthread.h>
#include <errno.h>
static int deny_create, starts, joins;
static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static void *gated_worker(void *arg);
static int start_worker(pthread_t *id, const pthread_attr_t *attr,
                        void *(*fn)(void *), void *arg) {
  (void)fn;
  if (deny_create)
    return EAGAIN;
  int rc = pthread_create(id, attr, gated_worker, arg);
  starts += !rc;
  return rc;
}
static int join_worker(pthread_t id, void **value) {
  int rc = pthread_join(id, value);
  joins += !rc;
  return rc;
}
#define pthread_create start_worker
#define pthread_join join_worker
#include "../runtime/naxus_async.c"
#undef pthread_create
#undef pthread_join
static void *gated_worker(void *arg) {
  pthread_mutex_lock(&gate);
  pthread_mutex_unlock(&gate);
  return worker(arg);
}
#include <assert.h>
#include <inttypes.h>
static char owner;
static int64_t call(int op, int64_t x, int64_t y, int64_t z, const void *p) {
  return nx_async_cmd(&owner, op, x, y, z, p, NULL);
}
static int compare(const void *a, const void *b) {
  int64_t x = *(const int64_t *)a, y = *(const int64_t *)b;
  return (x > y) - (x < y);
}
static void *notify(void *arg) {
  struct timespec delay = {0, 5000000};
  nanosleep(&delay, NULL);
  assert(write(*(int *)arg, "ab", 2) == 2);
  return NULL;
}
static void *feed(void *path) {
  int fd = open(path, O_WRONLY);
  assert(fd >= 0);
  struct timespec delay = {0, 5000000};
  nanosleep(&delay, NULL);
  assert(write(fd, "one\ntwo\n", 8) == 8);
  close(fd);
  return NULL;
}
static void mixed_io(void) {
  // A file worker must wake the executor even when its only other source
  // is a silent socket. Use a FIFO to exercise delayed publication.
  char path[] = "nx-pipe-XXXXXX";
  int tmp = mkstemp(path);
  assert(tmp >= 0);
  close(tmp);
  assert(!unlink(path) && !mkfifo(path, 0600));
  int pair[2];
  assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
  pthread_t thread;
  assert(!pthread_create(&thread, NULL, feed, path));
  NaxusString input = {path, strlen(path)};
  int32_t q[3], tail = 0, live = 2;
  int64_t file = call(4, 0, NX_ASYNC_NO_DEADLINE, 0, &input);
  int64_t blocked = call(5, pair[0], deadline(3000), 0, NULL);
  assert(file > 0 && blocked > 0);
  assert(call(11, file, 0, 0, q) == 1 && call(11, blocked, 1, 0, q) == 1);
  nx_async_wake(q, &tail, &live, NULL, 3, 0);
  assert(tail == 1 && q[0] == 0 && !call(11, file, 0, 0, q));
  assert(!call(12, file, 0, 0, NULL));
  NaxusString *line = (NaxusString *)(intptr_t)call(15, file, 0, 0, NULL);
  assert(line->len == 3 && !memcmp(line->data, "one", 3));
  free(line);
  assert(!call(19, file, 0, 0, NULL));
  assert(!call(21, 0, 0, 0, q));
  nx_async_wake(q, &tail, &live, NULL, 3, 0);
  assert(tail == 2 && q[1] == 1 && !find(blocked));
  assert(!pthread_join(thread, NULL));
  assert(!unlink(path));
  close(pair[0]);
  close(pair[1]);
  assert(!call(99, 0, 0, 0, NULL));
}
static void buffered_lines(void) {
  NaxusString input = {__FILE__, sizeof(__FILE__) - 1};
  int32_t q[3], tail = 0, live = 1;
  int64_t id = 0;
  for (int i = 0; i < 2; i++) {
    id = call(4, id, NX_ASYNC_NO_DEADLINE, 0, &input);
    assert(id > 0 && call(11, id, 1, 0, q) == 1);
    nx_async_wake(q, &tail, &live, NULL, 3, 0);
    assert(tail == i + 1 && !call(11, id, 1, 0, q));
    assert(!call(12, id, 0, 0, NULL));
    NaxusString *line = (NaxusString *)(intptr_t)call(15, id, 0, 0, NULL);
    assert(line->len > 0);
    free(line);
    assert(!call(16, id, 0, 0, NULL));
  }
  assert(loop.pipe[0] < 0 && !loop.parked);
  assert(!call(19, id, 0, 0, NULL));
  assert(!call(99, 0, 0, 0, NULL));
}
static void timer_queues(void) {
  int32_t outer[4], inner[4], tail = 0, live = 3;
  int64_t timer = call(1, 5000, NX_ASYNC_NO_DEADLINE, 0, NULL);
  assert(timer > 0 && call(11, timer, 2, 0, outer) == 1);
  int64_t signal = call(7, 0, NX_ASYNC_NO_DEADLINE, 0, NULL);
  int64_t cancelled = call(1, 5000, NX_ASYNC_NO_DEADLINE, signal, NULL);
  assert(cancelled > 0 && call(11, cancelled, 1, 0, inner) == 1);
  assert(!call(9, signal, 0, 0, NULL));
  nx_async_wake(inner, &tail, &live, NULL, 4, 0);
  assert(tail == 1 && inner[0] == 1 && call(12, cancelled, 0, 0, NULL) == -12);
  assert(loop.parked == 1 && loop.simple == 1);
  nx_async_wake(outer, &tail, &live, NULL, 4, 0);
  assert(tail == 1);
  assert(!call(21, 0, 0, 0, outer) && !call(21, 0, 0, 0, outer));
  nx_async_wake(outer, &tail, &live, NULL, 4, 0);
  assert(tail == 2 && outer[1] == 2 && !loop.simple && !loop.parked);
  assert(!call(99, 0, 0, 0, NULL));
  assert(!find(timer));
  // A timeout must not leave the next unrelated queue classified as timer-only.
  live = 1;
  tail = 0;
  int64_t short_limit = call(1, 5000, deadline(10), 0, NULL);
  assert(short_limit > 0 && call(11, short_limit, 0, 0, outer) == 1);
  nx_async_wake(outer, &tail, &live, NULL, 4, 0);
  assert(tail == 1 && !loop.simple && !loop.parked);
  assert(call(12, short_limit, 0, 0, NULL) == -11);
  assert(!call(99, 0, 0, 0, NULL));
  assert(call(1, -1, NX_ASYNC_NO_DEADLINE, 0, NULL) == -13 && !loop.list);
}

static void worker_lifetime(void) {
  NaxusString path = {__FILE__, sizeof(__FILE__) - 1};
  nx_async_runtime_enter();
  timer_queues();
  assert(!starts && !loop.started);
  deny_create = 1;
  assert(call(2, 0, NX_ASYNC_NO_DEADLINE, 0, &path) == -13 && !loop.list && !loop.started);
  deny_create = 0;
  // Hold the first worker while queuing to force overlap, even on fast disks.
  pthread_mutex_lock(&gate);
  assert(call(2, 0, NX_ASYNC_NO_DEADLINE, 0, &path) > 0 && starts == 1);
  deny_create = 1;
  assert(call(2, 0, NX_ASYNC_NO_DEADLINE, 0, &path) > 0 && starts == 1);
  deny_create = 0;
  for (int i = 0; i < 8; i++)
    assert(call(2, 0, NX_ASYNC_NO_DEADLINE, 0, &path) > 0);
  assert(starts == 4);
  pthread_mutex_unlock(&gate);
  assert(!call(99, 0, 0, 0, NULL)); // discard in-flight reads
  assert(!loop.list && !loop.outstanding && !joins);
  nx_async_runtime_enter();
  mixed_io();
  nx_async_runtime_leave();
  assert(loop.pipe[0] < 0 && !loop.notify);
  for (int i = 0; i < 50; i++)
    buffered_lines();
  assert(starts == 4 && !joins);
  nx_async_runtime_leave();
  assert(joins == starts && !loop.started);
  // Without an outer host scope, the last registration still owns cleanup.
  buffered_lines();
  assert(starts == 5 && joins == starts && !loop.started);
}

int main(void) {
  int64_t skew[101];
  clock_t cpu = clock();
  int64_t start = now();
  for (int i = 0; i < 101; i++) {
    int64_t id = call(1, 1, NX_ASYNC_NO_DEADLINE, 0, NULL);
    assert(id > 0);
    int64_t due = find(id)->due;
    assert(!call(11, id, 0, 0, NULL));
    skew[i] = now() - due;
    assert(skew[i] >= 0 && !call(12, id, 0, 0, NULL));
    assert(!call(16, id, 0, 0, NULL));
    assert(call(11, id, 0, 0, NULL) < 0);
  }
  double wall = (now() - start) * 1e-6;
  double cpu_ms = (clock() - cpu) * 1000.0 / CLOCKS_PER_SEC;
  qsort(skew, 101, sizeof *skew, compare);
  printf("timer p50=%" PRId64 "us p95=%" PRId64 "us p99=%" PRId64
         "us wall=%.3fms cpu=%.3fms\n",
         skew[50] / 1000, skew[95] / 1000, skew[99] / 1000, wall, cpu_ms);
  for (int i = 0; i < 1024; i++) {
    int64_t id = call(1, 3000 + (17 * i) % 31, NX_ASYNC_NO_DEADLINE, 0, NULL);
    assert(id > 0);
  }
  assert(loop.used == 1024);
  printf("timers=1024 job+heap=%zu bytes\n",
         loop.used * sizeof(Job) + (loop.capacity + 1) * sizeof(Job *));
  for (int i = 0; i < 1024; i++) {
    Job *j = loop.timers[1];
    for (size_t k = 1; k <= loop.used; k++)
      assert(loop.timers[k]->deadline >= j->deadline);
    remove_job(j);
  }
  for (int early = 0; early < 2; early++) {
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    int32_t queue[2] = {-1, -1}, tail = 0, live = 1;
    pthread_t thread;
    if (early)
      assert(write(pair[1], "ab", 2) == 2);
    else
      assert(!pthread_create(&thread, NULL, notify, &pair[1]));
    int64_t id = call(5, pair[0], NX_ASYNC_NO_DEADLINE, 0, NULL);
    assert(id > 0 && call(11, id, 1, 0, queue) == 1);
    nx_async_wake(queue, &tail, &live, NULL, 2, 0);
    nx_async_wake(queue, &tail, &live, NULL, 2, 0);
    assert(tail == 1 && queue[0] == 1 && !call(12, id, 0, 0, NULL));
    NaxusString *text = (NaxusString *)(intptr_t)call(15, id, 0, 0, NULL);
    assert(text->len == 2 && !memcmp(text->data, "ab", 2));
    free(text);
    assert(!call(16, id, 0, 0, NULL));
    if (!early)
      assert(!pthread_join(thread, NULL));
    close(pair[0]);
    close(pair[1]);
  }
  assert(!call(99, 0, 0, 0, NULL));
  assert(!loop.list && !loop.timers && !loop.started);
  worker_lifetime();
  puts("reactor passed");
}
