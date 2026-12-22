// Optional part of the thread-local reactor. Only DNS runs on the file pool.
// A socket is published as a generation number after connect/accept succeeds.
#include <arpa/inet.h>
#include <netdb.h>
#include <poll.h>
#ifdef NX_ASYNC_TLS
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <signal.h>
#endif
extern void *naxus_list_int_new(void);
extern void naxus_list_int_free(void *);
extern long long naxus_list_int_len(void *);
extern long long naxus_list_int_get(void *, long long);
extern int naxus_list_int_push(void *, long long);
static void remove_job(Job *);
static int submit(Job *);
static void socket_io(Job *);
int64_t nx_async_cmd(void *, int, int64_t, int64_t, int64_t,
                     const NaxusString *, const NaxusString *);
enum {
  NX_LISTEN = 22,
  NX_CONNECT,
  NX_ACCEPT,
  NX_CONNECT_TLS,
  NX_READ_BYTES,
  NX_WRITE_BYTES,
  NX_TAKE_SOCKET,
  NX_TAKE_BYTES,
  NX_CLOSE_SOCKET,
  NX_PORT,
  NX_ACCEPT_TLS,
  NX_OPEN
};
#define NX_HANDLE_BASE (INT64_C(1) << 32)
typedef struct Network {
  int action, port, writing, connecting, users, broken;
  struct addrinfo *addresses, *next;
  Job *owner;
#ifdef NX_ASYNC_TLS
  SSL *ssl;
  SSL_CTX *ctx;
#endif
} Network;
#ifdef NX_ASYNC_TLS
static void tls_io(Job *, SSL *, int);
#endif
static void release_network(Job *j) {
  Network *n = j->net;
  if (n->addresses)
    freeaddrinfo(n->addresses);
#ifdef NX_ASYNC_TLS
  if (n->ssl) {
    if (j->op == NX_OPEN && !n->broken)
      tls_io(j, n->ssl, 0);
    SSL_free(n->ssl);
  }
  if (n->ctx)
    SSL_CTX_free(n->ctx);
#endif
  if (n->owner) {
    n->owner->net->users--;
#ifdef NX_ASYNC_TLS
    if (n->owner->net->ssl && (!j->done || j->status))
      n->owner->net->broken = 1;
#endif
  }
  free(n);
}
static void resolve_host(Job *j) {
  Network *n = j->net;
  char port[8];
  snprintf(port, sizeof port, "%d", n->port);
  struct addrinfo hints = {.ai_family = AF_UNSPEC,
                           .ai_socktype = SOCK_STREAM,
                           .ai_flags = AI_NUMERICSERV};
  if (getaddrinfo(j->path, port, &hints, &n->addresses))
    j->status = 13;
  n->next = n->addresses;
}
static int configure(int fd) {
#ifdef SO_NOSIGPIPE
  int yes = 1;
  if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof yes))
    return -1;
