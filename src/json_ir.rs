//! `Json.decode<Struct>` と `Json.decode<List<Struct>>` 用 LLVM IR（規則の正本は `sem/json.rs`）。

use std::collections::BTreeSet;

use naxus_syntax::ast::{Expr, Stmt, StructDecl, StructField};
use naxus_syntax::di::ResolvedDi;
use naxus_syntax::plan_const_query;

/// Struct decodes, and the element types of `Json.decode<List<Struct>>`.
pub fn collect_json_decode_uses(di: &ResolvedDi) -> (BTreeSet<String>, BTreeSet<String>) {
    let mut structs = BTreeSet::new();
    let mut lists = BTreeSet::new();
    for c in di.classes.values() {
        for m in c.methods.iter().filter(|m| m.type_params.is_empty()) {
            walk_stmts(&m.body.stmts, &mut structs, &mut lists);
        }
    }
    (structs, lists)
}

fn walk_stmts(stmts: &[Stmt], structs: &mut BTreeSet<String>, lists: &mut BTreeSet<String>) {
    for s in stmts {
        match s {
            Stmt::Match { subject, arms } => {
                walk_expr(subject, structs, lists);
                for arm in arms {
                    walk_stmts(&arm.body.stmts, structs, lists);
                }
            }
            Stmt::Let { init: Some(e), .. } => walk_expr(e, structs, lists),
            Stmt::Let { init: None, .. } => {}
            Stmt::Throw(e) | Stmt::Return(e) => walk_expr(e, structs, lists),
            Stmt::SetField { value: e, .. } | Stmt::Expr(e) => walk_expr(e, structs, lists),
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                walk_expr(cond, structs, lists);
                walk_stmts(&then_branch.stmts, structs, lists);
                if let Some(b) = else_branch {
                    walk_stmts(&b.stmts, structs, lists);
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
                ..
            } => {
                if let Some(init) = init {
                    walk_stmts(std::slice::from_ref(init.as_ref()), structs, lists);
                }
                if let Some(c) = cond {
                    walk_expr(c, structs, lists);
                }
                if let Some(s) = step {
                    walk_expr(s, structs, lists);
                }
                walk_stmts(&body.stmts, structs, lists);
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => {
                walk_stmts(&b.stmts, structs, lists)
            }
        }
    }
}

fn walk_expr(e: &Expr, structs: &mut BTreeSet<String>, lists: &mut BTreeSet<String>) {
    match e {
        Expr::Variant { args: values, .. } => {
            for arg in values.iter().flatten() {
                walk_expr(arg, structs, lists);
            }
        }
        Expr::MethodCall {
            receiver,
            method,
            type_args,
            args,
            ..
        } if method == "decode"
            && matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "Json")
            && type_args.len() == 1 =>
        {
            if let Some(element) = naxus_syntax::json_list_element(&type_args[0]) {
                structs.insert(element.clone());
                lists.insert(element);
            } else {
                structs.insert(type_args[0].clone());
            }
            for a in args {
                walk_expr(a, structs, lists);
            }
        }
        Expr::Binary { left, right, .. } => {
            walk_expr(left, structs, lists);
            walk_expr(right, structs, lists);
        }
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            walk_expr(cond, structs, lists);
            walk_expr(then_expr, structs, lists);
            walk_expr(else_expr, structs, lists);
        }
        Expr::Call { args, .. } | Expr::MethodCall { args, .. } => {
            for a in args {
                walk_expr(a, structs, lists);
            }
        }
        Expr::Field { object, .. } => walk_expr(object, structs, lists),
        Expr::Index { object, index } => {
            walk_expr(object, structs, lists);
            walk_expr(index, structs, lists);
        }
        Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            walk_expr(object, structs, lists);
            walk_expr(index, structs, lists);
            walk_expr(value, structs, lists);
        }
        Expr::Assign { value, .. } => walk_expr(value, structs, lists),
        Expr::StructLit { fields, .. } => {
            for (_, v) in fields {
                walk_expr(v, structs, lists);
            }
        }
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            for (a, b) in entries {
                walk_expr(a, structs, lists);
                walk_expr(b, structs, lists);
            }
            for (_, v) in struct_fields {
                walk_expr(v, structs, lists);
            }
        }
        Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
            for e in elements {
                walk_expr(e, structs, lists);
            }
        }
        _ => {}
    }
}

pub fn collect_pg_list_fill_specs(di: &ResolvedDi) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    if di.module_globals.is_empty() {
        return out;
    }
    for c in di.classes.values() {
        for m in c.methods.iter().filter(|m| m.type_params.is_empty()) {
            walk_const_query_stmts(&m.body.stmts, di, Some(c), &mut out);
        }
    }
    out
}

