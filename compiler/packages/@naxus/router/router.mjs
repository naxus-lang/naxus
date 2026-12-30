// Each compiled pattern is split once. A dynamic segment has a type and a
// zero-based struct slot. Static segments win at the first difference.
function nxPattern([path, create, page]) {
  const parts = path.split("/").slice(1);
  return {parts, create, page, rank: parts.map(p => p.startsWith(":") ? "0" : "1").join("")};
}

function nxSegment(text) {
  if (!text || text === "." || text === ".." || /[\/\\\x00-\x1f\x7f]/.test(text)) return false;
  return true;
}

function nxMatch(path, candidates, choices) {
  if (path === "/index.html") path = "/";
  if (path.length > 1 && !path.endsWith("//") && path.endsWith("/")) path = path.slice(0, -1);
  const parts = path.split("/").slice(1);
  const missing = {path, create: nxRoutes[nxRoutes.length - 1].create, params: []};
  if (path.includes(".") || ["out", "__naxus"].includes(parts[0])) return missing;
  let best = "", match = missing;
  const count = choices ? choices.length : nxRoutes.length - 1;
  next: for (let i = 0; i < count; i++) {
    const k = choices ? choices[i] : i;
    const {parts: pattern, rank, create} = nxRoutes[k];
    if (pattern.length !== parts.length || (!candidates && rank <= best)) continue;
    const params = [];
    for (let i = 0; i < parts.length; i++) {
      const key = pattern[i], value = parts[i];
      if (!key.startsWith(":")) {
        if (key !== value) continue next;
      } else {
        let decoded;
        if (key[1] === "i" || key[1] === "l") {
          if (!/^-?[0-9]{1,19}$/.test(value)) continue next;
          if (key[1] === "i") {
            decoded = Number(value);
            if ((decoded | 0) !== decoded) continue next;
          } else {
            decoded = BigInt(value);
            if (BigInt.asIntN(64, decoded) !== decoded) continue next;
          }
        } else {
          try { decoded = decodeURIComponent(value); } catch { continue next; }
          if (!nxSegment(decoded)) continue next;
        }
        params[Number(key.slice(2))] = decoded;
      }
    }
    const candidate = {path, create, params, index: k};
    if (candidates) candidates.push(candidate);
    else {
      best = rank;
      match = candidate;
    }
  }
  return match;
}

function nxHref(index, params, choices) {
  const path = "/" + nxRoutes[index].parts.map(key => {
    if (!key.startsWith(":")) return key;
    const value = String(params[Number(key.slice(2))]);
    if (!nxSegment(value)) throw Error("Invalid route segment");
    return encodeURIComponent(value).replaceAll(".", "%2E");
  }).join("/");
  if (params) {
    const match = nxMatch(path, null, choices).index;
    // Alternatives share a checked pattern and parameter layout.
    if (match !== index && nxRoutes[match]?.parts.join("/") !== nxRoutes[index].parts.join("/"))
      throw Error("Shadowed route");
  }
  return path;
}

function nxNavigate(owner, index, replace, params) {
  if (owner.live) nxVisit(new URL(nxHref(index, params), location.origin), replace);
}

function nxQuery(name) { return new URLSearchParams(location.search).get(name) ?? ""; }
