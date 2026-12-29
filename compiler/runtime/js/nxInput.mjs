// DOM events are the only user-write path. A render never emits an event.
function nxWrite(owner, read, write) {
  const notify = nxHandle(owner, write);
  return value => {
    if (owner.live && !Object.is(read(), value)) notify(value);
  };
}

// One state per text binding. Only an active composition can commit on end.
// A cancelled one must never block the next ordinary edit.
class NxComposition {
  phase = "idle";
  get composing() { return this.phase === "composing"; }
  start(value, time) {
    if (this.phase === "disposed") return;
    this.phase = "composing";
    this.original = value;
    this.started = time;
  }
  cancel() {
    if (!this.composing) return;
    this.phase = "cancelled";
    this.original = undefined;
  }
  input(isComposing, editable) {
    if (this.phase === "disposed" || this.composing) return "ignore";
    if (!editable || isComposing) return this.phase === "cancelled" ? "restore" : "ignore";
    this.phase = "idle";
    return "commit";
  }
  end(value, time) {
    // An end queued before the current start belongs to an older edit.
    if (this.phase === "disposed" || (this.composing && time < this.started)) return "ignore";
    const changed = this.composing && value !== this.original;
    this.phase = "idle";
    this.original = undefined;
    return changed ? "commit" : "restore";
  }
  dispose() {
    this.phase = "disposed";
    this.original = undefined;
  }
}

function nxInput(owner, node, key, read, write, control, index) {
  const text = key === "value" && node.localName !== "select";
  const notify = nxWrite(owner, read, write);
  const ime = text ? new NxComposition() : null;
  function listen(type, fn) {
    node.addEventListener(type, fn);
    owner.off.push(() => node.removeEventListener(type, fn));
  }
  function render(force = false) {
    if (!owner.live) return;
    if (force) ime?.cancel();
    if (ime?.composing) {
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
  function editable() { return !node.disabled && !node.readOnly; }
  function apply(decision) {
    if (!owner.live || decision === "ignore") return;
    if (decision === "commit" && editable()) notify(node[key]);
    // A parent may reject or normalize a value without changing its Input.
    render();
  }
  if (ime) {
    owner.off.push(() => ime.dispose());
    listen("compositionstart", event => {
      if (editable()) ime.start(node.value, event.timeStamp);
    });
    listen("compositionend", event => apply(ime.end(node.value, event.timeStamp)));
    listen("input", event => apply(ime.input(event.isComposing, editable())));
  } else listen("change", () => apply("commit"));
  render.composing = () => ime?.composing ?? false;
  if (control) listen("blur", nxHandle(owner, () => control.touch()));
  return render;
}