fn walk_const_query_stmts(
    stmts: &[Stmt],
    di: &ResolvedDi,
    caller: Option<&naxus_syntax::ast::ClassDecl>,
    out: &mut BTreeSet<String>,
) {
    for s in stmts {
        match s {
            Stmt::Match { subject, arms } => {
                walk_const_query_expr(subject, di, caller, out);
                for arm in arms {
                    walk_const_query_stmts(&arm.body.stmts, di, caller, out);
                }
            }
            Stmt::Let { init: None, .. } => {}
            Stmt::Let { init: Some(e), .. } => walk_const_query_expr(e, di, caller, out),
            Stmt::Throw(e) | Stmt::Return(e) => walk_const_query_expr(e, di, caller, out),
            Stmt::SetField { value: e, .. } | Stmt::Expr(e) => {
                walk_const_query_expr(e, di, caller, out)
            }
            Stmt::If {
                then_branch,
                else_branch,
                cond,
                ..
            } => {
                walk_const_query_expr(cond, di, caller, out);
                walk_const_query_stmts(&then_branch.stmts, di, caller, out);
                if let Some(b) = else_branch {
                    walk_const_query_stmts(&b.stmts, di, caller, out);
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
                ..
            } => {
                if let Some(init) = init {
                    walk_const_query_stmts(std::slice::from_ref(init.as_ref()), di, caller, out);
                }
                if let Some(c) = cond {
                    walk_const_query_expr(c, di, caller, out);
                }
                if let Some(st) = step {
                    walk_const_query_expr(st, di, caller, out);
                }
                walk_const_query_stmts(&body.stmts, di, caller, out);
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => {
                walk_const_query_stmts(&b.stmts, di, caller, out)
            }
        }
    }
}

fn walk_const_query_expr(
    e: &Expr,
    di: &ResolvedDi,
    caller: Option<&naxus_syntax::ast::ClassDecl>,
    out: &mut BTreeSet<String>,
) {
    if let Ok(Some(plan)) = plan_const_query(di, caller, e) {
        if !plan.row_struct.is_empty() {
            out.insert(plan.row_struct);
        }
    }
    walk_const_query_subexprs(e, di, caller, out);
}

fn walk_const_query_subexprs(
    e: &Expr,
    di: &ResolvedDi,
    caller: Option<&naxus_syntax::ast::ClassDecl>,
    out: &mut BTreeSet<String>,
) {
    match e {
        Expr::Variant { args: values, .. } => {
            for arg in values.iter().flatten() {
                walk_const_query_expr(arg, di, caller, out);
            }
        }
        Expr::Binary { left, right, .. } => {
            walk_const_query_expr(left, di, caller, out);
            walk_const_query_expr(right, di, caller, out);
        }
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            walk_const_query_expr(cond, di, caller, out);
            walk_const_query_expr(then_expr, di, caller, out);
            walk_const_query_expr(else_expr, di, caller, out);
        }
        Expr::Call { args, .. } => {
            for a in args {
                walk_const_query_expr(a, di, caller, out);
            }
        }
        Expr::MethodCall { receiver, args, .. } => {
            walk_const_query_expr(receiver, di, caller, out);
            for a in args {
                walk_const_query_expr(a, di, caller, out);
            }
        }
        Expr::Field { object, .. } => walk_const_query_expr(object, di, caller, out),
        Expr::Index { object, index } => {
            walk_const_query_expr(object, di, caller, out);
            walk_const_query_expr(index, di, caller, out);
        }
        Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            walk_const_query_expr(object, di, caller, out);
            walk_const_query_expr(index, di, caller, out);
            walk_const_query_expr(value, di, caller, out);
        }
        Expr::Assign { value, .. } => walk_const_query_expr(value, di, caller, out),
        Expr::StructLit { fields, .. } => {
            for (_, v) in fields {
                walk_const_query_expr(v, di, caller, out);
            }
        }
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            for (a, b) in entries {
                walk_const_query_expr(a, di, caller, out);
                walk_const_query_expr(b, di, caller, out);
            }
            for (_, v) in struct_fields {
                walk_const_query_expr(v, di, caller, out);
            }
        }
        Expr::AnonStructLit { fields } => {
            for (_, v) in fields {
                walk_const_query_expr(v, di, caller, out);
            }
        }
        Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
            for el in elements {
                walk_const_query_expr(el, di, caller, out);
            }
        }
        _ => {}
    }
}

pub fn decode_symbol_name(struct_name: &str) -> String {
    format!("naxus_json_decode_{struct_name}")
}

pub fn decode_object_symbol_name(struct_name: &str) -> String {
    format!("naxus_json_decode_obj_{struct_name}")
}

pub fn json_list_fill_symbol_name(struct_name: &str) -> String {
    format!("naxus_json_list_fill_{struct_name}")
}

pub fn json_list_decode_symbol_name(struct_name: &str) -> String {
    format!("naxus_json_decode_list_{struct_name}")
}

pub fn emit_json_list_fill_functions(
    out: &mut String,
    di: &ResolvedDi,
    structs: &BTreeSet<String>,
) -> Result<(), String> {
    let mut names = structs
        .iter()
        .filter(|name| di.structs.contains_key(*name))
        .peekable();
    if names.peek().is_some() {
        out.push_str("declare i32 @naxus_list_ptr_try_push(ptr, ptr)\n\n");
    }
    for name in names {
        emit_json_list_fill_one(out, name);
        out.push('\n');
    }
    Ok(())
}

