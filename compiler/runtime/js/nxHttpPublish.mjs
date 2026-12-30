function nxHttpPublish(id, status) {
  const frame = nxHttpRequest.frame, done = frame.job.done, owner = done.owner;
  if (owner && !owner.live) return;
  frame.status = status;
  frame.job.visible = id;
  try { if (owner) done.invoke(); else done(); }
  finally {
    frame.job.visible = 0;
    owner?.invalidate?.();
  }
}
