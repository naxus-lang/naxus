// Parse against the declared slots. Do not let JSON.parse collapse duplicate
// keys or round a number before we know its destination type.
function nxJsonStrict(source, schema, readInteger) {
  let pos = 0;
  const quoted = /"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"/y;
  const numeric = /-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/y;
  function fail(path) { throw path || "$"; }
  function space() { while (pos < source.length && " \r\n\t".includes(source[pos])) pos++; }
  function take(token) {
    space();
    if (!source.startsWith(token, pos)) return false;
    pos += token.length;
    return true;
  }
  function string(path) {
    space();
    quoted.lastIndex = pos;
    const match = quoted.exec(source);
    if (!match) fail(path);
    pos = quoted.lastIndex;
    const value = JSON.parse(match[0]);
    if (/[\ud800-\udfff]/u.test(value)) fail(path);
    return value;
  }
  function number(path, raw, wide) {
    space();
    numeric.lastIndex = pos;
    const match = numeric.exec(source);
    if (!match) fail(path);
    pos = numeric.lastIndex;
    if (raw) return match[0];
    // A JSON number contains only ASCII, so these are scalar offsets
    // within the token, independent of the UTF-16 position in the document.
    const token = match[0];
    const [ok, value] = readInteger(token, 0, token.length, wide);
    if (!ok) fail(path);
    return wide ? value : Number(value);
  }
  function object(path, fields) {
    if (!take("{")) fail(path);
    const result = [];
    const seen = new Set();
    if (!take("}")) {
      do {
        const key = string(path);
        const index = fields?.findIndex(field => field[0] === key);
        if (index === -1) fail(path);
        const at = fields ? (path ? path + "." : "") + key : path;
        if (seen.has(key) || !take(":")) fail(at);
        seen.add(key);
        if (fields) result[index] = read(at, fields[index][1], fields[index][2]);
        else {
          space();
          result.push(source[pos] === '"' ? [key, "string", string(at)] : [key, "number", number(at, true)]);
        }
      } while (take(","));
      if (!take("}")) fail(path);
    }
    fields?.forEach(([key, type, child, initial], i) => {
      if (seen.has(key)) return;
      const at = (path ? path + "." : "") + key;
      if (initial !== undefined) {
        const input = source, next = pos;
        source = initial;
        pos = 0;
        result[i] = read(at, type, child);
        if (pos !== initial.length) fail(at);
        source = input;
        pos = next;
      } else if (type === "Json:Params" || type === "Json:Text") result[i] = null;
      else fail(at);
    });
    return result;
  }
  function read(path, type, child) {
    if (type.startsWith("List:")) {
      if (!take("[")) fail(path);
      const values = [];
      if (!take("]")) {
        do { values.push(read(path + "[" + values.length + "]", type.slice(5), child)); }
        while (take(","));
        if (!take("]")) fail(path);
      }
      return values;
    }
    if (child || type === "Json:Params") return object(path, child);
    if (type === "Json:Text" && take("null")) return null;
    if (type === "string" || type === "Json:Text") return string(path);
    if (type === "int" || type === "i64") return number(path, false, type === "i64");
    if (type === "boolean") {
      if (take("true")) return true;
      if (take("false")) return false;
    }
    fail(path);
  }
  try {
    const value = object("", schema);
    space();
    if (pos !== source.length) fail("");
    return {value, error: ""};
  } catch (path) {
    return {value: null, error: typeof path === "string" ? path : "$"};
  }
}
