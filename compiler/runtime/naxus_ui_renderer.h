// Private display list. Foundation values only, in top-left logical points.
// A retained list owns text, never a live element, control or event target.
#pragma once
#import "naxus_ui_events.h"

typedef enum { NXFill, NXBorder, NXText } NXPaintOp;
@interface NXPaint : NSObject
@property NXPaintOp op;
@property NXBox frame, clip;
@property unsigned rgb;
@property(copy) NSString *text;
@property double size;
@property BOOL bold, centered;
@end

static BOOL sameBox(NXBox a, NXBox b) {
  return a.x == b.x && a.y == b.y && a.width == b.width && a.height == b.height;
}

@implementation NXPaint
- (BOOL)isEqual:(id)object {
  if (![object isKindOfClass:NXPaint.class])
    return NO;
  NXPaint *p = object;
  return p.op == _op && sameBox(p.frame, _frame) && sameBox(p.clip, _clip) &&
         p.rgb == _rgb && p.size == _size && p.bold == _bold &&
         p.centered == _centered && (p.text == _text || [p.text isEqual:_text]);
}
- (NSUInteger)hash { return _op ^ _rgb ^ _text.hash; }
@end

// Keep intermediate stages available to the comparison host.
static BOOL paintsElement(NXElement *node, int stage) {
  return NX_UI_CALL(visible, node.kind, stage);
}

static NXPaint *command(NXPaintOp op, NXLayout layout, unsigned rgb) {
  NXPaint *p = [NXPaint new];
  p.op = op;
  p.frame = layout.frame;
  p.clip = layout.visible;
  p.rgb = rgb;
  return p;
}

typedef NXButtonState *(^NXButtonStatus)(NXElement *);
static void paintChildren(NXElement *parent, NSMutableArray<NXPaint *> *list,
                          int stage, NXButtonStatus status) {
  for (NXElement *node in parent.children) {
    NXLayout layout = node.layout;
    if (layout.visible.width && layout.visible.height && paintsElement(node, stage)) {
      NSDictionary *style = node.style;
      BOOL button = node.kind == 5;
      NXButtonState *state = button ? status(node) : nil;
      NSNumber *bg = style[@"background-color"], *fg = style[@"color"];
      for (int layer = 0; layer < 4; ++layer) {
        int64_t color = NX_UI_CALL(layer, layer, node.kind, bg ? bg.longLongValue : -1,
                                   fg ? fg.longLongValue : -1, state.pressed, state.focused,
                                   state.hovered, layout.frame.width, layout.frame.height);
        if (color < 0)
          continue;
        NXLayout target = layout;
        if (layer == 2) {
          target.frame.x++;
          target.frame.y++;
          target.frame.width -= 2;
          target.frame.height -= 2;
        }
        NXPaintOp ops[] = {NXFill, NXBorder, NXBorder, NXText};
        NXPaint *p = command(ops[layer], target, (unsigned)color);
        if (p.op == NXText) {
          p.text = node.text;
          p.centered = button;
          p.bold = NX_UI_CALL(bold, node.kind, style[@"font-size"] != nil, style[@"font-family"] != nil);
          p.size = NX_UI_CALL(size, node.kind,
                              style[@"font-size"] ? [style[@"font-size"] doubleValue] : -1);
        }
        [list addObject:p];
      }
    }
    // A label's child can remain visible even when the label is clipped.
    if (node.children.count)
      paintChildren(node, list, stage, status);
  }
}

static NSArray<NXPaint *> *displayList(NXElement *root, int stage, NXButtonStatus status) {
  NSMutableArray *list = [NSMutableArray new];
  [list addObject:command(NXFill, root.layout, (unsigned)NX_UI_CALL(layer, 0, 0, -1, -1, 0, 0, 0, 0, 0))];
  paintChildren(root, list, stage, status);
  return list;
}
