#include "naxus_web.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Naxus supplies the field order, prefixes and line boundaries. Keep the
// common, short line in a single socket write with no heap allocation.
static int safe(const NaxusString *v) {
  return v && v->len <= 64 && !memchr(v->data, '\r', v->len) &&
         !memchr(v->data, '\n', v->len) && !memchr(v->data, 0, v->len);
}
int nx_sse_open(int status, const NaxusString *reason, const NaxusString *mime,
                const NaxusString *cache) {
  if (!safe(reason) || !safe(mime) || !safe(cache)) return -1;
  char header[320];
  int n = snprintf(header, sizeof header,
      "HTTP/1.1 %d %.*s\r\nContent-Type: %.*s\r\nCache-Control: %.*s\r\nConnection: close\r\n\r\n",
      status, (int)reason->len, reason->data, (int)mime->len, mime->data,
      (int)cache->len, cache->data);
  if (n <= 0 || (size_t)n >= sizeof header || nx_web_stream(NX_WEB_EVENTS)) return -1;
  return nx_web_write(header, n);
}
int nx_sse_write_line(const NaxusString *prefix, const NaxusString *value,
                      size_t start, size_t end, int last) {
  if (!safe(prefix) || !value || start > end || end > value->len) return -1;
  size_t len = end - start, tail = last ? 2 : 1;
  char line[1090];
  if (len <= sizeof line - prefix->len - tail) {
    memcpy(line, prefix->data, prefix->len);
    memcpy(line + prefix->len, value->data + start, len);
    memcpy(line + prefix->len + len, "\n\n", tail);
    return nx_web_write(line, prefix->len + len + tail);
  }
  return nx_web_write(prefix->data, prefix->len) ||
         nx_web_write(value->data + start, len) || nx_web_write("\n\n", tail);
}
int nx_sse_write_number(const NaxusString *prefix, int64_t number) {
  if (!safe(prefix)) return -1;
  char buf[96];
  int n = snprintf(buf, sizeof buf, "%.*s%lld\n", (int)prefix->len, prefix->data, (long long)number);
  return n <= 0 || (size_t)n >= sizeof buf || nx_web_write(buf, n);
}

#ifndef NX_HTTP_PACKAGE
// Standalone entry points for the legacy compiler's direct stream ABI.
int64_t nx_sse_start(void) {
  static const char header[] =
      "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: "
      "no-cache\r\nConnection: close\r\n\r\n";
  if (nx_web_stream(NX_WEB_EVENTS))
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
#endif
