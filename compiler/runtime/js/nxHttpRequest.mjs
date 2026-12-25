// Keep the response scoped to its callback, including nested requests.
function nxHttpRequest(method, url, body, done) {
  const owner = done.owner;
  if (owner && !owner.live) return 0n;
  const pending = nxHttpRequest.pending ??= new Map();
  const ticket = nxHttpRequest.next = (nxHttpRequest.next ?? 0n) + 1n;
  const controller = new AbortController();
  const state = {status: 0n, rows: null, cancel};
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
  function cancel() {
    if (!pending.delete(ticket)) return;
    release();
    controller.abort();
  }
  async function send() {
    try {
      const response = await fetch(url, {
        method, mode: "same-origin", redirect: "error", cache: "no-store",
        signal: controller.signal, headers: {"Content-Type": "application/json"},
        body: method === "GET" || method === "HEAD" ? undefined : body
      });
      const raw = await response.text();
      state.status = BigInt(response.status);
      if (response.ok) {
        const data = JSON.parse(raw);
        const rows = Array.isArray(data) ? data : [data];
        if (rows.every(r => r && typeof r === "object" && !Array.isArray(r))) state.rows = rows;
      }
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
      pending.delete(ticket);
    }
  }
  queueMicrotask(() => { if (pending.has(ticket)) send(); });
  return ticket;
}
