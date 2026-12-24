// DOM events are the only user-write path. A render never emits an event.
function nxWrite(owner, read, write) {
  const notify = nxHandle(owner, write);
  return value => {
    if (owner.live && !Object.is(read(), value)) notify(value);
  };
}

function nxInput(owner, node, key, read, write, control, index) {
  const text = key === "value" && node.localName !== "select";
  const notify = nxWrite(owner, read, write);
  let composing = false, original, ignoreEnd = false;
  function listen(type, fn) {
    node.addEventListener(type, fn);
    owner.off.push(() => node.removeEventListener(type, fn));
  }
  function render(force = false) {
    if (!owner.live) return;
    if (force && composing) {
      composing = false;
      ignoreEnd = true;
    }
    if (composing) {
      if (nxWatch) nxWatch("composing", owner.token, index);
      return;
    }
    const value = read();
    if (Object.is(node[key], value)) return;
    const keep = text && node === document.activeElement && node.selectionStart != null;
    const start = keep && node.selectionStart, end = keep && node.selectionEnd;
    const direction = keep && node.selectionDirection;
    node[key] = value;
    if (nxWatch) nxWatch("property", owner.token, index);
    if (keep) node.setSelectionRange(start, end, direction);
  }
  function commit(event) {
    if (!owner.live || composing || ignoreEnd || event.isComposing || node.disabled || node.readOnly) return;
    notify(node[key]);
    // A parent may reject or normalize a value without changing its Input.
    render();
  }
  if (text) {
    listen("compositionstart", () => {
      original = node.value;
      composing = true;
      ignoreEnd = false;
    });
    listen("compositionend", event => {
      if (ignoreEnd || node.disabled || !composing) {
        composing = ignoreEnd = false;
        render();
        return;
      }
      composing = false;
      if (node.value === original) render();
      else commit(event);
    });
  }
  listen(text ? "input" : "change", commit);
  render.composing = () => composing;
  if (control) listen("blur", nxHandle(owner, () => control.touch()));
  return render;
}
