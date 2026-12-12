//! `Json.decode<Struct>` 用 LLVM IR（規則の正本は `sem/json.rs`）。

use std::collections::HashSet;

use naxus_syntax::ast::{Expr, Stmt, StructDecl, StructField, TopLevel};
use naxus_syntax::di::ResolvedDi;
use naxus_syntax::plan_pg_many_call;
use naxus_syntax::Program;

pub fn collect_json_decode_structs(program: &Program) -> HashSet<String> {
    let mut out = HashSet::new();
    for item in &program.items {
        let TopLevel::Class(c) = item else { continue };
        for m in &c.methods {
            walk_stmts(&m.body.stmts, &mut out);
        }
    }
    out
}

fn walk_stmts(stmts: &[Stmt], out: &mut HashSet<String>) {
    for s in stmts {
        match s {
            Stmt::Let { init: Some(e), .. } => walk_expr(e, out),
            Stmt::Let { init: None, .. } => {}
            Stmt::Return(e) => walk_expr(e, out),
            Stmt::SetField { value: e, .. } | Stmt::Expr(e) => walk_expr(e, out),
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                walk_expr(cond, out);
                walk_stmts(&then_branch.stmts, out);
                if let Some(b) = else_branch {
                    walk_stmts(&b.stmts, out);
                }
            }
            Stmt::For { init, cond, step, body, .. } => {
                if let Some(init) = init {
                    walk_stmts(std::slice::from_ref(init.as_ref()), out);
                }
                if let Some(c) = cond {
                    walk_expr(c, out);
                }
                if let Some(s) = step {
                    walk_expr(s, out);
                }
                walk_stmts(&body.stmts, out);
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => walk_stmts(&b.stmts, out),
        }
    }
}

fn walk_expr(e: &Expr, out: &mut HashSet<String>) {
    match e {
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
            out.insert(type_args[0].clone());
            for a in args {
                walk_expr(a, out);
            }
        }
        Expr::Binary { left, right, .. } => {
            walk_expr(left, out);
            walk_expr(right, out);
        }
        Expr::Ternary { cond, then_expr, else_expr } => {
            walk_expr(cond, out);
            walk_expr(then_expr, out);
            walk_expr(else_expr, out);
        }
        Expr::Call { args, .. } | Expr::MethodCall { args, .. } => {
            for a in args {
                walk_expr(a, out);
            }
        }
        Expr::Field { object, .. } => walk_expr(object, out),
        Expr::Index { object, index } => {
            walk_expr(object, out);
            walk_expr(index, out);
        }
        Expr::Assign { value, .. } => walk_expr(value, out),
        Expr::StructLit { fields, .. } => {
            for (_, v) in fields {
                walk_expr(v, out);
            }
        }
        Expr::New { entries, struct_fields, .. } => {
            for (a, b) in entries {
                walk_expr(a, out);
                walk_expr(b, out);
            }
            for (_, v) in struct_fields {
                walk_expr(v, out);
            }
        }
        Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
            for e in elements {
                walk_expr(e, out);
            }
        }
        _ => {}
    }
}

pub fn collect_pg_list_fill_specs(program: &Program, di: &ResolvedDi) -> HashSet<String> {
    let mut out = HashSet::new();
    let catalog = &di.decorator_artifacts.table_catalog;
    if catalog.is_empty() {
        return out;
    }
    for item in &program.items {
        let TopLevel::Class(c) = item else { continue };
        for m in &c.methods {
            walk_pg_many_stmts(&m.body.stmts, di, &mut out);
        }
    }
    out
}

