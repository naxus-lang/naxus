function nxHttpCookie(name) {
  try {
    const prefix = name + "=";
    const fields = document.cookie.split(";").map(s => s.trim()).filter(s => s.startsWith(prefix));
    if (fields.length === 1) return fields[0].slice(prefix.length);
  } catch {}
  return "";
}
