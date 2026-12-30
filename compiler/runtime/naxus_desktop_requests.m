// Private adapter for the Desktop review build. The Naxus core chooses
// admission, bounds, lifetime and the winner of cancellation vs delivery.
// URLSession and callbacks stay on the application's main queue.
#import "naxus_desktop_scope.h"
extern NaxusString *naxus_string_dup(const NaxusString *);
typedef int (*NXPublish)(void *, int64_t, void *);
typedef void (*NXCloseSource)(void *);

@interface NXRequest : NSObject <NSURLSessionDataDelegate>
@property(weak) NXScope *scope;
@property int number, owner, status;
@property int64_t generation;
@property(strong) NSURLSession *session;
@property(strong) NSURLSessionDataTask *task;
@property(strong) NSMutableData *data;
@property(copy) NSString *body;
@property NXPublish publish;
@property NXCloseSource closeSource;
- (void *)source;
- (void)close;
- (void)deliver;
@end

static void nxCancelRequest(NXScope *s, int number) {
  NXRequest *r = s.requests[@(number)];
  [s.requests removeObjectForKey:@(number)];
  [r.task cancel];
  [r.session invalidateAndCancel];
#ifdef NX_UI_ABORT
  NX_UI_ABORT(r);
#endif
  [r close];
}

static void nxCancelRequests(NXScope *s, int owner) {
  int number;
  while ((number = NX_UI_CALL(retireRequest, s.deliveries, owner)))
    nxCancelRequest(s, number);
}

@implementation NXRequest {
  void *channel;
}
- (void *)source { return &channel; }
- (void)close {
  NXScope *s = self.scope;
  for (NSUInteger i = s.watches.count; i > 0; --i) {
    NXWatch *watch = s.watches[i - 1];
    if (watch.source == &channel) {
      [watch cancel];
      [s.watches removeObjectAtIndex:i - 1];
    }
  }
  if (_closeSource) {
    _closeSource(&channel);
    _closeSource = NULL;
  }
  _publish = NULL;
}

- (void)deliver {
  NXScope *s = self.scope;
  if (!s)
    return;
  int64_t generation = s.owners[@(_owner)].longLongValue;
  if (!NX_UI_CALL(live, generation, _generation, true) ||
      !NX_UI_CALL(takeRequest, s.deliveries, _number, _owner, generation))
    return;
  // Remove before invoking user code. A callback may start a new request.
  [s.requests removeObjectForKey:@(_number)];
  NXRequest *prior = s.reply;
  @try {
    s.reply = self;
    if (_publish) {
      NXUIFailure failure = {0};
      if (_publish(&channel, _number, &failure) != 1 || failure.raised)
        ui_cancel(s);
    }
  } @finally {
    s.reply = prior;
    [self close];
  }
}

- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task
    willPerformHTTPRedirection:(NSHTTPURLResponse *)response
                    newRequest:(NSURLRequest *)request
             completionHandler:(void (^)(NSURLRequest *))completion {
  (void)session; (void)task; (void)response; (void)request;
  completion(nil);
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task
    didReceiveChallenge:(NSURLAuthenticationChallenge *)challenge
    completionHandler:(void (^)(NSURLSessionAuthChallengeDisposition, NSURLCredential *))completion {
  (void)session; (void)task; (void)challenge;
  completion(NSURLSessionAuthChallengeCancelAuthenticationChallenge, nil);
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task
    didReceiveData:(NSData *)chunk {
  (void)session;
  if (!NX_UI_CALL(requestLimit, (int64_t)_data.length + (int64_t)chunk.length)) {
    [task cancel];
    _data = nil;
    return;
  }
  [_data appendData:chunk];
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task
    didCompleteWithError:(NSError *)error {
  [session finishTasksAndInvalidate];
  _session = nil;
  if (error || !_data || ![task.response isKindOfClass:NSHTTPURLResponse.class]) {
    _status = 0;
  } else {
    _body = [[NSString alloc] initWithData:_data encoding:NSUTF8StringEncoding];
    _status = _body ? (int)[(NSHTTPURLResponse *)task.response statusCode] : 0;
  }
  _data = nil;
#ifdef NX_UI_READY
  NX_UI_READY(self);
#else
  [self deliver];
#endif
}
@end

int ui_request(NXScope *s, const NaxusString *method, const NaxusString *url,
               const NaxusString *body, void *failed) {
  (void)failed;
  int port = NX_UI_CALL(requestPort, method, url, body->len);
  if (!port)
    return 0;
  NSURL *target = [NSURL URLWithString:ui_text(url)];
  if (![target.host isEqual:@"127.0.0.1"] || target.port.intValue != port ||
      ![target.scheme isEqual:@"http"] || target.user || target.password)
    return 0;
  int owner = s.current;
  int64_t generation = s.owners[@(owner)].longLongValue;
  if (!generation)
    return 0;
  if (!s.deliveries) {
    s.deliveries = naxus_list_ptr_new();
    if (!s.deliveries)
      return 0;
    s.cancelRequests = nxCancelRequests;
    s.requests = [NSMutableDictionary new];
  }
  int number = NX_UI_CALL(issueRequest, s.deliveries, s.issued, owner, generation);
  if (!number)
    return 0;
  s.issued = number;
  NXRequest *r = [NXRequest new];
  r.scope = s;
  r.owner = owner;
  r.generation = generation;
  r.number = number;
  r.data = [NSMutableData new];
  s.requests[@(number)] = r;
  NSURLSessionConfiguration *config = NSURLSessionConfiguration.ephemeralSessionConfiguration;
  config.HTTPCookieStorage = nil;
  config.HTTPShouldSetCookies = NO;
  config.URLCredentialStorage = nil;
  config.URLCache = nil;
  config.connectionProxyDictionary = @{@"HTTPEnable": @NO, @"HTTPSEnable": @NO, @"SOCKSEnable": @NO};
  config.timeoutIntervalForResource = NX_UI_CALL(requestTimeout, port);
  config.timeoutIntervalForRequest = config.timeoutIntervalForResource;
  NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:target];
  request.HTTPMethod = ui_text(method);
  if (body->len) {
    request.HTTPBody = [NSData dataWithBytes:body->data length:body->len];
    [request setValue:@"text/plain; charset=utf-8" forHTTPHeaderField:@"Content-Type"];
  }
  r.session = [NSURLSession sessionWithConfiguration:config delegate:r delegateQueue:NSOperationQueue.mainQueue];
  r.task = [r.session dataTaskWithRequest:request];
  [r.task resume];
  return number;
}

void ui_abort_request(NXScope *s, int number, void *failed) {
  (void)failed;
  if (s.deliveries && NX_UI_CALL(takeRequest, s.deliveries, number, s.current,
                                 s.owners[@(s.current)].longLongValue))
    nxCancelRequest(s, number);
}

void *ui_completed(NXScope *s, int number, NXPublish publish, NXCloseSource closeSource) {
  if (!s.deliveries || NX_UI_CALL(pendingRequest, s.deliveries, number, s.current,
                                   s.owners[@(s.current)].longLongValue) < 0)
    return NULL;
  NXRequest *r = s.requests[@(number)];
  r.publish = publish;
  r.closeSource = closeSource;
  return r.source;
}

int ui_status(NXScope *s, int number, void *failed) {
  (void)failed;
  NXRequest *r = s.reply;
  if (!r || number != r.number || r.owner != s.current ||
      !NX_UI_CALL(live, s.owners[@(s.current)].longLongValue, r.generation, true))
    return 0;
  return r.status;
}

NaxusString *ui_body(NXScope *s, int number, _Bool *failed) {
  NaxusString view = {0};
  ui_view(ui_status(s, number, failed) ? s.reply.body : @"", &view);
  NaxusString *result = naxus_string_dup(&view);
  if (!result)
    *failed = 1;
  return result;
}
