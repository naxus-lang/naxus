// macOS text projection. The UTF-8 journal and scalar selections live in
// desktop-core. Only this boundary knows the client uses UTF-16 offsets.
#import "naxus_macos_core.h"

static NSRange nxEditRange(NSRange r, NSUInteger length) {
  NSUInteger start = MIN(r.location, length);
  return NSMakeRange(start, MIN(r.length, length - start));
}
static NSString *nxSingleLine(id value) {
  NSString *text =
      [value isKindOfClass:NSAttributedString.class] ? [value string] : value;
  return [[text
      componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet]
      componentsJoinedByString:@""];
}

// Locations of low surrogates, indexed on reset and incrementally shifted
// on a splice. No conversion walks the whole document on cursor movement.
static void nxIndexPairs(NSMutableIndexSet *pairs, NSString *text, NSUInteger offset) {
  unichar units[256];
  for (NSUInteger i = 0; i < text.length;) {
    NSUInteger n = MIN(256, text.length - i);
    [text getCharacters:units range:NSMakeRange(i, n)];
    for (NSUInteger j = 0; j < n; ++j)
      if (CFStringIsSurrogateLowCharacter(units[j]))
        [pairs addIndex:offset + i + j];
    i += n;
  }
}

static NSUInteger nxScalar(NSIndexSet *pairs, NSUInteger unit) {
  return unit - [pairs countOfIndexesInRange:NSMakeRange(0, unit + 1)];
}

static NSUInteger nxUnit(NSIndexSet *pairs, NSUInteger scalar) {
  NSUInteger lo = scalar, hi = scalar + pairs.count;
  while (lo < hi) {
    NSUInteger m = lo + (hi - lo) / 2;
    if (nxScalar(pairs, m) < scalar)
      lo = m + 1;
    else
      hi = m;
  }
  return lo;
}

static NSRange nxUnits(NSIndexSet *pairs, NSUInteger start, NSUInteger end) {
  NSUInteger location = nxUnit(pairs, start);
  return NSMakeRange(location, nxUnit(pairs, end) - location);
}

static NaxusString nxUTF8(NSString *value) {
  const char *data = value.UTF8String;
  if (!data)
    [NSException raise:NSInvalidArgumentException format:@"Invalid UTF-16 input"];
  return (NaxusString){data, [value lengthOfBytesUsingEncoding:NSUTF8StringEncoding]};
}

// Keep the borrowed bytes of typical input events on the caller's stack.
static NaxusString nxEventText(NSString *value, UInt8 *bytes, CFIndex capacity) {
  CFIndex length = value.length, used;
  if (length <= capacity / 3 &&
      CFStringGetBytes((__bridge CFStringRef)value, CFRangeMake(0, length),
                       kCFStringEncodingUTF8, 0, false, bytes, capacity, &used) == length)
    return (NaxusString){(const char *)bytes, used};
  return nxUTF8(value);
}

// Private Native row ABI. The pane and change rows are borrowed only until
// the next mutating call. Each change owns one contiguous UTF-8 splice.
typedef struct {
  int32_t anchor, cursor, length, mark, marked, past;
  double scroll;
} NXSelectionRow;
typedef struct {
  NaxusString *payload;
  int32_t split, deleted, inserted, start, anchor, cursor;
  double scroll;
} NXChangeRow;

static void nxReleaseChange(void *value) {
  NXChangeRow *row = value;
  naxus_string_free(row->payload);
}

// Only materialize an immutable value when requested by the host. Repeated
// reads of a growing field should not touch a new allocator size class at
// each length boundary. Tiny strings and documents use Foundation's copy.
enum { NXInlineUnits = 256 };
@interface NXShortSnapshot : NSString
- (instancetype)initFromText:(NSString *)text;
@end
@implementation NXShortSnapshot {
  NSUInteger count;
  unichar units[NXInlineUnits];
}
- (instancetype)initFromText:(NSString *)text {
  if ((self = [super init])) {
    count = text.length;
    if (count > NXInlineUnits)
      [NSException raise:NSRangeException format:@"Snapshot exceeds inline storage"];
    [text getCharacters:units range:NSMakeRange(0, count)];
  }
  return self;
}
- (NSUInteger)length { return count; }
- (unichar)characterAtIndex:(NSUInteger)i {
  if (i >= count)
    [NSException raise:NSRangeException format:@"String index out of bounds"];
  return units[i];
}
- (void)getCharacters:(unichar *)output range:(NSRange)range {
  if (range.location > count || range.length > count - range.location)
    [NSException raise:NSRangeException format:@"String range out of bounds"];
  if (range.length)
    memcpy(output, units + range.location, range.length * sizeof(unichar));
}
- (id)copyWithZone:(NSZone *)zone {
  (void)zone;
  return self;
}
@end

