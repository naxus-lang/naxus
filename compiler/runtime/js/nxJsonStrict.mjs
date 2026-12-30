// Index declared slots once at module initialization. Child layouts are
// immutable across rows. Defaults are parsed afresh into each result.
function nxJsonSlots(fields) {
  fields.slots = new Map();
  fields.forEach(([key, , child], i) => {
    fields.slots.set(key, i);
    if (child) nxJsonSlots(child);
  });
  return fields;
}

// Parse against the declared slots. Do not let JSON.parse collapse duplicate
// keys or round a number before we know its destination type.
function nxJsonStrict(source, schema, readInteger) {
  let pos = 0;
  const [alphabet, edges, final, root, unknown, duplicate, array, record, nil, yes, no] = nxJsonSyntax;
  function fail(path) { throw path || root; }
  function space() { while (alphabet[source.charCodeAt(pos)] === "s") pos++; }
  function take(token) {
    space();
    if (!source.startsWith(token, pos)) return false;
    pos += token.length;
    return true;
  }
  function string(path) {
    space();
    // Locate the closing delimiter without interpreting escape sequences.
    // Let the host decode that single string, never a map or a number.
    const start = pos;
    if (source[pos++] !== '"') fail(path);
    while (pos < source.length) {
      const ch = source[pos++];
      if (ch === '\\') { ++pos; continue; }
      if (ch !== '"') continue;
      let value;
      try { value = JSON.parse(source.slice(start, pos)); } catch { fail(path); }
      if (/[\ud800-\udfff]/u.test(value)) fail(path);
      return value;
    }
    fail(path);
  }
  function number(path, raw, wide) {
    space();
    // Use the longest complete token. An incomplete suffix is diagnosed
    // by its containing object, as with the previous sticky matcher.
    const start = pos;
    let state = 1;
    for (let i = start; i < source.length; ++i) {
      const input = alphabet[source.charCodeAt(i)];
      if (!input || input === "s") break;
      state = +edges[state * 7 + Number(input)];
      if (!state) break;
      if (final[state] === "1") pos = i + 1;
    }
    if (start === pos) fail(path);
    // Only the exact ASCII token crosses the scalar-offset boundary.
    const token = source.slice(start, pos);
    if (raw) return token;
    const [ok, value] = readInteger(token, 0, token.length, wide);
    if (!ok) fail(path);
    return wide ? value : Number(value);
  }
  function object(path, fields) {
    if (!take(record[0])) fail(path);
    const result = [];
    const seen = new Set();
    if (!take(record[1])) {
      do {
        const key = string(path);
        const index = fields?.slots.get(key);
        if (fields && index === undefined && unknown === "reject") fail(path);
        const at = fields ? (path ? path + "." : "") + key : path;
        if ((duplicate === "reject" && seen.has(key)) || !take(record[3])) fail(at);
        seen.add(key);
        if (fields) result[index] = read(at, fields[index][1], fields[index][2]);
        else {
          space();
          result.push(source[pos] === '"' ? [key, "string", string(at)] : [key, "number", number(at, true)]);
        }
      } while (take(record[2]));
      if (!take(record[1])) fail(path);
    }
    fields?.forEach(([key, type, child, initial], i) => {
      if (seen.has(key)) return;
      const at = (path ? path + "." : "") + key;
      if (initial === null) result[i] = null;
      else if (initial !== undefined) {
        const input = source, next = pos;
        source = initial;
        pos = 0;
        result[i] = read(at, type, child);
        if (pos !== initial.length) fail(at);
        source = input;
        pos = next;
      } else fail(at);
    });
    return result;
  }
  function read(path, type, child) {
    if (type === "strings" || type === "records") {
      if (!take(array[0])) fail(path);
      const values = [];
      if (!take(array[1])) {
        do { values.push(read(path + "[" + values.length + "]", type === "strings" ? "string" : "record", child)); }
        while (take(array[2]));
        if (!take(array[1])) fail(path);
      }
      return values;
    }
    if (type === "record" || type === "params") return object(path, child);
    if (type === "optional" && take(nil)) return null;
    if (type === "string" || type === "optional") return string(path);
    if (type === "int" || type === "i64") return number(path, false, type === "i64");
    if (type === "boolean") {
      if (take(yes)) return true;
      if (take(no)) return false;
    }
    fail(path);
  }
  try {
    const value = object("", schema);
    space();
    if (pos !== source.length) fail("");
    return {value, error: ""};
  } catch (path) {
    return {value: null, error: typeof path === "string" ? path : root};
  }
}
