// RFC 6455, no extensions. Control frames may interleave fragments. One
// writer per connection, bounded messages, no unbounded outbound queue.
#include "naxus_web.h"
#include <openssl/evp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

enum { MAX_MESSAGE = 1024 * 1024 };
typedef struct {
  NaxusString view;
  unsigned char *bytes;
  int opcode, closed;
  size_t limit;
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
int nx_ws_open(const NaxusString *key, int status, size_t limit);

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
  return nx_ws_open(key, 101, MAX_MESSAGE);
}
#endif
int nx_ws_open(const NaxusString *key, int status, size_t limit) {
  if (!key || key->len != 24 || memcmp(key->data + 22, "==", 2) || !limit || limit > MAX_MESSAGE)
    return -1;
  unsigned char decoded[24], check[25], hash[EVP_MAX_MD_SIZE], accept[32];
  unsigned int n;
  if (EVP_DecodeBlock(decoded, (const unsigned char *)key->data, 24) != 18 ||
      EVP_EncodeBlock(check, decoded, 16) != 24 || memcmp(key->data, check, 24))
    return -1;
  char data[61];
  memcpy(data, key->data, 24);
  memcpy(data + 24, "258EAFA5-E914-47DA-95CA-C5AB0DC85B11", 36);
  if (!EVP_Digest(data, 60, hash, &n, EVP_sha1(), NULL) || n != 20 ||
      EVP_EncodeBlock(accept, hash, n) != 28)
    return -1;
  void **r = nx_web_resource(0, release);
  if (!r || *r || !(*r = calloc(1, sizeof(Socket))) || nx_web_stream(status))
    return -1;
  ((Socket *)*r)->limit = limit;
  char buf[256];
  int len = snprintf(
      buf, sizeof buf,
      "HTTP/1.1 %d Switching Protocols\r\nUpgrade: websocket\r\nConnection: "
      "Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n",
      status, accept);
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
int nx_ws_opcode(void) {
  Socket *s = current();
  return s && !s->closed ? s->opcode : 0;
}
void nx_ws_finish(int reason) {
  Socket *s = current();
  if (s)
    finish(s, reason);
}
#ifndef NX_HTTP_PACKAGE
void nx_ws_close(void) { nx_ws_finish(1000); }
#endif
int64_t nx_ws_next(void) {
  Socket *s = current();
  if (!s || s->closed)
    return 0;
  size_t used = 0;
  s->opcode = 0;
  for (;;) {
    unsigned char h[2], mask[4], control[125];
    if (nx_web_read(h, 2))
      return 0;
    int op = h[0] & 15, fin = h[0] & 128;
    uint64_t n = h[1] & 127;
    if ((h[0] & 112) || !(h[1] & 128) || (op >= 8 && (!fin || n > 125)))
      return finish(s, 1002);
    if (n >= 126) {
      int bytes = n == 126 ? 2 : 8;
      unsigned char size[8];
      if (nx_web_read(size, bytes))
        return 0;
      n = 0;
      for (int i = 0; i < bytes; i++)
        n = n * 256 + size[i];
      if (n < 126 || (bytes == 8 && (n < 65536 || size[0] & 128)))
        return finish(s, 1002);
    }
    if (nx_web_read(mask, 4))
      return 0;
    unsigned char *out = control;
    if (op < 8) {
      if (op > 2 || (!op && !s->opcode) || (op && s->opcode))
        return finish(s, 1002);
      if (n > s->limit - used)
        return finish(s, 1009);
      if (op)
        s->opcode = op;
      unsigned char *p = realloc(s->bytes, used + n + 1);
      if (!p)
        return finish(s, 1011);
      s->bytes = p;
      out = p + used;
    }
    if (nx_web_read(out, n))
      return 0;
    for (size_t i = 0; i < n; i++)
      out[i] ^= mask[i % 4];
    if (op == 9) {
      if (frame(10, out, n))
        return 0;
      continue;
    }
    if (op == 10)
      continue;
    if (op == 8) {
      if (n == 1)
        return finish(s, 1002);
      if (n >= 2) {
        int code = out[0] * 256 + out[1];
        if (code < 1000 || code >= 5000 || (code > 1014 && code < 3000) ||
            code == 1004 || code == 1005 || code == 1006)
          return finish(s, 1002);
        if (!naxus_valid_utf8((char *)out + 2, n - 2))
          return finish(s, 1007);
      }
      frame(8, out, n);
      s->closed = 1;
      return 0;
    }
    if (op >= 8)
      return finish(s, 1002);
    used += n;
    if (fin) {
      if (s->opcode == 1 && !naxus_valid_utf8((char *)s->bytes, used))
        return finish(s, 1007);
      s->bytes[used] = 0;
      s->view = (NaxusString){(char *)s->bytes, used};
      return 1;
    }
  }
}
const NaxusString *nx_ws_text(void) {
  Socket *s = current();
  return s ? &s->view : NULL;
}
int64_t nx_ws_send(const NaxusString *v) {
  Socket *s = current();
  if (!s || s->closed || !v || v->len > s->limit)
    return -1;
  if (s->opcode == 1 && !naxus_valid_utf8(v->data, v->len))
    return -1;
  return frame(s->opcode == 2 ? 2 : 1, v->data, v->len);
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
