// Keep the response scoped to its callback, including nested requests.
function nxHttpRequest(method, url, body, done, headers) {
  const owner = done.owner;
  if (owner && !owner.live) return 0;
  const pending = nxHttpRequest.pending ??= new Map();
  let ticket = nxHttpRequest.next ?? 0;
  do { ticket = ticket === 2147483647 ? 1 : ticket + 1; }
  while (pending.has(ticket));
  nxHttpRequest.next = ticket;
  const controller = new AbortController();
  // Only the legacy row readers need a normalized array. A typed reader
  // must see the original root and every wire key, including duplicates.
  let rows;
  const state = {
    status: 0, raw: "", type: "", cancel,
    get rows() {
      if (rows !== undefined) return rows;
      if (this.status < 200 || this.status >= 300) return null;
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
    if (pending.get(ticket) !== state) return false;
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
      state.status = response.status;
      state.raw = raw;
      state.type = response.headers?.get("content-type")?.split(";", 1)[0].trim().toLowerCase() ?? "";
    } catch {
      // Network loss or timeout keeps status zero. Malformed JSON keeps the HTTP status.
    }
    if (pending.get(ticket) !== state) return;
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
  queueMicrotask(() => { if (pending.get(ticket) === state) send(); });
  return ticket;
}
