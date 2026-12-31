// Per-mount storage. No AppKit dependency. All calls take place on the UI
// thread. A method borrows its arguments for the current autorelease pool.
#import "naxus_desktop_scope.h"
#ifndef NX_UI_TRACE
#define NX_UI_TRACE(scope, kind, index) ((void)0)
#endif
@implementation NXBinding
- (void)dealloc {
  naxus_list_ptr_free(_deps, NULL);
}
@end

// This replaces the owner dictionary. All fixed entries share one Native
// value buffer, with no component object, hook closure or per-owner map.
@implementation NXOwners
- (instancetype)init {
  if ((self = [super init])) {
    _rows = naxus_list_ptr_new();
    if (!_rows)
      [NSException raise:NSMallocException format:@"Cannot allocate owner table"];
  }
  return self;
}
- (NSNumber *)objectForKeyedSubscript:(NSNumber *)index {
  int64_t value = NX_UI_CALL(generation, _rows, index.intValue);
  return value ? @(value) : nil;
}
- (void)dealloc { naxus_list_ptr_free(_rows, NULL); }
@end

@implementation NXWatch
- (void)cancel {
  if (_ticket) {
    _releaseTicket(_ticket);
    _ticket = NULL;
  }
}
- (void)dealloc { [self cancel]; }
@end


@implementation NXScope
- (instancetype)init {
  if ((self = [super init])) {
    _values = [NSMutableDictionary new];
    _outputs = [NSMutableDictionary new];
    _owners = [NXOwners new];
    _selectors = [NSMutableArray new];
    _subscriptions = [NSMutableArray new];
    _pending = [NSMutableSet new];
    _registration = naxus_list_ptr_new();
    if (!_registration)
      [NSException raise:NSMallocException format:@"Cannot allocate subscriptions"];
  }
  return self;
}
- (void)dealloc {
  naxus_list_ptr_free(_deliveries, NULL);
  naxus_list_ptr_free(_registration, NULL);
}
- (void)clearBindings {
  [_subscriptions removeAllObjects];
  naxus_list_ptr_free(_registration, NULL);
  _registration = NULL;
}
- (void)schedule {
}
- (void)detach:(int)owner {
  if (_owners[@(owner)]) {
    NX_UI_CALL(attach, _owners.rows, owner, 0);
    _owners.count--;
  }
  [_pending removeObject:@(owner)];
  if (_cancelRequests)
    _cancelRequests(self, owner);
  for (NSUInteger i = _watches.count; i > 0; --i) {
    NXWatch *watch = _watches[i - 1];
    if (watch.owner == owner) {
      [watch cancel];
      [_watches removeObjectAtIndex:i - 1];
    }
  }
  if (_stopDirectories)
    _stopDirectories(self, owner);
  if (_registration) {
    NX_UI_CALL(unlisten, _registration, owner);
    for (NSUInteger i = _subscriptions.count; i > 0; --i)
      if (_subscriptions[i - 1].owner == owner)
        [_subscriptions removeObjectAtIndex:i - 1];
  }
  for (NSNumber *slot in _outputs.allKeys)
    if ([(NXBinding *)_outputs[slot] owner] == owner)
      [_outputs removeObjectForKey:slot];
}
@end

