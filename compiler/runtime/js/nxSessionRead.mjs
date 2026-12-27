function nxSessionRead(key) {
  try {
    const row = JSON.parse(sessionStorage.getItem(key));
    if (Number.isSafeInteger(row?.until) && typeof row.value === "string") {
      if (Date.now() < row.until) return row.value;
      sessionStorage.removeItem(key);
    }
  } catch { /* unavailable or malformed */ }
  return "";
}
