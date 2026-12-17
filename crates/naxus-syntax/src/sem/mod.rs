mod applied;
pub mod array;
mod liveness;
pub mod references;
pub use applied::generic_factory_value;
pub mod builtin;
pub mod check;
pub mod const_query;
pub mod decimal;
pub mod decorators;
pub mod di;
mod enums;
pub(crate) mod ffi;
pub mod generics;
pub mod json;
pub mod layout;
mod namespace;
pub mod numeric;
pub mod object;
pub mod overload;
pub mod ownership;
mod specialize;
pub mod string;

pub mod types;

mod effects;
mod flow;
pub mod parallel;
