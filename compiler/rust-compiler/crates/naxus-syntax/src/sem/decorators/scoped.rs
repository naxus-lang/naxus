use std::collections::HashMap;

use super::{DecoratorApplication, DecoratorArtifacts, DecoratorDefinition, DecoratorSite};
use crate::ast::{ClassDecl, Expr, StructDecl};

pub(super) fn accumulate_scoped(
    applications: &[DecoratorApplication],
    _classes: &HashMap<String, ClassDecl>,
    _structs: &HashMap<String, StructDecl>,
    definitions: &HashMap<String, DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<(), String> {
    let Some(def) = definitions.get("Scoped") else {
        return Ok(());
    };
    if !matches!(def.ctor_params.as_slice(), [p] if p.type_name == "ClassRef") {
        return Err("@Scoped の定義には ClassRef 型の引数が 1 個必要です".into());
    }
    for app in applications.iter().filter(|a| a.decorator_name == "Scoped") {
        let owner = match &app.site {
            DecoratorSite::Class { class_name } => class_name,
            DecoratorSite::Method {
                class_name,
                method_name,
            } => {
                return Err(format!(
                    "{class_name}.{method_name}: @Scoped は class にだけ付けられます"
                ));
            }
            DecoratorSite::Struct { struct_name } => {
                return Err(format!(
                    "struct {struct_name}: @Scoped は class にだけ付けられます"
                ));
            }
        };
        let [Expr::Variable { name: scope, .. }] = app.args.as_slice() else {
            return Err("@Scoped にはスコープを識別する class 名が 1 個必要です".into());
        };
        if artifacts
            .class_scopes
            .insert(owner.clone(), scope.clone())
            .is_some()
        {
            return Err(format!("class {owner}: @Scoped は 1 個だけ指定できます"));
        }
    }
    Ok(())
}
