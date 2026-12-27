// Explicit double-submit transport. A zero ticket means no request was queued.
function nxHttpWrite(method, url, body, ...args) {
  const done = args.pop();
  const [name, value, second, other] = args;
  if (!["POST", "PUT", "DELETE"].includes(method)) return 0n;
  let target, tokens;
  try {
    target = new URL(url, document.baseURI);
    if (target.origin !== location.origin || target.username || target.password) return 0n;
    tokens = document.cookie.split(";").map(s => s.trim()).filter(s => s.startsWith("XSRF-TOKEN="));
  } catch { return 0n; }
  if (tokens.length !== 1) return 0n;
  const token = tokens[0].slice("XSRF-TOKEN=".length);
  if (!token || /[^\x21-\x7e]/.test(token)) return 0n;
  const headers = {Accept: "application/json", "x-xsrf-token": token};
  if (body !== "") headers["Content-Type"] = "application/json";
  for (const [key, text] of [[name, value], [second, other]]) {
    if (!key && !text) continue;
    if (!/^[a-zA-Z][a-zA-Z0-9-]*$/.test(key) || !/^[\x21-\x7e]+$/.test(text)) return 0n;
    const field = key.toLowerCase();
    if (["accept", "content-type", "x-xsrf-token", "authorization", "cookie", "host",
         "origin", "referer", "connection", "content-length", "transfer-encoding"].includes(field)
        || /^(sec-|proxy-)/.test(field) || Object.hasOwn(headers, field)) return 0n;
    headers[field] = text;
  }
  return nxHttpRequest(method, target.href, body === "" ? undefined : body, done, headers);
}
