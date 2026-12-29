// Symbols cannot collide with JSON data or turn a numeric root into a row.
// Without a source token, reject the number instead of trusting a rounded value.
function nxHttpNumberSource(_, field, context) {
  if (typeof field !== "number") return field;
  return context?.source ? Symbol(context.source) : NaN;
}

// Only identical wire objects can share a read-only row and its resolved fields.
// The table belongs to this response. JSON.parse still validates every distinct
// object. A delimiter inside text or a child can split a row, so an unsuccessful
// split always falls back to parsing the original document.
function nxHttpInternRows(raw) {
  if (!raw.startsWith("[{") || !raw.endsWith("}]")) return null;
  const items = raw.slice(2, -2).split("},{");
  if (items.length < 2) return null;
  // A small dictionary bounds both lookups and the number of per-row parses.
  // For high cardinality the host handles the entire document instead.
  const maxEntries = 16;
  const keys = [], values = [];
  try {
    for (let i = 0; i < items.length; i++) {
      const key = items[i];
      let slot = keys.indexOf(key);
      if (slot < 0) {
        if (keys.length === maxEntries) return null;
        slot = keys.length;
        keys.push(key);
        values.push(JSON.parse("{" + key + "}", nxHttpNumberSource));
      }
      items[i] = values[slot];
    }
    return items;
  } catch { return null; }
}

function nxHttpRow(ticket, row) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  const current = nxHttpRequest.reading;
  const rows = current?.ticket === ticket ? current.rows : nxHttpRequest.pending?.get(ticket)?.rows;
  // Only the array index crosses this boundary. Numeric fields keep their source.
  return rows?.[Number(row)];
}

function nxHttpToken(ticket, row, key) {
  const value = nxHttpRow(ticket, row)?.[key];
  return typeof value === "symbol" ? value.description : "";
}
