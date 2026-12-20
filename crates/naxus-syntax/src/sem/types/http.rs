use super::arguments::resolve_method_param_type;
use super::fields::field_type;
use super::{
    Diagnostic, Expr, HTTP_GET_METHOD, HTTP_HANDLE_METHOD, HTTP_PARSE_QUERY_METHOD,
    HTTP_REQUEST_STRUCT, HTTP_RESPONSE_STRUCT, HTTP_SERVE_METHOD, MethodTypes, PRIMITIVE_STRING,
    ValType, err, infer_expr, is_primitive_type, method_return_type, span_diag,
};

pub(super) fn infer_http_builtin(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match method {
        HTTP_SERVE_METHOD => {
            check_http_serve(ctx, args, span, where_at)?;
            Ok(ValType::Double)
        }
        HTTP_PARSE_QUERY_METHOD => {
            if args.len() != 1 {
                return Err(span_diag(
                    span,
                    "Http.parseQuery は query 文字列 1 引数です",
                ));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Http.parseQuery の引数は string です"));
            }
            Ok(ValType::MapInstance {
                key_type: PRIMITIVE_STRING.to_string(),
                value_type: PRIMITIVE_STRING.to_string(),
            })
        }
        HTTP_GET_METHOD => {
            if args.len() != 1 {
                return Err(span_diag(span, "Http.get は URL 文字列 1 引数です"));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Http.get の引数は string です"));
            }
            Ok(ValType::String)
        }
        _ => Err(span_diag(
            span,
            format!(
                "Http.{method} は未対応です。組み込みは Http.serve / Http.parseQuery / Http.get です（import 不要）"
            ),
        )),
    }
}

fn check_http_serve(
    ctx: &mut MethodTypes<'_>,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<(), Diagnostic> {
    if args.len() != 2 {
        return Err(span_diag(
            span,
            "Http.serve は port（double）と this.フィールドの 2 引数です",
        ));
    }
    if infer_expr(ctx, &args[0], where_at)? != ValType::Double {
        return Err(span_diag(
            span,
            "Http.serve の第1引数は double（ポート）です",
        ));
    }
    let handler_class = http_handler_class(ctx, &args[1], span, where_at)?;
    let class = ctx
        .di
        .classes
        .get(&handler_class)
        .ok_or_else(|| err(where_at, format!("クラスが見つかりません: {handler_class}")))?;
    let routes = ctx.di.decorator_artifacts.http_routes.get(&handler_class);
    let handle = class.methods.iter().find(|m| m.name == HTTP_HANDLE_METHOD);
    if handle.is_none() && routes.is_none_or(|r| r.is_empty()) {
        return Err(span_diag(
            span,
            format!(
                "class {handler_class} に `handle(req: HttpRequest)` か ルートデコレータが必要です"
            ),
        ));
    }
    if let Some(routes) = routes {
        if !routes.is_empty() {
            if handle.is_some() {
                return Err(span_diag(
                    span,
                    format!(
                        "class {handler_class}: `handle()` とルートデコレータは同時に使えません"
                    ),
                ));
            }
            if !ctx.di.structs.contains_key(HTTP_REQUEST_STRUCT) {
                return Err(span_diag(
                    span,
                    format!(
                        "struct `{HTTP_REQUEST_STRUCT}` がプログラムにありません（http-types などを import してください）"
                    ),
                ));
            }
            if !ctx.di.structs.contains_key(HTTP_RESPONSE_STRUCT) {
                return Err(span_diag(
                    span,
                    format!("struct `{HTTP_RESPONSE_STRUCT}` がプログラムにありません"),
                ));
            }
            return Ok(());
        }
    }
    let handle = handle.ok_or_else(|| {
        span_diag(
            span,
            format!("class {handler_class} に `handle(req: HttpRequest)` が必要です"),
        )
    })?;
    if handle.params.len() != 1 {
        return Err(span_diag(
            span,
            format!(
                "{handler_class}.handle は仮引数 1 個（`req: HttpRequest`）である必要があります"
            ),
        ));
    }
    let pty = resolve_method_param_type(ctx.di, &handle.params[0].type_name)?;
    if pty != ValType::Struct(HTTP_REQUEST_STRUCT.to_string()) {
        return Err(span_diag(
            span,
            format!(
                "{handler_class}.handle の仮引数は `{HTTP_REQUEST_STRUCT}` 型です（いま: `{}`）",
                handle.params[0].type_name
            ),
        ));
    }
    if !ctx.di.structs.contains_key(HTTP_REQUEST_STRUCT) {
        return Err(span_diag(
            span,
            format!(
                "struct `{HTTP_REQUEST_STRUCT}` がプログラムにありません（http-types などを import してください）"
            ),
        ));
    }
    if !ctx.di.structs.contains_key(HTTP_RESPONSE_STRUCT) {
        return Err(span_diag(
            span,
            format!("struct `{HTTP_RESPONSE_STRUCT}` がプログラムにありません"),
        ));
    }
    match method_return_type(ctx.di, &handler_class, HTTP_HANDLE_METHOD) {
        Ok(ValType::Struct(name)) if name == HTTP_RESPONSE_STRUCT => Ok(()),
        Ok(_) => Err(span_diag(
            span,
            format!(
                "{handler_class}.handle() の戻りは `{HTTP_RESPONSE_STRUCT}` である必要があります"
            ),
        )),
        Err(e) => Err(e),
    }
}

fn http_handler_class(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<String, Diagnostic> {
    match expr {
        Expr::Field { object, field } if matches!(object.as_ref(), Expr::This) => {
            let ty = field_type(ctx.class, field)
                .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
            if is_primitive_type(ty) {
                return Err(span_diag(
                    span,
                    format!("Http.serve の第2引数はクラス型フィールドです（this.{field}）"),
                ));
            }
            Ok(ty.to_string())
        }
        _ => Err(span_diag(
            span,
            "Http.serve の第2引数は this.フィールド（クラス型）です",
        )),
    }
}