fn walk_pg_many_stmts(
    stmts: &[Stmt],
    di: &ResolvedDi,
    out: &mut HashSet<String>,
) {
    for s in stmts {
        match s {
            Stmt::Let { init: None, .. } => {}
            Stmt::Let { init: Some(e), .. } => walk_pg_many_expr(e, di, out),
            Stmt::Return(e) => walk_pg_many_expr(e, di, out),
            Stmt::SetField { value: e, .. } | Stmt::Expr(e) => walk_pg_many_expr(e, di, out),
            Stmt::If {
                then_branch,
                else_branch,
                cond,
                ..
            } => {
                walk_pg_many_expr(cond, di, out);
                walk_pg_many_stmts(&then_branch.stmts, di, out);
                if let Some(b) = else_branch {
                    walk_pg_many_stmts(&b.stmts, di, out);
                }
            }
            Stmt::For { init, cond, step, body, .. } => {
                if let Some(init) = init {
                    walk_pg_many_stmts(std::slice::from_ref(init.as_ref()), di, out);
                }
                if let Some(c) = cond {
                    walk_pg_many_expr(c, di, out);
                }
                if let Some(st) = step {
                    walk_pg_many_expr(st, di, out);
                }
                walk_pg_many_stmts(&body.stmts, di, out);
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => walk_pg_many_stmts(&b.stmts, di, out),
        }
    }
}

fn walk_pg_many_expr(e: &Expr, di: &ResolvedDi, out: &mut HashSet<String>) {
    let catalog = &di.decorator_artifacts.table_catalog;
    if let Expr::MethodCall {
        receiver,
        method,
        args,
        ..
    } = e
    {
        if method == "many" {
            if let Ok(Some(plan)) = plan_pg_many_call(catalog, receiver, args) {
                out.insert(plan.row_struct.clone());
            }
        }
    }
    walk_pg_many_subexprs(e, di, out);
}

fn walk_pg_many_subexprs(e: &Expr, di: &ResolvedDi, out: &mut HashSet<String>) {
    match e {
        Expr::Binary { left, right, .. } => {
            walk_pg_many_expr(left, di, out);
            walk_pg_many_expr(right, di, out);
        }
        Expr::Ternary { cond, then_expr, else_expr } => {
            walk_pg_many_expr(cond, di, out);
            walk_pg_many_expr(then_expr, di, out);
            walk_pg_many_expr(else_expr, di, out);
        }
        Expr::Call { args, .. } => {
            for a in args {
                walk_pg_many_expr(a, di, out);
            }
        }
        Expr::MethodCall { receiver, args, .. } => {
            walk_pg_many_expr(receiver, di, out);
            for a in args {
                walk_pg_many_expr(a, di, out);
            }
        }
        Expr::Field { object, .. } => walk_pg_many_expr(object, di, out),
        Expr::Index { object, index } => {
            walk_pg_many_expr(object, di, out);
            walk_pg_many_expr(index, di, out);
        }
        Expr::Assign { value, .. } => walk_pg_many_expr(value, di, out),
        Expr::StructLit { fields, .. } => {
            for (_, v) in fields {
                walk_pg_many_expr(v, di, out);
            }
        }
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            for (a, b) in entries {
                walk_pg_many_expr(a, di, out);
                walk_pg_many_expr(b, di, out);
            }
            for (_, v) in struct_fields {
                walk_pg_many_expr(v, di, out);
            }
        }
        Expr::AnonStructLit { fields } => {
            for (_, v) in fields {
                walk_pg_many_expr(v, di, out);
            }
        }
        Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
            for el in elements {
                walk_pg_many_expr(el, di, out);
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

pub fn pg_list_fill_symbol_name(struct_name: &str) -> String {
    format!("naxus_pg_list_fill_{struct_name}")
}

pub fn emit_pg_list_fill_functions(
    out: &mut String,
    di: &ResolvedDi,
    structs: &HashSet<String>,
) -> Result<(), String> {
    for name in structs {
        if !di.structs.contains_key(name) {
            continue;
        }
        emit_pg_list_fill_one(out, name)?;
        out.push('\n');
    }
    Ok(())
}

fn emit_pg_list_fill_one(out: &mut String, struct_name: &str) -> Result<(), String> {
    let sym = pg_list_fill_symbol_name(struct_name);
    let dec = decode_object_symbol_name(struct_name);
    out.push_str(&format!(
        "define ptr @{sym}(ptr %arr) {{\nentry:\n"
    ));
    out.push_str("  %bad = icmp eq ptr %arr, null\n");
    out.push_str("  br i1 %bad, label %fail, label %init\n\ninit:\n");
    out.push_str("  %list = call ptr @naxus_list_ptr_new()\n");
    out.push_str("  %len = call i64 @naxus_json_array_len(ptr %arr)\n");
    out.push_str("  br label %loop\n\nloop:\n");
    out.push_str("  %i = phi i64 [ 0, %init ], [ %next, %push ]\n");
    out.push_str("  %cmp = icmp slt i64 %i, %len\n");
    out.push_str("  br i1 %cmp, label %body, label %done\n\nbody:\n");
    out.push_str(
        "  %elem = call ptr @naxus_json_array_at(ptr %arr, i64 %i)\n",
    );
    out.push_str(&format!(
        "  %row_sz = getelementptr %{struct_name}, ptr null, i32 1\n"
    ));
    out.push_str("  %row_n = ptrtoint ptr %row_sz to i64\n");
    out.push_str("  %row = call ptr @malloc(i64 %row_n)\n");
    out.push_str(&format!(
        "  %err = call i8 @{dec}(ptr %elem, ptr %row)\n"
    ));
    out.push_str("  %de = icmp ne i8 %err, 0\n");
    out.push_str("  br i1 %de, label %fail, label %push\n\npush:\n");
    out.push_str("  call void @naxus_list_ptr_push(ptr %list, ptr %row)\n");
    out.push_str("  %next = add i64 %i, 1\n");
    out.push_str("  br label %loop\n\ndone:\n");
    out.push_str("  ret ptr %list\n\nfail:\n");
    out.push_str("  ret ptr null\n}\n");
    Ok(())
}

pub fn emit_json_decode_object_functions(
    out: &mut String,
    di: &ResolvedDi,
    structs: &HashSet<String>,
) -> Result<(), String> {
    for name in structs {
        emit_decode_object_one(out, di, name)?;
        out.push('\n');
    }
    Ok(())
}

fn emit_decode_object_one(out: &mut String, di: &ResolvedDi, struct_name: &str) -> Result<(), String> {
    let decl = di
        .structs
        .get(struct_name)
        .ok_or_else(|| format!("Json.decode: struct がありません: {struct_name}"))?;
    let sym = decode_object_symbol_name(struct_name);
    out.push_str(&format!(
        "define i8 @{sym}(ptr %obj, ptr %out) {{\nentry:\n"
    ));
    out.push_str(&format!(
        "  %unk = call i32 @naxus_json_object_unknown_key(ptr %obj, ptr @naxus.json.keys.{struct_name}, i64 {})\n",
        decl.fields.len()
    ));
    out.push_str("  %has_unk = icmp ne i32 %unk, 0\n");
    out.push_str("  br i1 %has_unk, label %fail, label %fill\n\nfill:\n");
    emit_fill_object(out, di, struct_name, decl, "%obj", "%out", "fail")?;
    out.push_str("  ret i8 0\n\nfail:\n  ret i8 1\n}\n");
    Ok(())
}

pub fn emit_json_decode_functions(
    out: &mut String,
    di: &ResolvedDi,
    structs: &HashSet<String>,
) -> Result<(), String> {
    let mut queued = HashSet::new();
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

fn queue_struct_keys(di: &ResolvedDi, name: &str, out: &mut HashSet<String>) {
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
    out.push_str("  %body_data = load ptr, ptr %body_str, align 8\n");
    out.push_str("  %root = call ptr @naxus_json_parse(ptr %body_data)\n");
    out.push_str("  %bad_parse = icmp eq ptr %root, null\n");
    out.push_str("  br i1 %bad_parse, label %fail, label %keys\n\nkeys:\n");
    out.push_str(&format!(
        "  %unk = call i32 @naxus_json_object_unknown_key(ptr %root, ptr @naxus.json.keys.{struct_name}, i64 {})\n",
        decl.fields.len()
    ));
    out.push_str("  %has_unk = icmp ne i32 %unk, 0\n");
    out.push_str("  br i1 %has_unk, label %fail, label %fill\n\nfill:\n");
    emit_fill_object(out, di, struct_name, decl, "%root", "%out", "fail")?;
    out.push_str("  call void @naxus_json_free(ptr %root)\n");
    out.push_str("  ret i8 0\n\nfail:\n  ret i8 1\n}\n");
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
        let sep = if i + 1 == decl.fields.len() { "\n" } else { ",\n" };
        out.push_str(&format!(
            "  ptr @naxus.json.key.{}.{i}{sep}",
            decl.name
        ));
    }
    out.push_str("]\n\n");
}

fn emit_fill_object(
    out: &mut String,
    di: &ResolvedDi,
    st_name: &str,
    decl: &StructDecl,
    json_obj: &str,
    dest: &str,
    fail: &str,
) -> Result<(), String> {
    let mut slot: u32 = 0;
    for (i, field) in decl.fields.iter().enumerate() {
        emit_field(out, di, st_name, dest, &mut slot, i, field, json_obj, fail)?;
    }
    Ok(())
}

fn slot_count(field: &StructField, di: &ResolvedDi) -> u32 {
    if field.type_name == "List" || field.type_name == "Map" {
        return if field.nullable { 2 } else { 1 };
    }
    if field.nullable && field.type_name == "string" {
        return 1;
    }
    if field.nullable {
        return 1 + type_slots(&field.type_name, di);
    }
    type_slots(&field.type_name, di)
}

fn type_slots(type_name: &str, di: &ResolvedDi) -> u32 {
    if type_name == "List" || type_name == "Map" {
        return 1;
    }
    if let Some(st) = di.structs.get(type_name) {
        let mut n = 0;
        for f in &st.fields {
            n += slot_count(f, di);
        }
        return n;
    }
    1
}

fn emit_field(
    out: &mut String,
    di: &ResolvedDi,
    st_name: &str,
    dest: &str,
    slot: &mut u32,
    field_idx: usize,
    field: &StructField,
    json_obj: &str,
    fail: &str,
) -> Result<(), String> {
    let key = format!("@naxus.json.key.{st_name}.{field_idx}");
    emit_field_with_key(out, di, st_name, dest, slot, field_idx, field, json_obj, &key, fail)
}

fn emit_field_with_key(
    out: &mut String,
    di: &ResolvedDi,
    st_name: &str,
    dest: &str,
    slot: &mut u32,
    field_idx: usize,
    field: &StructField,
    json_obj: &str,
    key: &str,
    fail: &str,
) -> Result<(), String> {
    let slot_start = *slot;
    let _ = field_idx;
    out.push_str(&format!(
        "  %atom_{slot_start} = call ptr @naxus_json_object_field(ptr {json_obj}, ptr {key})\n"
    ));
    if field.nullable {
        out.push_str(&format!("  %miss_{slot_start} = icmp eq ptr %atom_{slot_start}, null\n"));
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
        emit_json_list_field(out, di, st_name, dest, slot_start, field, fail)?;
        out.push_str(&format!("done_{slot_start}:\n"));
        *slot += slot_count(field, di);
        return Ok(());
    }
    if field.type_name == "Map" {
        emit_json_map_field(out, di, st_name, dest, slot_start, field, fail)?;
        out.push_str(&format!("done_{slot_start}:\n"));
        *slot += slot_count(field, di);
        return Ok(());
    }
    if di.structs.contains_key(&field.type_name) {
        let sub = di.structs.get(&field.type_name).expect("struct");
        let gep = format!("%emb_{slot_start}");
        out.push_str(&format!(
            "  {gep} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot_start}\n"
        ));
        out.push_str(&format!(
            "  %sub_{slot_start} = call ptr @naxus_json_value_as_object(ptr %atom_{slot_start})\n"
        ));
        out.push_str(&format!(
            "  %subbad_{slot_start} = icmp eq ptr %sub_{slot_start}, null\n"
        ));
        out.push_str(&format!(
            "  br i1 %subbad_{slot_start}, label %{fail}, label %subfill_{slot_start}\n"
        ));
        out.push_str(&format!("subfill_{slot_start}:\n"));
        out.push_str(&format!(
            "  %subunk_{slot_start} = call i32 @naxus_json_object_unknown_key(ptr %sub_{slot_start}, ptr @naxus.json.keys.{}, i64 {})\n",
            field.type_name,
            sub.fields.len()
        ));
        out.push_str(&format!(
            "  br i1 %subunk_{slot_start}, label %{fail}, label %subkeys_{slot_start}\n"
        ));
        out.push_str(&format!("subkeys_{slot_start}:\n"));
        emit_fill_object(
            out,
            di,
            &field.type_name,
            sub,
            &format!("%sub_{slot_start}"),
            &gep,
            fail,
        )?;
        out.push_str(&format!("  br label %done_{slot_start}\n"));
        out.push_str(&format!("done_{slot_start}:\n"));
        *slot += slot_count(field, di);
        return Ok(());
    }
    match field.type_name.as_str() {
        "string" => store_string(out, st_name, dest, slot_start, field.nullable, fail)?,
        "int" => store_int(out, st_name, dest, slot_start, field.nullable)?,
        "double" => store_double(out, st_name, dest, slot_start, field.nullable)?,
        "boolean" => store_bool(out, st_name, dest, slot_start, field.nullable)?,
        other => return Err(format!("Json.decode 未対応のフィールド型: {other}")),
    }
    if !field.nullable {
        out.push_str(&format!("  br label %done_{slot_start}\n"));
    }
    out.push_str(&format!("done_{slot_start}:\n"));
    *slot += slot_count(field, di);
    Ok(())
}

fn emit_json_list_field(
    out: &mut String,
    _di: &ResolvedDi,
    st_name: &str,
    dest: &str,
    slot_start: u32,
    field: &StructField,
    fail: &str,
) -> Result<(), String> {
    let elem = field
        .type_args
        .first()
        .map(|s| s.as_str())
        .unwrap_or("?");
    let (new_fn, fill_fn) = match elem {
        "string" => ("@naxus_list_string_new", "@naxus_json_fill_list_string"),
        "int" => ("@naxus_list_int_new", "@naxus_json_fill_list_int"),
        other => {
            return Err(format!("Json.decode: List<{other}> は未対応（string / int のみ）"));
        }
    };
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
    if field.nullable {
        out.push_str(&format!(
            "  %ltag_{slot_start} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot_start}\n"
        ));
        out.push_str(&format!("  store i8 1, ptr %ltag_{slot_start}, align 1\n"));
        out.push_str(&format!(
            "  %lslot_{slot_start} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {}\n",
            slot_start + 1
        ));
        out.push_str(&format!(
            "  %lst_{slot_start} = call ptr {new_fn}()\n"
        ));
        out.push_str(&format!(
            "  %lferr_{slot_start} = call i32 {fill_fn}(ptr %arr_{slot_start}, ptr %lst_{slot_start})\n"
        ));
        out.push_str(&format!(
            "  %lferrb_{slot_start} = icmp ne i32 %lferr_{slot_start}, 0\n"
        ));
        out.push_str(&format!(
            "  br i1 %lferrb_{slot_start}, label %{fail}, label %liststore_{slot_start}\n"
        ));
        out.push_str(&format!("liststore_{slot_start}:\n"));
        out.push_str(&format!(
            "  store ptr %lst_{slot_start}, ptr %lslot_{slot_start}, align 8\n"
        ));
    } else {
        let gep = format!("%lgep_{slot_start}");
        out.push_str(&format!(
            "  {gep} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot_start}\n"
        ));
        out.push_str(&format!(
            "  %lst_{slot_start} = call ptr {new_fn}()\n"
        ));
        out.push_str(&format!(
            "  %lferr2_{slot_start} = call i32 {fill_fn}(ptr %arr_{slot_start}, ptr %lst_{slot_start})\n"
        ));
        out.push_str(&format!(
            "  %lferrb2_{slot_start} = icmp ne i32 %lferr2_{slot_start}, 0\n"
        ));
        out.push_str(&format!(
            "  br i1 %lferrb2_{slot_start}, label %{fail}, label %liststore2_{slot_start}\n"
        ));
        out.push_str(&format!("liststore2_{slot_start}:\n"));
        out.push_str(&format!(
            "  store ptr %lst_{slot_start}, ptr {gep}, align 8\n"
        ));
    }
    out.push_str(&format!("  br label %done_{slot_start}\n"));
    Ok(())
}

fn emit_json_map_field(
    out: &mut String,
    _di: &ResolvedDi,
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
        "string" => "@naxus_json_fill_map_string",
        "int" => "@naxus_json_fill_map_int",
        other => {
            return Err(format!(
                "Json.decode: Map<string, {other}> は未対応（string / int のみ）"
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
    let gep = format!("%mmap_{slot_start}");
    out.push_str(&format!(
        "  %mferr_{slot_start} = call i32 {fill_fn}(ptr %mobj_{slot_start}, ptr {gep})\n"
    ));
    out.push_str(&format!(
        "  %mferrb_{slot_start} = icmp ne i32 %mferr_{slot_start}, 0\n"
    ));
    out.push_str(&format!(
        "  br i1 %mferrb_{slot_start}, label %{fail}, label %mapstore_{slot_start}\n"
    ));
    out.push_str(&format!("mapstore_{slot_start}:\n"));
    out.push_str(&format!(
        "  %mslot = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {map_slot}\n"
    ));
    out.push_str(&format!("  store ptr {gep}, ptr %mslot, align 8\n"));
    out.push_str(&format!("  br label %done_{slot_start}\n"));
    let _ = fail;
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
    if field.type_name == "string" && field.nullable {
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
        out.push_str(&format!(
            "  %sempty_{slot} = icmp eq i64 %slen_{slot}, 0\n"
        ));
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
        "  store ptr %snew_{slot}, ptr %sval_{slot}, align 8\n"
    ));
    if nullable {
        out.push_str(&format!("  br label %done_{slot}\n"));
    }
    Ok(())
}

fn store_int(out: &mut String, st_name: &str, dest: &str, slot: u32, nullable: bool) -> Result<(), String> {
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
        out.push_str(&format!("  store i64 %i64_{slot}, ptr %ivalp_{slot}, align 8\n"));
    } else {
        out.push_str(&format!(
            "  %ivalp_{slot} = getelementptr %{st_name}, ptr {dest}, i32 0, i32 {slot}\n"
        ));
        out.push_str(&format!(
            "  %i64_{slot} = fptosi double %inum_{slot} to i64\n"
        ));
        out.push_str(&format!("  store i64 %i64_{slot}, ptr %ivalp_{slot}, align 8\n"));
    }
    Ok(())
}

fn store_double(out: &mut String, st_name: &str, dest: &str, slot: u32, nullable: bool) -> Result<(), String> {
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
    out.push_str(&format!("  store double %dnum_{slot}, ptr %dval_{slot}, align 8\n"));
    Ok(())
}

fn store_bool(out: &mut String, st_name: &str, dest: &str, slot: u32, nullable: bool) -> Result<(), String> {
    out.push_str(&format!(
        "  %bnum_{slot} = call i32 @naxus_json_value_as_bool(ptr %atom_{slot})\n"
    ));
    out.push_str(&format!(
        "  %bi8_{slot} = trunc i32 %bnum_{slot} to i8\n"
    ));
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
    out.push_str(&format!("  store i8 %bi8_{slot}, ptr %bval_{slot}, align 1\n"));
    Ok(())
}

fn escape_c(s: &str) -> String {
    s.replace('\\', "\\5C").replace('"', "\\22")
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;
    use naxus_syntax::ast::StructDecl;
    use naxus_syntax::di::ResolvedDi;
    use naxus_syntax::DecoratorArtifacts;

    fn test_di(row: StructDecl) -> ResolvedDi {
        ResolvedDi {
            classes: HashMap::new(),
            structs: HashMap::from([(row.name.clone(), row)]),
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
        emit_json_decode_functions(&mut out, &di, &HashSet::from([name])).expect("emit");
        assert!(out.contains("@naxus_json_value_as_array"));
        assert!(out.contains("@naxus_list_string_new"));
        assert!(out.contains("@naxus_json_fill_list_string"));
        assert!(out.contains("@naxus_json_fill_map_string"));
        assert!(out.contains("define i8 @naxus_json_decode_Row"));
    }
}
