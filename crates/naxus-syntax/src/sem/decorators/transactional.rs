//! `@Transactional` compile-time 登録。

use std::collections::HashMap;

use crate::ast::{ClassDecl, StructDecl};
use crate::sem::decorators::{
    DecoratorApplication, DecoratorArtifacts, DecoratorDefinition, DecoratorSite,
};

pub fn validate_transactional_args(args_len: usize) -> Result<(), String> {
    if args_len != 0 {
        return Err("@Transactional() に引数は書けません（`()` のみ）".to_string());
    }
    Ok(())
}

pub fn accumulate_transactional(
    applications: &[DecoratorApplication],
    classes: &HashMap<String, ClassDecl>,
    _structs: &HashMap<String, StructDecl>,
    _definitions: &HashMap<String, DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<(), String> {
    for app in applications {
        if app.decorator_name != "Transactional" {
            continue;
        }
        validate_transactional_args(app.args.len())?;
        match &app.site {
            DecoratorSite::Method {
                class_name,
                method_name,
            } => {
                artifacts
                    .transactional_methods
                    .insert((class_name.clone(), method_name.clone()));
            }
            DecoratorSite::Class { class_name } => {
                let class = classes
                    .get(class_name)
                    .ok_or_else(|| format!("内部エラー: class が見つかりません: {class_name}"))?;
                for m in &class.methods {
                    artifacts
                        .transactional_methods
                        .insert((class_name.clone(), m.name.clone()));
                }
            }
            DecoratorSite::Struct { .. } => {}
        }
    }
    Ok(())
}

pub fn validate_transactional_requires_pg(
    providers: &[String],
    artifacts: &DecoratorArtifacts,
) -> Result<(), String> {
    if artifacts.transactional_methods.is_empty() {
        return Ok(());
    }
    if providers.iter().any(|p| p == "Pg") {
        return Ok(());
    }
    Err(
        "@Transactional を使うには DI グラフに Pg が必要です（PgSettings → Pg → PgAdapter → …）"
            .to_string(),
    )
}

pub fn is_transactional_method(
    artifacts: &DecoratorArtifacts,
    class_name: &str,
    method_name: &str,
) -> bool {
    artifacts
        .transactional_methods
        .contains(&(class_name.to_string(), method_name.to_string()))
}
