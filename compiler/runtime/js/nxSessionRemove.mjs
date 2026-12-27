function nxSessionRemove(key) {
  try { sessionStorage.removeItem(key); } catch { /* storage disabled */ }
}
