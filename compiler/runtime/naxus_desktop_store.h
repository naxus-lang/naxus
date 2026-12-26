// Per-mount storage. No AppKit dependency. All calls take place on the UI
// thread. A method borrows its arguments for the current autorelease pool.
@import Foundation;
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
@property NXMethod method;
@property(strong) NSMutableSet *deps;
@end
@implementation NXBinding
@end

@interface NXScope : NSObject
@property(strong) NSMutableDictionary *values, *outputs, *owners;
@property(strong) NSMutableArray<NXBinding *> *selectors, *subscriptions;
@property(strong) NSMutableSet *pending;
@property BOOL busy, initializing;
@property NSUInteger generation;
- (void)schedule;
- (void)detach:(int)owner;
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
  }
  return self;
}
- (void)schedule {
}
- (void)detach:(int)owner {
  [_owners removeObjectForKey:@(owner)];
  [_pending removeObject:@(owner)];
  for (NXBinding *b in _subscriptions.reverseObjectEnumerator.allObjects)
    if (b.owner == owner)
      [_subscriptions removeObjectIdenticalTo:b];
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
id ui_contains(NSString *s, NSString *q) {
  return @(!q.length ||
           [s rangeOfString:q options:NSLiteralSearch].location != NSNotFound);
}
id ui_add(NSNumber *a, NSNumber *b) {
  return @((int64_t)(a.unsignedLongLongValue + b.unsignedLongLongValue));
}
id ui_less(NSNumber *a, NSNumber *b) {
  return @(a.longLongValue < b.longLongValue);
}
_Bool ui_truth(NSNumber *a) { return a.boolValue; }
_Bool ui_positive(NSNumber *a) { return a.longLongValue > 0; }
void ui_log(id value) { puts([value description].UTF8String); }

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
  return (!target || [target isEqual:@(owner)]) &&
         ui_attached(s, owner) != attach;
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
  b.deps = [NSMutableSet new];
  [s.selectors addObject:b];
  ui_set(s, slot, eval(s, nil));
}
void ui_dep(NXScope *s, int slot) {
  [s.selectors.lastObject.deps addObject:@(slot)];
}

static void deliver(NXScope *s, NXBinding *b) {
  if (![s.subscriptions containsObject:b] || !s.owners[@(b.owner)])
    return;
  NX_UI_TRACE(s, "notify", [s.subscriptions indexOfObjectIdenticalTo:b]);
  @try {
    b.method(s, [ui_get(s, b.slot) copy]);
  } @finally {
    ui_schedule(s, b.owner);
  }
}
void ui_subscribe(NXScope *s, int owner, int slot, NXMethod receiver) {
  NXBinding *b = [NXBinding new];
  b.slot = slot;
  b.owner = owner;
  b.method = receiver;
  [s.subscriptions addObject:b];
  BOOL prior = s.busy;
  s.busy = YES;
  @try {
    deliver(s, b);
  } @finally {
    s.busy = prior;
  }
}
void ui_action(NXScope *s, NXMethod reduce, id action) {
  if (s.busy)
    [NSException raise:NSInternalInconsistencyException
                format:@"reentrant Store dispatch"];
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
    NSMutableSet *changed = [NSMutableSet new];
    for (NSNumber *key in s.values)
      if (![s.values[key] isEqual:old[key]])
        [changed addObject:key];
    for (NXBinding *b in s.selectors) {
      if (![b.deps intersectsSet:changed])
        continue;
      NX_UI_TRACE(s, "evaluate", b.slot);
      id value = b.method(s, nil);
      if (![value isEqual:old[@(b.slot)]]) {
        ui_set(s, b.slot, value);
        [changed addObject:@(b.slot)];
      }
    }
    committed = YES;
    for (NXBinding *b in [s.subscriptions copy])
      if ([changed containsObject:@(b.slot)])
        deliver(s, b);
  } @finally {
    if (!committed)
      s.values = old;
    s.busy = NO;
  }
}
