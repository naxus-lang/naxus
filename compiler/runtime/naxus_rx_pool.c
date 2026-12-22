// A subscription owns the storage. A producer runs a new lane up to its first
// suspension, driving existing work only when admission requires a free slot.
// The front of the frame is the queue used by M22.5's event dispatcher.
#include <stdint.h>
#include <string.h>

typedef void (*Wake)(void *, void *, void *, int32_t *, int64_t, int);
enum { ADD = 1, DRAIN, YIELD, FINISH, PARK };
enum { LIVE, HEAD, TAIL, REQUEST, VALUE, HEADER };

int64_t nx_rx_step(int64_t *q, int64_t width, int64_t stride, int op,
                   int64_t lane, int64_t input, Wake wake) {
  int64_t *h = q + width;
  int64_t *frames = h + HEADER;
  if (op == ADD || op == DRAIN) {
    h[REQUEST] = op;
    h[VALUE] = input;
  } else {
    if (op == FINISH) {
      frames[lane * stride] = -1;
      --h[LIVE];
    } else if (op == YIELD) {
      q[h[TAIL]] = lane;
      h[TAIL] = (h[TAIL] + 1) % width;
    }
    if (!h[REQUEST])
      return -1;
  }
  if (h[REQUEST] == ADD && h[LIVE] < width) {
    int64_t i = 0;
    while (i < width && frames[i * stride] != -1)
      ++i;
    if (i == width)
      return -1;
    h[REQUEST] = 0;
    ++h[LIVE];
    frames[i * stride] = 0;
    frames[i * stride + 1] = h[VALUE];
    return i;
  }
  if (!h[LIVE])
    return -1;
  if (wake)
    wake(q, h + TAIL, h + LIVE, NULL, width, 1);
  int64_t i = q[h[HEAD]];
  h[HEAD] = (h[HEAD] + 1) % width;
  return i;
}

void nx_rx_reset(int64_t *q, int64_t width, int64_t stride) {
  int64_t *h = q + width;
  memset(h, 0, HEADER * sizeof(*h));
  for (int64_t i = 0; i < width; ++i)
    h[HEADER + i * stride] = -1;
}
