// Shared synchronous Store policy. A plan contains selectors in dependency
// order. Field and selector slots are distinct, statically resolved keys.
function nxStore(initial, plan, declaration, owner) {
  const trace = nxWatch && nxWatch("store", declaration, owner);
  let current;
  const fields = Object.keys(initial);
  let busy = false;
  const subscriptions = new Set();

  function commit(next, changed, initializing) {
    for (const [key, project, inputs] of plan) {
      if (current && !inputs.some(input => changed.has(input))) {
        if (trace) nxWatch("skipped", trace, key);
        continue;
      }
      if (trace) nxWatch("project", trace, key);
      const value = project(next);
      if (current && nxValueEqual(current[key], value)) {
        if (trace) nxWatch("equal", trace, key);
        continue;
      }
      if (trace) nxWatch(current ? "changed" : "initial", trace, key);
      next[key] = value;
      changed.add(key);
    }
    // No observer can see a partially evaluated snapshot. A failed action
    // or projection leaves the entire previous snapshot intact.
    current = next;
    if (trace && !initializing) nxWatch("commit", trace);
    for (const entry of [...subscriptions]) {
      if (changed.has(entry.key) && subscriptions.has(entry)) {
        if (trace) nxWatch("notify", entry.trace);
        entry.send(nxValueCopy(current[entry.key]));
      }
    }
  }

  commit(initial, new Set(), true);
  return {
    dispatch(reduce, action) {
      if (trace) nxWatch("dispatch", trace, reduce.name, busy);
      if (busy) throw new Error("Reentrant Store dispatch");
      busy = true;
      try {
        const next = {...current};
        reduce(next, action);
        const changed = new Set();
        for (const key of fields) {
          if (!nxValueEqual(next[key], current[key])) changed.add(key);
        }
        if (trace) for (const key of changed) nxWatch("field", trace, key);
        if (changed.size) commit(next, changed);
        if (trace) nxWatch("done", trace);
      } finally {
        busy = false;
        if (trace) nxWatch("end", trace);
      }
    },
    snapshot(key) {
      if (trace) nxWatch("snapshot", trace, key);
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
          if (trace) entry.trace = nxWatch("subscribe", trace, owner.token, key);
          send(nxValueCopy(current[key]));
        } catch (error) {
          if (trace) nxWatch("initialFailed", entry.trace);
          subscriptions.delete(entry);
          throw error;
        } finally {
          busy = nested;
        }
      }};
    }
  };
}
