// Secure contexts only. Never substitute a timestamp or Math.random().
function nxRandomUuid() {
  return globalThis.crypto?.randomUUID?.() ?? "";
}
