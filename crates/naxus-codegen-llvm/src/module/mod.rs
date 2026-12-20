//! Module-wide emission order. Keep the declarations shared by all units.
pub(super) mod classes;
mod declarations;
pub(super) mod literals;
pub(super) mod symbols;
pub(super) mod units;
use super::*;

pub fn emit_units(
    checked: &CheckedProgram,
    storage: DiStorage,
    count: usize,
    partition: Partition,
    mode: Output,
) -> Result<Vec<String>, String> {
    if !(1..=64).contains(&count) {
        return Err("LLVM IR の出力単位数は 1〜64 です".into());
    }
    let mut di = object::with_object_layouts(checked.lowered());
    let (mut json_structs, mut list_fills) = builtin::json::collect_json_decode_uses(&di);
    // A generic `Json.decode<List<Row>>` is instantiated at the call. The
    // parameter name is not a struct.
    json_structs.retain(|name| di.structs.contains_key(name));
    list_fills.retain(|name| di.structs.contains_key(name));
    list_fills.extend(builtin::json::collect_pg_list_fill_specs(&di));
    json_structs.extend(list_fills.iter().cloned());

    let mut out = declarations::emit(checked, &di, mode)?;
    let mut arena = match storage {
        DiStorage::Arena => Some(arena_layout(&di)?),
        DiStorage::Stack => None,
    };
    if count == 1
        && !mode.host()
        && let Some(layout) = &mut arena
    {
        constants::fold(&mut di, layout);
    }
    emit_class_types(&mut out, &di)?;
    emit_struct_types(&mut out, &di)?;
    cleanup::declare_clones(&mut out);
    let header = std::mem::take(&mut out);
    cleanup::emit_drop_functions(&mut out, &di);
    object::emit_object_drops(&mut out, &di);
    if !json_structs.is_empty() {
        builtin::json::emit_json_decode_functions(&mut out, &di, &json_structs)?;
        builtin::json::emit_json_decode_object_functions(&mut out, &di, &json_structs)?;
        out.push('\n');
    }
    if !list_fills.is_empty() {
        builtin::json::emit_json_list_fill_functions(&mut out, &di, &list_fills)?;
        builtin::json::emit_json_decode_list_functions(&mut out, &list_fills)?;
        out.push('\n');
    }
    out.push('\n');
    if entry::enabled(&di) {
        entry::drop_function(&mut out, &di);
    }
    let mut emitter = ModuleEmitter::new(header, count, mode);
    emitter.units[0].body = out;
    let units::Unit { body, literals } = &mut emitter.units[0];
    object::emit_object_methods(body, &di, literals, checked)?;
    parallel::callbacks(body, &di, literals)?;

    body.push('\n');
    match arena {
        Some(layout) => emit_bootstrap_main_arena(body, &di, mode, layout)?,
        None => emit_bootstrap_main_stack(body, &di, mode)?,
    }
    body.push('\n');
    if !mode.host() {
        let argv = di.extern_fns.contains_key("nx_process_arg")
            || di.extern_fns.contains_key("nx_process_count");
        body.push_str(&emit_lli_exit_wrapper(argv));
    }
    emitter.finish(&di, partition, checked)
}

/// The header is shared. Each unit owns a body and a separate literal pool.
struct ModuleEmitter {
    header: String,
    units: Vec<units::Unit>,
    mode: Output,
}
impl ModuleEmitter {
    fn new(header: String, count: usize, mode: Output) -> Self {
        Self {
            header,
            units: (0..count).map(|_| units::Unit::default()).collect(),
            mode,
        }
    }

    fn finish(
        mut self,
        di: &ResolvedDi,
        partition: Partition,
        checked: &CheckedProgram,
    ) -> Result<Vec<String>, String> {
        emit_class_methods(&mut self.units, di, partition, checked)?;
        self.mode.finish(di, &self.header, self.units)
    }
}