id ui_string(const char *s, int64_t length) {
  return [[NSString alloc] initWithBytes:s
                                  length:length
                                encoding:NSUTF8StringEncoding];
}
// Immutable UI snapshots own UTF-8 copied from a native view. In the
// opposite direction the synchronous native call borrows the event text.
id ui_text(const NaxusString *value) {
  return ui_string(value->data, value->len);
}
void ui_view(NSString *value, NaxusString *view) {
  view->data = value.UTF8String;
  view->len = [value lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
}
int64_t ui_number(NSNumber *value) { return value.longLongValue; }
void ui_begin(NXScope *s) { s.cancelled = NO; }
void ui_cancel(NXScope *s) { s.cancelled = YES; }
_Bool ui_cancelled(NXScope *s) { return s.cancelled; }
id ui_int(int64_t i) { return @(i); }
id ui_concat(NSString *prefix, id value) {
  return [(prefix ?: @"") stringByAppendingString:[value description]];
}
id ui_list(void) { return [NSMutableArray new]; }
id ui_insert(NSMutableArray *row, int index, id value) {
  while (row.count <= (NSUInteger)index)
    [row addObject:NSNull.null];
  row[index] = value;
  return row;
}
id ui_field(NSArray *row, int index) { return row[index]; }
id ui_at(NSArray *list, NSNumber *index) {
  return list[index.unsignedIntegerValue];
}
void ui_push(NSMutableArray *list, NSArray *row) {
  [list addObject:[row copy]];
}
id ui_length(NSArray *list) { return @(list.count); }
_Bool ui_positive(NSNumber *a) { return a.longLongValue > 0; }

// Slot zero's namespace also holds the root-scoped Store. Declaration
// slots are module-wide. A child can only access a parent via its bindings.
static NSNumber *nxSlot(int owner, int slot) {
  return @(((int64_t)owner << 32) | (uint32_t)slot);
}
id ui_read(NXScope *s, int owner, int slot) {
  return s.values[nxSlot(owner, slot)];
}
id ui_get(NXScope *s, int slot) { return ui_read(s, s.current, slot); }
id ui_shared(NXScope *s, int slot) { return ui_read(s, 0, slot); }
void ui_set(NXScope *s, int slot, id value) {
  s.values[nxSlot(s.current, slot)] = [value copy];
}
// Keep the Native owning return until the instance releases its field.
// Only an explicit owned object needs this holder.
@interface NXOwned : NSObject <NSCopying>
@property void *raw;
@property void (*drop)(void *);
@end
@implementation NXOwned
- (id)copyWithZone:(NSZone *)zone { return self; }
- (void)dealloc { if (_raw) _drop(_raw); }
@end
id ui_own(void *raw, void (*drop)(void *)) {
  NXOwned *field = [NXOwned new];
  field.raw = raw;
  field.drop = drop;
  return field;
}
void *ui_object(NXScope *s, int slot) {
  NXOwned *field = ui_get(s, slot);
  return field.raw;
}

void ui_append(NXScope *s, int slot, id value) {
  NSArray *rows = ui_get(s, slot);
  ui_set(s, slot, [rows arrayByAddingObject:[value copy]]);
}
int ui_owner(NXScope *s) { return s.current; }
void ui_select(NXScope *s, int owner) { s.current = owner; }
void ui_walk(NXScope *s) {
  s.current = 0;
  s.order = 0;
  s.epoch++;
}
void ui_mute(NXScope *s, NSNumber *target, _Bool muted) {
  NX_UI_CALL(mute, s.owners.rows, target ? target.intValue : -1, muted);
}
int ui_visit(NXScope *s, int parent, int site, NSNumber *key, int definition) {
  int owner = NX_UI_CALL(visit, s.owners.rows, parent, site, key.longLongValue,
                         definition, s.epoch, s.order++);
  if (owner == -2)
    [NSException raise:NSInvalidArgumentException format:@"duplicate desktop key"];
  return owner;
}
void ui_prune(NXScope *s, void (*destroy)(NXScope *, int)) {
  int count = NX_UI_CALL(invalidate, s.owners.rows, s.epoch);
  s.owners.count -= count;
  while (count-- > 0) {
    int owner = NX_UI_CALL(retiring, s.owners.rows);
    s.current = owner;
    int definition = NX_UI_CALL(release, s.owners.rows, owner, s.epoch);
    destroy(s, definition);
  }
  s.current = 0;
}
_Bool ui_attached(NXScope *s, int owner) {
  return s.owners[@(owner)] != nil;
}
// A null target selects the whole sibling group. Repeating a transition
// must not re-run hooks or register duplicate observers.
_Bool ui_transition(NXScope *s, int owner, NSNumber *target, _Bool attach) {
  return NX_UI_CALL(transition, !target || [target isEqual:@(owner)],
                    ui_attached(s, owner), attach);
}
void ui_attach(NXScope *s, int owner) {
  if (!ui_attached(s, owner))
    s.owners.count++;
  NX_UI_CALL(attach, s.owners.rows, owner, ++s.generation);
}
void ui_detach(NXScope *s, int owner) { [s detach:owner]; }
void ui_schedule(NXScope *s, int owner) {
  if (s.initializing || !s.owners[@(owner)])
    return;
  [s.pending addObject:@(owner)];
  [s schedule];
}
static void nxReceive(void *context, int64_t value, void *failed) {
  NXWatch *watch = (__bridge NXWatch *)context;
  NXScope *s = watch.scope;
  int owner = watch.owner;
  if (!watch.ticket || !s ||
      !NX_UI_CALL(live, s.owners[@(owner)].longLongValue, watch.generation, true))
    return;
  int prior = s.current;
  @try {
    s.current = owner;
    watch.sink((__bridge void *)s, value, failed);
  } @finally {
    s.current = prior;
    ui_schedule(s, owner);
  }
}

void *ui_watch(NXScope *s, void *source, NXSink sink, NXObserve observe,
               void (*releaseTicket)(void *)) {
  NXWatch *watch = [NXWatch new];
  watch.scope = s;
  watch.owner = s.current;
  watch.generation = s.owners[@(s.current)].longLongValue;
  if (!watch.generation || !source)
    return NULL;
  watch.source = source;
  watch.sink = sink;
  watch.releaseTicket = releaseTicket;
  watch.ticket = observe(source, (__bridge void *)watch, NULL, nxReceive, -1, 0);
  if (watch.ticket) {
    if (!s.watches)
      s.watches = [NSMutableArray new];
    [s.watches addObject:watch];
  }
  return watch.ticket;
}

_Bool ui_input(NXScope *s, int to, id value, _Bool fresh) {
  if (fresh || ![ui_get(s, to) isEqual:value]) {
    ui_set(s, to, value);
    if (!fresh)
      ui_schedule(s, s.current);
    return 1;
  }
  return 0;
}
void ui_bind_output(NXScope *s, int owner, int receiver, int slot,
                    NXMethod output, id capture) {
  NSNumber *address = nxSlot(owner, slot);
  NXBinding *b = s.outputs[address];
  if (b) {
    b.capture = capture;
    return;
  }
  b = [NXBinding new];
  b.capture = capture;
  b.generation = s.owners[@(owner)].longLongValue;
  b.receiverGeneration = s.owners[@(receiver)].longLongValue;
  b.owner = owner;
  b.receiver = receiver;
  b.method = output;
  s.outputs[address] = b;
}
void ui_emit(NXScope *s, int slot, id arg) {
  int sender = s.current;
  NXBinding *b = s.outputs[nxSlot(sender, slot)];
  if (!b || !NX_UI_CALL(live, s.owners[@(sender)].longLongValue, b.generation, true)
      || !NX_UI_CALL(live, s.owners[@(b.receiver)].longLongValue, b.receiverGeneration, true))
    return;
  @try {
    s.current = b.receiver;
    b.method(s, b.capture ? @[ b.capture, arg ] : arg);
  } @finally {
    // An output also runs a parent handler, even when its Store dispatch
    // leaves every selector equal. Match the parent invalidation in nxHandle.
    s.current = sender;
    ui_schedule(s, b.receiver);
  }
}
void ui_project(NXScope *s, int slot, NXMethod eval) {
  NXBinding *b = [NXBinding new];
  b.slot = slot;
  b.method = eval;
  // Self-hosted Native packs List<int> in value rows as well.
  b.deps = naxus_list_ptr_new();
  if (!b.deps)
    [NSException raise:NSMallocException format:@"Cannot allocate selector inputs"];
  [s.selectors addObject:b];
  ui_set(s, slot, eval(s, nil));
}
void ui_dep(NXScope *s, int slot) {
  NX_UI_CALL(depend, s.selectors.lastObject.deps, slot);
}

static void deliver(NXScope *s, NXBinding *b, NSUInteger index, void *changed) {
  BOOL live = NX_UI_CALL(live, s.owners[@(b.owner)].longLongValue, b.generation, true);
  if (!NX_UI_CALL(notify, !changed, changed && NX_UI_CALL(changed, changed, b.slot),
                  index < s.subscriptions.count && s.subscriptions[index] == b, live))
    return;
  NX_UI_TRACE(s, "notify", index);
  int prior = s.current;
  @try {
    s.current = b.owner;
    b.method(s, [ui_shared(s, b.slot) copy]);
  } @finally {
    s.current = prior;
    ui_schedule(s, b.owner);
  }
}
void ui_subscribe(NXScope *s, int owner, int slot, NXMethod receiver) {
  if (!s.registration || !ui_attached(s, owner))
    return;
  NXBinding *b = [NXBinding new];
  b.slot = slot;
  b.owner = owner;
  b.method = receiver;
  b.generation = s.owners[@(owner)].longLongValue;
  b.token = ++s.sequence;
  NSUInteger index = NX_UI_CALL(listen, s.registration, owner, b.token);
  [s.subscriptions addObject:b];
  BOOL prior = s.busy;
  s.busy = YES;
  @try {
    deliver(s, b, index, NULL);
  } @finally {
    s.busy = prior;
  }
}
void ui_action(NXScope *s, NXMethod reduce, id action) {
  if (s.busy)
    [NSException raise:NSInternalInconsistencyException
                format:@"reentrant Store dispatch"];
  void *changed = naxus_list_ptr_new();
  if (!changed)
    [NSException raise:NSMallocException format:@"Cannot allocate Store changes"];
  s.busy = YES;
  int sender = s.current;
  s.current = 0;
  NSMutableDictionary *old = s.values;
  BOOL committed = NO;
  @try {
    s.values = [old mutableCopy];
#ifdef NX_UI_REPLAY
    NX_UI_REPLAY(s, reduce, action);
#endif
    NX_UI_TRACE(s, "action", 0);
    reduce(s, action);
    if (s.cancelled)
      return;
    for (NSNumber *key in s.values)
      if (key.longLongValue <= INT32_MAX)
        NX_UI_CALL(record, changed, key.intValue, [s.values[key] isEqual:old[key]]);
    for (NXBinding *b in s.selectors) {
      if (!NX_UI_CALL(evaluate, b.deps, changed))
        continue;
      NX_UI_TRACE(s, "evaluate", b.slot);
      id value = b.method(s, nil);
      if (s.cancelled)
        return;
      if (NX_UI_CALL(record, changed, b.slot, [value isEqual:old[@(b.slot)]])) {
        ui_set(s, b.slot, value);
      }
    }
    committed = YES;
    int64_t after = 0, limit = s.sequence;
    while (s.registration) {
      int64_t index = NX_UI_CALL(next, s.registration, after, limit);
      if (index < 0)
        break;
      NXBinding *b = s.subscriptions[index];
      after = b.token;
      deliver(s, b, index, changed);
    }
  } @finally {
    if (!committed)
      s.values = old;
    naxus_list_ptr_free(changed, NULL);
    s.current = sender;
    s.busy = NO;
  }
}
