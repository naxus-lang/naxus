// The handle can be reused while a previous fetch is still settling.
function nxHttpRequest(id, method, url, body, entity, mode, credentials, referrerPolicy,
                       redirect, cache, timeout, initial, ready) {
  const jobs = nxHttpOpen.jobs, job = jobs.get(id), owner = job.done.owner;
  const controller = new AbortController();
  const live = () => jobs.get(id) === job;
  const timer = setTimeout(() => deliver("timeout"), timeout);
  const dispose = () => deliver("dispose");
  if (owner) owner.off.push(dispose);
  job.abort = () => {
    release();
    controller.abort();
  };
  function release() {
    if (!live()) return;
    jobs.delete(id);
    clearTimeout(timer);
    if (owner) {
      const i = owner.off.indexOf(dispose);
      if (i >= 0) owner.off.splice(i, 1);
    }
  }
  let delivering = false;
  function deliver(event, status, raw, type) {
    if (!live() || delivering) return;
    delivering = true;
    const previous = nxHttpRequest.frame;
    nxHttpRequest.frame = {job, event, status, raw, type};
    try { ready(); }
    finally { nxHttpRequest.frame = previous; release(); }
  }
  async function send() {
    if (!live()) return;
    let reply, raw, type;
    try {
      reply = await fetch(url, {method, mode, credentials, referrerPolicy, redirect, cache,
        headers: job.headers, body: entity ? body : undefined, signal: controller.signal});
      raw = await reply.text();
      type = reply.headers?.get("content-type");
    } catch { return deliver("failure"); }
    deliver("response", reply.status, raw, type);
  }
  const queue = initial && nxHttpRequest.initial;
  queueMicrotask(() => {
    if (!live()) return;
    if (queue) {
      queue.push({url, send, reply: (status, raw, type) => deliver("response", status, raw, type)});
    } else send();
  });
}
