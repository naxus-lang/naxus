//! Only provider-bound dynamic subscriptions need the native slot table.
use super::*;

pub(super) fn shutdown(
    s: &mut String,
    di: &ResolvedDi,
    order: &[String],
    instances: &HashMap<String, String>,
    boundary: usize,
) {
    if !di.decorator_artifacts.provider_subscriptions {
        return;
    }
    // Detach all owners before dropping any source. Also run at failed-open
    // labels, which skip the close method of the provider that failed.
    for (prefix, action) in [("#tickets", "detach"), ("#source.", "close")] {
        for name in order {
            for (i, field) in di.classes[name].instance_fields.iter().enumerate() {
                if !field.name.starts_with(prefix) {
                    continue;
                }
                let dst = format!("%rx.{boundary}.{name}.{i}");
                s.push_str(&format!("  {dst} = getelementptr %{name}, ptr {}, i32 0, i32 {i}\n  call void @nx_rx_{action}(ptr {dst})\n",instances[name]));
            }
        }
    }
}

impl FunctionEmitter<'_> {
    pub(super) fn rx_op(&mut self, op: &str, args: &[Expr]) -> Result<(String, ValType), String> {
        let parts = op.split(':').collect::<Vec<_>>();
        let owner = self
            .method_ctx
            .as_ref()
            .ok_or("Provider が必要です")?
            .class_name
            .clone();
        let status = self.fresh_tmp();
        let ok = self.fresh_tmp();
        match parts.as_slice() {
            ["#rx", "emit", index, item] => {
                let (mut value, _) = self.emit_expr(&args[0])?;
                if *item != "int" {
                    let op = match *item {
                        "double" => "bitcast double",
                        "boolean" => "zext i8",
                        "string" => "ptrtoint ptr",
                        _ => return Err("unknown event type".into()),
                    };
                    let bits = self.fresh_tmp();
                    self.emit_line(format!("  {bits} = {op} {value} to i64"));
                    value = bits;
                }
                let source = self.fresh_tmp();
                self.emit_line(format!(
                    "  {source} = getelementptr %{owner}, ptr %this, i32 0, i32 {index}"
                ));
                self.emit_line(format!(
                    "  {status} = call i32 @nx_rx_emit(ptr {source}, i64 {value}, ptr %nx.state)"
                ));
                let valid = self.fresh_tmp();
                self.emit_line(format!("  {valid} = icmp sge i32 {status}, 0"));
                self.branch_failure(valid, 3)?;
                self.emit_line(format!("  {ok} = icmp ne i32 {status}, 0"));
                self.branch_failure(ok, 0)?;
            }
            ["#rx", "bind", index, dep, method, item, cap] => {
                let (instance, ValType::ClassInstance(class)) =
                    self.emit_field_ptr(&Expr::This, dep)?
                else {
                    return Err("発行元の Provider が必要です".into());
                };
                let source = self.fresh_tmp();
                self.emit_line(format!(
                    "  {source} = getelementptr %{class}, ptr {instance}, i32 0, i32 {index}"
                ));
                let (tickets, _) = self.this_field_address("#tickets")?;
                let callback = entry::symbol(self.di.unwrap(), &owner, method);
                let kind = match *item {
                    "int" => 0,
                    "double" => 1,
                    "boolean" => 2,
                    "string" => 3,
                    _ => return Err("unknown event type".into()),
                };
                if kind == 0 && *cap == "0" {
                    self.emit_line(format!("  {status} = call i32 @nx_rx_bind(ptr {source}, ptr {tickets}, ptr %this, ptr @{callback})"));
                } else {
                    let arena = if *cap == "0" {
                        "null"
                    } else {
                        "@naxus_arena_new"
                    };
                    self.emit_line(format!("  {status} = call i32 @nx_rx_bind_ex(ptr {source}, ptr {tickets}, ptr %this, ptr @{callback}, i32 {kind}, i64 {cap}, ptr {arena})"));
                }
                self.emit_line(format!("  {ok} = icmp ne i32 {status}, 0"));
                self.allocation_result(ok)?;
            }
            _ => return Err("invalid provider subscription".into()),
        }
        Ok((String::new(), ValType::Void))
    }
}