fn emit_json_list_fill_one(out: &mut String, struct_name: &str) {
    let sym = json_list_fill_symbol_name(struct_name);
    let dec = decode_object_symbol_name(struct_name);
    let drop_fields = format!("@naxus_drop_fields_{struct_name}");
    out.push_str(&format!("define ptr @{sym}(ptr %arr) {{\nentry:\n"));
    out.push_str("  %bad = icmp eq ptr %arr, null\n");
    out.push_str("  br i1 %bad, label %fail, label %init\n\ninit:\n");
    out.push_str("  %list = call ptr @naxus_list_ptr_new()\n");
    out.push_str("  %no_list = icmp eq ptr %list, null\n");
    out.push_str("  br i1 %no_list, label %fail, label %start\n\nstart:\n");
    out.push_str("  %len = call i64 @naxus_json_array_len(ptr %arr)\n");
    out.push_str("  br label %loop\n\nloop:\n");
    out.push_str("  %i = phi i64 [ 0, %start ], [ %next, %push ]\n");
    out.push_str("  %cmp = icmp slt i64 %i, %len\n");
    out.push_str("  br i1 %cmp, label %body, label %done\n\nbody:\n");
    out.push_str("  %elem = call ptr @naxus_json_array_at(ptr %arr, i64 %i)\n");
    out.push_str(&format!(
        "  %row_sz = getelementptr %{struct_name}, ptr null, i32 1\n"
    ));
    out.push_str("  %row_n = ptrtoint ptr %row_sz to i64\n");
    out.push_str("  %row = call ptr @malloc(i64 %row_n)\n");
    out.push_str("  %no_row = icmp eq ptr %row, null\n");
    out.push_str("  br i1 %no_row, label %drop_list, label %decode\n\ndecode:\n");
    out.push_str(&format!("  %err = call i8 @{dec}(ptr %elem, ptr %row)\n"));
    out.push_str("  %de = icmp ne i8 %err, 0\n");
    out.push_str("  br i1 %de, label %drop_row, label %push\n\npush:\n");
    out.push_str("  %pushed = call i32 @naxus_list_ptr_try_push(ptr %list, ptr %row)\n");
    out.push_str("  %ok = icmp ne i32 %pushed, 0\n");
    out.push_str("  %next = add i64 %i, 1\n");
    out.push_str("  br i1 %ok, label %loop, label %drop_row\n\ndone:\n");
    out.push_str("  ret ptr %list\n\ndrop_row:\n");
    // Until try_push succeeds, this row is not part of the list.
    out.push_str(&format!("  call void {drop_fields}(ptr %row)\n"));
    out.push_str("  call void @free(ptr %row)\n");
    out.push_str("  br label %drop_list\n\ndrop_list:\n");
    out.push_str(&format!(
        "  call void @naxus_list_ptr_free(ptr %list, ptr {drop_fields})\n"
    ));
    out.push_str("  br label %fail\n\nfail:\n");
    out.push_str("  ret ptr null\n}\n");
}

/// `string` の JSON 配列を、共有の行フィルで所有 `List` にする。失敗時は null。
pub fn emit_json_decode_list_functions(
    out: &mut String,
    structs: &BTreeSet<String>,
) -> Result<(), String> {
    for name in structs {
        let sym = json_list_decode_symbol_name(name);
        let fill = json_list_fill_symbol_name(name);
        out.push_str(&format!("define ptr @{sym}(ptr %body_str) {{\nentry:\n"));
        out.push_str("  %missing = icmp eq ptr %body_str, null\n");
        out.push_str("  br i1 %missing, label %fail, label %parse\n\nparse:\n");
        out.push_str("  %body_data = load ptr, ptr %body_str, align 8\n");
        out.push_str("  %root = call ptr @naxus_json_parse_value(ptr %body_data)\n");
        out.push_str("  %bad_parse = icmp eq ptr %root, null\n");
        out.push_str("  br i1 %bad_parse, label %fail, label %array\n\narray:\n");
        out.push_str("  %arr = call ptr @naxus_json_value_as_array(ptr %root)\n");
        out.push_str("  %no_arr = icmp eq ptr %arr, null\n");
        out.push_str("  br i1 %no_arr, label %drop_root, label %fill\n\nfill:\n");
        out.push_str(&format!("  %list = call ptr @{fill}(ptr %arr)\n"));
        out.push_str("  call void @naxus_json_free(ptr %root)\n");
        out.push_str("  ret ptr %list\n\ndrop_root:\n");
        out.push_str("  call void @naxus_json_free(ptr %root)\n");
        out.push_str("  br label %fail\n\nfail:\n  ret ptr null\n}\n\n");
    }
    Ok(())
}

pub fn emit_json_decode_object_functions(
    out: &mut String,
    di: &ResolvedDi,
    structs: &BTreeSet<String>,
) -> Result<(), String> {
    for name in structs {
        emit_decode_object_one(out, di, name)?;
        out.push('\n');
    }
    Ok(())
}

fn emit_decode_object_one(
    out: &mut String,
    di: &ResolvedDi,
    struct_name: &str,
) -> Result<(), String> {
    let decl = di
        .structs
        .get(struct_name)
        .ok_or_else(|| format!("Json.decode: struct がありません: {struct_name}"))?;
    let sym = decode_object_symbol_name(struct_name);
    out.push_str(&format!(
        "define i8 @{sym}(ptr %obj, ptr %out) {{\nentry:\n"
    ));
    // Even an unknown key can fail before the first field is written.
    out.push_str(&format!(
        "  store %{struct_name} zeroinitializer, ptr %out\n"
    ));
    out.push_str(&format!(
        "  %unk = call i32 @naxus_json_object_unknown_key(ptr %obj, ptr @naxus.json.keys.{struct_name}, i64 {})\n",
        decl.fields.len()
    ));
    out.push_str("  %has_unk = icmp ne i32 %unk, 0\n");
    out.push_str("  br i1 %has_unk, label %fail, label %fill\n\nfill:\n");
    emit_fill_object(out, di, struct_name, decl, "%obj", &mut 0, "fail")?;
    out.push_str("  ret i8 0\n\nfail:\n  ret i8 1\n}\n");
    Ok(())
}

