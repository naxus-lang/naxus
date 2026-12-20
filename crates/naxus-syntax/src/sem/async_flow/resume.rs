//! Checkpoints shared by lowering and code generation. Group IDs, lanes and
//! program counters belong to the language lowering, not the native queue ABI.
use crate::ast::{Expr, Stmt};

pub const PREFIX: &str = "#resume:";
pub const YIELD: &str = "#resume:yield";
pub const BOUNDARY: &str = "#resume:boundary";
pub const LOAD: &str = "#resume:load";
pub const STORE: &str = "#resume:store";
pub const INDEX: &str = "#resume:index";
pub const LANE: &str = "#resume:lane";
pub const INPUT: &str = "#resume:input";
pub const POOL: &str = "#resume:pool";
pub const POOL_DONE: &str = "#resume:pool_done";
pub const CANCEL: &str = "#resume:cancel";
pub const DYNAMIC: &str = "#resume:dynamic";

/// Liveness must not carry non-suspendable resources past these calls.
pub(crate) fn suspends(name: &str) -> bool {
    matches!(name, BOUNDARY | WAIT | PAUSE | YIELD)
}

/// A wait has no continuation until the enclosing parent has been scheduled.
pub(super) fn pending_wait(target: usize) -> Stmt {
    Stmt::Expr(Expr::Call {
        callee: WAIT.into(),
        args: vec![Expr::Int(target as i64)],
    })
}

pub(super) fn yield_now() -> Stmt {
    Stmt::Expr(Expr::Call {
        callee: YIELD.into(),
        args: vec![],
    })
}

// One declaration defines the name, ordered operands, and exact decoding
// pattern. The first operand is always the owning group.
macro_rules! checkpoints {
    ($($tag:ident $name:literal => $variant:ident { $($field:ident),+ }),+ $(,)?) => {
        $(pub const $tag: &str = concat!("#resume:", $name);)+

        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Resume {
            $($variant { $($field: usize),+ }),+
        }

        impl Resume {
            pub(super) fn marker(self, group: usize) -> Stmt {
                let (name, args) = match self {
                    $(Self::$variant { $($field),+ } =>
                        ($tag, vec![Expr::Int(group as i64), $(Expr::Int($field as i64)),+])),+
                };
                Stmt::Expr(Expr::Call { callee: name.into(), args })
            }

            pub fn decode(name: &str, args: &[Expr]) -> Result<(usize, Self), &'static str> {
                let number = |v: i64| u32::try_from(v).map(|n| n as usize)
                    .map_err(|_| "invalid resume operand");
                let (group, operation) = match (name, args) {
                    $(($tag, [Expr::Int(group), $(Expr::Int($field)),+]) =>
                        (number(*group)?, Self::$variant { $($field: number(*$field)?),+ })),+,
                    _ => return Err("invalid resume operation or operands"),
                };
                match operation {
                    Self::Group { width: 0, .. } | Self::Nested { width: 0, .. }
                    | Self::Batch { width: 0, .. } => Err("empty resume group"),
                    Self::Group { spawned, .. } | Self::Nested { spawned, .. }
                        if spawned > 1 => Err("invalid spawn flag"),
                    _ => Ok((group, operation)),
                }
            }
        }
    };
}

checkpoints! {
    GROUP "group" => Group { width, spawned },
    NESTED "nested" => Nested { width, spawned, outer, lane, pc },
    BATCH "batch" => Batch { width, checkpoints },
    TASK "task" => Task { lane, checkpoints },
    PAUSE "pause" => Pause { lane, pc },
    WAIT "wait" => Wait { lane, pc, target },
    DONE "done" => Done { lane },
    NOTIFY "notify" => Notify { lane, parent },
    COMPLETE "complete" => Complete { lane },
    JOIN "join" => Join { count },
}

#[cfg(test)]
#[path = "resume.test.rs"]
mod tests;
