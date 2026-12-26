// Parse against the declared slots. Do not let JSON.parse collapse duplicate
// keys or round a number before we know its destination type.
function nxJsonStrict(source, schema) {
  let pos = 0;
  const quoted = /"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"/y;
  const numeric = /-?(0|[1-9][0-9]*)(?:\.([0-9]+))?(?:[eE]([+-]?[0-9]+))?/y;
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
  function number(path, raw) {
    space();
    numeric.lastIndex = pos;
    const match = numeric.exec(source);
    if (!match) fail(path);
    pos = numeric.lastIndex;
    if (raw) return match[0];
    const fraction = match[2] || "";
    const digits = (match[1] + fraction).replace(/^0+/, "");
    if (!digits) return 0n;
    // Saturate outside the range that any mantissa here could cancel.
    let exponent = 0;
    for (const digit of match[3] || "") {
      if (digit === "+" || digit === "-") continue;
      exponent = exponent * 10 + digit.charCodeAt(0) - 48;
      if (exponent > source.length + 19) fail(path);
    }
    if (match[3]?.startsWith("-")) exponent = -exponent;
    const width = digits.length + exponent - fraction.length;
    if (width < 1 || width > 19 || /[1-9]/.test(digits.slice(width))) fail(path);
    const value = BigInt(digits.slice(0, width).padEnd(width, "0")) * (match[0][0] === "-" ? -1n : 1n);
    if (BigInt.asIntN(64, value) !== value) fail(path);
    return value;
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
    fields?.forEach(([key, type], i) => {
      if (seen.has(key)) return;
      if (type === "Json:Params") result[i] = null;
      else fail((path ? path + "." : "") + key);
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
    if (type === "int") return number(path, false);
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
