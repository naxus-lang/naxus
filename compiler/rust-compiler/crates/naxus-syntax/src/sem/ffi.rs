//! Contracts at the C boundary. No LLVM types or library-specific symbols.
use super::types::{MethodTypes, infer_expr, infer_receiver, native_handle, split_angle_type};
use crate::{
    ArrayElement, Diagnostic as D, Numeric, ValType as V,
    ast::{Expr, FunctionAst},
    di::ResolvedDi,
};

pub fn slot(s: &str) -> Option<&str> {
    s.strip_prefix("NativeHandle<")?.strip_suffix(">?")
}

fn value(di: &ResolvedDi, s: &str) -> Result<V, D> {
    if let Some(n) = Numeric::named(s) {
        return Ok(n.ty());
    }
    if let Some(st) = di.structs.get(s)
        && st.type_params.is_empty()
        && !st.is_enum()
        && super::layout::options(di, st).c
    {
        return Ok(V::Struct(s.into()));
    }
    Err(D::new(format!(
        "C ABI 非対応の型 {s}。数値または @Repr(\"C\") struct が必要です"
    )))
}
fn aggregate(di: &ResolvedDi, s: &str) -> Result<V, D> {
    let v = value(di, s)?;
    if matches!(v, V::Struct(_))
        && !cfg!(any(
            all(target_os = "macos", target_arch = "aarch64"),
            all(target_os = "linux", target_arch = "x86_64")
        ))
    {
        return Err(D::new(
            "このターゲットで C struct の値渡し・返却は未対応です",
        ));
    }
    Ok(v)
}
pub(super) fn parameter(di: &ResolvedDi, s: &str) -> Result<V, D> {
    match s {
        "CStr" => return Ok(V::CStr),
        "CBytes" => return Ok(V::CBytes),
        "CStrArray" => return Ok(V::CStrArray),
        "CStrArray?" | "CStr?" | "CBytes?" => {
            return Ok(V::Nullable(Box::new(parameter(di, &s[..s.len() - 1])?)));
        }
        _ => {}
    }
    if let Some((base, args)) = split_angle_type(s) {
        if base == "NativeHandle" {
            return native_handle(di, &args);
        }
        if let [t] = args.as_slice() {
            if base == "Ptr" && t == "void" {
                return Ok(V::Ptr(Box::new(V::Void)));
            }
            if matches!(base.as_str(), "Ptr" | "Ref" | "MutRef") {
                return super::references::reference(&base, value(di, t)?);
            }
        }
    }
    aggregate(di, s)
}
pub(super) fn result(di: &ResolvedDi, f: &FunctionAst) -> Result<V, D> {
    if let Some((array, count)) = &f.counted_by {
        let param = |name: &str| {
            f.params
                .iter()
                .find(|p| p.name == name)
                .map(|p| p.type_name.as_str())
        };
        if !matches!(param(array), Some("CStrArray" | "CStrArray?"))
            || !matches!(
                param(count),
                Some("CInt" | "i32" | "CUInt" | "u32" | "CSize" | "u64" | "int")
            )
        {
            return Err(D::new(
                "@CountedBy には CStrArray 引数と件数の整数引数が必要です",
            ));
        }
    }
    let s = f.return_type_name.as_str();
    let bare = s.strip_suffix('?').unwrap_or(s);
    let t = match bare {
        "void" => V::Void,
        "CStr" | "CBytes" => {
            if !f.params.iter().any(|p| {
                Some(&p.name) == f.borrowed_from.as_ref()
                    && p.type_name.starts_with("NativeHandle<")
            }) {
                return Err(D::new(
                    "C の借用返却には NativeHandle 引数を指す @BorrowedFrom が必要です",
                ));
            }
            parameter(di, bare)?
        }
        _ if bare.starts_with("NativeHandle<") || bare.starts_with("Ptr<") => parameter(di, bare)?,
        _ => aggregate(di, bare)?,
    };
    if f.borrowed_from.is_some() && !matches!(t, V::CStr | V::CBytes) {
        return Err(D::new("借用元を指定できるのは CStr / CBytes だけです"));
    }
    if s != bare {
        if !matches!(t, V::NativeHandle(_) | V::CStr | V::CBytes) {
            return Err(D::new(
                "C の nullable 返却にはハンドル・借用ポインタが必要です",
            ));
        }
        return Ok(V::Nullable(Box::new(t)));
    }
    Ok(t)
}
pub(super) fn inner(t: &V) -> &V {
    if let V::Nullable(v) = t { v } else { t }
}
pub(super) fn borrowed(t: &V) -> bool {
    matches!(inner(t), V::CStr | V::CBytes)
}
pub(super) fn restricted(t: &V) -> bool {
    borrowed(t) || matches!(inner(t), V::NativeHandle(_))
}
pub(super) fn argument(
    ctx: &mut MethodTypes<'_>,
    arg: &Expr,
    expected: &V,
    at: &str,
) -> Result<bool, D> {
    if matches!(arg, Expr::Null) && matches!(expected, V::Ptr(_) | V::Nullable(_)) {
        return Ok(true);
    }
    let ok = match inner(expected) {
        V::NativeHandle(_) => match arg {
            Expr::Variable { .. } => infer_receiver(ctx, arg, at)? == *expected,
            Expr::Field { object, .. } if matches!(object.as_ref(), Expr::This) => {
                inner(&infer_receiver(ctx, arg, at)?) == expected
            }
            _ => false,
        },
        V::CStrArray => {
            let Expr::Call { callee, args } = arg else {
                return Err(D::new("cStrings(...) が必要です"));
            };
            if callee != "cStrings" || args.is_empty() {
                return Err(D::new("1 個以上の文字列または null が必要です"));
            }
            for e in args {
                if !matches!(e, Expr::Null) && infer_expr(ctx, e, at)? != V::String {
                    return Err(D::new("cStrings の要素には string または null が必要です"));
                }
            }
            true
        }
        V::CBytes => matches!(
            infer_expr(ctx, arg, at)?,
            V::CBytes | V::Slice(ArrayElement::Number(Numeric::U8)) | V::String
        ),
        V::CStr => matches!(infer_expr(ctx, arg, at)?, V::CStr | V::String),
        _ => return Ok(false),
    };
    if !ok {
        return Err(D::new(format!(
            "{at}: C 引数の型が一致しません。NULL 判定と資源型を確認してください"
        )));
    }
    Ok(true)
}
pub(super) fn builtin(
    ctx: &mut MethodTypes<'_>,
    name: &str,
    args: &[Expr],
    at: &str,
) -> Result<Option<V>, D> {
    let t = match (name, args) {
        ("cByteAt", [v, i])
            if infer_expr(ctx, v, at)? == V::CBytes && infer_expr(ctx, i, at)? == V::Int =>
        {
            Numeric::U8.ty()
        }
        ("cCopy", [v]) if infer_expr(ctx, v, at)? == V::CStr => V::String,
        ("cCopyBytes", [v, len])
            if infer_expr(ctx, v, at)? == V::CBytes && infer_expr(ctx, len, at)? == V::Int =>
        {
            V::String
        }
        ("cCopyOwned", [v @ Expr::Variable { .. }])
            if matches!(infer_receiver(ctx, v, at)?, V::NativeHandle(_)) =>
        {
            V::String
        }
        _ => return Ok(None),
    };
    Ok(Some(t))
}
