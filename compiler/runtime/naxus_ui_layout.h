// Private desktop layout. Measure synchronously after updating text and fonts.
// A negative width asks for the intrinsic, unconstrained size.
#import "naxus_ui_tree.h"

typedef NXLayoutSize (^NXMeasure)(NXElement *element, double width);

static NXBox intersectBoxes(NXBox a, NXBox b) {
  double x = MAX(a.x, b.x), y = MAX(a.y, b.y);
  double w = NX_UI_CALL(clip, x, a.x + a.width, b.x + b.width);
  double h = NX_UI_CALL(clip, y, a.y + a.height, b.y + b.height);
  return w > 0 && h > 0 ? (NXBox){x, y, w, h} : (NXBox){0};
}

static void placeElement(NXElement *element, NXBox frame, NXBox clip) {
  element.layout = (NXLayout){.frame = frame, .clip = clip,
                              .visible = intersectBoxes(frame, clip)};
}

static double extent(NXElement *part, NSString *key, NSString *minimum,
                      double natural) {
  NSNumber *value = part.style[key];
  return NX_UI_CALL(extent, value != nil, value.doubleValue, [part.style[minimum] doubleValue], natural);
}

static double measuredHeight(NXElement *node, double width, NXMeasure measure) {
  return extent(node, @"height", @"min-height", NX_UI_CALL(lineHeight, measure(node, width).height));
}

// Scrolling changes the projection only. Document positions, editing state
// and the resolved flex sizes remain unchanged.
static void projectPanel(NXElement *panel, double scrollY) {
  NXLayout box = panel.layout;
  NXBox clip = box.frame;
  clip.width = box.documentSize.width;
  clip = intersectBoxes(clip, box.clip);
  for (NXElement *child in panel.children) {
    NXLayout item = child.layout;
    item.frame = item.documentFrame;
    item.frame.x += box.frame.x;
    item.frame.y += box.frame.y - scrollY;
    item.clip = clip;
    item.visible = intersectBoxes(item.frame, clip);
    child.layout = item;
  }
}

// The compiler restricts panels to one level with control children.
// Measure a column at its final cross size, and a row after flex distribution.
static double placePanel(NXElement *panel, NXBox root, double top, NXMeasure measure, void *items) {
  NSArray<NXElement *> *children = panel.children;
  NSUInteger count = children.count;
  BOOL column = [panel.style[@"flex-direction"] intValue] == 2;
  int overflow = [panel.style[@"overflow-y"] intValue];
  double pad = [panel.style[@"padding"] doubleValue];
  double gap = [panel.style[@"gap"] doubleValue];
  double gaps = count ? gap * (count - 1) : 0;
  double width = MAX(0, root.width - 2 * pad);
  double inner = width, height = 0, total = 0;
  BOOL scroller = NX_UI_CALL(overflow, overflow, 0, 0);
  // A non-overlay scroll bar may narrow a column and cause more text to wrap.
  for (;;) {
    if (scroller)
      inner = measure(panel, width).width;
    double naturalHeight = gaps;
    for (NSUInteger j = 0; j < count; ++j) {
      NXElement *child = children[j];
      NSDictionary *style = child.style;
      NSNumber *basis = style[@"flex-basis"] ?: style[column ? @"height" : @"width"];
      double minimum = [style[column ? @"min-height" : @"min-width"] doubleValue];
      double grow = [style[@"flex-grow"] doubleValue];
      double shrink = style[@"flex-shrink"] ? [style[@"flex-shrink"] doubleValue] : 1;
      double measured;
      if (basis)
        measured = basis.doubleValue;
      else if (column) {
        double w = extent(child, @"width", @"min-width", inner);
        measured = NX_UI_CALL(lineHeight, measure(child, w).height);
      } else
        measured = measure(child, -1).width;
      naturalHeight += NX_UI_CALL(measure, items, j, measured, minimum, grow, shrink);
    }
    if (column)
      height = extent(panel, @"height", @"min-height", naturalHeight);
    double used = NX_UI_CALL(arrange, items, column ? height : inner, gap);
    if (!column) {
      naturalHeight = 0;
      for (NSUInteger j = 0; j < count; ++j) {
        double h = measuredHeight(children[j], NX_UI_CALL(mainSize, items, j), measure);
        naturalHeight = MAX(naturalHeight, h);
      }
      height = extent(panel, @"height", @"min-height", naturalHeight);
      break;
    }
    total = used;
    if (scroller || !NX_UI_CALL(overflow, overflow, total, height))
      break;
    scroller = YES;
  }
  NXBox frame = {pad, top + pad, width, height};
  placeElement(panel, frame, root);
  NXLayout box = panel.layout;
  box.scroller = scroller;
  box.documentSize = (NXLayoutSize){inner, MAX(total, height)};
  panel.layout = box;
  for (NSUInteger j = 0; j < count; ++j) {
    NXElement *child = children[j];
    double offset = NX_UI_CALL(offset, items, j);
    double size = NX_UI_CALL(mainSize, items, j);
    double w = column ? extent(child, @"width", @"min-width", inner) : size;
    double h = column ? size : extent(child, @"height", @"min-height", height);
    NXBox local = {column ? 0 : offset, column ? offset : 0, w, h};
    if (overflow)
      child.layout = (NXLayout){.documentFrame = local};
    else {
      local.x += frame.x;
      local.y += frame.y;
      placeElement(child, local, root);
    }
  }
  if (overflow)
    projectPanel(panel, 0);
  return height + 2 * pad;
}

static double layoutPanel(NXElement *panel, NXBox root, double top, NXMeasure measure) {
  void *items = naxus_list_ptr_new();
  if (!items)
    [NSException raise:NSMallocException format:@"Cannot allocate flex measurements"];
  @try {
    return placePanel(panel, root, top, measure, items);
  } @finally {
    naxus_list_ptr_free(items, NULL);
  }
}

static double layoutChildren(NXElement *parent, NXBox root, double top, NXMeasure measure) {
  for (NXElement *node in parent.children) {
    if (node.kind == 7) {
      top = NX_UI_CALL(flow, node.kind, top, layoutPanel(node, root, top, measure));
      continue;
    }
    if (node.kind > 7) {
      // Hosts, branches, lists and repetitions add no spacing.
      double start = top;
      top = layoutChildren(node, root, top, measure);
      placeElement(node, (NXBox){0, start, root.width, NX_UI_CALL(flow, node.kind, start, top - start)}, root);
      continue;
    }
    double indent = NX_UI_CALL(indent, node.kind);
    double width = extent(node, @"width", @"min-width", NX_UI_CALL(flowWidth, node.kind, root.width));
    double height = measuredHeight(node, width, measure);
    placeElement(node, (NXBox){indent, top, width, height}, root);
    top = NX_UI_CALL(flow, node.kind, top, height);
    // A label may own an input, which occupies the next line.
    top = layoutChildren(node, root, top, measure);
  }
  return top;
}

static void layoutTree(NXTree *tree, NXLayoutSize size, NXMeasure measure) {
  NXBox root = {0, 0, size.width, size.height};
  placeElement(tree.root, root, root);
  layoutChildren(tree.root, root, NX_UI_CALL(flow, 0, 0, 0), measure);
}
