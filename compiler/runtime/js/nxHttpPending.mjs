function nxHttpPending(id) {
  return typeof nxHttpOpen === "function" && !!nxHttpOpen.jobs?.has(id);
}
