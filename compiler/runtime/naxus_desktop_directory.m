#import "naxus_directory.h"
#import "naxus_desktop_scope.h"

extern NaxusString *naxus_string_dup(const NaxusString *);
typedef int (*NXDirectoryPublish)(void *, int64_t, void *);
typedef void (*NXDirectoryClose)(void *);

// A directory observation lives only as long as its binding. One worker
// turn at a time, with a weak completion returning to the application loop.
@interface NXDirectoryWatch : NSObject
@property(weak) NXScope *scope;
@property int owner;
@property int64_t generation;
@property(copy) NSURL *folder;
@property(copy) NSArray<NSString *> *entries;
@property NXDirectoryPublish publish;
@property NXDirectoryClose closeSource;
- (void *)start;
- (void)stop;
@end

@implementation NXDirectoryWatch {
  NXDirectory *directory;
  NSArray *last;
  void *channel;
}
- (void)deliver:(NSArray *)names {
  NXScope *s = self.scope;
  if (!_publish || !s || !NX_UI_CALL(live, s.owners[@(_owner)].longLongValue,
                                       _generation, true))
    return;
  // Do not rebuild a stable list at every timer tick.
  if (names && [names isEqualToArray:last])
    return;
  last = [names copy];
  NXDirectoryWatch *prior = s.directoryReply;
  @try {
    s.directoryReply = self;
    self.entries = names;
    NXUIFailure failure = {0};
    int64_t count = names && names.count <= INT_MAX ? (int64_t)names.count : -1;
    if (_publish(&channel, count, &failure) != 1 || failure.raised)
      ui_cancel(s);
  } @finally {
    self.entries = nil;
    s.directoryReply = prior;
  }
}
- (void *)start {
  __weak NXDirectoryWatch *weak = self;
  directory = [[NXDirectory alloc] initWithFolder:self.folder reader:^NSArray *(NSURL *path) {
    return nxRegularFiles(path);
  } receive:^(NSArray *names) {
    [weak deliver:names];
  }];
  [directory start];
  return &channel;
}
- (void)stop {
  _publish = NULL;
  [directory stop];
  directory = nil;
  if (_closeSource)
    _closeSource(&channel);
  _closeSource = NULL;
  _scope = nil;
}
@end

static void nxStopDirectories(NXScope *s, int owner) {
  for (NXDirectoryWatch *watch in [s.directories copy]) {
    if (watch.owner == owner) {
      [watch stop];
      [s.directories removeObjectIdenticalTo:watch];
    }
  }
}

void *ui_directory(NXScope *s, const NaxusString *path, NXDirectoryPublish publish,
                   NXDirectoryClose closeSource) {
  NXDirectoryWatch *watch = [NXDirectoryWatch new];
  watch.owner = s.current;
  watch.generation = s.owners[@(s.current)].longLongValue;
  NSString *folder = ui_text(path);
  if (!watch.generation || !folder.length)
    return NULL;
  watch.folder = [NSURL fileURLWithPath:folder isDirectory:YES];
  watch.scope = s;
  watch.publish = publish;
  watch.closeSource = closeSource;
  if (!s.directories)
    s.directories = [NSMutableArray new];
  s.stopDirectories = nxStopDirectories;
  [s.directories addObject:watch];
  return [watch start];
}

NaxusString *ui_directory_name(NXScope *s, int index, _Bool *failed) {
  NXDirectoryWatch *watch = s.directoryReply;
  NaxusString value = {0};
  if (!watch || watch.owner != s.current || index < 0 ||
      (NSUInteger)index >= watch.entries.count ||
      !NX_UI_CALL(live, s.owners[@(s.current)].longLongValue, watch.generation, true)) {
    *failed = 1;
    return NULL;
  }
  ui_view(watch.entries[index], &value);
  NaxusString *result = naxus_string_dup(&value);
  if (!result)
    *failed = 1;
  return result;
}
