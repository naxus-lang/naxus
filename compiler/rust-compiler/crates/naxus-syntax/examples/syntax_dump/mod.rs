//! Project the parsed Rust AST into ordered events. Never infer missing AST
//! data from source text: that would hide a dropped import or subtree.
mod body;
use naxus_syntax::ast::{DeclKind, Decorator, FileDecl, SourceFile};
type Supported = Result<(), &'static str>;

fn ty(name: &str, args: &[String]) -> String {
    if args.is_empty() {
        name.into()
    } else {
        format!("{name}<{}>", args.join(", "))
    }
}

fn hex(text: &str) -> String {
    text.bytes().map(|b| format!("{b:02x}")).collect()
}

pub fn file(file: &SourceFile) -> Supported {
    if !file.constants.is_empty() {
        return Err("constants");
    }
    for import in &file.imports {
        for name in &import.names {
            println!("name {name}");
        }
        println!("import {} {}", import.names.len(), hex(&import.path));
    }
    match &file.decl {
        FileDecl::Struct(s) | FileDecl::Enum(s) => {
            if s.is_view || !s.decorators.is_empty() || !s.type_params.is_empty() {
                return Err("specialized struct");
            }
            if s.is_enum() {
                println!("enum {}", s.name);
                for v in &s.variants {
                    println!("variant {} {}", v.name, v.payload.as_deref().unwrap_or("-"));
                }
            } else {
                println!("struct {}", s.name);
                for f in &s.fields {
                    if f.nullable || f.spread_source().is_some() {
                        return Err("specialized field");
                    }
                    println!("property {} {}", f.name, ty(&f.type_name, &f.type_args));
                }
            }
        }
        FileDecl::Class(c) => {
            if !c.type_params.is_empty() {
                return Err("class type parameters");
            }
            decorators(&c.decorators)?;
            let kind = match c.kind {
                DeclKind::Class => "class",
                DeclKind::Object => "object",
                DeclKind::Namespace => return Err("namespace"),
            };
            println!("{kind} {}", c.name);
            for f in &c.instance_fields {
                println!("property {} {}", f.name, f.type_name);
            }
            for p in &c.ctor_params {
                println!("ctor {} {}", p.name, p.type_name);
            }
            for m in &c.methods {
                if m.is_async || !m.type_params.is_empty() {
                    return Err("async or generic method");
                }
                decorators(&m.decorators)?;
                println!("method {}", m.name);
                for p in &m.params {
                    if p.is_variadic {
                        return Err("variadic parameter");
                    }
                    println!("param {} {}", p.name, p.type_name);
                }
                println!("result {}", m.return_type_name.as_deref().unwrap_or("-"));
                body::block(&m.body)?;
                println!("end");
            }
        }
        FileDecl::Extern {
            resources,
            functions,
            transfers,
        } => {
            if !transfers.is_empty() {
                return Err("native transfer");
            }
            for (name, attr) in resources {
                decorators(std::slice::from_ref(attr))?;
                println!("extern type {name}");
            }
            for f in functions {
                if f.c_abi || f.params.iter().any(|p| p.is_variadic) {
                    return Err("C ABI or variadic extern");
                }
                println!("extern function {}", f.name);
                for p in &f.params {
                    println!("param {} {}", p.name, p.type_name);
                }
                println!("result {}", f.return_type_name);
            }
        }
    }
    Ok(())
}

fn decorators(attrs: &[Decorator]) -> Supported {
    for d in attrs {
        for arg in &d.args {
            body::expr(arg)?;
        }
        println!("decorator {} {} {}", d.name, d.paren as u8, d.args.len());
    }
    Ok(())
}
