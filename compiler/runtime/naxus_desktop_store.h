// Per-mount storage. No AppKit dependency. All calls take place on the UI
// thread. A method borrows its arguments for the current autorelease pool.
@import Foundation;
#import "naxus_string.h"
#import "naxus_macos_core.h"
#ifndef NX_UI_TRACE
#define NX_UI_TRACE(scope, kind, index) ((void)0)
#endif
typedef id (*NXMethod)(id, id);
typedef int (*NXEntry)(id, int, id);
enum {
  NXMount = -1,
  NXAttach = -2,
  NXDetach = -3,
  NXDestroy = -4,
  NXClose = -5,
  NXRender = -6,
  NXQuit = -7
};
@interface NXBinding : NSObject
@property int owner, slot, receiver;
@property int64_t token;
@property NXMethod method;
@property void *deps;
@end
@implementation NXBinding
- (void)dealloc {
  naxus_list_ptr_free(_deps, NULL);
}
@end

@interface NXScope : NSObject
@property(strong) NSMutableDictionary *values, *outputs, *owners;
@property(strong) NSMutableArray<NXBinding *> *selectors, *subscriptions;
@property(strong) NSMutableSet *pending;
@property BOOL busy, initializing;
@property BOOL cancelled;
@property NSUInteger generation;
@property int64_t sequence;
@property(readonly) void *registration;
- (void)schedule;
- (void)detach:(int)owner;
- (void)clearBindings;
@end

@implementation NXScope
- (instancetype)init {
  if ((self = [super init])) {
    _values = [NSMutableDictionary new];
    _outputs = [NSMutableDictionary new];
    _owners = [NSMutableDictionary new];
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
  [_owners removeObjectForKey:@(owner)];
  [_pending removeObject:@(owner)];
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

id ui_get(NXScope *s, int slot) { return s.values[@(slot)]; }
void ui_set(NXScope *s, int slot, id value) {
  s.values[@(slot)] = [value copy];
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
  s.owners[@(owner)] = @(++s.generation);
}
void ui_detach(NXScope *s, int owner) { [s detach:owner]; }
void ui_schedule(NXScope *s, int owner) {
  if (s.initializing || !s.owners[@(owner)])
    return;
  [s.pending addObject:@(owner)];
  [s schedule];
}
_Bool ui_input(NXScope *s, int owner, int to, int from) {
  if (s.owners[@(owner)] &&
      (s.initializing || ![ui_get(s, to) isEqual:ui_get(s, from)])) {
    ui_set(s, to, ui_get(s, from));
    ui_schedule(s, owner);
    return 1;
  }
  return 0;
}
void ui_bind_output(NXScope *s, int owner, int receiver, int slot,
                    NXMethod output) {
  NXBinding *b = [NXBinding new];
  b.owner = owner;
  b.receiver = receiver;
  b.method = output;
  s.outputs[@(slot)] = b;
}
void ui_emit(NXScope *s, int slot, id arg) {
  NXBinding *b = s.outputs[@(slot)];
  if (!b || !ui_attached(s, b.receiver))
    return;
  @try {
    b.method(s, arg);
  } @finally {
    // An output also runs a parent handler, even when its Store dispatch
    // leaves every selector equal. Match the parent invalidation in nxHandle.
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
  if (!NX_UI_CALL(notify, !changed, changed && NX_UI_CALL(changed, changed, b.slot),
                  index < s.subscriptions.count && s.subscriptions[index] == b, ui_attached(s, b.owner)))
    return;
  NX_UI_TRACE(s, "notify", index);
  @try {
    b.method(s, [ui_get(s, b.slot) copy]);
  } @finally {
    ui_schedule(s, b.owner);
  }
}
void ui_subscribe(NXScope *s, int owner, int slot, NXMethod receiver) {
  if (!s.registration)
    return;
  NXBinding *b = [NXBinding new];
  b.slot = slot;
  b.owner = owner;
  b.method = receiver;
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
      NX_UI_CALL(record, changed, key.longLongValue, [s.values[key] isEqual:old[key]]);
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
    s.busy = NO;
  }
}