#endif
  return fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ||
                 fcntl(fd, F_SETFL, O_NONBLOCK) < 0
             ? -1
             : 0;
}
static void fail_socket(Job *j) {
  j->status = 13;
  j->done = 1;
}
#ifdef NX_ASYNC_TLS
// OpenSSL must see the same buffer on retry. A read may need write readiness
// and vice versa, including during the handshake.
static void tls_step(Job *j, SSL *ssl, int handshake) {
  Network *n = j->net;
  size_t size = 0;
  ERR_clear_error();
  // Best effort on a nonblocking close. Do not wait for the peer here.
  if (j->op == NX_OPEN) {
    SSL_shutdown(ssl);
    return;
  }
  int r = handshake ? SSL_do_handshake(ssl)
          : j->op == 5
              ? SSL_read_ex(ssl, j->data, j->size, &size)
              : SSL_write_ex(ssl, j->data + j->sent, j->size - j->sent, &size);
  if (r == 1) {
    if (handshake)
      j->done = 1;
    else if (j->op == 5) {
      j->size = size;
      j->done = 1;
    } else {
      j->sent += size;
      j->done = j->sent == j->size;
    }
    return;
  }
  int error = SSL_get_error(ssl, r);
  if (error == SSL_ERROR_WANT_READ || error == SSL_ERROR_WANT_WRITE)
    n->writing = error == SSL_ERROR_WANT_WRITE;
  else if (!handshake && j->op == 5 && error == SSL_ERROR_ZERO_RETURN) {
    j->done = 1;
    j->size = 0;
  } else
    fail_socket(j);
}
static void tls_io(Job *j, SSL *ssl, int handshake) {
#ifdef SO_NOSIGPIPE
  tls_step(j, ssl, handshake);
#else
  // Do not change the process-wide SIGPIPE disposition.
  sigset_t set, old, pending;
  sigemptyset(&set);
  sigaddset(&set, SIGPIPE);
  if (pthread_sigmask(SIG_BLOCK, &set, &old)) {
    fail_socket(j);
    return;
  }
  sigpending(&pending);
  tls_step(j, ssl, handshake);
  if (!sigismember(&pending, SIGPIPE)) {
    struct timespec zero = {0};
    while (sigtimedwait(&set, NULL, &zero) < 0 && errno == EINTR) {
    }
  }
  pthread_sigmask(SIG_SETMASK, &old, NULL);
#endif
}
static void start_tls(Job *j) {
  Network *n = j->net;
  int client = n->action == NX_CONNECT_TLS;
  if (!(n->ssl = SSL_new(n->ctx)) || SSL_set_fd(n->ssl, j->fd) != 1) {
    fail_socket(j);
    return;
  }
  if (client) {
    unsigned char addr[16];
    if (inet_pton(AF_INET, j->path, addr) == 1 ||
        inet_pton(AF_INET6, j->path, addr) == 1) {
      if (!X509_VERIFY_PARAM_set1_ip_asc(SSL_get0_param(n->ssl), j->path)) {
        fail_socket(j);
        return;
      }
    } else if (!SSL_set_tlsext_host_name(n->ssl, j->path) ||
               !SSL_set1_host(n->ssl, j->path)) {
      fail_socket(j);
      return;
    }
    SSL_set_connect_state(n->ssl);
  } else
    SSL_set_accept_state(n->ssl);
  tls_io(j, n->ssl, 1);
}
#endif
static void connected(Job *j) {
#ifdef NX_ASYNC_TLS
  if (j->net->ctx) {
    start_tls(j);
    return;
  }
#endif
  j->done = 1;
}
static void network_io(Job *j) {
  Network *n = j->net;
#ifdef NX_ASYNC_TLS
  if (n->ssl) {
    tls_io(j, n->ssl, 1);
    return;
  }
  if (n->owner && n->owner->net->ssl) {
    tls_io(j, n->owner->net->ssl, 0);
    return;
  }
#endif
  if (n->action == NX_ACCEPT || n->action == NX_ACCEPT_TLS) {
    int fd = accept(j->fd, NULL, NULL);
    if (fd < 0) {
      if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
        fail_socket(j);
      return;
    }
    close(j->fd);
    j->fd = fd;
    n->owner->net->users--;
    n->owner = NULL;
    if (configure(fd))
      fail_socket(j);
    else
      connected(j);
    return;
  }
  if (n->action != NX_CONNECT && n->action != NX_CONNECT_TLS &&
      n->action != NX_LISTEN) {
    socket_io(j);
    return;
  }
  if (n->connecting) {
    struct pollfd p = {.fd = j->fd, .events = POLLOUT};
    int ready = poll(&p, 1, 0);
    if (!ready || (ready < 0 && errno == EINTR))
      return;
    int error = 0;
    socklen_t len = sizeof error;
    n->connecting = 0;
    if (ready > 0 && !getsockopt(j->fd, SOL_SOCKET, SO_ERROR, &error, &len) &&
        !error) {
      connected(j);
      return;
    }
    close(j->fd);
    j->fd = -1;
  }
  while (n->next) {
    struct addrinfo *a = n->next;
    n->next = a->ai_next;
    j->fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
    if (j->fd < 0)
      continue;
    if (!configure(j->fd)) {
      if (n->action == NX_LISTEN) {
        if (!bind(j->fd, a->ai_addr, a->ai_addrlen) &&
            !listen(j->fd, SOMAXCONN)) {
          j->done = 1;
          return;
        }
      } else if (!connect(j->fd, a->ai_addr, a->ai_addrlen)) {
        connected(j);
        return;
      } else if (errno == EINPROGRESS) {
        n->writing = n->connecting = 1;
        return;
      }
    }
    close(j->fd);
    j->fd = -1;
  }
  fail_socket(j);
}
static int valid_name(const NaxusString *s) {
  return s && s->len && !memchr(s->data, 0, s->len);
}
static int setup_network(Job *j, int op, int64_t x, const NaxusString *a,
                         const NaxusString *b) {
  Network *n = j->net;
  n->action = op;
  n->writing = j->op == 6;
#ifdef NX_ASYNC_TLS
  if (op == NX_CONNECT_TLS || op == NX_ACCEPT_TLS) {
    int client = op == NX_CONNECT_TLS;
    n->ctx = SSL_CTX_new(client ? TLS_client_method() : TLS_server_method());
    if (!n->ctx || !SSL_CTX_set_min_proto_version(n->ctx, TLS1_2_VERSION))
      return 13;
    if (client) {
      SSL_CTX_set_verify(n->ctx, SSL_VERIFY_PEER, NULL);
      if (!SSL_CTX_set_default_verify_paths(n->ctx))
        return 13;
    } else {
      if (!valid_name(a) || !valid_name(b))
        return 13;
      char *cert = copy(a), *key = copy(b);
      int ok =
          cert && key &&
          SSL_CTX_use_certificate_chain_file(n->ctx, cert) == 1 &&
          SSL_CTX_use_PrivateKey_file(n->ctx, key, SSL_FILETYPE_PEM) == 1 &&
          SSL_CTX_check_private_key(n->ctx) == 1;
      free(cert);
      free(key);
      if (!ok)
        return 13;
    }
  }
#else
  (void)b;
  if (op == NX_CONNECT_TLS || op == NX_ACCEPT_TLS)
    return 13;
#endif
  if (op == NX_LISTEN || op == NX_CONNECT || op == NX_CONNECT_TLS) {
    if (!valid_name(a) || a->data[0] == '.' || x < 0 || x > 65535 ||
        (!x && op != NX_LISTEN))
      return 13;
    if (!(j->path = copy(a)))
      return 5;
    n->port = (int)x;
    return submit(j) ? 13 : 0;
  }
  int accepting = op == NX_ACCEPT || op == NX_ACCEPT_TLS;
  if (x >= NX_HANDLE_BASE) {
    Job *h = find(x - NX_HANDLE_BASE);
    if (!h || h->op != NX_OPEN || h->net->broken ||
        accepting != (h->net->action == NX_LISTEN))
      return 13;
#ifdef NX_ASYNC_TLS
    if (h->net->ssl && h->net->users)
      return 13;
#endif
    n->owner = h;
    h->net->users++;
    j->fd = dup(h->fd);
  } else if (!accepting && x >= 0 && x <= INT_MAX)
    j->fd = dup((int)x);
  if (j->fd < 0)
    return 13;
  if (accepting)
    return 0;
  if (j->op == 5) {
    j->size = 4096;
    j->data = malloc(j->size);
  } else if (op == NX_WRITE_BYTES) {
    void *list = (void *)a;
    j->size = (size_t)naxus_list_int_len(list);
    j->data = malloc(j->size ? j->size : 1);
    if (!j->data)
      return 5;
    for (size_t i = 0; i < j->size; i++) {
      long long v = naxus_list_int_get(list, i);
      if (v < 0 || v > 255)
        return 13;
      j->data[i] = (char)(unsigned char)v;
    }
  } else {
    j->size = a->len;
    j->data = copy(a);
  }
  if (!j->data)
    return 5;
  if (!j->size)
    j->done = 1;
  return 0;
}
int64_t nx_async_net(void *scope, int op, int64_t x, int64_t y, int64_t z,
                     const NaxusString *a, const NaxusString *b) {
  if (op == NX_PORT || op == NX_CLOSE_SOCKET) {
    Job *h = x > NX_HANDLE_BASE ? find(x - NX_HANDLE_BASE) : NULL;
    if (!h || h->op != NX_OPEN)
      return -13;
    if (op == NX_CLOSE_SOCKET) {
      if (h->net->users)
        return -13;
      remove_job(h);
      return 0;
    }
    struct sockaddr_storage addr;
    socklen_t len = sizeof addr;
    if (getsockname(h->fd, (struct sockaddr *)&addr, &len))
      return -13;
    return ntohs(addr.ss_family == AF_INET
                     ? ((struct sockaddr_in *)&addr)->sin_port
                     : ((struct sockaddr_in6 *)&addr)->sin6_port);
  }
  if (op == NX_TAKE_SOCKET || op == NX_TAKE_BYTES) {
    Job *j = find(x);
    if (!j || !j->net || !j->done || j->status || j->op == NX_OPEN)
      return -13;
    if (op == NX_TAKE_SOCKET) {
      j->op = NX_OPEN;
      if (j->net->addresses) {
        freeaddrinfo(j->net->addresses);
        j->net->addresses = j->net->next = NULL;
      }
      free(j->path);
      j->path = NULL;
      return NX_HANDLE_BASE + x;
    }
    void *list = naxus_list_int_new();
    if (!list) {
      remove_job(j);
      return -5;
    }
    for (size_t i = 0; i < j->size; i++)
      if (!naxus_list_int_push(list, (unsigned char)j->data[i])) {
        naxus_list_int_free(list);
        remove_job(j);
        return -5;
      }
    remove_job(j);
    return (intptr_t)list;
  }
  int64_t id = nx_async_cmd(scope, 7, 0, y, z, NULL, NULL);
  if (id < 0)
    return id;
  Job *j = find(id);
  j->op = op == 6 || op == NX_WRITE_BYTES ? 6 : 5;
  if (j->done)
    return id;
  j->net = calloc(1, sizeof(Network));
  int error = j->net ? setup_network(j, op, x, a, b) : 5;
  if (error) {
    remove_job(j);
    return -error;
  }
  return id;
}
#ifdef NX_ASYNC_TLS
int64_t nx_async_tls(void *scope, int op, int64_t x, int64_t y, int64_t z,
                     const NaxusString *a, const NaxusString *b) {
  return nx_async_net(scope, op, x, y, z, a, b);
}
#endif
