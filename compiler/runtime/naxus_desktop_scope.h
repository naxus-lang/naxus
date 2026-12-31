// Internal interfaces shared by independently linked Desktop adapters.
#pragma once
#import "naxus_macos_core.h"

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
@property int64_t token, generation, receiverGeneration;
@property(strong) id capture;
@property NXMethod method;
@property void *deps;
@end

@interface NXOwners : NSObject
@property(readonly) void *rows;
@property NSUInteger count;
- (NSNumber *)objectForKeyedSubscript:(NSNumber *)index;
@end

@class NXScope, NXRequest, NXDirectoryWatch;
typedef void (*NXSink)(void *, int64_t, void *);
typedef void *(*NXObserve)(void *, void *, void *, NXSink, int64_t, int64_t);
@interface NXWatch : NSObject
@property(weak) NXScope *scope;
@property int owner;
@property int64_t generation;
@property NXSink sink;
@property void *ticket, *source;
@property void (*releaseTicket)(void *);
- (void)cancel;
@end

@interface NXScope : NSObject
@property(strong) NSMutableDictionary<NSNumber *, NXRequest *> *requests;
@property(strong) NXRequest *reply;
@property(strong) NSMutableArray<NXDirectoryWatch *> *directories;
@property(strong) NXDirectoryWatch *directoryReply;
@property void (*stopDirectories)(NXScope *, int);
@property void *deliveries;
@property void (*cancelRequests)(NXScope *, int);
@property int issued;
@property(strong) NSMutableArray<NXWatch *> *watches;
@property(strong) NSMutableDictionary *values, *outputs;
@property(strong) NXOwners *owners;
@property int current, order;
@property int64_t epoch;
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

id ui_text(const NaxusString *);
void ui_view(NSString *, NaxusString *);
void ui_cancel(NXScope *);
