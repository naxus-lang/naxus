// Private macOS adapter for stateless Native module exports. The SDK links
// the exact module prefix for this profile. A signature change must fail to
// link rather than binding to another overload. No public C ABI is exposed.
#pragma once
@import Foundation;
#include "naxus_string.h"

typedef struct {
  _Bool raised;
  void *object;
  int64_t code;
  int32_t cause;
  _Bool handled;
} NXUIFailure;

#ifdef NX_UI_PREFIX
#define NX_BIND(name, result, symbol, ...) \
  extern result nx_impl_##name(void *, __VA_ARGS__, NXUIFailure *) \
      __asm__("_" NX_UI_PREFIX symbol); \
  result (*const nx_ui_##name)(void *, __VA_ARGS__, NXUIFailure *) = nx_impl_##name
#else
#define NX_BIND(name, result, symbol, ...) \
  extern result (*const nx_ui_##name)(void *, __VA_ARGS__, NXUIFailure *)
#endif

NX_BIND(requestPort, int32_t, "Deliveries.port$.string.string.i64", const NaxusString *, const NaxusString *, int64_t);
NX_BIND(requestLimit, _Bool, "Deliveries.accepts$.i64", int64_t);
NX_BIND(requestTimeout, int32_t, "Deliveries.deadline$.int", int32_t);
NX_BIND(issueRequest, int32_t, "Deliveries.issue$.List$Delivery.int.int.i64", void *, int32_t, int32_t, int64_t);
NX_BIND(pendingRequest, int32_t, "Deliveries.pending$.List$Delivery.int.int.i64", void *, int32_t, int32_t, int64_t);
NX_BIND(takeRequest, _Bool, "Deliveries.take$.List$Delivery.int.int.i64", void *, int32_t, int32_t, int64_t);
NX_BIND(retireRequest, int32_t, "Deliveries.retire$.List$Delivery.int", void *, int32_t);
NX_BIND(generation, int64_t, "Instances.generation$.List$Instance.int", void *, int32_t);
NX_BIND(attach, int32_t, "Instances.attach$.List$Instance.int.i64", void *, int32_t, int64_t);
NX_BIND(visit, int32_t, "Instances.visit$.List$Instance.int.int.i64.int.i64.int",
        void *, int32_t, int32_t, int64_t, int32_t, int64_t, int32_t);
NX_BIND(mute, int32_t, "Instances.mute$.List$Instance.int.boolean", void *, int32_t, _Bool);
NX_BIND(invalidate, int32_t, "Instances.invalidate$.List$Instance.i64", void *, int64_t);
NX_BIND(retiring, int32_t, "Instances.retiring$.List$Instance", void *);
NX_BIND(release, int32_t, "Instances.release$.List$Instance.int.i64", void *, int32_t, int64_t);
NX_BIND(stage, int32_t, "Elements.stage$.List$Mount.List$Mount.boolean.int.int.int.i64.int",
        void *, void *, _Bool, int32_t, int32_t, int32_t, int64_t, int32_t);
NX_BIND(previous, int32_t, "Elements.previous$.List$Mount.int", void *, int32_t);
NX_BIND(retire, int32_t, "Elements.retire$.List$Mount.int.int", void *, int32_t, int32_t);
NX_BIND(transition, _Bool, "Elements.transition$.boolean.boolean.boolean", _Bool, _Bool, _Bool);
NX_BIND(live, _Bool, "Elements.live$.i64.i64.boolean", int64_t, int64_t, _Bool);
NX_BIND(notify, _Bool, "Elements.notify$.boolean.boolean.boolean.boolean",
        _Bool, _Bool, _Bool, _Bool);
NX_BIND(listen, int32_t, "Subscriptions.add$.List$Subscription.int.i64", void *, int32_t, int64_t);
NX_BIND(unlisten, int32_t, "Subscriptions.remove$.List$Subscription.int", void *, int32_t);
NX_BIND(next, int32_t, "Subscriptions.next$.List$Subscription.i64.i64", void *, int64_t, int64_t);
NX_BIND(depend, int32_t, "Dispatch.depend$.List$int.int", void *, int32_t);
NX_BIND(changed, _Bool, "Dispatch.changed$.List$int.int", void *, int32_t);
NX_BIND(record, _Bool, "Dispatch.record$.List$int.int.boolean", void *, int32_t, _Bool);
NX_BIND(evaluate, _Bool, "Dispatch.evaluate$.List$int.List$int", void *, void *);
NX_BIND(focusable, _Bool, "Input.focusable$.int", int32_t);
NX_BIND(tab, int32_t, "Input.tab$.int.int.boolean", int32_t, int32_t, _Bool);
NX_BIND(pressed, _Bool, "Input.pressed$.boolean.boolean.int", _Bool, _Bool, int32_t);
NX_BIND(contains, _Bool, "Input.contains$.double.double.double.double.double.double",
        double, double, double, double, double, double);
NX_BIND(pointer, int32_t, "Input.pointer$.int.boolean.boolean.int", int32_t, _Bool, _Bool, int32_t);
NX_BIND(keyboard, int32_t, "Input.keyboard$.int.int.boolean.boolean.boolean.boolean.boolean",
        int32_t, int32_t, _Bool, _Bool, _Bool, _Bool, _Bool);
NX_BIND(extent, double, "Layout.extent$.boolean.double.double.double", _Bool, double, double, double);
NX_BIND(cascade, int32_t, "Layout.cascade$.List$Declaration.string.int", void *, const NaxusString *, int32_t);
NX_BIND(indent, double, "Layout.indent$.int", int32_t);
NX_BIND(flowWidth, double, "Layout.flowWidth$.int.double", int32_t, double);
NX_BIND(lineHeight, double, "Layout.lineHeight$.double", double);
NX_BIND(flow, double, "Layout.flow$.int.double.double", int32_t, double, double);
NX_BIND(overflow, _Bool, "Layout.overflow$.int.double.double", int32_t, double, double);
NX_BIND(clip, double, "Layout.clip$.double.double.double", double, double, double);
NX_BIND(arrange, double, "Layout.arrange$.List$FlexItem.double.double", void *, double, double);
NX_BIND(offset, double, "Layout.offset$.List$FlexItem.int", void *, int32_t);
NX_BIND(measure, double, "Layout.measure$.List$FlexItem.int.double.double.double.double",
        void *, int32_t, double, double, double, double);
NX_BIND(mainSize, double, "Layout.size$.List$FlexItem.int", void *, int32_t);
NX_BIND(visible, _Bool, "Paint.visible$.int.int", int32_t, int32_t);
NX_BIND(layer, int32_t, "Paint.layer$.int.int.int.int.boolean.boolean.boolean.double.double",
        int32_t, int32_t, int32_t, int32_t, _Bool, _Bool, _Bool, double, double);
NX_BIND(bold, _Bool, "Paint.bold$.int.boolean.boolean", int32_t, _Bool, _Bool);
NX_BIND(size, double, "Paint.size$.int.double", int32_t, double);
NX_BIND(open, void *, "Editor.open$.string", const NaxusString *);
NX_BIND(join, void *, "Editor.join$.int.int", int32_t, int32_t);
NX_BIND(follow, _Bool, "Editor.follow$.List$Selection.List$Change.int.double", void *, void *, int32_t, double);
NX_BIND(view, void *, "Editor.view$.int", int32_t);
NX_BIND(insert, int32_t, "Editor.insert$.List$Selection.List$Change.string.double",
        void *, void *, const NaxusString *, double);
NX_BIND(move, int32_t, "Editor.move$.List$Selection.int.boolean.double", void *, int32_t, _Bool, double);
NX_BIND(step, int32_t, "Editor.step$.List$Selection.int.boolean", void *, int32_t, _Bool);
NX_BIND(collapse, int32_t, "Editor.collapse$.List$Selection.boolean", void *, _Bool);
NX_BIND(eraseEdge, int32_t, "Editor.eraseEdge$.List$Selection.int.boolean.boolean",
        void *, int32_t, _Bool, _Bool);
NX_BIND(start, int32_t, "Editor.start$.List$Selection", void *);
NX_BIND(end, int32_t, "Editor.end$.List$Selection", void *);
NX_BIND(left, int32_t, "Editor.left$.List$Selection.List$Change.int", void *, void *, int32_t);
NX_BIND(right, int32_t, "Editor.right$.List$Selection.List$Change.int", void *, void *, int32_t);
NX_BIND(replace, _Bool, "Editor.replace$.List$Selection.List$Change.int.int.string.string.boolean.int.int.double",
        void *, void *, int32_t, int32_t, const NaxusString *, const NaxusString *, _Bool, int32_t, int32_t, double);
NX_BIND(finish, _Bool, "Editor.finish$.List$Selection.List$Change.double", void *, void *, double);
NX_BIND(target, int32_t, "Editor.target$.List$Selection.List$Change.int", void *, void *, int32_t);
NX_BIND(restore, _Bool, "Editor.restore$.List$Selection.List$Change.int.double", void *, void *, int32_t, double);
NX_BIND(future, int32_t, "Editor.future$.List$Selection.List$Change", void *, void *);
#undef NX_BIND

#define NX_UI_CALL(name, ...) ({ \
  NXUIFailure nxFailure = {0}; \
  __auto_type nxResult = nx_ui_##name(NULL, __VA_ARGS__, &nxFailure); \
  if (nxFailure.raised) \
    [NSException raise:NSInternalInconsistencyException format:@"Desktop core " #name " failed (%d)", nxFailure.cause]; \
  nxResult; \
})

extern void *naxus_list_ptr_new(void);
extern void naxus_list_ptr_free(void *, void (*)(void *));
extern void *naxus_list_ptr_get(void *, long long);
extern void naxus_string_free(void *);
