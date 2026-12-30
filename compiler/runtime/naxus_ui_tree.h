// macOS handles for the private Desktop ABI. Elements.stage validates
// each proposed mount before any control is detached.
// Element keys include the numeric owner and the local control slot.
#import "naxus_desktop_store.h"

// Logical units, top left origin. The frame and clip are in root coordinates.
// Only children of a viewport also need an unscrolled document rectangle.
typedef struct { double width, height; } NXLayoutSize;
typedef struct { double x, y, width, height; } NXBox;
typedef struct {
  NXBox frame, clip, visible, documentFrame;
  NXLayoutSize documentSize;
  BOOL scroller;
} NXLayout;

@interface NXElement : NSObject
@property NXLayout layout;
@property(strong) NSMutableDictionary<NSString *, NSNumber *> *style;
@property int owner, event, kind;
@property(strong) NSNumber *editorSlot;
@property int64_t parentIndex;
@property NSInteger ordinal;
@property(strong) NSNumber *generation;
@property(strong) id key;
@property(copy) NSString *text, *attribute;
@property(weak) NXElement *parent;
@property(strong) NSMutableArray<NXElement *> *children;
- (void)declare:(const char *)key value:(int)value;
- (void)resolveStyle;
@end

typedef struct {
  NaxusString *name;
  int32_t value;
} NXDeclarationRow;
static void nxReleaseDeclaration(void *value) {
  naxus_string_free(((NXDeclarationRow *)value)->name);
}

@implementation NXElement {
  void *declarations;
  int64_t count;
}
- (void)dealloc {
  naxus_list_ptr_free(declarations, nxReleaseDeclaration);
}
- (void)declare:(const char *)key value:(int)value {
  if (!declarations)
    declarations = naxus_list_ptr_new();
  if (!declarations)
    [NSException raise:NSMallocException format:@"Cannot allocate declarations"];
  NaxusString name = {key, strlen(key)};
  count = NX_UI_CALL(cascade, declarations, &name, value);
}
- (void)resolveStyle {
  if (!declarations)
    return;
  _style = [NSMutableDictionary dictionaryWithCapacity:count];
  for (int64_t i = 0; i < count; ++i) {
    NXDeclarationRow *row = naxus_list_ptr_get(declarations, i);
    _style[ui_string(row->name->data, row->name->len)] = @(row->value);
  }
  naxus_list_ptr_free(declarations, nxReleaseDeclaration);
  declarations = NULL;
}
@end

@interface NXTree : NXScope
@property(strong) NXElement *root;
@property(strong) NSMutableDictionary<id, NXElement *> *elements;
@property(strong) NSMutableArray<NXElement *> *draft;
- (NXElement *)createElement;
- (void)retire:(NXElement *)element;
- (NSString *)commitTree;
- (void)clearTree;
@end

void ui_element(NXTree *s, int owner, int index, int parent, int kind,
                NSString *text, NSString *attribute, int event) {
  if (!s.owners[@(owner)])
    return;
  NXElement *p = [NXElement new];
  p.key = nxSlot(s.current, index);
  p.parentIndex = parent == -1 ? -1 : nxSlot(s.current, parent).longLongValue;
  p.kind = kind;
  p.owner = owner;
  p.generation = s.owners[@(owner)];
  p.text = text ?: @"";
  p.attribute = attribute;
  p.event = event;
  [s.draft addObject:p];
}

// A multiline field is a text input for layout, focus and event dispatch.
// Only the resolved value slot may join panes, never the displayed text.
void ui_multiline(NXTree *tree, int slot) {
  tree.draft.lastObject.editorSlot = @(slot);
}

// Fixed selectors are matched in the compiler. Fold their declarations in
// cascade order on the draft, before exposing any computed value to layout.
void ui_style(NXTree *screen, const char *key, int value) {
  [screen.draft.lastObject declare:key value:value];
}

// Component host, active branch, list and repetition have no control.
void ui_group(NXTree *s, int owner, int index, int parent, int kind) {
  ui_element(s, owner, index, parent, kind, nil, nil, 0);
}

// A child host is the one edge across two local element namespaces.
void ui_host(NXTree *s, int owner, int receiver, int parent) {
  ui_group(s, owner, -2, -1, 8);
  if (parent != -1)
    s.draft.lastObject.parentIndex = nxSlot(receiver, parent).longLongValue;
}