pub fn emit_json_decode_functions(
    out: &mut String,
    di: &ResolvedDi,
    structs: &BTreeSet<String>,
) -> Result<(), String> {
    let mut queued = BTreeSet::new();
    for name in structs {
        queue_struct_keys(di, name, &mut queued);
    }
    for name in &queued {
        if let Some(decl) = di.structs.get(name) {
            emit_key_globals(out, decl);
        }
    }
    for name in structs {
        emit_one(out, di, name)?;
        out.push('\n');
    }
    Ok(())
}

fn queue_struct_keys(di: &ResolvedDi, name: &str, out: &mut BTreeSet<String>) {
    if !out.insert(name.to_string()) {
        return;
    }
    if let Some(st) = di.structs.get(name) {
        for f in &st.fields {
            if di.structs.contains_key(&f.type_name) {
                queue_struct_keys(di, &f.type_name, out);
            }
        }
    }
}

fn emit_one(out: &mut String, di: &ResolvedDi, struct_name: &str) -> Result<(), String> {
    let decl = di
        .structs
        .get(struct_name)
        .ok_or_else(|| format!("Json.decode: struct がありません: {struct_name}"))?;
    let sym = decode_symbol_name(struct_name);
    out.push_str(&format!(
        "define i8 @{sym}(ptr %body_str, ptr %out) {{\nentry:\n"
    ));
    out.push_str(&format!(
        "  store %{struct_name} zeroinitializer, ptr %out\n"
    ));
    out.push_str("  %missing = icmp eq ptr %body_str, null\n");
    out.push_str("  br i1 %missing, label %fail, label %parse\n\nparse:\n");
    out.push_str("  %body_data = load ptr, ptr %body_str, align 8\n");
    out.push_str("  %root = call ptr @naxus_json_parse(ptr %body_data)\n");
    out.push_str("  %bad_parse = icmp eq ptr %root, null\n");
    out.push_str("  br i1 %bad_parse, label %fail, label %keys\n\nkeys:\n");
    out.push_str(&format!(
        "  %unk = call i32 @naxus_json_object_unknown_key(ptr %root, ptr @naxus.json.keys.{struct_name}, i64 {})\n",
        decl.fields.len()
    ));
    out.push_str("  %has_unk = icmp ne i32 %unk, 0\n");
    out.push_str("  br i1 %has_unk, label %drop_root, label %fill\n\nfill:\n");
    emit_fill_object(out, di, struct_name, decl, "%root", &mut 0, "drop_root")?;
    out.push_str("  call void @naxus_json_free(ptr %root)\n");
    out.push_str("  ret i8 0\n\ndrop_root:\n");
    out.push_str("  call void @naxus_json_free(ptr %root)\n");
    out.push_str("  br label %fail\n\nfail:\n  ret i8 1\n}\n");
    Ok(())
}

fn emit_key_globals(out: &mut String, decl: &StructDecl) {
    for (i, f) in decl.fields.iter().enumerate() {
        out.push_str(&format!(
            "@naxus.json.key.{}.{} = private unnamed_addr constant [{} x i8] c\"{}\\00\"\n",
            decl.name,
            i,
            f.name.len() + 1,
            escape_c(f.name.as_str())
        ));
    }
    if decl.fields.is_empty() {
        out.push_str(&format!(
            "@naxus.json.keys.{} = private unnamed_addr constant [0 x ptr] []\n\n",
            decl.name
        ));
        return;
    }
    out.push_str(&format!(
        "@naxus.json.keys.{} = private unnamed_addr constant [{} x ptr] [\n",
        decl.name,
        decl.fields.len()
    ));
    for i in 0..decl.fields.len() {
        let sep = if i + 1 == decl.fields.len() {
            "\n"
        } else {
            ",\n"
        };
        out.push_str(&format!("  ptr @naxus.json.key.{}.{i}{sep}", decl.name));
    }
    out.push_str("]\n\n");
}

