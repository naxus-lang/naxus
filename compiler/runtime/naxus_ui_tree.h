// Private Desktop ABI. Like NXScope, this uses Foundation values only.
// Keys are module-wide ViewPlan indices or (loop index, track value).
#import "naxus_desktop_store.h"

@interface NXElement : NSObject
@property(strong) NSMutableDictionary<NSString *, NSNumber *> *style;
@property int owner, event, kind, parentIndex;
@property(strong) NSNumber *generation;
@property(strong) id key;
@property(copy) NSString *text, *attribute;
@property(weak) NXElement *parent;
@property(strong) NSMutableArray<NXElement *> *children;
@end
@implementation NXElement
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
  p.key = @(index);
  p.parentIndex = parent;
  p.kind = kind;
  p.owner = owner;
  p.generation = s.owners[@(owner)];
  p.text = text ?: @"";
  p.attribute = attribute;
  p.event = event;
  [s.draft addObject:p];
}

// Component host, active branch, list and repetition have no control.
void ui_group(NXTree *s, int owner, int index, int parent, int kind) {
  ui_element(s, owner, index, parent, kind, nil, nil, 0);
}

void ui_rows(NXTree *s, int owner, int index, NSArray *rows, int key,
             int label) {
  if (!s.owners[@(owner)])
    return;
  for (NSArray *row in rows) {
    ui_element(s, owner, index, index, 6, [row[label] description], nil, 0);
    s.draft.lastObject.key = @[ @(index), row[key] ];
  }
}

@implementation NXTree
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
- (void)releaseBranch:(NXElement *)node {
  for (NXElement *child in node.children.reverseObjectEnumerator)
    [self releaseBranch:child];
  [node.children removeAllObjects];
  node.parent = nil;
  [_elements removeObjectForKey:node.key];
  [self retire:node];
}
- (void)clearTree {
  for (NXElement *child in _root.children.reverseObjectEnumerator)
    [self releaseBranch:child];
  [_root.children removeAllObjects];
  _draft = nil;
}
- (void)detach:(int)owner {
  [super detach:owner];
  // Direct children each own a complete host subtree.
  for (NXElement *node in _root.children.reverseObjectEnumerator.allObjects) {
    if (node.owner == owner) {
      [_root.children removeObjectIdenticalTo:node];
      [self releaseBranch:node];
    }
  }
}
- (void)prune:(NXElement *)parent keeping:(NSDictionary *)next {
  for (NXElement *child in parent.children.reverseObjectEnumerator) {
    if (next[child.key] == child)
      [self prune:child keeping:next];
    else
      [self releaseBranch:child];
  }
  [parent.children removeAllObjects];
}
- (NSString *)commitTree {
  // Validate the entire preorder before changing any live element or view.
  // Return errors normally so ARC releases next and its retained nodes even
  // when the adapter is built without -fobjc-arc-exceptions.
  NSMutableDictionary *next = [NSMutableDictionary new];
  for (NXElement *d in _draft) {
    if (next[d.key])
      return @"duplicate desktop key";
    NXElement *parent = d.parentIndex < 0 ? _root : next[@(d.parentIndex)];
    if (!parent)
      return @"missing desktop parent";
    NXElement *old = _elements[d.key];
    if (old.parent != parent || old.kind != d.kind ||
        ![old.generation isEqual:d.generation])
      old = nil;
    next[d.key] = old ?: [self createElement];
  }
  [self prune:_root keeping:next];
  _elements = next;
  for (NXElement *d in _draft) {
    NXElement *node = next[d.key];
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
    node.text = d.text;
    node.style = d.style;
    if (d.attribute && ![node.attribute isEqual:d.attribute])
      NX_UI_TRACE(self, "write", 3);
    node.attribute = d.attribute;
  }
  return nil;
}
@end
