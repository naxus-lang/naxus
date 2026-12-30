// Installed by a parser-blocking script before the deferred application module.
const state = document.currentScript.dataset;
const table = literalTable();
const key = Symbol.for("naxus.literal");
globalThis[key] = table.mount;
const running = Number(state.version);
let applied = running;
const base = "/__naxus/hmr/" + state.session + "/";
const modulePath = base + running + "/out/debug/main.mjs";
let loaded = false;
const loading = new AbortController();
document.addEventListener("load", event => {
  if (event.target instanceof HTMLScriptElement && event.target.getAttribute("src") === modulePath) loaded = true;
}, {capture: true, signal: loading.signal});

async function read(version) {
  const response = await fetch(base + version, {cache: "no-store"});
  return response.ok ? response.text() : "reload";
}

async function updateStyles(version) {
  const link = [...document.querySelectorAll('link[rel="stylesheet"]')].find(
    item => new URL(item.href).origin === location.origin &&
      new URL(item.href).pathname === "/styles.css");
  if (!link) throw new Error("Missing generated stylesheet");
  const replacement = link.cloneNode();
  replacement.href = "/styles.css?v=" + version;
  await new Promise((resolve, reject) => {
    replacement.onload = resolve;
    replacement.onerror = reject;
    link.after(replacement);
  });
  link.remove();
}

async function poll() {
  let payload;
  try {
    payload = await read(applied);
    // A second save can supersede a patch while it is in flight.
    if (payload !== "=" && payload !== "reload" && await read(applied + 1) !== "=") {
      return location.reload();
    }
  } catch {
    setTimeout(poll, 150);
    return;
  }
  if (payload === "reload") return location.reload();
  if (payload !== "=") {
    try {
      const {from, to, changes, stylesheet} = JSON.parse(payload);
      if (!loaded || from !== applied || to !== applied + 1 || to - running >= 128) {
        return location.reload();
      }
      if (stylesheet) await updateStyles(to);
      table.apply(changes);
      applied = to;
      state.applied = String(to);
    } catch (error) {
      console.warn("Naxus: reloading after text update failed", error);
      return location.reload();
    }
  }
  setTimeout(poll, 150);
}

document.addEventListener("DOMContentLoaded", () => {
  loading.abort();
  if (globalThis[key] === table.mount) delete globalThis[key];
  poll();
}, {once: true});
