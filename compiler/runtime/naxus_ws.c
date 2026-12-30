// RFC 6455, no extensions. Control frames may interleave fragments. One
// writer per connection, bounded messages, no unbounded outbound queue.
#include "naxus_web.h"
#include "naxus_digest.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#ifndef NX_HTTP_PACKAGE
enum { MAX_MESSAGE = 1024 * 1024 };
#endif
typedef struct {
  NaxusString view;
  unsigned char *bytes;
  int opcode, text_opcode, closed;
  size_t limit, capacity, length;
  unsigned char control[125], mask[4], op, final_part;
} Socket;
static void release(void *arg) {
  Socket *s = arg;
  free(s->bytes);
  free(s);
}
static Socket *current(void) {
  void **r = nx_web_resource(0, release);
  return r ? *r : NULL;
}
#ifndef NX_HTTP_PACKAGE
static int matches(const NaxusString *v, const char *s) {
  return v && v->len == strlen(s) && !strncasecmp(v->data, s, v->len);
}
#endif
int nx_ws_token(const NaxusString *v, const NaxusString *token) {
  if (!v)
    return 0;
  size_t i = 0;
  while (i < v->len) {
    while (i < v->len && strchr(" \t,", v->data[i]))
      i++;
    size_t j = i;
    while (j < v->len && !strchr(" \t,", v->data[j]))
      j++;
    if (j - i == token->len && !strncasecmp(v->data + i, token->data, token->len))
      return 1;
    i = j;
  }
  return 0;
}

#ifndef NX_HTTP_PACKAGE
// Legacy direct ABI. The request entry uses HttpSocket.start.
int64_t nx_ws_start(void) {
  static const NaxusString upgrade = {"upgrade", 7};
  const NaxusString *key = nx_web_header("sec-websocket-key");
  const NaxusString *origin = nx_web_header("origin"),
                    *host = nx_web_header("host");
  if (origin) {
    int prefix =
        origin->len >= 8 && !strncasecmp(origin->data, "https://", 8)  ? 8
        : origin->len >= 7 && !strncasecmp(origin->data, "http://", 7) ? 7
                                                                       : 0;
    if (!prefix || !host || origin->len != host->len + prefix ||
        strncasecmp(origin->data + prefix, host->data, host->len)) {
      nx_web_fail(403);
      return -1;
    }
  }
  if (!key || key->len != 24 || memcmp(key->data + 22, "==", 2) ||
      !matches(nx_web_header("sec-websocket-version"), "13") ||
      !matches(nx_web_header("upgrade"), "websocket") ||
      !nx_ws_token(nx_web_header("connection"), &upgrade))
    return -1;
  static const NaxusString suffix = {"258EAFA5-E914-47DA-95CA-C5AB0DC85B11", 36};
  static const NaxusString reason = {"Switching Protocols", 19}, protocol = {"websocket", 9},
                           mode = {"Upgrade", 7};
  return nx_ws_open(key, 101, MAX_MESSAGE, 1, &suffix, &reason, &protocol, &mode);
}
#endif
static int field(const NaxusString *v) {
  return v && v->len && v->len <= 64 && !memchr(v->data, '\r', v->len) &&
         !memchr(v->data, '\n', v->len) && !memchr(v->data, 0, v->len);
}
int nx_ws_open(const NaxusString *key, int status, size_t limit, int text_opcode,
               const NaxusString *suffix,
               const NaxusString *reason, const NaxusString *protocol, const NaxusString *mode) {
  if (!field(reason) || !field(protocol) || !field(mode)) return -1;
  if (!suffix || suffix->len != 36) return -1;
  if (!key || key->len != 24 || memcmp(key->data + 22, "==", 2) || !limit || limit >= SIZE_MAX / 2)
    return -1;
  if (!nx_base64_valid_16(key->data))
    return -1;
  char data[60], accept[29];
  memcpy(data, key->data, 24);
  memcpy(data + 24, suffix->data, 36);
  if (!nx_sha1_base64(data, sizeof data, accept))
    return -1;
  void **r = nx_web_resource(0, release);
  if (!r || *r || !(*r = calloc(1, sizeof(Socket))) || nx_web_stream(NX_WEB_UPGRADED))
    return -1;
  Socket *s = *r;
  s->limit = limit;
  s->text_opcode = s->opcode = text_opcode;
  char buf[320];
  int len = snprintf(
      buf, sizeof buf,
      "HTTP/1.1 %d %.*s\r\nUpgrade: %.*s\r\nConnection: %.*s\r\nSec-WebSocket-Accept: %s\r\n\r\n",
      status, (int)reason->len, reason->data, (int)protocol->len, protocol->data,
      (int)mode->len, mode->data, accept);
  if (len <= 0 || (size_t)len >= sizeof buf) return -1;
  return nx_web_write(buf, len);
}
static int frame(int op, const void *p, size_t n) {
  unsigned char head[135] = {128 | op};
  int k = 2;
  if (n < 126) {
    head[1] = n;
    if (n)
      memcpy(head + 2, p, n);
    return nx_web_write(head, n + 2);
  } else {
    int size = n < 65536 ? 2 : 8;
    head[1] = size == 2 ? 126 : 127;
    for (int i = size; i-- > 0;)
      head[k++] = (unsigned char)(n >> (8 * i));
  }
  return nx_web_write(head, k) || nx_web_write(p, n);
}
static int finish(Socket *s, int reason) {
  if (!s->closed) {
    s->closed = 1;
    unsigned char code[2] = {reason >> 8, reason};
    frame(8, code, 2);
  }
  return 0;
}
void nx_ws_finish(int reason) {
  Socket *s = current();
  if (s)
    finish(s, reason);
}

