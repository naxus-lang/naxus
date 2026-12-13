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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TransactionSpec {
    pub owner: String,
    pub handle: String,
    pub begin: String,
    pub end: String,
}

pub fn accumulate_transactional(
    applications: &[DecoratorApplication],
    classes: &HashMap<String, ClassDecl>,
    _structs: &HashMap<String, StructDecl>,
    definitions: &HashMap<String, DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<(), String> {
    for app in applications {
        let Some(def) = definitions.get(&app.decorator_name) else {
            continue;
        };
        let Some(owner) = def.meta.get("owner").filter(|s| !s.is_empty()) else {
            continue;
        };
        let spec = TransactionSpec {
            owner: owner.clone(),
            handle: required_meta(def, "handle")?,
            begin: required_meta(def, "begin")?,
            end: required_meta(def, "end")?,
        };
        if let Some(previous) = &artifacts.transaction {
            if previous != &spec {
                return Err("トランザクションの開始と終了の宣言が一致しません".into());
            }
        } else {
            artifacts.transaction = Some(spec);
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

fn required_meta(def: &DecoratorDefinition, key: &str) -> Result<String, String> {
    def.meta
        .get(key)
        .filter(|s| !s.is_empty())
        .cloned()
        .ok_or_else(|| format!("トランザクションの describe に `{key}` が必要です"))
}

pub fn validate_transactional_requires_pg(
    providers: &[String],
    artifacts: &DecoratorArtifacts,
) -> Result<(), String> {
    if artifacts.transactional_methods.is_empty() {
        return Ok(());
    }
    let Some(spec) = &artifacts.transaction else {
        return Err("トランザクションの開始と終了が宣言されていません".into());
    };
    if providers.iter().any(|p| p == &spec.owner) {
        return Ok(());
    }
    Err(format!(
        "@Transactional を使うには DI グラフに {} が必要です",
        spec.owner
    ))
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
