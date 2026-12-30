// Each host may claim its initial document once. Navigation keeps its normal
// factory and the initial payload is released after attach.
const nxInitial = new WeakMap();

function nxMountServer(id) {
  return nxMountServerHost(document.getElementById(id), id);
}

function nxMountServerHost(host, id = host) {
  const seed = host?.firstChild;
  if (seed?.localName !== "template" || !seed.hasAttribute("data-nx-route")) return nxMountHost(host, id);
  // A dynamic document needs keyed ranges and per-placement seeds.
  // Never claim it with the fixed-layout protocol.
  if (seed.hasAttribute("data-nx-dynamic")) return nxMountHost(host, id);
  if (nxRoots.has(id)) throw Error("Already mounted #" + id);
  const match = nxInitialRoute().route;
  if (nxServerRoutes.get(match.index) !== seed.getAttribute("data-nx-version") ||
      seed.getAttribute("data-nx-route") !== String(match.index))
    return nxMountHost(host, id);
  seed.remove();
  nxInitial.set(host, seed);
  const slot = {host, create: nxRoot, values: () => ({}), outputs: {}};
  try {
    nxCreate(slot);
    nxRoots.set(id, slot.current);
  } finally { nxInitial.delete(host); }
}

function nxSeed(host, key, fallback) {
  const raw = nxInitial.get(host)?.getAttribute(key);
  if (raw == null) return fallback;
  if (typeof fallback === "string") return raw;
  if (!/^-?(0|[1-9][0-9]{0,18})$/.test(raw)) return fallback;
  if (typeof fallback === "number") {
    const n = Number(raw);
    return n === (n | 0) ? n : fallback;
  }
  const n = BigInt(raw);
  return BigInt.asIntN(64, n) === n ? n : fallback;
}

// The generated function visits only fixed nodes. It does not register
// handlers, run hooks or subscribe. Failed matching can retry this part alone.
function nxLayout(host, build) {
  const seed = nxInitial.get(host);
  nxInitial.delete(host);
  const last = [];
  let edits;
  if (seed) {
    const cursors = new Map([[host, host.firstChild]]);
    const boundaries = [];
    function take(parent, type, expected) {
      const n = cursors.get(parent);
      if (n?.nodeType !== type || (expected !== undefined &&
          (type === 1 ? n.localName : n.data) !== expected))
        throw new Error("expected " + (expected ?? "text") + ", found " + (n?.nodeName ?? "end"));
      cursors.set(parent, n.nextSibling);
      return n;
    }
    try {
      build({
        element(parent, tag, key, child) {
          const node = take(parent, 1, tag);
          if (key && node.getAttribute("data-nx-node") !== key) throw Error("expected control " + key);
          if (child || tag === "router-outlet") boundaries.push(node);
          else cursors.set(node, node.firstChild);
          return node;
        },
        fixed(node, key, value) {
          if (node.getAttribute(key) !== value) throw Error("expected attribute " + key);
        },
        literal(parent, value) { take(parent, 3, value); },
        text(parent, index) {
          take(parent, 8, "nx");
          let node;
          if (cursors.get(parent)?.nodeType === 3) node = take(parent, 3);
          const end = take(parent, 8, "/nx");
          if (!node) node = parent.insertBefore(document.createTextNode(""), end);
          last[index] = node.data;
          return node;
        },
        attribute(node, key, index) { last[index] = node.getAttribute(key); }
      });
      for (const node of cursors.values()) if (node) throw Error("unexpected " + node.nodeName);
      for (const node of boundaries) nxInitial.set(node, seed);
      return last;
    } catch (error) {
      console.warn("Hydration in " + host.localName + ": " + error.message);
      edits = new Map();
      for (const input of host.querySelectorAll("input[data-nx-node]")) {
        const key = input.getAttribute("data-nx-node");
        edits.set(key, edits.has(key) ? null : {
          input, focused: input === document.activeElement, start: input.selectionStart,
          end: input.selectionEnd, direction: input.selectionDirection
        });
      }
      host.replaceChildren();
      last.length = 0;
    }
  }
  const restore = [];
  build({
    element(parent, tag, key) {
      const node = nxElement(parent, tag);
      if (key) node.setAttribute("data-nx-node", key);
      const edit = edits?.get(key);
      if (edit && tag === "input") restore.push(() => {
        const {input, focused, start, end, direction} = edit;
        if (node.type !== input.type || !["text", "search", "email", "tel", "url"].includes(node.type)) return;
        if (nxEdited(input)) {
          node.defaultValue = input.defaultValue;
          node.value = input.value;
        }
        if (focused) {
          node.focus({preventScroll: true});
          if (start != null) node.setSelectionRange(start, end, direction);
        }
      });
      return node;
    },
    fixed(node, key, value) { node.setAttribute(key, value); },
    literal(parent, value) { parent.append(value); },
    text(parent) { return parent.appendChild(document.createTextNode("")); },
    attribute() {}
  });
  for (const apply of restore) apply();
  return last;
}

