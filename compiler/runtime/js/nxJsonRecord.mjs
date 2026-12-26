// A fresh parse owns the arrays. Only a fully validated record can reach
// the caller. Errors contain declared keys and positions, never payloads.
function nxJsonRecord(raw, keys) {
  const fail = error => ({value: null, error});
  let data;
  try { data = JSON.parse(raw); } catch { return fail("invalid JSON"); }
  if (!data || typeof data !== "object" || Array.isArray(data)) return fail("expected object");
  const value = [];
  for (const key of keys) {
    if (!Object.hasOwn(data, key)) return fail("missing " + key);
    const items = data[key];
    if (!Array.isArray(items)) return fail("expected array: " + key);
    for (let i = 0; i < items.length; ++i) {
      if (typeof items[i] !== "string" || /[\uD800-\uDFFF]/u.test(items[i]))
        return fail("expected string: " + key + "[" + i + "]");
    }
    value.push(items);
  }
  if (Object.keys(data).length !== keys.length) return fail("unknown field");
  // JSON.parse keeps the last duplicate. With only string arrays admitted,
  // each colon outside a string must correspond to exactly one declared key.
  let quoted = false, count = 0;
  for (let i = 0; i < raw.length; ++i) {
    const c = raw[i];
    if (quoted && c === "\\") ++i;
    else if (c === '"') quoted = !quoted;
    else if (!quoted && c === ":") ++count;
  }
  if (count !== keys.length) return fail("duplicate field");
  return {value, error: ""};
}
