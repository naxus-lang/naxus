// Only deferred navigation can fail after a history traversal.
function nxTransition(url) {
  const next = nxSelection(nxMatch((url ?? location).pathname));
  if (nxLoad) {
    next.href = (url ?? location).href;
    next.position = nxPosition();
  }
  return next;
}

function nxAccept(next, url, replace) {
  if (url) {
    nxCommit(url, replace, null);
    if (nxLoad) next.position = nxPosition();
  }
}
