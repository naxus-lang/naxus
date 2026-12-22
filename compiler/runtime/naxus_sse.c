#include "naxus_web.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int64_t nx_sse_start(void) {
  static const char header[] =
      "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: "
      "no-cache\r\nConnection: close\r\n\r\n";
  if (nx_web_stream(200))
    return -1;
  return nx_web_write(header, sizeof header - 1);
}
static int field(const char *key, const NaxusString *value) {
  if (!value || !value->len)
    return 0;
  if (!naxus_valid_utf8(value->data, value->len) ||
      memchr(value->data, '\r', value->len) ||
      memchr(value->data, '\n', value->len) ||
      memchr(value->data, 0, value->len))
    return -1;
  return nx_web_write(key, strlen(key)) ||
         nx_web_write(value->data, value->len) || nx_web_write("\n", 1);
}
int64_t nx_sse_event(const NaxusString *id, const NaxusString *name,
                     const NaxusString *v, int64_t retry) {
  if (!v || !naxus_valid_utf8(v->data, v->len) || field("id: ", id) ||
      field("event: ", name))
    return -1;
  if (retry >= 0) {
    char buf[40];
    int n = snprintf(buf, sizeof buf, "retry: %lld\n", (long long)retry);
    if (nx_web_write(buf, n))
      return -1;
  }
  if (v->len <= 1024 && !memchr(v->data, '\r', v->len) &&
      !memchr(v->data, '\n', v->len)) {
    char line[1032] = "data: ";
    if (v->len)
      memcpy(line + 6, v->data, v->len);
    memcpy(line + 6 + v->len, "\n\n", 2);
    return nx_web_write(line, v->len + 8);
  }
  size_t start = 0;
  for (size_t i = 0; i <= v->len; i++) {
    if (i == v->len || v->data[i] == '\n' || v->data[i] == '\r') {
      if (nx_web_write("data: ", 6) ||
          nx_web_write(v->data + start, i - start) || nx_web_write("\n", 1))
        return -1;
      if (i + 1 < v->len && v->data[i] == '\r' && v->data[i + 1] == '\n')
        i++;
      start = i + 1;
    }
  }
  return nx_web_write("\n", 1);
}
int64_t nx_sse_emit(const NaxusString *value) {
  return nx_sse_event(NULL, NULL, value, -1);
}
