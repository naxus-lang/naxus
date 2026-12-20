//! DI オブジェクトの配置（アリーナ）とスタック可否の静的見積もり。

use crate::ast::ClassDecl;
use crate::di::{ResolvedDi, provider_order};

use super::{TARGET, TargetLayout, round};
/// この合計バイト以下ならスタック配置の候補（将来 `--di-stack` 用）。
pub const STACK_CANDIDATE_LIMIT: u64 = 64 * 1024;

#[derive(Debug, Clone)]
pub struct ClassSlot {
    pub name: String,
    pub offset: u64,
    pub size: u64,
}

#[derive(Debug, Clone)]
pub struct ArenaLayout {
    pub slots: Vec<ClassSlot>,
    pub total_bytes: u64,
}

#[derive(Debug, Clone)]
pub struct StorageReport {
    pub layout: ArenaLayout,
    pub stack_candidate: bool,
    pub stack_note: &'static str,
}

fn class_layout(class: &ClassDecl, target: TargetLayout) -> Result<(u64, u64), String> {
    let mut size = 0u64;
    let mut align = target.pointer;
    for ty in class
        .instance_fields
        .iter()
        .map(|f| {
            if f.type_name == "int" {
                "int"
            } else if f.type_name == "double" {
                "double"
            } else {
                "ptr"
            }
        })
        .chain(std::iter::repeat_n("ptr", class.ctor_params.len()))
    {
        let item = target.scalar(ty);
        align = align.max(item.align);
        size = round(size, item.align)?
            .checked_add(item.size)
            .ok_or("DI サイズ超過")?;
    }
    Ok((round(size.max(target.pointer), align)?, align))
}

pub fn arena_layout(di: &ResolvedDi) -> Result<ArenaLayout, String> {
    let order = provider_order(&di.providers, &di.classes)?;
    layout_for_order(di, &order)
}

pub fn layout_for_order(di: &ResolvedDi, order: &[String]) -> Result<ArenaLayout, String> {
    let mut offset = 0u64;
    let mut slots = Vec::new();
    let mut max_align = TARGET.pointer;
    for name in order {
        let class = di
            .classes
            .get(name)
            .ok_or_else(|| format!("未知の DI クラス: {name}"))?;
        let (size, align) = class_layout(class, TARGET)?;
        max_align = max_align.max(align);
        offset = round(offset, align)?;
        slots.push(ClassSlot {
            name: name.clone(),
            offset,
            size,
        });
        offset = offset.checked_add(size).ok_or("DI サイズ超過")?;
    }
    let total_bytes = round(offset, max_align)?;
    Ok(ArenaLayout { slots, total_bytes })
}

pub fn storage_report(di: &ResolvedDi) -> Result<StorageReport, String> {
    let layout = arena_layout(di)?;
    let (stack_candidate, stack_note) = if layout.total_bytes > STACK_CANDIDATE_LIMIT {
        (false, "アリーナ合計が閾値超過（既定はヒープ・アリーナ）")
    } else if pointers_escape_main(di) {
        (false, "DI ポインタがエントリ外へエスケープする可能性あり")
    } else {
        (true, "閉包のみ・合計が閾値内（将来スタック配置の候補）")
    };
    Ok(StorageReport {
        layout,
        stack_candidate,
        stack_note,
    })
}

/// 現状の言語仕様では DI は `__naxus_user_main` 内だけ。将来フィールドに外部保存が入ったら更新する。
fn pointers_escape_main(_di: &ResolvedDi) -> bool {
    false
}

pub fn format_di_graph(di: &ResolvedDi, report: &StorageReport) -> String {
    let mut out = String::new();
    out.push_str(if di.scope_providers.is_empty() {
        "DI グラフ（App から ctor 閉包）\n"
    } else {
        "DI グラフ（アプリ共有：子が必要とする共有依存を含む）\n"
    });
    for name in &di.providers {
        let class = di.classes.get(name).expect("validated");
        out.push_str(&format!("  {name}\n"));
        for dep in &class.ctor_params {
            out.push_str(&format!("    └─ ctor → {0}\n", dep.type_name));
        }
    }
    let hooks = &di.decorator_artifacts.method_hooks;
    if !hooks.is_empty() {
        out.push_str("\nメソッドの Interceptor（外側 → 内側）\n");
        for ((class, method), layers) in hooks {
            let path = layers
                .iter()
                .map(|l| l.provider.as_str())
                .collect::<Vec<_>>()
                .join(" → ");
            out.push_str(&format!("  {class}.{method}  {path}\n"));
            for (provider, _, ty) in crate::CallComposition::recovery_order(layers) {
                out.push_str(&format!("    {ty} → {provider}.error({ty})\n"));
            }
        }
    }
    out.push_str("\nアリーナ配置\n");
    for slot in &report.layout.slots {
        out.push_str(&format!(
            "  {} @ offset {} size {} bytes\n",
            slot.name, slot.offset, slot.size
        ));
    }
    out.push_str(&format!("\n合計: {} bytes\n", report.layout.total_bytes));
    out.push_str(&format!(
        "スタック候補: {} — {}\n",
        report.stack_candidate, report.stack_note
    ));
    for (scope, providers) in &di.scope_providers {
        out.push_str(&format!("\n子スコープ {scope}（境界ごとに生成）\n"));
        for name in providers {
            out.push_str(&format!("  {name}\n"));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::di::resolve;
    use crate::load::load_program;
    use std::path::PathBuf;

    #[test]
    fn layout_examples() {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/main.nx");
        let prog = load_program(&root).unwrap();
        let di = resolve(&prog).unwrap();
        let report = storage_report(&di).unwrap();
        assert_eq!(report.layout.slots.len(), 2);
        assert!(report.stack_candidate);
        assert!(report.layout.total_bytes >= 16);
    }
}
