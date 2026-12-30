function nxHttpOpen(id, done) {
  const owner = done.owner;
  if (owner && !owner.live) return false;
  (nxHttpOpen.jobs ??= new Map()).set(id, {id, done, headers: {}});
  return true;
}
