// Keep the response scoped to its callback, including nested requests.
function nxHttpRequest(method, url, body, done, headers) {
  const owner = done.owner;
  if (owner && !owner.live) return 0n;
  const pending = nxHttpRequest.pending ??= new Map();
  const ticket = nxHttpRequest.next = (nxHttpRequest.next ?? 0n) + 1n;
  const controller = new AbortController();
  // Only the legacy row readers need a normalized array. A typed reader
  // must see the original root and every wire key, including duplicates.
  let rows;
  const state = {
    status: 0n, raw: "", type: "", cancel,
    get rows() {
      if (rows !== undefined) return rows;
      if (this.status < 200n || this.status >= 300n) return null;
      rows = null;
      // Count/text-only programs do not link the numeric token reader.
      const capture = typeof nxHttpNumberSource === "function" ? nxHttpNumberSource : undefined;
      try {
        if (capture) rows = nxHttpInternRows(this.raw);
        if (!rows) {
          const value = JSON.parse(this.raw, capture);
          const items = Array.isArray(value) ? value : [value];
          if (items.every(r => r && typeof r === "object" && !Array.isArray(r))) rows = items;
        }
      } catch { /* Malformed JSON retains the HTTP status. */ }
      // This is the one synchronous callback currently reading fields.
      if (capture && rows) nxHttpRequest.reading = {ticket, rows};
      return rows;
    }
  };
  pending.set(ticket, state);
  const timer = setTimeout(() => controller.abort(), 15000);
  if (owner) owner.off.push(cancel);
  function release() {
    clearTimeout(timer);
    if (owner) {
      const index = owner.off.indexOf(cancel);
      if (index >= 0) owner.off.splice(index, 1);
    }
  }
  function forget() {
    if (nxHttpRequest.reading?.ticket === ticket) nxHttpRequest.reading = undefined;
    return pending.delete(ticket);
  }
  function cancel() {
    if (!forget()) return;
    release();
    controller.abort();
  }
  async function send() {
    try {
      const response = await fetch(url, {
        method, mode: "same-origin", redirect: "error", cache: "no-store",
        signal: controller.signal, credentials: "same-origin",
        headers: headers ?? {"Content-Type": "application/json"},
        body: method === "GET" || method === "HEAD" ? undefined : body
      });
      const raw = await response.text();
      state.status = BigInt(response.status);
      state.raw = raw;
      state.type = response.headers?.get("content-type")?.split(";", 1)[0].trim().toLowerCase() ?? "";
    } catch {
      // Network loss or timeout keeps status zero. Malformed JSON keeps the HTTP status.
    }
    if (!pending.has(ticket)) return;
    release();
    try {
      if (!owner) done();
      else if (owner.live) {
        try { done.invoke(); } finally { owner.invalidate?.(); }
      }
    } finally {
      forget();
    }
  }
  queueMicrotask(() => { if (pending.has(ticket)) send(); });
  return ticket;
}
