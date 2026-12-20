use super::{ResolvedDi, ValType, struct_field_decl_type};

/// FFI の native は不透明ハンドル。LLVM 上で同じ ptr でもクラスとは互換でない。
pub fn method_arg_assignable(expected: &ValType, got: &ValType) -> bool {
    expected == got
}

/// `let` 注釈と推論結果の互換（`List<UserRow>` ≒ `List<{ id: int, … }>`）。
pub fn val_types_assignable(di: &ResolvedDi, expected: &ValType, got: &ValType) -> bool {
    if expected == got {
        return true;
    }
    match (expected, got) {
        (
            ValType::ListInstance {
                element_type: exp_elem,
                anon_element: None,
            },
            ValType::ListInstance {
                anon_element: Some(anon),
                ..
            },
        ) => anon_struct_matches_named(di, anon, exp_elem),
        _ => false,
    }
}

fn anon_struct_matches_named(di: &ResolvedDi, anon: &ValType, struct_name: &str) -> bool {
    let ValType::AnonStruct(anon_fields) = anon else {
        return false;
    };
    let Some(decl) = di.structs.get(struct_name) else {
        return false;
    };
    if decl.fields.len() != anon_fields.len() {
        return false;
    }
    for (sf, (an, aty)) in decl.fields.iter().zip(anon_fields.iter()) {
        if sf.name != *an {
            return false;
        }
        let expected_ty = struct_field_decl_type(sf, di);
        let Ok(expected_ty) = expected_ty else {
            return false;
        };
        if &expected_ty != aty {
            return false;
        }
    }
    true
}
