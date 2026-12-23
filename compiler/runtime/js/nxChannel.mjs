// Component-owned synchronous subscriptions, including output bindings.
function nxChannel() {
  const handlers = new Set();
  let sending = false;
  return {
    subscribe(owner, action) {
      if (!owner.live) return;
      const handler = value => {
        if (!owner.live) return;
        try { action(value); } finally { owner.invalidate?.(); }
      };
      handlers.add(handler);
      owner.off.push(() => handlers.delete(handler));
    },
    next(value) {
      if (sending) throw new Error("Reentrant notification");
      sending = true;
      try {
        for (const handler of [...handlers]) {
          if (handlers.has(handler)) handler(value);
        }
      } finally {
        sending = false;
      }
    }
  };
}
