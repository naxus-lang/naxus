//! naxus AST（TypeScript 風・1 ファイル 1 トップレベル型）。

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone, Copy, Default)]
pub struct SourceSpan {
    pub line: u32,
    pub column: u32,
}

impl From<crate::lexer::Span> for SourceSpan {
    fn from(s: crate::lexer::Span) -> Self {
        Self {
            line: s.line as u32,
            column: s.col as u32,
        }
    }
}

#[derive(Debug, Clone)]
pub struct ModuleExport {
    pub name: String,
    pub init: Expr,
    pub source: std::path::PathBuf,
}

#[derive(Debug, Clone)]
pub struct Program {
    pub resources: std::collections::BTreeMap<String, Decorator>,
    pub items: Vec<TopLevel>,
    /// Import edges before transitive closure, in source / directory order.
    pub direct_imports: std::collections::HashMap<String, Vec<String>>,
    /// namespace の定数（load が収集）。
    pub module_exports: Vec<ModuleExport>,
    /// import されたモジュール export 名（`Tables.users` など）。
    pub imported_module_bindings: std::collections::HashSet<String>,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct SourceFile {
    pub imports: Vec<ImportDecl>,
    pub constants: Vec<(String, Expr)>,
    pub decl: FileDecl,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub enum FileDecl {
    Class(ClassDecl),
    Struct(StructDecl),
    Enum(StructDecl),
    Extern {
        resources: Vec<(String, Decorator)>,
        functions: Vec<FunctionAst>,
        /// Only the self-hosted Native compiler implements transfer of ownership.
        /// Keep these declarations separate from the ordinary C ABI.
        #[cfg_attr(feature = "serialization", serde(default))]
        transfers: Vec<(FunctionAst, Decorator)>,
    },
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct ImportDecl {
    /// Empty only for `import * from` (expanded by the loader).
    pub names: Vec<String>,
    pub path: String,
}

#[derive(Debug, Clone)]
pub enum TopLevel {
    Function(FunctionAst),
    Class(ClassDecl),
    Struct(StructDecl),
    Enum(StructDecl),
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct EnumVariant {
    pub name: String,
    pub span: SourceSpan,
    /// Normalized to a concrete nominal or primitive type by the loader.
    pub payload: Option<String>,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct MatchArm {
    pub variant: String,
    pub span: SourceSpan,
    pub binding: Option<String>,
    pub body: Block,
}

/// Named data declarations share the same import and type registry.
#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct StructDecl {
    pub is_view: bool,
    pub variants: Vec<EnumVariant>,
    /// Concrete type arguments, independent of the LLVM layout name.
    pub application: Option<TypeRef>,
    pub decorators: Vec<Decorator>,
    pub name: String,
    /// `struct Box<T>` の `T` など。
    pub type_params: Vec<String>,
    pub fields: Vec<StructField>,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct StructField {
    /// 展開時は `...Row`。展開元の取得には `spread_source()` を使う。
    pub name: String,
    /// `field?: T` — JSON / 式上の null を許す（型 `T` はプリミティブ）。
    pub nullable: bool,
    pub type_name: String,
    /// `List<string>` / `Map<string, int>` など（プリミティブ・単一 ident のときは空）。
    pub type_args: Vec<String>,
}

impl StructDecl {
    pub fn is_enum(&self) -> bool {
        !self.variants.is_empty()
    }
    pub fn tag_only(&self) -> bool {
        self.is_enum() && self.variants.iter().all(|v| v.payload.is_none())
    }
}
impl StructField {
    pub fn spread_source(&self) -> Option<&str> {
        self.name.strip_prefix("...")
    }
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct Decorator {
    pub span: Option<SourceSpan>,
    pub name: String,
    pub args: Vec<Expr>,
    /// `@Foo(...)` と書かれた場合 true（`@decorator()` 判定用）。
    pub paren: bool,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct ClassField {
    pub name: String,
    pub type_name: String,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeclKind {
    Class,
    Object,
    Namespace,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct ClassDecl {
    pub source: Option<std::path::PathBuf>,
    pub kind: DeclKind,
    pub name: String,
    /// 宣言全体で使える型パラメータ。
    pub type_params: Vec<String>,
    pub decorators: Vec<Decorator>,
    /// `private handle: native;`（DI 外のインスタンスフィールド）。
    pub instance_fields: Vec<ClassField>,
    pub ctor_params: Vec<CtorParam>,
    pub methods: Vec<MethodDecl>,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct CtorParam {
    pub span: Option<SourceSpan>,
    pub name: String,
    pub type_name: String,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct MethodDecl {
    pub is_async: bool,
    pub flow: bool,
    pub span: Option<SourceSpan>,
    pub name: String,
    pub type_params: Vec<String>,
    pub decorators: Vec<Decorator>,
    pub params: Vec<MethodParam>,
    /// 省略時は本体の `return` から推論する。
    pub return_type_name: Option<String>,
    pub body: Block,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct MethodParam {
    pub name: String,
    /// 省略時パーサが `double` を入れる。
    pub type_name: String,
    /// `...name: T` の残余仮引数（メソッド末尾 1 個のみ）。
    pub is_variadic: bool,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct FunctionAst {
    pub name: String,
    pub params: Vec<MethodParam>,
    /// `extern` の戻り型（例: `double` / `string` / `native`）。
    pub return_type_name: String,
    pub body: Option<Block>,
    pub is_extern: bool,
    pub c_abi: bool,
    pub borrowed_from: Option<String>,
    pub counted_by: Option<(String, String)>,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct Block {
    pub spans: Vec<SourceSpan>,
    pub stmts: Vec<Stmt>,
}

/// `List<UserRow>` など let 注釈用。
#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TypeRef {
    pub name: String,
    pub type_args: Vec<String>,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub enum Stmt {
    Match {
        subject: Expr,
        arms: Vec<MatchArm>,
    },
    Let {
        name: String,
        type_ann: Option<TypeRef>,
        init: Option<Expr>,
    },
    Return(Expr),
    Throw(Expr),
    Expr(Expr),
    SetField {
        field: String,
        value: Expr,
    },
    WithScope {
        field: String,
        scope: String,
        binding: String,
        body: Block,
    },
    If {
        cond: Expr,
        then_branch: Block,
        else_branch: Option<Block>,
    },
    For {
        init: Option<Box<Stmt>>,
        cond: Option<Expr>,
        step: Option<Expr>,
        body: Block,
    },
    Block(Block),
}

/// `...source.mapFields((key, value, index) => body)` によるフィールド展開。
#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub struct FieldMap {
    pub source: String,
    pub bindings: [String; 3],
    pub body: Expr,
}

#[cfg_attr(
    feature = "serialization",
    derive(serde::Serialize, serde::Deserialize)
)]
#[derive(Debug, Clone)]
pub enum Expr {
    /// Lexical arrow. Arguments without annotations use contextual inference.
    Arrow {
        params: Vec<MethodParam>,
        is_async: bool,
        body: Box<Block>,
    },
    /// Qualified constructor after import and lexical name resolution.
    Variant {
        name: String,
        variant: String,
        args: Option<Vec<Expr>>,
        span: SourceSpan,
    },
    Binary {
        op: String,
        left: Box<Expr>,
        right: Box<Expr>,
    },
    Ternary {
        cond: Box<Expr>,
        then_expr: Box<Expr>,
        else_expr: Box<Expr>,
    },
    Call {
        callee: String,
        args: Vec<Expr>,
    },
    MethodCall {
        receiver: Box<Expr>,
        method: String,
        /// `Json.decode<User>(...)` など。
        type_args: Vec<String>,
        args: Vec<Expr>,
        span: Option<SourceSpan>,
    },
    Field {
        object: Box<Expr>,
        field: String,
    },
    /// `list[i]` または `map[key]`。読み取りは所有するコピー。
    Index {
        object: Box<Expr>,
        index: Box<Expr>,
    },
    /// `list[i] = value` / `map[key] = value`。値はコピーして格納する。
    IndexAssign {
        object: Box<Expr>,
        index: Box<Expr>,
        value: Box<Expr>,
    },
    Assign {
        name: String,
        value: Box<Expr>,
    },
    This,
    Number(f64),
    Int(i64),
    Bool(bool),
    /// リテラル `null`（nullable フィールド・式用）。
    Null,
    String(String),
    Variable {
        name: String,
        span: Option<SourceSpan>,
    },
    StructLit {
        type_name: String,
        fields: Vec<(String, Expr)>,
    },
    /// `new Map<string, Point> { ("k", { x: 1.0, y: 2.0 }) }` / `new Point { x: 1.0, y: 2.0 }` など。
    New {
        /// Only direct lexical bindings can select a region.
        region: Option<(String, u64)>,
        type_name: String,
        type_args: Vec<String>,
        /// Map 初期化子 `(key, value)` の列（struct の `new` では空）。
        entries: Vec<(Expr, Expr)>,
        /// struct の `new` 用フィールド（Map では空）。
        struct_fields: Vec<(String, Expr)>,
        field_map: Option<Box<FieldMap>>,
        span: Option<SourceSpan>,
    },
    /// 型注釈省略の struct リテラル（`{ x: 1.0, y: 2.0 }`）。
    AnonStructLit {
        fields: Vec<(String, Expr)>,
    },
    /// `[ a, b, … ]`（DB `select([…])` など）。
    ArrayLit {
        elements: Vec<Expr>,
    },
}

/// The named base of a field or index chain, independent of its inferred type.
pub(crate) fn root_name(mut expr: &Expr) -> Option<&str> {
    while let Expr::Field { object, .. } | Expr::Index { object, .. } = expr {
        expr = object;
    }
    match expr {
        Expr::Variable { name, .. } => Some(name),
        _ => None,
    }
}