fn emit_fill_object(
    out: &mut String,
    di: &ResolvedDi,
    st_name: &str,
    decl: &StructDecl,
    json_obj: &str,
    slot: &mut u32,
    fail: &str,
) -> Result<(), String> {
    // Embedded structs share the root's flattened layout and drop routine.
    // Keep the JSON path distinct from the destination slot (a parent and
    // its first child can start at the same slot).
    for (i, field) in decl.fields.iter().enumerate() {
        let key = format!("@naxus.json.key.{}.{i}", decl.name);
        let Some(sub) = di.structs.get(&field.type_name) else {
            emit_field(out, st_name, "%out", *slot, field, json_obj, &key, fail)?;
            *slot += 1 + u32::from(
                field.nullable && !matches!(field.type_name.as_str(), "string" | "decimal"),
            );
            continue;
        };
        let path = format!("{}_{i}", json_obj.trim_start_matches('%'));
        out.push_str(&format!(
            "  %{path} = call ptr @naxus_json_object_field(ptr {json_obj}, ptr {key})\n"
        ));
        if field.nullable {
            out.push_str(&format!(
                "  %kind_{path} = call i32 @naxus_json_value_kind(ptr %{path})\n"
            ));
            out.push_str(&format!("  %null_{path} = icmp eq i32 %kind_{path}, 0\n"));
            out.push_str(&format!(
                "  br i1 %null_{path}, label %done_{path}, label %set_{path}\nset_{path}:\n"
            ));
            out.push_str(&format!(
                "  %tag_{path} = getelementptr %{st_name}, ptr %out, i32 0, i32 {slot}\n"
            ));
            out.push_str(&format!("  store i8 1, ptr %tag_{path}, align 1\n"));
            *slot += 1;
        }
        // The runtime also rejects missing and non-object values here.
        out.push_str(&format!(
            "  %unk_{path} = call i32 @naxus_json_object_unknown_key(ptr %{path}, ptr @naxus.json.keys.{}, i64 {})\n",
            sub.name,
            sub.fields.len()
        ));
        out.push_str(&format!("  %bad_{path} = icmp ne i32 %unk_{path}, 0\n"));
        out.push_str(&format!(
            "  br i1 %bad_{path}, label %{fail}, label %fill_{path}\nfill_{path}:\n"
        ));
        emit_fill_object(out, di, st_name, sub, &format!("%{path}"), slot, fail)?;
        if field.nullable {
            out.push_str(&format!("  br label %done_{path}\ndone_{path}:\n"));
        }
    }
    Ok(())
}

fn emit_field(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot_start: u32,
    field: &StructField,
    json_obj: &str,
    key: &str,
    fail: &str,
) -> Result<(), String> {
    out.push_str(&format!(
        "  %atom_{slot_start} = call ptr @naxus_json_object_field(ptr {json_obj}, ptr {key})\n"
    ));
    if field.nullable {
        out.push_str(&format!(
            "  %miss_{slot_start} = icmp eq ptr %atom_{slot_start}, null\n"
        ));
        out.push_str(&format!(
            "  br i1 %miss_{slot_start}, label %null_{slot_start}, label %k_{slot_start}\n"
        ));
        out.push_str(&format!(
            "k_{slot_start}:\n  %kind_{slot_start} = call i32 @naxus_json_value_kind(ptr %atom_{slot_start})\n"
        ));
        out.push_str(&format!(
            "  %jsonnull_{slot_start} = icmp eq i32 %kind_{slot_start}, 0\n"
        ));
        out.push_str(&format!(
            "  br i1 %jsonnull_{slot_start}, label %null_{slot_start}, label %set_{slot_start}\n"
        ));
        out.push_str(&format!("null_{slot_start}:\n"));
        store_null(out, st_name, dest, slot_start, field);
        out.push_str(&format!("  br label %done_{slot_start}\n"));
        out.push_str(&format!("set_{slot_start}:\n"));
    } else {
        out.push_str(&format!(
            "  %req_{slot_start} = icmp eq ptr %atom_{slot_start}, null\n"
        ));
        out.push_str(&format!(
            "  br i1 %req_{slot_start}, label %{fail}, label %set_{slot_start}\nset_{slot_start}:\n"
        ));
    }
    if field.type_name == "List" {
        emit_json_list_field(out, st_name, dest, slot_start, field, fail)?;
        out.push_str(&format!("done_{slot_start}:\n"));
        return Ok(());
    }
    if field.type_name == "Map" {
        emit_json_map_field(out, st_name, dest, slot_start, field, fail)?;
        out.push_str(&format!("done_{slot_start}:\n"));
        return Ok(());
    }
    match field.type_name.as_str() {
        "decimal" => {
            let i = slot_start;
            out.push_str(&format!("  %dec_{i} = call ptr @naxus_json_decimal(ptr %atom_{i})\n  %baddec_{i} = icmp eq ptr %dec_{i}, null\n  br i1 %baddec_{i}, label %{fail}, label %decok_{i}\ndecok_{i}:\n  %dslot_{i} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {i}\n  store ptr %dec_{i}, ptr %dslot_{i}\n"));
        }
        "string" => store_string(out, st_name, dest, slot_start, field.nullable, fail)?,
        "int" => store_int(out, st_name, dest, slot_start, field.nullable)?,
        "double" => store_double(out, st_name, dest, slot_start, field.nullable)?,
        "boolean" => store_bool(out, st_name, dest, slot_start, field.nullable)?,
        other => return Err(format!("Json.decode 未対応のフィールド型: {other}")),
    }
    out.push_str(&format!("  br label %done_{slot_start}\n"));
    out.push_str(&format!("done_{slot_start}:\n"));
    Ok(())
}

