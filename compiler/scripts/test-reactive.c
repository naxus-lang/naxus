#include "../runtime/naxus_reactive.c"
#include <assert.h>

static Source *source;
static Ticket *early, *late, *added;
static int log_values[40], count;
static int ids[24];

static void record(void *object, int64_t value, void *state) {
  (void)state;
  log_values[count++] = *(int *)object + (int)value;
}

static void change(void *object, int64_t value, void *state) {
  record(object, value, state);
  assert(nx_rx_emit(&source, 0, state) == -1);
  nx_rx_detach(&early);
  nx_rx_detach(&late);
  for (int i = 0; i < 24; ++i) {
    ids[i] = i;
    assert(nx_rx_bind(&source, &added, &ids[i], record));
  }
}

static void number(void *owner, double value, void *state) {
  *(double *)owner = value;
  *(int32_t *)state = 256; // Not representable by the self-hosted i1.
}

static void boolean(void *owner, uint8_t value, void *state) {
  (void)state;
  *(uint8_t *)owner = value;
}

static void text(void *owner, void *value, void *state) {
  (void)state;
  *(void **)owner = value;
}

static void scalar(int kind, LegacyCallback f, void *owner, int64_t value) {
  Source *s = NULL;
  Ticket *ticket = NULL;
  int32_t state = 0;
  assert(nx_rx_bind_ex(&s, &ticket, owner, f.integer, kind, 0, NULL));
  assert(nx_rx_emit(&s, value, &state) == (kind != 1));
  nx_rx_detach(&ticket);
  nx_rx_close(&s);
}

int main(void) {
  int64_t bits;
  double expected = 1.25, result = 0;
  memcpy(&bits, &expected, sizeof bits);
  scalar(1, (LegacyCallback){.number = number}, &result, bits);
  assert(result == expected);
  uint8_t flag = 0;
  scalar(2, (LegacyCallback){.boolean = boolean}, &flag, 1);
  assert(flag == 1);
  void *payload = NULL;
  scalar(3, (LegacyCallback){.text = text}, &payload, (int64_t)(uintptr_t)ids);
  assert(payload == ids);

  int32_t state = 0;
  assert(nx_rx_bind(&source, &early, ids, change));
  assert(nx_rx_bind(&source, &late, ids, record));
  assert(nx_rx_emit(&source, 1, &state) == 1);
  assert(count == 1 && log_values[0] == 1);
  assert(nx_rx_emit(&source, 7, &state) == 1);
  assert(count == 25);
  for (int i = 0; i < 24; ++i)
    assert(log_values[i + 1] == 7 + i);
  Ticket *stale = malloc(sizeof *stale);
  assert(stale);
  Ticket *oldest = added;
  while (oldest->next)
    oldest = oldest->next;
  *stale = *oldest;
  stale->next = NULL;
  nx_rx_detach(&added);
  assert(nx_rx_bind(&source, &early, ids, record));
  assert(early->index == stale->index &&
         early->generation != stale->generation);
  nx_rx_detach(&stale);
  assert(nx_rx_emit(&source, 10, &state) == 1 && count == 26);
  nx_rx_detach(&early);
  nx_rx_detach(&early);
  nx_rx_close(&source);
  nx_rx_close(&source);
  assert(nx_rx_bind(&source, &early, ids, record) && early == NULL);
}
