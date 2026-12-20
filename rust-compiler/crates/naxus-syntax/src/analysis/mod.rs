//! Shared frontend for callers that need a fully checked program.
//! Editors and graph inspection can still stop at parsing or DI resolution.

pub use crate::sem::overload::ResolvedCalls;
use crate::{
    Diagnostic, Program,
    ast::{MethodDecl, StructDecl, TopLevel},
    di::ResolvedDi,
    layout::{StorageReport, TypeLayout},
};
use std::path::Path;

/// The input and its checked, lowered declarations belong to one analysis.
/// Only successful type and ownership checking can construct this pair.
pub struct CheckedProgram {
    source: Program,
    lowered: ResolvedDi,
    calls: ResolvedCalls,
}

impl CheckedProgram {
    pub fn source(&self) -> &Program {
        &self.source
    }

    /// Backend view. The original signatures can differ after async lowering.
    pub fn lowered(&self) -> &ResolvedDi {
        &self.lowered
    }

    /// Read-only selections for backends that transform the checked declarations.
    pub fn calls(&self) -> &ResolvedCalls {
        &self.calls
    }

    /// A previously checked overload, keyed by the concrete receiver and
    /// argument types. Missing entries require normal selection, including
    /// for synthetic calls and unique specialization symbols.
    pub fn resolved_overload(
        &self,
        owner: &str,
        name: &str,
        args: &[crate::ValType],
    ) -> Option<&str> {
        self.calls.lookup(owner, name, args)
    }

    pub fn storage_report(&self) -> Result<StorageReport, String> {
        crate::storage_report(&self.lowered)
    }

    pub fn layouts(&self) -> impl Iterator<Item = (&str, &StructDecl, &TypeLayout)> {
        self.lowered
            .layouts
            .iter()
            .map(|(name, layout)| (name.as_str(), &self.lowered.structs[name], layout))
    }

    /// Resolve a lowered method symbol back to the source declaration.
    /// Specializations share a declaration but have distinct backend names.
    /// Synthesized methods with no declaration have no source location.
    pub fn source_method(&self, owner: &str, symbol: &str) -> Option<&MethodDecl> {
        let class = self.lowered.classes.get(owner)?;
        let span = class.methods.iter().find(|m| m.name == symbol)?.span?;
        self.source.items.iter().find_map(|item| {
            let TopLevel::Class(original) = item else {
                return None;
            };
            if original.source != class.source || original.name != owner && class.source.is_none() {
                return None;
            }
            original.methods.iter().find(|m| {
                m.span
                    .is_some_and(|s| (s.line, s.column) == (span.line, span.column))
            })
        })
    }

    pub(crate) fn into_parts(self) -> (Program, ResolvedDi) {
        (self.source, self.lowered)
    }
}

pub fn analyze_file(
    path: &Path,
    warn: impl FnMut(&Diagnostic),
    mut begin: impl FnMut(&'static str),
) -> Result<CheckedProgram, Diagnostic> {
    begin("load");
    let source =
        crate::load::load_program_detailed(path).map_err(crate::load::LoadError::diagnostic)?;
    analyze_program(source, warn, begin)
}

/// Accepts ordinary, parallel, incremental and synthesized inputs.
/// Warnings precede checking, even when a later phase reports an error.
pub fn analyze_program(
    source: Program,
    mut warn: impl FnMut(&Diagnostic),
    mut begin: impl FnMut(&'static str),
) -> Result<CheckedProgram, Diagnostic> {
    begin("resolve");
    let mut lowered = crate::resolve(&source).map_err(Diagnostic::from_loader)?;
    for warning in &lowered.warnings {
        warn(warning);
    }
    begin("check");
    let calls = crate::check::check_with_calls(&mut lowered)?;
    Ok(CheckedProgram {
        source,
        lowered,
        calls,
    })
}