function nxEdited(node) {
  return node.value !== node.defaultValue &&
    !node.disabled && !node.readOnly;
}

// nxConnect has already delivered the latest Store snapshot. Only a real
// pre-attach edit takes precedence over that value, never the SSR default.
function nxClaimControl(owner, node, control, index) {
  if (typeof control.value === "string" && nxEdited(node)) control.edit(node.value);
  if (typeof control.value === "boolean" && node.checked !== node.defaultChecked &&
      !node.disabled && !node.readOnly) control.edit(node.checked);
  nxControl(owner, node, control, index);
}

// Attach in capture, before the original event reaches the target. A pending
// slot has no component, Store subscription, update queue or application hooks.
function nxChildWhenVisible(parent, host, create) {
  const slot = {parent, host, create, values: () => ({}), outputs: {}};
  parent.children.push(slot);
  if (!nxInitial.has(host)) return nxCreate(slot);
  // A focused dirty field can be in the middle of an IME session started
  // before this module loaded. Do not publish its draft to the Store.
  const active = document.activeElement;
  const focused = host.contains(active);
  const editing = focused && active.localName === "input" && nxEdited(active);
  const visible = typeof IntersectionObserver === "function";
  if (!editing && (focused || !visible)) return nxCreate(slot);

  const events = ["focusin", "pointerdown", "click", "keydown", "compositionstart",
    "beforeinput", "input", "change", "submit", "reset"];
  if (editing) events.push("compositionend", "blur");
  let waiting = true;
  const observer = !editing && new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) attach();
  });
  function cancel() {
    waiting = false;
    if (observer) observer.disconnect();
    for (const type of events) host.removeEventListener(type, attach, true);
  }
  function attach(event) {
    if (!waiting || !parent.live) return;
    if (editing) {
      if (event.isComposing || event.type === "beforeinput") return;
      // A submit without a preceding key, pointer, blur or committed input
      // cannot tell a draft from a committed value.
      if (event.type === "submit") { event.preventDefault(); return; }
    }
    cancel();
    nxCreate(slot);
    // A structural repair can detach the original target. Only redirect a
    // matching, uniquely identified control in the newly built child.
    if (!event || host.contains(event.target) || event.defaultPrevented) return;
    const type = event.type;
    if (type !== "click" && type !== "submit" && type !== "reset") return;
    event.preventDefault();
    const old = event.target.closest(type === "click" ? "button" : "form");
    const key = old?.getAttribute("data-nx-node");
    if (!key) return;
    const node = [...host.querySelectorAll(old.localName)].find(n => n.getAttribute("data-nx-node") === key);
    if (!node || node.type !== old.type) return;
    if (type === "submit") node.requestSubmit();
    else node[type]();
  }
  slot.dispose = () => {
    if (waiting) cancel();
    nxInitial.delete(host);
    nxDestroy(slot.current);
  };
  for (const type of events) host.addEventListener(type, attach, true);
  if (observer) observer.observe(host);
}
