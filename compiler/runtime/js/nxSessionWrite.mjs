function nxSessionWrite(key, value, lifetimeMs) {
  const until = Date.now() + Number(lifetimeMs);
  if (lifetimeMs <= 0n || !Number.isSafeInteger(until)) return false;
  try {
    sessionStorage.setItem(key, JSON.stringify({until, value}));
    return true;
  } catch { return false; }
}