fn emit_json_list_field(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot_start: u32,
    field: &StructField,
    fail: &str,
) -> Result<(), String> {
    let elem = field.type_args.first().map(|s| s.as_str()).unwrap_or("?");
    match elem {
        "string" | "int" | "decimal" => {}
        other => {
            return Err(format!(
                "Json.decode: List<{other}> は未対応（string / int / decimal のみ）"
            ));
        }
    }
    out.push_str(&format!(
        "  %arr_{slot_start} = call ptr @naxus_json_value_as_array(ptr %atom_{slot_start})\n"
    ));
    out.push_str(&format!(
        "  %arrbad_{slot_start} = icmp eq ptr %arr_{slot_start}, null\n"
    ));
    out.push_str(&format!(
        "  br i1 %arrbad_{slot_start}, label %{fail}, label %listfill_{slot_start}\n"
    ));
    out.push_str(&format!("listfill_{slot_start}:\n"));
    let storage = if elem == "decimal" { "string" } else { elem };
    let list_slot = if field.nullable {
        out.push_str(&format!(
            "  %ltag_{slot_start} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot_start}\n"
        ));
        out.push_str(&format!("  store i8 1, ptr %ltag_{slot_start}, align 1\n"));
        slot_start + 1
    } else {
        slot_start
    };
    // Publish the handle first so the owner can drop partially filled collections.
    out.push_str(&format!(
        "  %lslot_{slot_start} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {list_slot}\n"
    ));
    out.push_str(&format!(
        "  %lst_{slot_start} = call ptr @naxus_list_{storage}_new()\n"
    ));
    out.push_str(&format!(
        "  store ptr %lst_{slot_start}, ptr %lslot_{slot_start}, align 8\n"
    ));
    out.push_str(&format!(
        "  %lferr_{slot_start} = call i32 @naxus_json_fill_list_{elem}(ptr %arr_{slot_start}, ptr %lst_{slot_start})\n"
    ));
    out.push_str(&format!(
        "  %lferrb_{slot_start} = icmp ne i32 %lferr_{slot_start}, 0\n"
    ));
    // The runtime's void push ABI does not signal allocation failure.
    out.push_str(&format!(
        "  %expected_{slot_start} = call i64 @naxus_json_array_len(ptr %arr_{slot_start})\n"
    ));
    out.push_str(&format!(
        "  %actual_{slot_start} = call i64 @naxus_list_{storage}_len(ptr %lst_{slot_start})\n"
    ));
    out.push_str(&format!(
        "  %short_{slot_start} = icmp ne i64 %expected_{slot_start}, %actual_{slot_start}\n"
    ));
    out.push_str(&format!(
        "  %lbad_{slot_start} = or i1 %lferrb_{slot_start}, %short_{slot_start}\n"
    ));
    out.push_str(&format!(
        "  br i1 %lbad_{slot_start}, label %{fail}, label %done_{slot_start}\n"
    ));
    Ok(())
}

fn emit_json_map_field(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot_start: u32,
    field: &StructField,
    fail: &str,
) -> Result<(), String> {
    if field.type_args.len() != 2 || field.type_args[0] != "string" {
        return Err("Json.decode: Map のキー型は string のみです".to_string());
    }
    let fill_fn = match field.type_args[1].as_str() {
        "decimal" => "@naxus_json_fill_map_decimal",
        "string" => "@naxus_json_fill_map_string",
        "int" => "@naxus_json_fill_map_int",
        other => {
            return Err(format!(
                "Json.decode: Map<string, {other}> は未対応（string / int / decimal のみ）"
            ));
        }
    };
    out.push_str(&format!(
        "  %mobj_{slot_start} = call ptr @naxus_json_value_as_object(ptr %atom_{slot_start})\n"
    ));
    out.push_str(&format!(
        "  %mobjbad_{slot_start} = icmp eq ptr %mobj_{slot_start}, null\n"
    ));
    out.push_str(&format!(
        "  br i1 %mobjbad_{slot_start}, label %{fail}, label %mapfill_{slot_start}\n"
    ));
    out.push_str(&format!("mapfill_{slot_start}:\n"));
    let map_slot = if field.nullable {
        out.push_str(&format!(
            "  %mtag_{slot_start} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot_start}\n"
        ));
        out.push_str(&format!("  store i8 1, ptr %mtag_{slot_start}, align 1\n"));
        slot_start + 1
    } else {
        slot_start
    };
    out.push_str(&format!(
        "  %mmap_{slot_start} = call ptr @naxus_map_new()\n"
    ));
    out.push_str(&format!(
        "  %mslot_{slot_start} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {map_slot}\n"
    ));
    out.push_str(&format!(
        "  store ptr %mmap_{slot_start}, ptr %mslot_{slot_start}, align 8\n"
    ));
    out.push_str(&format!(
        "  %mferr_{slot_start} = call i32 {fill_fn}(ptr %mobj_{slot_start}, ptr %mmap_{slot_start})\n"
    ));
    out.push_str(&format!(
        "  %mferrb_{slot_start} = icmp ne i32 %mferr_{slot_start}, 0\n"
    ));
    out.push_str(&format!(
        "  br i1 %mferrb_{slot_start}, label %{fail}, label %done_{slot_start}\n"
    ));
    Ok(())
}

