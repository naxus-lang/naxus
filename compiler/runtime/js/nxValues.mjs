// Structs use dense, declaration-ordered slots. Lists and rows contain
// only value types, so a snapshot never aliases a mutable cache entry.
function nxValueEqual(a, b) {
  if (a === b) return true;
  if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
  for (let i = 0; i < a.length; ++i) {
    if (!nxValueEqual(a[i], b[i])) return false;
  }
  return true;
}

function nxValueCopy(value) {
  return Array.isArray(value) ? value.map(nxValueCopy) : value;
}

function nxIndex(list, index) {
  if (index < 0n || index >= list.length) throw new RangeError("List index out of bounds");
  return index;
}

function nxOwnSubscription(owner, entries, entry) {
  if (owner.invalidate) {
    const send = entry.send;
    entry.send = value => {
      try { send(value); } finally { owner.invalidate?.(); }
    };
  }
  entries.add(entry);
  owner.off.push(() => {
    if (entries.delete(entry) && entry.trace) nxWatch("unsubscribe", entry.trace);
  });
}
