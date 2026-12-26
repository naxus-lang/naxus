// Private retained 2D bands. All coordinates are points, origin at top left.
// The producer owns context through the synchronous draw. Its key must change
// for any change to the visible prefix, including width-dependent layout.
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

typedef struct {
  int width, height, scale, scroll, bandHeight, count;
  void *context;
  uint64_t (*key)(void *, int index);
  // Fill a complete band with opaque BGRA8 sRGB pixels, tightly packed.
  bool (*paint)(void *, int index, void *pixels, size_t bytes);
} NXGraphicsFrame;

typedef struct {
  int index, width;
  uint64_t key;
} NXBand;

typedef struct {
  int first, last, slots;
} NXVisible;

static inline bool nx_visible(NXGraphicsFrame f, NXVisible *v) {
  if (!f.paint || !f.key || f.width <= 0 || f.height <= 0 || f.scroll < 0 ||
      f.count <= 0 || f.bandHeight <= 0 || (f.scale != 1 && f.scale != 2) ||
      (int64_t)f.scroll + f.height > (int64_t)f.count * f.bandHeight)
    return false;
  v->first = f.scroll / f.bandHeight;
  v->last = ((int64_t)f.scroll + f.height - 1) / f.bandHeight;
  int64_t slots =
      ((int64_t)f.height + 2LL * (f.bandHeight - 1)) / f.bandHeight + 8;
  v->slots = slots < f.count ? slots : f.count;
  return true;
}

// A narrower prefix can be reused only while its layout key still matches.
static inline bool nx_reuse(NXBand old, NXBand next) {
  return old.index == next.index && old.width >= next.width &&
         old.key == next.key;
}