fn store_null(out: &mut String, st_name: &str, dest: &str, slot: u32, field: &StructField) {
    if (field.type_name == "List" || field.type_name == "Map") && field.nullable {
        let tag = format!("%ntag_lm_{slot}");
        out.push_str(&format!(
            "  {tag} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!("  store i8 0, ptr {tag}, align 1\n"));
        let val = format!("%nul_lm_{slot}");
        out.push_str(&format!(
            "  {val} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {}\n",
            slot + 1
        ));
        out.push_str(&format!("  store ptr null, ptr {val}, align 8\n"));
        return;
    }
    if matches!(field.type_name.as_str(), "string" | "decimal") && field.nullable {
        let gep = format!("%nul_{slot}");
        out.push_str(&format!(
            "  {gep} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!("  store ptr null, ptr {gep}, align 8\n"));
        return;
    }
    let tag = format!("%ntag_{slot}");
    out.push_str(&format!(
        "  {tag} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
    ));
    out.push_str(&format!("  store i8 0, ptr {tag}, align 1\n"));
}

fn store_string(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot: u32,
    nullable: bool,
    fail: &str,
) -> Result<(), String> {
    out.push_str(&format!(
        "  %scstr_{slot} = call ptr @naxus_json_value_as_cstr(ptr %atom_{slot})\n"
    ));
    out.push_str(&format!(
        "  %scbad_{slot} = icmp eq ptr %scstr_{slot}, null\n"
    ));
    out.push_str(&format!(
        "  br i1 %scbad_{slot}, label %{fail}, label %sclen_{slot}\n"
    ));
    out.push_str(&format!(
        "sclen_{slot}:\n  %slen_{slot} = call i64 @strlen(ptr %scstr_{slot})\n"
    ));
    if nullable {
        out.push_str(&format!("  %sempty_{slot} = icmp eq i64 %slen_{slot}, 0\n"));
        out.push_str(&format!(
            "  br i1 %sempty_{slot}, label %null_{slot}, label %sstore_{slot}\n"
        ));
        out.push_str(&format!("sstore_{slot}:\n"));
    }
    out.push_str(&format!(
        "  %sval_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
    ));
    out.push_str(&format!(
        "  %snew_{slot} = call ptr @naxus_string_from_cstr(ptr %scstr_{slot})\n"
    ));
    out.push_str(&format!(
        "  %soom_{slot} = icmp eq ptr %snew_{slot}, null\n"
    ));
    out.push_str(&format!(
        "  br i1 %soom_{slot}, label %{fail}, label %sowned_{slot}\nsowned_{slot}:\n"
    ));
    out.push_str(&format!(
        "  store ptr %snew_{slot}, ptr %sval_{slot}, align 8\n"
    ));
    Ok(())
}

fn store_int(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot: u32,
    nullable: bool,
) -> Result<(), String> {
    out.push_str(&format!(
        "  %inum_{slot} = call double @naxus_json_value_as_number(ptr %atom_{slot})\n"
    ));
    if nullable {
        out.push_str(&format!(
            "  %itag_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!("  store i8 1, ptr %itag_{slot}, align 1\n"));
        out.push_str(&format!(
            "  %ivalp_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {}\n",
            slot + 1
        ));
        out.push_str(&format!(
            "  %i64_{slot} = fptosi double %inum_{slot} to i64\n"
        ));
        out.push_str(&format!(
            "  store i64 %i64_{slot}, ptr %ivalp_{slot}, align 8\n"
        ));
    } else {
        out.push_str(&format!(
            "  %ivalp_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!(
            "  %i64_{slot} = fptosi double %inum_{slot} to i64\n"
        ));
        out.push_str(&format!(
            "  store i64 %i64_{slot}, ptr %ivalp_{slot}, align 8\n"
        ));
    }
    Ok(())
}

fn store_double(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot: u32,
    nullable: bool,
) -> Result<(), String> {
    out.push_str(&format!(
        "  %dnum_{slot} = call double @naxus_json_value_as_number(ptr %atom_{slot})\n"
    ));
    if nullable {
        out.push_str(&format!(
            "  %dtag_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!("  store i8 1, ptr %dtag_{slot}, align 1\n"));
        out.push_str(&format!(
            "  %dval_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {}\n",
            slot + 1
        ));
    } else {
        out.push_str(&format!(
            "  %dval_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
    }
    out.push_str(&format!(
        "  store double %dnum_{slot}, ptr %dval_{slot}, align 8\n"
    ));
    Ok(())
}

fn store_bool(
    out: &mut String,
    st_name: &str,
    dest: &str,
    slot: u32,
    nullable: bool,
) -> Result<(), String> {
    out.push_str(&format!(
        "  %bnum_{slot} = call i32 @naxus_json_value_as_bool(ptr %atom_{slot})\n"
    ));
    out.push_str(&format!("  %bi8_{slot} = trunc i32 %bnum_{slot} to i8\n"));
    if nullable {
        out.push_str(&format!(
            "  %btag_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!("  store i8 1, ptr %btag_{slot}, align 1\n"));
        out.push_str(&format!(
            "  %bval_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {}\n",
            slot + 1
        ));
    } else {
        out.push_str(&format!(
            "  %bval_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
    }
    out.push_str(&format!(
        "  store i8 %bi8_{slot}, ptr %bval_{slot}, align 1\n"
    ));
    Ok(())
}

fn escape_c(s: &str) -> String {
    s.replace('\\', "\\5C").replace('"', "\\22")
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;
    use naxus_syntax::DecoratorArtifacts;
    use naxus_syntax::ast::StructDecl;
    use naxus_syntax::di::ResolvedDi;

    fn test_di(row: StructDecl) -> ResolvedDi {
        ResolvedDi {
            ownership: Default::default(),
            classes: HashMap::new(),
            structs: HashMap::from([(row.name.clone(), row)]),
            native_releases: Default::default(),
            extern_fns: HashMap::new(),
            providers: vec![],
            scope_providers: Default::default(),
            entry_class: "App".to_string(),
            entry_method: "run".to_string(),
            decorator_artifacts: DecoratorArtifacts::default(),
            module_globals: HashMap::new(),
            imported_globals: HashMap::new(),
            warnings: vec![],
        }
    }

    fn collections_row() -> StructDecl {
        StructDecl {
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Row".to_string(),
            type_params: vec![],
            fields: vec![
                StructField {
                    name: "tags".to_string(),
                    nullable: true,
                    type_name: "List".to_string(),
                    type_args: vec!["string".to_string()],
                },
                StructField {
                    name: "meta".to_string(),
                    nullable: true,
                    type_name: "Map".to_string(),
                    type_args: vec!["string".to_string(), "string".to_string()],
                },
            ],
        }
    }

    #[test]
    fn emit_decode_ir_for_list_and_map_fields() {
        let row = collections_row();
        let name = row.name.clone();
        let di = test_di(row);
        let mut out = String::new();
        emit_json_decode_functions(&mut out, &di, &BTreeSet::from([name])).expect("emit");
        assert!(out.contains("@naxus_json_value_as_array"));
        assert!(out.contains("@naxus_list_string_new"));
        assert!(out.contains("@naxus_json_fill_list_string"));
        assert!(out.contains("@naxus_json_fill_map_string"));
        assert!(out.contains("define i8 @naxus_json_decode_Row"));
    }

    #[test]
    fn pg_list_transfers_ownership_only_after_successful_push() {
        let di = test_di(collections_row());
        let mut out = String::new();
        emit_json_list_fill_functions(&mut out, &di, &BTreeSet::new()).unwrap();
        assert!(out.is_empty());
        emit_json_list_fill_functions(&mut out, &di, &BTreeSet::from(["Row".into()])).unwrap();
        assert_eq!(
            out.matches("declare i32 @naxus_list_ptr_try_push").count(),
            1
        );
        assert!(out.contains("br i1 %no_list, label %fail, label %start"));
        assert!(out.contains("br i1 %no_row, label %drop_list, label %decode"));
        assert!(out.contains("br i1 %de, label %drop_row, label %push"));
        assert!(out.contains("call i32 @naxus_list_ptr_try_push(ptr %list, ptr %row)"));
        assert!(out.contains("br i1 %ok, label %loop, label %drop_row"));
        assert!(out.contains("done:\n  ret ptr %list"));
        assert!(out.contains(
            "drop_row:\n  call void @naxus_drop_fields_Row(ptr %row)\n  call void @free(ptr %row)\n  br label %drop_list"
        ));
        assert!(out.contains(
            "drop_list:\n  call void @naxus_list_ptr_free(ptr %list, ptr @naxus_drop_fields_Row)"
        ));
    }

    #[test]
    fn nested_fields_use_the_same_flat_slots_as_the_drop_callback() {
        let mut row = collections_row();
        let nested = StructDecl {
            variants: Vec::new(),
            application: None,
            name: "Inner".into(),
            fields: std::mem::take(&mut row.fields),
            ..row.clone()
        };
        for nullable in [false, true] {
            row.fields.push(StructField {
                name: if nullable { "optional" } else { "required" }.into(),
                nullable,
                type_name: nested.name.clone(),
                type_args: vec![],
            });
        }
        let mut di = test_di(row);
        di.structs.insert(nested.name.clone(), nested);
        let mut out = String::new();
        emit_json_decode_object_functions(&mut out, &di, &BTreeSet::from(["Row".into()])).unwrap();
        // Inner = { tag, list, tag, map }; the second Inner adds its own tag.
        for slot in [1, 3, 6, 8] {
            assert!(out.contains(&format!(
                "getelementptr %Row, ptr %out, i32 0, i32 {slot}\n"
            )));
        }
        assert!(!out.contains("getelementptr %Inner"));
        assert_eq!(out.matches("ptr @naxus.json.key.Inner.0)").count(), 2);
    }

    #[test]
    fn partially_decoded_fields_are_safe_to_drop() {
        let mut row = collections_row();
        row.fields.push(StructField {
            name: "ids".into(),
            nullable: false,
            type_name: "List".into(),
            type_args: vec!["int".into()],
        });
        for nullable in [false, true] {
            row.fields.push(StructField {
                name: if nullable { "alias" } else { "name" }.into(),
                nullable,
                type_name: "string".into(),
                type_args: vec![],
            });
        }
        let di = test_di(row);
        let structs = BTreeSet::from(["Row".into()]);
        let mut body = String::new();
        let mut obj = String::new();
        emit_json_decode_functions(&mut body, &di, &structs).unwrap();
        emit_json_decode_object_functions(&mut obj, &di, &structs).unwrap();
        assert!(body.contains("drop_root:\n  call void @naxus_json_free(ptr %root)"));
        assert!(!obj.contains("call void @naxus_json_free"));
        for ir in [body, obj] {
            assert!(ir.contains("entry:\n  store %Row zeroinitializer, ptr %out"));
            for (handle, fill) in [
                ("%lst_0", "list_string"),
                ("%mmap_2", "map_string"),
                ("%lst_4", "list_int"),
            ] {
                let store = ir.find(&format!("store ptr {handle},")).unwrap();
                let fill = ir
                    .find(&format!("call i32 @naxus_json_fill_{fill}"))
                    .unwrap();
                assert!(store < fill);
            }
            assert!(ir.contains("call i64 @naxus_list_string_len(ptr %lst_0)"));
            assert!(ir.contains("call i64 @naxus_list_int_len(ptr %lst_4)"));
            for slot in [5, 6] {
                assert!(ir.contains(&format!("icmp eq ptr %snew_{slot}, null")));
                assert!(ir.contains(&format!("store ptr %snew_{slot}, ptr %sval_{slot}")));
            }
        }
    }
}