void ui_rows(NXTree *s, int owner, int index, NSArray *rows, int key,
             int label) {
  if (!s.owners[@(owner)])
    return;
  for (NSArray *row in rows) {
    ui_element(s, owner, index, index, 6, [row[label] description], nil, 0);
    s.draft.lastObject.key = @[ nxSlot(s.current, index), row[key] ];
  }
}

@implementation NXTree {
  void *mounts;
  NSMutableArray *handles;
}
- (instancetype)init {
  if ((self = [super init])) {
    _root = [NXElement new];
    _root.children = [NSMutableArray new];
    _elements = [NSMutableDictionary new];
  }
  return self;
}
- (NXElement *)createElement {
  return [NXElement new];
}
- (void)retire:(NXElement *)element {
  (void)element;
}
- (void)dealloc {
  naxus_list_ptr_free(mounts, NULL);
}
// Drop only host resources here. The Native preorder also covers a parent
// that is replaced while a descendant retains the same placement key.
- (void)releaseOwner:(int)owner keeping:(NSDictionary *)next {
  int64_t i = handles.count;
  while (i > 0) {
    i = NX_UI_CALL(retire, mounts, owner, i);
    if (i < 0)
      break;
    if (handles[i] == NSNull.null)
      continue;
    NXElement *node = handles[i];
    [node.children removeAllObjects];
    if (next[node.key] == node)
      continue;
    if (owner >= 0)
      [node.parent.children removeObjectIdenticalTo:node];
    node.parent = nil;
    handles[i] = NSNull.null;
    [_elements removeObjectForKey:node.key];
    [self retire:node];
  }
  if (owner < 0)
    [_root.children removeAllObjects];
}
- (void)clearTree {
  [self releaseOwner:-1 keeping:nil];
  handles = nil;
  naxus_list_ptr_free(mounts, NULL);
  mounts = NULL;
  _draft = nil;
}
- (void)detach:(int)owner {
  [super detach:owner];
  [self releaseOwner:owner keeping:nil];
}
- (NSString *)commitTree {
  // The first pass assigns draft ordinals, never mutating a live handle.
  // Reject a duplicate or missing parent without changing the live tree.
  NSMutableDictionary *next = [NSMutableDictionary new];
  NSMutableArray *ordered = [NSMutableArray arrayWithCapacity:_draft.count];
  void *draft = naxus_list_ptr_new();
  if (!draft)
    [NSException raise:NSMallocException format:@"Cannot allocate mount table"];
  @try {
    for (NXElement *d in _draft) {
      NXElement *parent = next[@(d.parentIndex)];
      NXElement *old = _elements[d.key];
      NSInteger ownerIndex = d.parentIndex < 0 ? -1 : parent ? parent.ordinal : -2;
      NSInteger index = NX_UI_CALL(stage, mounts, draft, next[d.key] != nil,
                                   ownerIndex, old ? old.ordinal : -1, d.owner,
                                   d.generation.longLongValue, d.kind);
      if (index == -1)
        return @"duplicate desktop key";
      if (index == -2)
        return @"missing desktop parent";
      d.ordinal = index;
      next[d.key] = d;
    }
    for (NXElement *d in _draft) {
      [d resolveStyle];
      NSInteger old = NX_UI_CALL(previous, draft, d.ordinal);
      NXElement *node = old < 0 ? [self createElement] : handles[old];
      [ordered addObject:node];
      next[d.key] = node;
    }
    [self releaseOwner:-1 keeping:next];
    naxus_list_ptr_free(mounts, NULL);
    mounts = draft;
    draft = NULL;
    handles = ordered;
  } @finally {
    naxus_list_ptr_free(draft, NULL);
  }
  _elements = next;
  for (NXElement *d in _draft) {
    NXElement *node = next[d.key];
    node.ordinal = d.ordinal;
    node.key = d.key;
    node.parentIndex = d.parentIndex;
    node.parent = d.parentIndex < 0 ? _root : next[@(d.parentIndex)];
    if (!node.children)
      node.children = [NSMutableArray new];
    [node.parent.children addObject:node];
    node.owner = d.owner;
    node.generation = d.generation;
    node.kind = d.kind;
    node.event = d.event;
    node.editorSlot = d.editorSlot;
    node.text = d.text;
    node.style = d.style;
    if (d.attribute && ![node.attribute isEqual:d.attribute])
      NX_UI_TRACE(self, "write", 3);
    node.attribute = d.attribute;
  }
  return nil;
}
@end