// Native history belongs to the value binding. A view borrows the list
// from this owner and keeps its own UTF-16 display projection and cursor.
@class NXEditBuffer;
@interface NXEditJournal : NSObject
@property void *changes;
@property int32_t past;
@property BOOL shared;
@property(copy) NSString *committed, *identity;
@property(weak) NXEditBuffer *composition;
@end
@implementation NXEditJournal
- (void)dealloc { naxus_list_ptr_free(_changes, nxReleaseChange); }
@end

@interface NXEditBuffer : NSObject
@property(readonly) NXEditJournal *document;
@property(readonly) NSString *text;
@property(readonly) NSUInteger displayLength;
- (NSString *)substring:(NSRange)range;
@property(readonly) NSRange selection, marked;
@property(readonly) NSUInteger anchor, cursor;
@property double scroll;
@property(readonly) NSIndexSet *past, *future;
@end

@implementation NXEditBuffer {
  void *pane, *journal;
  NSMutableIndexSet *pairs;
  NSMutableString *projection;
  NSString *snapshot;
}
- (instancetype)init {
  if ((self = [super init]))
    [self reset:@""];
  return self;
}
- (void)dealloc {
  naxus_list_ptr_free(pane, NULL);
  if (!_document)
    naxus_list_ptr_free(journal, nxReleaseChange);
}
- (void)reset:(NSString *)text {
  NaxusString seed = nxUTF8(text);
  NSMutableIndexSet *index = [NSMutableIndexSet new];
  nxIndexPairs(index, text, 0);
  void *next = NX_UI_CALL(open, &seed);
  void *selection;
  @try {
    selection = NX_UI_CALL(view, text.length - index.count);
  } @catch (NSException *exception) {
    naxus_list_ptr_free(next, nxReleaseChange);
    @throw;
  }
  naxus_list_ptr_free(pane, NULL);
  if (!_document)
    naxus_list_ptr_free(journal, nxReleaseChange);
  _document = nil;
  pane = selection;
  journal = next;
  pairs = index;
  projection = [text mutableCopy];
  snapshot = [text copy];
  _scroll = 0;
}
- (NXSelectionRow)state {
  return *(NXSelectionRow *)naxus_list_ptr_get(pane, 0);
}
- (void)connect:(NXEditJournal *)document {
  if (_document == document)
    return;
  NSString *text = document.committed;
  NSMutableIndexSet *index = [NSMutableIndexSet new];
  nxIndexPairs(index, text, 0);
  void *selection = NX_UI_CALL(join, document.past, text.length - index.count);
  naxus_list_ptr_free(pane, NULL);
  if (!_document)
    naxus_list_ptr_free(journal, nxReleaseChange);
  _document = document;
  journal = document.changes;
  pane = selection;
  pairs = index;
  projection = [text mutableCopy];
  snapshot = text;
  _scroll = 0;
}
- (void)followCommit {
  if (!NX_UI_CALL(follow, pane, journal, _document.past, _scroll))
    [NSException raise:NSInternalInconsistencyException format:@"Out of sequence edit"];
  NSString *text = _document.committed;
  pairs = [NSMutableIndexSet new];
  nxIndexPairs(pairs, text, 0);
  projection = [text mutableCopy];
  snapshot = text;
}
- (NSString *)text {
  if (!snapshot) {
    NSUInteger n = projection.length;
    snapshot = n >= 32 && n <= NXInlineUnits ? [[NXShortSnapshot alloc] initFromText:projection]
                                              : [projection copy];
  }
  return snapshot;
}
- (NSUInteger)displayLength { return projection.length; }
- (NSString *)substring:(NSRange)range { return [projection substringWithRange:range]; }
- (NSIndexSet *)past {
  return [NSIndexSet indexSetWithIndexesInRange:NSMakeRange(2, self.state.past)];
}
- (NSIndexSet *)future {
  return [NSIndexSet indexSetWithIndexesInRange:
      NSMakeRange(2 + self.state.past, NX_UI_CALL(future, pane, journal))];
}
- (NSRange)selection {
  NXSelectionRow s = self.state;
  return nxUnits(pairs, MIN(s.anchor, s.cursor), MAX(s.anchor, s.cursor));
}
- (NSRange)marked {
  NXSelectionRow s = self.state;
  if (s.mark < 0)
    return NSMakeRange(NSNotFound, 0);
  return nxUnits(pairs, s.mark, s.mark + s.marked);
}
- (NSUInteger)anchor { return nxUnit(pairs, self.state.anchor); }
- (NSUInteger)cursor { return nxUnit(pairs, self.state.cursor); }
- (void)move:(NSUInteger)position extend:(BOOL)extend {
  NX_UI_CALL(move, pane, nxScalar(pairs, MIN(position, projection.length)), extend, _scroll);
}
- (NSUInteger)boundary:(BOOL)right {
  NSUInteger i = self.cursor;
  if (right && i < projection.length)
    i = NSMaxRange([projection rangeOfComposedCharacterSequenceAtIndex:i]);
  else if (!right && i)
    i = [projection rangeOfComposedCharacterSequenceAtIndex:i - 1].location;
  return nxScalar(pairs, i);
}
- (NSUInteger)step:(BOOL)right {
  return nxUnit(pairs, NX_UI_CALL(step, pane, [self boundary:right], right));
}
- (void)arrow:(BOOL)right {
  int64_t position = NX_UI_CALL(collapse, pane, right);
  if (position < 0)
    position = NX_UI_CALL(step, pane, [self boundary:right], right);
  NX_UI_CALL(move, pane, position, false, _scroll);
}
- (NSRange)deletion:(BOOL)forward {
  NSUInteger boundary = [self boundary:forward];
  NSUInteger start = NX_UI_CALL(eraseEdge, pane, boundary, forward, false);
  NSUInteger end = NX_UI_CALL(eraseEdge, pane, boundary, forward, true);
  return nxUnits(pairs, start, end);
}
- (BOOL)canRestore:(BOOL)redo {
  return NX_UI_CALL(target, pane, journal, redo ? 1 : -1) != 0;
}
- (void)project:(NSRange)range value:(NSString *)value {
  if (pairs.count) {
    [pairs removeIndexesInRange:range];
    [pairs shiftIndexesStartingAtIndex:NSMaxRange(range)
                                    by:(NSInteger)value.length - (NSInteger)range.length];
  }
  nxIndexPairs(pairs, value, range.location);
  [projection replaceCharactersInRange:range withString:value];
  snapshot = nil;
}
- (BOOL)applyHistory:(int)direction {
  if (_document.composition && _document.composition != self)
    return NO;
  int64_t index = NX_UI_CALL(target, pane, journal, direction);
  if (!index)
    return NO;
  NXChangeRow *entry = naxus_list_ptr_get(journal, index);
  BOOL redo = direction == 1;
  NSUInteger offset = redo ? entry->split : 0;
  NSUInteger bytes = redo ? entry->payload->len - offset : (NSUInteger)entry->split;
  NSString *value = [[NSString alloc] initWithBytes:entry->payload->data + offset length:bytes
                                           encoding:NSUTF8StringEncoding];
  NSUInteger length = redo ? entry->deleted : entry->inserted;
  NSRange range = nxUnits(pairs, entry->start, entry->start + length);
  if (_document.shared && direction) {
    // A patch in a shared journal is not a selection snapshot of this
    // pane. Project its inverse (or forward splice) on the local cursor.
    if (!NX_UI_CALL(follow, pane, journal, _document.past + direction, _scroll))
      return NO;
  } else if (!NX_UI_CALL(restore, pane, journal, direction, _scroll))
    return NO;
  [self project:range value:value];
  _scroll = self.state.scroll;
  return YES;
}
- (void)cancel { [self applyHistory:0]; }
- (BOOL)restore:(BOOL)redo { return [self applyHistory:redo ? 1 : -1]; }
- (BOOL)finish { return NX_UI_CALL(finish, pane, journal, _scroll); }
- (BOOL)replace:(NSRange)range
           with:(NSString *)value
           mark:(BOOL)mark
      selection:(NSRange)relative {
  if (_document.composition && _document.composition != self)
    return NO;
  UInt8 bytes[96];
  NaxusString added = nxEventText(value, bytes, sizeof bytes);
  if (!mark && range.location == NSNotFound) {
    int64_t position = NX_UI_CALL(insert, pane, journal, &added, _scroll);
    if (position >= 0) {
      NSUInteger unit = nxUnit(pairs, position);
      // One well-formed UTF-16 unit cannot introduce a surrogate pair.
      if (!pairs.count && value.length == 1) {
        [projection insertString:value atIndex:unit];
        snapshot = nil;
      } else {
        [self project:NSMakeRange(unit, 0) value:value];
      }
      return YES;
    }
  }
  NSUInteger start, end;
  if (range.location == NSNotFound) {
    start = NX_UI_CALL(start, pane);
    end = NX_UI_CALL(end, pane);
  } else {
    range = nxEditRange(range, projection.length);
    start = nxScalar(pairs, range.location);
    end = nxScalar(pairs, NSMaxRange(range));
    if (range.length && [pairs containsIndex:NSMaxRange(range)])
      ++end;
  }
  range = nxUnits(pairs, start, end);
  NSUInteger left = NX_UI_CALL(left, pane, journal, start);
  NSUInteger right = NX_UI_CALL(right, pane, journal, end);
  __attribute__((objc_precise_lifetime)) NSString *fragment =
      left == right ? @"" : [projection substringWithRange:nxUnits(pairs, left, right)];
  NaxusString span = nxUTF8(fragment);
  NSUInteger anchor = 0, cursor = 0;
  if (mark && value.length) {
    relative = nxEditRange(relative, value.length);
    NSMutableIndexSet *index = [NSMutableIndexSet new];
    nxIndexPairs(index, value, 0);
    anchor = nxScalar(index, relative.location);
    cursor = nxScalar(index, NSMaxRange(relative));
  }
  BOOL changed = NX_UI_CALL(replace, pane, journal, start, end, &span, &added,
                            mark, anchor, cursor, _scroll);
  [self project:range value:value];
  return changed;
}
@end
