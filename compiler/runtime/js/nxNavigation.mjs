// The ordinary path does not need guard callbacks or history positions.
function nxTransition(url, replace) {
  const next = nxSelection(nxMatch((url ?? location).pathname));
  if (url) nxCommit(url, replace, null);
  return next;
}
