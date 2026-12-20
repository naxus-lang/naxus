//! JSON 値 → struct フィールドの正規化規則（HTTP body 等の正本）。
//!
//! - オブジェクトのキーは JSON 上 **常に string**（配列・オブジェクトは値のみ）。
//! - キーが無い / JSON `null` / （`string?` のみ）`""` → **null**
//! - struct に無いキー → **エラー**
//! - 型が合わない（例: `int?` に `""`）→ **エラー**

use std::collections::HashMap;

use crate::ast::{StructDecl, StructField};
use crate::sem::builtin::MAP_BUILTIN;
use crate::sem::types::{
    LIST_BUILTIN, PRIMITIVE_BOOLEAN, PRIMITIVE_DOUBLE, PRIMITIVE_INT, PRIMITIVE_STRING, ValType,
};

#[derive(Debug, Clone, PartialEq)]
pub enum JsonAtom {
    Missing,
    Null,
    String(String),
    Number(f64),
    /// Keep the token intact until the destination type is known.
    NumberText(String),
    Bool(bool),
    Object(HashMap<String, JsonAtom>),
    Array(Vec<JsonAtom>),
}

#[derive(Debug, Clone, PartialEq)]
pub enum CoercedField {
    Null,
    String(String),
    Int(i64),
    Decimal(String),
    Double(f64),
    Bool(bool),
    Struct(Vec<(String, CoercedField)>),
    /// 要素 0 も **null ではなく空の List**（`[]`）。
    List(Vec<CoercedField>),
    /// エントリ 0 も **null ではなく空の Map**（`{}`）。キーは string。
    Map(Vec<(String, CoercedField)>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum JsonFieldError {
    TypeMismatch {
        field: String,
        expected: String,
        got: String,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum JsonCoerceError {
    Parse(String),
    UnknownProperty(String),
    Field(JsonFieldError),
}

/// nullable かつフィールド欠損・JSON null。
pub fn json_atom_is_null(atom: &JsonAtom, nullable: bool) -> bool {
    nullable && matches!(atom, JsonAtom::Missing | JsonAtom::Null)
}

/// 1 フィールド分の型検査（後方互換・ユニットテスト用）。
pub fn coerce_nullable_field(
    field: &str,
    type_name: &str,
    nullable: bool,
    atom: &JsonAtom,
    structs: &HashMap<String, StructDecl>,
) -> Result<Option<ValType>, JsonFieldError> {
    match coerce_field(field, type_name, nullable, atom, structs)? {
        CoercedField::Null => Ok(None),
        CoercedField::String(_) if type_name == PRIMITIVE_STRING => Ok(Some(ValType::String)),
        CoercedField::Decimal(_) if type_name == "decimal" => Ok(Some(ValType::Decimal)),
        CoercedField::Int(_) if type_name == PRIMITIVE_INT => Ok(Some(ValType::Int)),
        CoercedField::Double(_) if type_name == PRIMITIVE_DOUBLE => Ok(Some(ValType::Double)),
        CoercedField::Bool(_) if type_name == PRIMITIVE_BOOLEAN => Ok(Some(ValType::Bool)),
        _ => Err(type_mismatch_name(field, type_name, atom)),
    }
}

fn type_mismatch_name(field: &str, type_name: &str, atom: &JsonAtom) -> JsonFieldError {
    JsonFieldError::TypeMismatch {
        field: field.to_string(),
        expected: type_name.to_string(),
        got: format!("{atom:?}"),
    }
}

pub fn coerce_struct_field(
    field: &StructField,
    atom: &JsonAtom,
    structs: &HashMap<String, StructDecl>,
) -> Result<CoercedField, JsonFieldError> {
    if !field.nullable {
        if matches!(atom, JsonAtom::Missing | JsonAtom::Null) {
            return Err(JsonFieldError::TypeMismatch {
                field: field.name.clone(),
                expected: field_display_type(field),
                got: "missing or null".to_string(),
            });
        }
    } else if json_atom_is_null(atom, true) {
        return Ok(CoercedField::Null);
    }

    match field.type_name.as_str() {
        LIST_BUILTIN => coerce_list_field(field, atom, structs),
        MAP_BUILTIN => coerce_map_field(field, atom, structs),
        other => coerce_primitive_or_struct(&field.name, other, field.nullable, atom, structs),
    }
}

fn field_display_type(field: &StructField) -> String {
    if field.type_args.is_empty() {
        field.type_name.clone()
    } else {
        format!("{}<{}>", field.type_name, field.type_args.join(", "))
    }
}

pub fn coerce_field(
    field: &str,
    type_name: &str,
    nullable: bool,
    atom: &JsonAtom,
    structs: &HashMap<String, StructDecl>,
) -> Result<CoercedField, JsonFieldError> {
    let sf = StructField {
        name: field.to_string(),
        nullable,
        type_name: type_name.to_string(),
        type_args: vec![],
    };
    coerce_struct_field(&sf, atom, structs)
}

fn coerce_list_field(
    field: &StructField,
    atom: &JsonAtom,
    structs: &HashMap<String, StructDecl>,
) -> Result<CoercedField, JsonFieldError> {
    let elem = field
        .type_args
        .first()
        .ok_or_else(|| JsonFieldError::TypeMismatch {
            field: field.name.clone(),
            expected: field_display_type(field),
            got: "missing List element type".to_string(),
        })?;
    let JsonAtom::Array(items) = atom else {
        return Err(type_mismatch_name(
            &field.name,
            &field_display_type(field),
            atom,
        ));
    };
    let mut out = Vec::with_capacity(items.len());
    for (i, item) in items.iter().enumerate() {
        let pseudo = StructField {
            name: format!("{}[{i}]", field.name),
            nullable: false,
            type_name: elem.clone(),
            type_args: vec![],
        };
        out.push(coerce_struct_field(&pseudo, item, structs)?);
    }
    Ok(CoercedField::List(out))
}

fn coerce_map_field(
    field: &StructField,
    atom: &JsonAtom,
    structs: &HashMap<String, StructDecl>,
) -> Result<CoercedField, JsonFieldError> {
    let val_type = field
        .type_args
        .get(1)
        .ok_or_else(|| JsonFieldError::TypeMismatch {
            field: field.name.clone(),
            expected: field_display_type(field),
            got: "missing Map value type".to_string(),
        })?;
    let JsonAtom::Object(map) = atom else {
        return Err(type_mismatch_name(
            &field.name,
            &field_display_type(field),
            atom,
        ));
    };
    let mut keys: Vec<_> = map.keys().collect();
    keys.sort();
    let mut out = Vec::with_capacity(keys.len());
    for k in keys {
        let item = map.get(k).expect("key");
        if val_type == LIST_BUILTIN || val_type == MAP_BUILTIN {
            return Err(JsonFieldError::TypeMismatch {
                field: field.name.clone(),
                expected: field_display_type(field),
                got: "Map 値に入れ子の List / Map は未対応".to_string(),
            });
        }
        let pseudo = StructField {
            name: format!("{}.{k}", field.name),
            nullable: false,
            type_name: val_type.clone(),
            type_args: vec![],
        };
        out.push((k.clone(), coerce_struct_field(&pseudo, item, structs)?));
    }
    Ok(CoercedField::Map(out))
}

fn coerce_primitive_or_struct(
    field: &str,
    type_name: &str,
    nullable: bool,
    atom: &JsonAtom,
    structs: &HashMap<String, StructDecl>,
) -> Result<CoercedField, JsonFieldError> {
    match type_name {
        PRIMITIVE_STRING => {
            let JsonAtom::String(s) = atom else {
                return Err(type_mismatch(field, type_name, atom));
            };
            if nullable && s.is_empty() {
                return Ok(CoercedField::Null);
            }
            if !nullable && s.is_empty() {
                return Err(JsonFieldError::TypeMismatch {
                    field: field.to_string(),
                    expected: type_name.to_string(),
                    got: "empty string".to_string(),
                });
            }
            Ok(CoercedField::String(s.clone()))
        }
        "decimal" => {
            let (JsonAtom::String(s) | JsonAtom::NumberText(s)) = atom else {
                return Err(type_mismatch(field, type_name, atom));
            };
            crate::lex::decimal::canonical(s)
                .map(CoercedField::Decimal)
                .ok_or_else(|| type_mismatch(field, type_name, atom))
        }
        PRIMITIVE_INT => {
            let n = match atom {
                JsonAtom::NumberText(s) => crate::lex::decimal::canonical(s)
                    .and_then(|v| v.parse().ok())
                    .ok_or_else(|| type_mismatch(field, type_name, atom))?,
                JsonAtom::Number(n)
                    if n.fract() == 0.0 && *n >= i64::MIN as f64 && *n <= i64::MAX as f64 =>
                {
                    *n as i64
                }
                JsonAtom::String(s) if s.is_empty() => {
                    return Err(type_mismatch(field, type_name, atom));
                }
                _ => return Err(type_mismatch(field, type_name, atom)),
            };
            Ok(CoercedField::Int(n))
        }
        PRIMITIVE_DOUBLE => match atom {
            JsonAtom::NumberText(s) => s
                .parse()
                .map(CoercedField::Double)
                .map_err(|_| type_mismatch(field, type_name, atom)),
            JsonAtom::Number(n) => Ok(CoercedField::Double(*n)),
            JsonAtom::String(s) if s.is_empty() => Err(type_mismatch(field, type_name, atom)),
            _ => Err(type_mismatch(field, type_name, atom)),
        },
        PRIMITIVE_BOOLEAN => match atom {
            JsonAtom::Bool(b) => Ok(CoercedField::Bool(*b)),
            JsonAtom::String(s) if s.is_empty() => Err(type_mismatch(field, type_name, atom)),
            _ => Err(type_mismatch(field, type_name, atom)),
        },
        other => {
            let nested = structs
                .get(other)
                .ok_or_else(|| type_mismatch(field, type_name, atom))?;
            let JsonAtom::Object(map) = atom else {
                return Err(type_mismatch(field, type_name, atom));
            };
            let fields =
                coerce_json_object_to_struct(nested, map, structs).map_err(|e| match e {
                    JsonCoerceError::Field(f) => f,
                    JsonCoerceError::UnknownProperty(k) => JsonFieldError::TypeMismatch {
                        field: field.to_string(),
                        expected: type_name.to_string(),
                        got: format!("unknown property `{k}`"),
                    },
                    JsonCoerceError::Parse(m) => JsonFieldError::TypeMismatch {
                        field: field.to_string(),
                        expected: type_name.to_string(),
                        got: m,
                    },
                })?;
            Ok(CoercedField::Struct(fields))
        }
    }
}

/// JSON オブジェクト文字列をパース（ルートは `{...}` のみ。余計なトークンはエラー）。
pub fn parse_json_object(input: &str) -> Result<HashMap<String, JsonAtom>, JsonCoerceError> {
    let mut p = Parser::new(input);
    p.skip_ws();
    let map = p.parse_object()?;
    p.skip_ws();
    if !p.eof() {
        return Err(JsonCoerceError::Parse(
            "JSON の後に余計な文字があります".to_string(),
        ));
    }
    Ok(map)
}

/// struct 宣言に従いオブジェクトを正規化。未知キーはエラー。
pub fn coerce_json_object_to_struct(
    decl: &StructDecl,
    obj: &HashMap<String, JsonAtom>,
    structs: &HashMap<String, StructDecl>,
) -> Result<Vec<(String, CoercedField)>, JsonCoerceError> {
    for key in obj.keys() {
        if !decl.fields.iter().any(|f| f.name == *key) {
            return Err(JsonCoerceError::UnknownProperty(key.clone()));
        }
    }
    let mut out = Vec::with_capacity(decl.fields.len());
    for field in &decl.fields {
        let atom = obj.get(&field.name).cloned().unwrap_or(JsonAtom::Missing);
        let coerced = coerce_struct_field(field, &atom, structs).map_err(JsonCoerceError::Field)?;
        out.push((field.name.clone(), coerced));
    }
    Ok(out)
}

/// `parse_json_object` + `coerce_json_object_to_struct`。
pub fn parse_json_body_for_struct(
    decl: &StructDecl,
    json: &str,
    structs: &HashMap<String, StructDecl>,
) -> Result<Vec<(String, CoercedField)>, JsonCoerceError> {
    let obj = parse_json_object(json)?;
    coerce_json_object_to_struct(decl, &obj, structs)
}

fn type_mismatch(field: &str, type_name: &str, atom: &JsonAtom) -> JsonFieldError {
    JsonFieldError::TypeMismatch {
        field: field.to_string(),
        expected: type_name.to_string(),
        got: format!("{atom:?}"),
    }
}

struct Parser<'a> {
    s: &'a str,
    i: usize,
}

impl<'a> Parser<'a> {
    fn new(s: &'a str) -> Self {
        Self { s, i: 0 }
    }

    fn eof(&self) -> bool {
        self.i >= self.s.len()
    }

    fn peek(&self) -> Option<char> {
        self.s[self.i..].chars().next()
    }

    fn bump(&mut self) -> Option<char> {
        let c = self.peek()?;
        self.i += c.len_utf8();
        Some(c)
    }

    fn skip_ws(&mut self) {
        while let Some(c) = self.peek() {
            if c.is_whitespace() {
                self.bump();
            } else {
                break;
            }
        }
    }

    fn expect(&mut self, ch: char, msg: &str) -> Result<(), JsonCoerceError> {
        self.skip_ws();
        if self.bump() != Some(ch) {
            return Err(JsonCoerceError::Parse(msg.to_string()));
        }
        Ok(())
    }

    fn parse_array(&mut self) -> Result<Vec<JsonAtom>, JsonCoerceError> {
        self.expect('[', "配列は `[` で始まります")?;
        self.skip_ws();
        let mut items = Vec::new();
        if self.peek() == Some(']') {
            self.bump();
            return Ok(items);
        }
        loop {
            items.push(self.parse_value()?);
            self.skip_ws();
            match self.peek() {
                Some(',') => {
                    self.bump();
                    self.skip_ws();
                }
                Some(']') => {
                    self.bump();
                    break;
                }
                _ => {
                    return Err(JsonCoerceError::Parse(
                        "配列の要素区切りは `,` です".to_string(),
                    ));
                }
            }
        }
        Ok(items)
    }

    fn parse_object(&mut self) -> Result<HashMap<String, JsonAtom>, JsonCoerceError> {
        self.expect('{', "オブジェクトは `{` で始まります")?;
        self.skip_ws();
        let mut map = HashMap::new();
        if self.peek() == Some('}') {
            self.bump();
            return Ok(map);
        }
        loop {
            let key = self.parse_string()?;
            self.skip_ws();
            self.expect(':', "オブジェクトのキーの後は `:` が必要です")?;
            let value = self.parse_value()?;
            if map.insert(key.clone(), value).is_some() {
                return Err(JsonCoerceError::Parse(format!(
                    "オブジェクトに重複キー `{key}` があります"
                )));
            }
            self.skip_ws();
            match self.peek() {
                Some(',') => {
                    self.bump();
                    self.skip_ws();
                }
                Some('}') => {
                    self.bump();
                    break;
                }
                _ => {
                    return Err(JsonCoerceError::Parse(
                        "オブジェクトのメンバー区切りは `,` です".to_string(),
                    ));
                }
            }
        }
        Ok(map)
    }

    fn parse_value(&mut self) -> Result<JsonAtom, JsonCoerceError> {
        self.skip_ws();
        match self.peek() {
            Some('"') => self.parse_string().map(JsonAtom::String),
            Some('n') => self.parse_literal("null", JsonAtom::Null),
            Some('t') => self.parse_literal("true", JsonAtom::Bool(true)),
            Some('f') => self.parse_literal("false", JsonAtom::Bool(false)),
            Some(c) if c == '-' || c.is_ascii_digit() => self.parse_number(),
            Some('{') => self.parse_object().map(JsonAtom::Object),
            Some('[') => self.parse_array().map(JsonAtom::Array),
            _ => Err(JsonCoerceError::Parse(
                "JSON 値を読み取れません".to_string(),
            )),
        }
    }

    fn parse_literal(&mut self, word: &str, value: JsonAtom) -> Result<JsonAtom, JsonCoerceError> {
        if self.s[self.i..].starts_with(word) {
            self.i += word.len();
            Ok(value)
        } else {
            Err(JsonCoerceError::Parse(format!("`{word}` を期待しました")))
        }
    }

    fn parse_number(&mut self) -> Result<JsonAtom, JsonCoerceError> {
        let start = self.i;
        if self.peek() == Some('-') {
            self.bump();
        }
        if !matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
            return Err(JsonCoerceError::Parse("数値の整数部が不正です".into()));
        }
        if self.peek() == Some('0') {
            self.bump();
        } else {
            while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                self.bump();
            }
        }
        if self.peek() == Some('.') {
            self.bump();
            if !matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                return Err(JsonCoerceError::Parse("数値の小数部が不正です".to_string()));
            }
            while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                self.bump();
            }
        }
        let slice = &self.s[start..self.i];
        Ok(JsonAtom::NumberText(slice.to_string()))
    }

    fn parse_string(&mut self) -> Result<String, JsonCoerceError> {
        self.skip_ws();
        if self.bump() != Some('"') {
            return Err(JsonCoerceError::Parse(
                "文字列は `\"` で始まります".to_string(),
            ));
        }
        let mut out = String::new();
        loop {
            let c = self
                .bump()
                .ok_or_else(|| JsonCoerceError::Parse("文字列が閉じられていません".to_string()))?;
            if c == '"' {
                return Ok(out);
            }
            if c == '\\' {
                let esc = self
                    .bump()
                    .ok_or_else(|| JsonCoerceError::Parse("エスケープが不完全です".to_string()))?;
                match esc {
                    '"' => out.push('"'),
                    '\\' => out.push('\\'),
                    '/' => out.push('/'),
                    'b' => out.push('\u{0008}'),
                    'f' => out.push('\u{000C}'),
                    'n' => out.push('\n'),
                    'r' => out.push('\r'),
                    't' => out.push('\t'),
                    'u' => {
                        let mut hex = String::with_capacity(4);
                        for _ in 0..4 {
                            let h = self.bump().ok_or_else(|| {
                                JsonCoerceError::Parse(
                                    "\\u の後に 4 桁の 16 進数が必要です".to_string(),
                                )
                            })?;
                            hex.push(h);
                        }
                        if hex.chars().any(|h| !h.is_ascii_hexdigit()) {
                            return Err(JsonCoerceError::Parse(
                                "\\u の後に 4 桁の 16 進数が必要です".to_string(),
                            ));
                        }
                        let code = u32::from_str_radix(&hex, 16).map_err(|_| {
                            JsonCoerceError::Parse("Unicode エスケープが不正です".to_string())
                        })?;
                        let ch = char::from_u32(code).ok_or_else(|| {
                            JsonCoerceError::Parse("Unicode エスケープが不正です".to_string())
                        })?;
                        out.push(ch);
                    }
                    _ => {
                        return Err(JsonCoerceError::Parse(format!(
                            "未対応のエスケープ `\\{esc}` です"
                        )));
                    }
                }
            } else if c.is_control() {
                return Err(JsonCoerceError::Parse(
                    "文字列に制御文字を含められません".to_string(),
                ));
            } else {
                out.push(c);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::StructField;

    fn row_map() -> HashMap<String, StructDecl> {
        HashMap::from([("Row".to_string(), row_decl())])
    }

    fn row_decl() -> StructDecl {
        StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Row".to_string(),
            type_params: vec![],
            fields: vec![
                StructField {
                    name: "id".to_string(),
                    nullable: false,
                    type_name: "int".to_string(),
                    type_args: vec![],
                },
                StructField {
                    name: "note".to_string(),
                    nullable: true,
                    type_name: "string".to_string(),
                    type_args: vec![],
                },
            ],
        }
    }

    #[test]
    fn decimal_text_and_number_preserve_precision() {
        let obj = parse_json_object(
            r#"{"a":123456789012345678901234567890.123456789,"b":"-000.000","bad":"0.1.2"}"#,
        )
        .unwrap();
        let read = |key: &str| coerce_field(key, "decimal", false, &obj[key], &row_map());
        assert_eq!(
            read("a"),
            Ok(CoercedField::Decimal(
                "123456789012345678901234567890.123456789".into()
            ))
        );
        assert_eq!(read("b"), Ok(CoercedField::Decimal("0".into())));
        assert!(read("bad").is_err());
    }

    #[test]
    fn nullable_string_empty_is_null() {
        assert!(
            coerce_nullable_field(
                "n",
                "string",
                true,
                &JsonAtom::String(String::new()),
                &row_map()
            )
            .unwrap()
            .is_none()
        );
    }

    #[test]
    fn nullable_int_rejects_empty_string() {
        assert!(
            coerce_nullable_field(
                "n",
                "int",
                true,
                &JsonAtom::String(String::new()),
                &row_map()
            )
            .is_err()
        );
    }

    #[test]
    fn required_string_rejects_missing() {
        assert!(
            coerce_nullable_field("n", "string", false, &JsonAtom::Missing, &row_map()).is_err()
        );
    }

    #[test]
    fn object_missing_nullable_field_is_null() {
        let fields = parse_json_body_for_struct(&row_decl(), r#"{ "id": 1 }"#, &row_map()).unwrap();
        assert_eq!(fields[0].1, CoercedField::Int(1));
        assert_eq!(fields[1].1, CoercedField::Null);
    }

    #[test]
    fn object_empty_string_note_is_null() {
        let fields =
            parse_json_body_for_struct(&row_decl(), r#"{ "id": 2, "note": "" }"#, &row_map())
                .unwrap();
        assert_eq!(fields[1].1, CoercedField::Null);
    }

    #[test]
    fn object_unknown_key_errors() {
        let err = parse_json_body_for_struct(&row_decl(), r#"{ "id": 1, "extra": 9 }"#, &row_map())
            .unwrap_err();
        assert_eq!(err, JsonCoerceError::UnknownProperty("extra".to_string()));
    }

    #[test]
    fn object_int_question_rejects_empty_string() {
        let err =
            parse_json_body_for_struct(&row_decl(), r#"{ "id": "", "note": null }"#, &row_map())
                .unwrap_err();
        assert!(matches!(err, JsonCoerceError::Field(_)));
    }

    #[test]
    fn list_empty_is_not_null() {
        let decl = StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Tags".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "items".to_string(),
                nullable: true,
                type_name: LIST_BUILTIN.to_string(),
                type_args: vec![PRIMITIVE_STRING.to_string()],
            }],
        };
        let m = HashMap::from([("Tags".to_string(), decl.clone())]);
        let ok = parse_json_body_for_struct(&decl, r#"{ "items": [] }"#, &m).unwrap();
        assert_eq!(ok[0].1, CoercedField::List(vec![]));
        let null_case = parse_json_body_for_struct(&decl, r#"{}"#, &m).unwrap();
        assert_eq!(null_case[0].1, CoercedField::Null);
    }

    #[test]
    fn map_empty_is_not_null() {
        let decl = StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Meta".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "props".to_string(),
                nullable: true,
                type_name: MAP_BUILTIN.to_string(),
                type_args: vec![PRIMITIVE_STRING.to_string(), PRIMITIVE_STRING.to_string()],
            }],
        };
        let m = HashMap::from([("Meta".to_string(), decl.clone())]);
        let ok = parse_json_body_for_struct(&decl, r#"{ "props": {} }"#, &m).unwrap();
        assert_eq!(ok[0].1, CoercedField::Map(vec![]));
        let null_case = parse_json_body_for_struct(&decl, r#"{}"#, &m).unwrap();
        assert_eq!(null_case[0].1, CoercedField::Null);
    }

    #[test]
    fn list_string_elements_coerce() {
        let decl = StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Tags".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "items".to_string(),
                nullable: false,
                type_name: LIST_BUILTIN.to_string(),
                type_args: vec![PRIMITIVE_STRING.to_string()],
            }],
        };
        let m = HashMap::from([("Tags".to_string(), decl.clone())]);
        let ok = parse_json_body_for_struct(&decl, r#"{ "items": ["a", "b"] }"#, &m).unwrap();
        assert_eq!(
            ok[0].1,
            CoercedField::List(vec![
                CoercedField::String("a".to_string()),
                CoercedField::String("b".to_string()),
            ])
        );
    }

    #[test]
    fn list_int_elements_coerce() {
        let decl = StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Nums".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "vals".to_string(),
                nullable: false,
                type_name: LIST_BUILTIN.to_string(),
                type_args: vec![PRIMITIVE_INT.to_string()],
            }],
        };
        let m = HashMap::from([("Nums".to_string(), decl.clone())]);
        let ok = parse_json_body_for_struct(&decl, r#"{ "vals": [1, 2] }"#, &m).unwrap();
        assert_eq!(
            ok[0].1,
            CoercedField::List(vec![CoercedField::Int(1), CoercedField::Int(2)])
        );
    }

    #[test]
    fn map_int_values_coerce() {
        let decl = StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Meta".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "counts".to_string(),
                nullable: false,
                type_name: MAP_BUILTIN.to_string(),
                type_args: vec![PRIMITIVE_STRING.to_string(), PRIMITIVE_INT.to_string()],
            }],
        };
        let m = HashMap::from([("Meta".to_string(), decl.clone())]);
        let ok = parse_json_body_for_struct(&decl, r#"{ "counts": { "a": 3 } }"#, &m).unwrap();
        assert_eq!(
            ok[0].1,
            CoercedField::Map(vec![("a".to_string(), CoercedField::Int(3))])
        );
    }

    #[test]
    fn map_string_values_coerce() {
        let decl = StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Meta".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "props".to_string(),
                nullable: false,
                type_name: MAP_BUILTIN.to_string(),
                type_args: vec![PRIMITIVE_STRING.to_string(), PRIMITIVE_STRING.to_string()],
            }],
        };
        let m = HashMap::from([("Meta".to_string(), decl.clone())]);
        let ok = parse_json_body_for_struct(&decl, r#"{ "props": { "k": "v" } }"#, &m).unwrap();
        assert_eq!(
            ok[0].1,
            CoercedField::Map(vec![(
                "k".to_string(),
                CoercedField::String("v".to_string())
            )])
        );
    }
}
