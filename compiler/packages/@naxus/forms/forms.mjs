// A model owns edit metadata. DOM adapters belong to their view and detach
// independently when a branch disappears.
class NxControl {
  constructor(initial, group, index) {
    this.initial = initial;
    if (!group) this.current = initial;
    this.group = group;
    this.index = index;
    this.dirty = this.touched = this.disabled = this.invalid = false;
    this.errors = [];
  }
  get value() { return this.group ? this.group.slots[this.index] : this.current; }
  get error() { return this.errors[0] ?? ""; }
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
    if (this.disabled === disabled) return;
    this.disabled = disabled || !!this.fixedDisabled;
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
  disable() { this.disabled = true; for (const control of this.controls) control.disable(); }
  enable() { this.disabled = false; for (const control of this.controls) control.enable(); }
}

function nxControl(owner, node, control, index) {
  if (control.paint) throw Error("Control already bound");
  const key = typeof control.value === "boolean" ? "checked" : "value";
  control.required = node.required;
  control.min = node.minLength ?? -1;
  control.max = node.maxLength ?? -1;
  control.fixedDisabled = node.disabled;
  control.disabled = control.group?.disabled || node.disabled || control.disabled;
  control.validate();
  const render = nxInput(owner, node, key, () => control.value, value => control.edit(value), control, index);
  control.paint = force => {
    nxProperty(node, "disabled", control.disabled, index, owner);
    render(force);
  };
  control.composing = render.composing;
  control.paint();
  owner.off.push(() => {
    control.paint = control.composing = null;
    if (control.fixedDisabled) {
      control.fixedDisabled = false;
      control.disabled = !!control.group?.disabled;
      control.validate();
    }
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
