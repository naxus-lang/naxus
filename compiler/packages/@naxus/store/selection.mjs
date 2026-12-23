// Shared synchronous Store policy. A plan contains selectors in dependency
// order. Field and selector slots are distinct, statically resolved keys.
function nxStore(initial, plan) {
  let current;
  const fields = Object.keys(initial);
  let busy = false;
  const subscriptions = new Set();

  function commit(next, changed) {
    for (const [key, project, inputs] of plan) {
      if (current && !inputs.some(input => changed.has(input))) continue;
      const value = project(next);
      if (current && nxValueEqual(current[key], value)) continue;
      next[key] = value;
      changed.add(key);
    }
    // No observer can see a partially evaluated snapshot. A failed action
    // or projection leaves the entire previous snapshot intact.
    current = next;
    for (const entry of [...subscriptions]) {
      if (changed.has(entry.key) && subscriptions.has(entry)) {
        entry.send(nxValueCopy(current[entry.key]));
      }
    }
  }

  commit(initial, new Set());
  return {
    dispatch(reduce, action) {
      if (busy) throw new Error("Reentrant Store dispatch");
      busy = true;
      try {
        const next = {...current};
        reduce(next, action);
        const changed = new Set();
        for (const key of fields) {
          if (!nxValueEqual(next[key], current[key])) changed.add(key);
        }
        if (changed.size) commit(next, changed);
      } finally {
        busy = false;
      }
    },
    snapshot(key) {
      return nxValueCopy(current[key]);
    },
    select(key) {
      return {subscribe(owner, send) {
        if (!owner.live) return;
        const entry = {key, send};
        const nested = busy;
        busy = true;
        try {
          nxOwnSubscription(owner, subscriptions, entry);
          send(nxValueCopy(current[key]));
        } catch (error) {
          subscriptions.delete(entry);
          throw error;
        } finally {
          busy = nested;
        }
      }};
    }
  };
}
