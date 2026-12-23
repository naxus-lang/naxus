function nxUnmount(id) {
  const c = nxRoots.get(id);
  nxRoots.delete(id);
  nxDestroy(c);
}