// Read a bounded, masked wire header. Keep the extended length unsigned
// until it is known to fit in the destination. No application close codes.
static int header(Socket *s) {
  unsigned char h[2];
  if (!s || s->closed || nx_web_read(h, 2)) return -2;
  if ((h[0] & 112) || !(h[1] & 128)) return -1;
  s->op = h[0] & 15;
  s->final_part = h[0] >> 7;
  s->length = h[1] & 127;
  return s->op;
}

// Control storage is separate so a ping cannot invalidate a partial
// message. Reuse the data buffer across messages and grow only as needed.
static int payload(Socket *s, int control, int start) {
  uint64_t n = s->length;
  if (control && n > sizeof s->control) return -1;
  if (n >= 126) {
    int bytes = n == 126 ? 2 : 8;
    unsigned char size[8];
    if (nx_web_read(size, bytes)) return -4;
    n = 0;
    for (int i = 0; i < bytes; ++i) n = n * 256 + size[i];
    if (n < 126 || (bytes == 8 && (n < 65536 || size[0] & 128))) return -1;
  }
  if (nx_web_read(s->mask, sizeof s->mask)) return -4;
  unsigned char *out = s->control;
  if (!control) {
    size_t used = start ? 0 : s->view.len;
    if (n > s->limit - used) return -2;
    if (start) s->opcode = s->op;
    size_t total = used + n;
    if (total + 1 > s->capacity) {
      // Many short fragments must not require one allocation per fragment.
      size_t capacity = s->capacity * 2;
      if (capacity < total + 1) capacity = total + 1;
      if (capacity > s->limit + 1) capacity = s->limit + 1;
      unsigned char *p = realloc(s->bytes, capacity);
      if (!p) return -3;
      s->bytes = p;
      s->capacity = capacity;
    }
    out = s->bytes + used;
    s->bytes[total] = 0;
    s->view = (NaxusString){(char *)s->bytes, total};
  }
  if (nx_web_read(out, n)) return -4;
  for (size_t i = 0; i < n; ++i) out[i] ^= s->mask[i % 4];
  return 0;
}
static int control_code(Socket *s) {
  if (!s->length) return -1;
  if (s->length == 1) return -2;
  return s->control[0] * 256 + s->control[1];
}
static int valid_text(Socket *s, int control) {
  if (control) return s->length >= 2 && s->length <= sizeof s->control &&
      naxus_valid_utf8((char *)s->control + 2, s->length - 2);
  return naxus_valid_utf8(s->view.data, s->view.len);
}
static int echo_control(Socket *s, int opcode, int closed) {
  if (s->length > sizeof s->control) return -1;
  s->closed = closed;
  return frame(opcode, s->control, s->length);
}

