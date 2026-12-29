// A model owns edit metadata. DOM adapters belong to their view and detach
// independently when a branch disappears.
class NxControl {
  constructor(initial, group, index) {
    this.initial = initial;
    if (!group) this.current = initial;
    this.group = group;
    this.index = index;
    this.dirty = this.touched = this.invalid = false;
    this.ownDisabled = this.fixedDisabled = false;
    this.errors = [];
  }
  get value() { return this.group ? this.group.slots[this.index] : this.current; }
  get error() { return this.errors[0] ?? ""; }
  get disabled() { return this.disabledWith(this.group?.disabled); }
  disabledWith(parentDisabled) { return !!parentDisabled || this.ownDisabled || this.fixedDisabled; }
  get valid() { return !this.invalid && !this.disabled; }
  validate() {
    const value = this.value;
    const errors = this.errors;
    errors.length = 0;
    if (!this.disabled) {
      if (this.required && !value) errors.push(typeof value === "boolean" ? "requiredTrue" : "required");
      if (value && (this.min >= 0 || this.max >= 0)) {
        let length = 0;
        for (const scalar of value) length++;
        if (length < this.min) errors.push("minLength");
        if (this.max >= 0 && length > this.max) errors.push("maxLength");
      }
    }
    const invalid = errors.length !== 0;
    if (invalid !== this.invalid && this.group) this.group.failures += invalid ? 1 : -1;
    this.invalid = invalid;
  }
  touch() {
    if (!this.disabled) {
      this.touched = true;
      if (this.group) this.group.touched = true;
    }
  }
  accept(value) {
    if (Object.is(this.value, value)) return;
    if (this.group) this.group.slots[this.index] = value;
    else this.current = value;
    this.validate();
    this.paint?.();
  }
  edit(value) {
    if (this.disabled || Object.is(value, this.value)) return;
    this.setValue(value);
    this.dirty = true;
    if (this.group) this.group.dirty = true;
  }
  setValue(value) {
    if (this.group?.patch) return this.group.patch(this.index, value);
    if (this.group?.send) {
      const model = this.group.value;
      model[this.index] = value;
      this.group.send(model);
    } else this.accept(value);
  }
  reset() {
    this.dirty = this.touched = false;
    this.setValue(this.initial);
    this.paint?.(true);
  }
  disable() { this.toggle(true); }
  enable() { this.toggle(false); }
  toggle(disabled) {
    const previous = this.disabled;
    this.ownDisabled = disabled;
    this.refreshDisabled(previous);
  }
  refreshDisabled(previous) {
    // A masked change is remembered, but does not interrupt the input adapter.
    if (previous === this.disabled) return;
    this.validate();
    this.paint?.(true);
  }
}

class NxGroup {
  constructor(values) {
    // One dense tuple per view. Grouped controls address their slot directly.
    this.slots = values;
    this.controls = values.map((value, i) => new NxControl(value, this, i));
    this.dirty = this.touched = this.disabled = false;
    this.failures = 0;
  }
  get invalid() { return this.failures !== 0; }
  get valid() { return !this.disabled && !this.invalid; }
  get value() { return this.slots.slice(); }
  accept(values) {
    for (let i = 0; i < values.length; i++) this.controls[i].accept(values[i]);
  }
  setValue(values) {
    if (this.send) this.send(values);
    else this.accept(values);
  }
  reset() {
    this.touched = this.dirty = false;
    this.setValue(this.controls.map(control => control.initial));
    for (const control of this.controls) {
      control.dirty = control.touched = false;
      control.paint?.(true);
    }
  }
  disable() { this.toggle(true); }
  enable() { this.toggle(false); }
  toggle(disabled) {
    const previous = this.disabled;
    if (previous === disabled) return;
    this.disabled = disabled;
    for (const control of this.controls) control.refreshDisabled(control.disabledWith(previous));
  }
}

function nxControl(owner, node, control, index) {
  if (control.paint) throw Error("Control already bound");
  const key = typeof control.value === "boolean" ? "checked" : "value";
  function syncBinding(fixedDisabled) {
    const disabled = control.disabled, error = control.error;
    control.fixedDisabled = fixedDisabled;
    control.validate();
    // A branch can bind after the component has rendered its status fields.
    if (owner.component && (disabled !== control.disabled || error !== control.error))
      nxInvalidate(owner.component);
  }
  control.required = node.required;
  control.min = node.minLength ?? -1;
  control.max = node.maxLength ?? -1;
  syncBinding(!!node.disabled);
  const render = nxInput(owner, node, key, () => control.value, value => control.edit(value), control, index);
  control.paint = force => {
    nxProperty(node, "disabled", control.disabled, index, owner);
    render(force);
  };
  control.composing = render.composing;
  control.paint();
  owner.off.push(() => {
    control.paint = control.composing = null;
    // A reused node must expose its original attribute, not our last paint.
    nxProperty(node, "disabled", control.fixedDisabled, index, owner);
    if (control.fixedDisabled) syncBinding(false);
  });
}

function nxGroup(owner, node, group, save) {
  node.nxGroup = group;
  node.noValidate = true;
  nxListen(owner, node, "reset", event => {
    event.preventDefault();
    group.reset();
  });
  nxListen(owner, node, "submit", event => {
    event.preventDefault();
    if (!save || group.disabled || group.controls.some(control => control.composing?.())) return;
    for (const control of group.controls) control.touch();
    if (group.valid) save(group.value);
  });
  owner.off.push(() => { node.nxGroup = null; });
}
