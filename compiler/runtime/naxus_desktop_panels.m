// AppKit owns the dialogs. Return immutable, explicitly owned results
// so a nested event or the next autorelease pool cannot change a path.
@import AppKit;
@import UniformTypeIdentifiers;
#include <sys/stat.h>
#include <unistd.h>

@interface NXPanelResult : NSObject
@property(copy) NSString *value, *location;
@property int size;
@end
@implementation NXPanelResult
@end

static void *nxPanelValue(NSString *value, int size) {
  if (!value)
    return NULL;
  NXPanelResult *result = [NXPanelResult new];
  result.value = value;
  result.size = size;
  return (__bridge_retained void *)result;
}

void nx_desktop_result_free(void *value) {
  NXPanelResult *result = (__bridge_transfer NXPanelResult *)value;
  (void)result;
}

const char *nx_desktop_value(void *result) {
  return ((__bridge NXPanelResult *)result).value.UTF8String;
}

const char *nx_desktop_location(void *result) {
  return ((__bridge NXPanelResult *)result).location.UTF8String;
}

int nx_desktop_size(void *result) {
  return ((__bridge NXPanelResult *)result).size;
}

void *nx_desktop_inspect(const char *path, int writing) {
  if (!path || !*path)
    return NULL;
  NSString *name = [NSString stringWithUTF8String:path];
  if (!name.length)
    return NULL;
  NSURL *url = [NSURL fileURLWithPath:name isDirectory:NO];
  NXPanelResult *result = [NXPanelResult new];
  result.location = url.URLByStandardizingPath.path;
  struct stat st;
  if (lstat(path, &st)) {
    if (!writing || errno != ENOENT)
      return NULL;
    result.value = @"";
    return (__bridge_retained void *)result;
  }
  if (!S_ISREG(st.st_mode) || st.st_size > INT_MAX || (writing && access(path, W_OK)))
    return NULL;
  NSString *version = [NSString stringWithFormat:@"%d/%llu/%lld/%lld/%ld",
      st.st_dev, (unsigned long long)st.st_ino, (long long)st.st_size,
      (long long)st.st_mtimespec.tv_sec, st.st_mtimespec.tv_nsec];
  result.value = version;
  result.size = (int)st.st_size;
  return (__bridge_retained void *)result;
}

void *nx_desktop_pick(int writing, const char *current) {
  if (!NSThread.isMainThread)
    return NULL;
  NSSavePanel *panel;
  if (writing) {
    panel = [NSSavePanel savePanel];
  } else {
    NSOpenPanel *open = [NSOpenPanel openPanel];
    open.resolvesAliases = NO;
    open.allowsMultipleSelection = NO;
    open.canChooseDirectories = NO;
    panel = open;
  }
  if (current && *current) {
    NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:current]];
    panel.directoryURL = url.URLByDeletingLastPathComponent;
    if (writing)
      panel.nameFieldStringValue = url.lastPathComponent;
  }
  panel.allowedContentTypes = @[ UTTypePlainText ];
  panel.allowsOtherFileTypes = NO;
  if ([panel runModal] != NSModalResponseOK || !panel.URL.isFileURL)
    return NULL;
  return nxPanelValue(panel.URL.path, 0);
}

int nx_desktop_confirm(void) {
  if (!NSThread.isMainThread)
    return 0;
  NSAlert *alert = [NSAlert new];
  alert.messageText = @"変更を保存しますか？";
  alert.informativeText = @"破棄すると、保存していない変更は失われます。";
  [alert addButtonWithTitle:@"保存"];
  [alert addButtonWithTitle:@"キャンセル"].keyEquivalent = @"\e";
  [alert addButtonWithTitle:@"破棄"].hasDestructiveAction = YES;
  switch ([alert runModal]) {
  case NSAlertFirstButtonReturn: return 1;
  case NSAlertThirdButtonReturn: return 2;
  default: return 0;
  }
}