#ifdef NX_HTTP_PACKAGE
int nx_ws_header(void) { return header(current()); }
int nx_ws_final(void) { return current()->final_part; }
int nx_ws_payload(int control, int start) { return payload(current(), control, start); }
int nx_ws_code(void) { return control_code(current()); }
int nx_ws_utf8(int control) { return valid_text(current(), control); }
int nx_ws_echo(int opcode, int closed) { return echo_control(current(), opcode, closed); }
#else
// Legacy direct ABI. Only this compiler needs a C message loop.
void nx_ws_close(void) { nx_ws_finish(1000); }
int64_t nx_ws_next(void) {
  Socket *s = current();
  if (!s || s->closed) return 0;
  s->opcode = 0;
  for (;;) {
    int op = header(s);
    if (op == -2) return 0;
    if (op < 0 || (op >= 8 && !s->final_part) ||
        (op < 8 && (op > 2 || (!op && !s->opcode) || (op && s->opcode))))
      return finish(s, 1002);
    int rc = payload(s, op >= 8, op != 0);
    if (rc == -4) return 0;
    if (rc == -1) return finish(s, 1002);
    if (rc < 0) return finish(s, rc == -2 ? 1009 : 1011);
    if (op == 9) {
      if (echo_control(s, 10, 0)) return 0;
      continue;
    }
    if (op == 10) continue;
    if (op == 8) {
      int code = control_code(s);
      if (code != -1) {
        if (code < 1000 || code >= 5000 || (code > 1014 && code < 3000) ||
            code == 1004 || code == 1005 || code == 1006)
          return finish(s, 1002);
        if (!valid_text(s, 1)) return finish(s, 1007);
      }
      echo_control(s, 8, 1);
      return 0;
    }
    if (op >= 8) return finish(s, 1002);
    if (s->final_part) {
      if (s->opcode == 1 && !valid_text(s, 0)) return finish(s, 1007);
      return 1;
    }
  }
}
#endif
const NaxusString *nx_ws_text(void) {
  Socket *s = current();
  return s ? &s->view : NULL;
}
int64_t nx_ws_send(const NaxusString *v) {
  Socket *s = current();
  if (!s || s->closed || !v || v->len > s->limit)
    return -1;
  if (s->opcode == s->text_opcode && v != &s->view && !naxus_valid_utf8(v->data, v->len))
    return -1;
  return frame(s->opcode, v->data, v->len);
}

#if defined(NX_WS_BINARY) && !defined(NX_HTTP_PACKAGE)
extern void *naxus_list_int_new(void);
extern void naxus_list_int_free(void *);
extern int naxus_list_int_push(void *, long long);
extern long long naxus_list_int_len(void *);
extern long long naxus_list_int_get(void *, long long);

int64_t nx_ws_next_binary(void) {
  if (!nx_ws_next())
    return 0;
  Socket *s = current();
  return s->opcode == 2 ? 1 : finish(s, 1003);
}

// The next frame may reuse Socket.bytes. Hand the caller an owned list.
void *nx_ws_bytes(void) {
  Socket *s = current();
  if (!s || s->closed || s->opcode != 2)
    return NULL;
  void *list = naxus_list_int_new();
  if (!list)
    return NULL;
  for (size_t i = 0; i < s->view.len; i++) {
    if (!naxus_list_int_push(list, s->bytes[i])) {
      naxus_list_int_free(list);
      return NULL;
    }
  }
  return list;
}

int64_t nx_ws_send_bytes(void *list) {
  Socket *s = current();
  if (!s || s->closed || !list)
    return -1;
  size_t n = naxus_list_int_len(list);
  if (n > s->limit) {
    finish(s, 1009);
    return -1;
  }
  unsigned char *data = malloc(n ? n : 1);
  if (!data) {
    finish(s, 1011);
    return -1;
  }
  for (size_t i = 0; i < n; i++) {
    long long byte = naxus_list_int_get(list, i);
    if (byte < 0 || byte > 255) {
      free(data);
      finish(s, 1007);
      return -1;
    }
    data[i] = (unsigned char)byte;
  }
  int rc = frame(2, data, n);
  free(data);
  return rc;
}
#endif
