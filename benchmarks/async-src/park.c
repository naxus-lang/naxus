// Keep one runnable lane while parking N children. Then cancel and drain all.
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
extern int64_t nx_async_cmd(void *, int, int64_t, int64_t, int64_t,
                            const void *, const void *);
extern void nx_async_wake(void *, void *, void *, int32_t *, int64_t, int);
double __naxus_user_main(void) {
  enum { N = 1024 };
  int32_t queue[N + 1], tail = 0, live = N + 1;
  unsigned char seen[N] = {0};
  char scope;
  for (int i = 0; i < N; i++) {
    int64_t id = nx_async_cmd(&scope, 1, 60000, 0, 0, NULL, NULL);
    assert(id > 0);
    int64_t parked = nx_async_cmd(&scope, 11, id, i, 0, queue, NULL);
    assert(parked == 1);
    nx_async_wake(queue, &tail, &live, NULL, N + 1, 0);
    assert(!tail);
  }
  nx_async_cmd(&scope, 21, 0, 0, 0, queue, NULL);
  nx_async_wake(queue, &tail, &live, NULL, N + 1, 0);
  assert(tail == N);
  for (int i = 0; i < N; i++) {
    assert(queue[i] >= 0 && queue[i] < N && !seen[queue[i]]);
    seen[queue[i]] = 1;
  }
  nx_async_cmd(&scope, 99, 0, 0, 0, NULL, NULL);
  return tail;
}
