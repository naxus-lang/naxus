// Symbols cannot collide with JSON data or turn a numeric root into a row.
// Without a source token, reject the number instead of trusting a rounded value.
function nxHttpNumberSource(_, field, context) {
  if (typeof field !== "number") return field;
  return context?.source ? Symbol(context.source) : NaN;
}

function nxHttpToken(ticket, row, key) {
  if (typeof nxHttpRequest === "undefined") throw new Error("No HTTP request");
  const value = nxHttpRequest.pending?.get(ticket)?.rows?.[row]?.[key];
  return typeof value === "symbol" ? value.description : "";
}
