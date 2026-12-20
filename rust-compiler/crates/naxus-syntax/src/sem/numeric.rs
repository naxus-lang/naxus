//! Numeric semantics shared by check, overload selection and code generation.
use super::types::ValType;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Numeric {
    U8,
    I32,
    U32,
    I64,
    U64,
    F32,
    F64,
}

impl Numeric {
    pub fn named(s: &str) -> Option<Self> {
        Some(match s {
            "u8" => Self::U8,
            "i32" | "CInt" => Self::I32,
            "u32" | "CUInt" => Self::U32,
            "i64" | "int" => Self::I64,
            "u64" | "CSize" => Self::U64,
            "f32" => Self::F32,
            "double" => Self::F64,
            _ => return None,
        })
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::U8 => "u8",
            Self::I32 => "i32",
            Self::U32 => "u32",
            Self::I64 => "int",
            Self::U64 => "u64",
            Self::F32 => "f32",
            Self::F64 => "double",
        }
    }
    pub fn bits(self) -> u32 {
        match self {
            Self::U8 => 8,
            Self::I32 | Self::U32 | Self::F32 => 32,
            _ => 64,
        }
    }
    pub fn signed(self) -> bool {
        matches!(self, Self::I32 | Self::I64)
    }
    pub fn float(self) -> bool {
        matches!(self, Self::F32 | Self::F64)
    }
    pub fn ty(self) -> ValType {
        match self {
            Self::I64 => ValType::Int,
            Self::F64 => ValType::Double,
            _ => ValType::Number(self),
        }
    }
}

impl ValType {
    pub fn numeric(&self) -> Option<Numeric> {
        match self {
            Self::Int => Some(Numeric::I64),
            Self::Double => Some(Numeric::F64),
            Self::Number(n) => Some(*n),
            _ => None,
        }
    }
}
