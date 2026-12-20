use super::*;

pub(super) fn validate_ctor_dependencies(
    classes: &HashMap<String, ClassDecl>,
    class_files: &HashMap<String, PathBuf>,
    structs: &HashMap<String, StructDecl>,
) -> Result<(), String> {
    for (owner, class) in classes {
        if class.kind != DeclKind::Class {
            continue;
        }
        let from = class_files
            .get(owner)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| owner.clone());
        for param in &class.ctor_params {
            let from = param
                .span
                .map(|s| format!("{from}:{}:{}", s.line, s.column))
                .unwrap_or_else(|| from.clone());
            if crate::sem::decorators::is_decorator_definition_class(class) {
                if !matches!(
                    param.type_name.as_str(),
                    "string" | "double" | "int" | "boolean" | "ClassRef" | "MethodRef"
                ) {
                    return Err(format!(
                        "{from}: デコレータ定義 class の ctor は string / double / int / boolean / ClassRef / MethodRef のみです（いま: `{}`）",
                        param.type_name
                    ));
                }
                continue;
            }
            if param.type_name == crate::sem::types::PRIMITIVE_NATIVE {
                continue;
            }
            if is_primitive_type(&param.type_name) {
                return Err(format!(
                    "{from}: ctor の型 `{ty}` は MVP では未対応です（依存注入はクラス型のみ）",
                    ty = param.type_name
                ));
            }
            if structs.contains_key(&param.type_name) {
                return Err(format!(
                    "{from}: ctor の型 `{ty}` に struct は使えません（依存注入は class のみ）",
                    ty = param.type_name
                ));
            }
            if param.type_name == MAP_BUILTIN {
                continue;
            }
            if let Some(dep) = classes.get(&param.type_name) {
                match dep.kind {
                    DeclKind::Class => continue,
                    DeclKind::Object => {
                        return Err(format!(
                            "{from}: object {} は DI で共有できません。new で生成してください",
                            dep.name
                        ));
                    }
                    DeclKind::Namespace => {
                        return Err(format!(
                            "{from}: namespace {} は ctor に注入できません（依存注入は class のみ）",
                            dep.name
                        ));
                    }
                }
            }
            let stem = class_to_kebab_stem(&param.type_name);
            return Err(format!(
                "{from}: コンストラクタの型 {ty} がプログラムにありません。`import {{ {ty} }} from './{stem}.nx';` を追加するか、import パスを確認してください",
                ty = param.type_name
            ));
        }
    }
    Ok(())
}
