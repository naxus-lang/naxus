//! C calls are classified once for the whole signature (including register
//! pressure on SysV). Declarations and calls consume the same plan.
use super::{
    Expr, FunctionAst, FunctionEmitter, Numeric, ResolvedDi, ValType as V, extern_param_types,
    extern_return_type, llvm_val_type,
};

#[derive(Debug)]
enum Mode {
    Scalar(String),
    // One or two registers, at consecutive eight-byte offsets.
    Registers(Vec<String>),
    Indirect(String),
}
impl Mode {
    fn types(&self) -> Vec<String> {
        match self {
            Self::Scalar(t) | Self::Indirect(t) => vec![t.clone()],
            Self::Registers(parts) => parts.clone(),
        }
    }
    fn output(&self) -> String {
        match self {
            Self::Indirect(_) => "void".into(),
            Self::Registers(v) if v.len() > 1 => format!("{{ {} }}", v.join(", ")),
            _ => self.types()[0].clone(),
        }
    }
}
pub(super) struct Signature {
    ret: V,
    result: Mode,
    params: Vec<(V, Mode)>,
}
impl Signature {
    pub(super) fn declare(&self, f: &FunctionAst) -> String {
        let mut args = vec![];
        if let Mode::Indirect(t) = &self.result {
            args.push(t.clone())
        }
        for (_, mode) in &self.params {
            args.extend(mode.types())
        }
        format!(
            "declare {} @{}({})",
            self.result.output(),
            f.name,
            args.join(", ")
        )
    }
}

/// Native LP64 C ABI only. Register classification needs field declarations
/// and physical offsets, independent of providers and call resolution.
#[derive(Clone, Copy)]
struct NativeLayouts<'a> {
    structs: &'a std::collections::HashMap<String, naxus_syntax::ast::StructDecl>,
    layouts: &'a naxus_syntax::layout::Layouts,
}

impl<'a> From<&'a ResolvedDi> for NativeLayouts<'a> {
    fn from(di: &'a ResolvedDi) -> Self {
        Self {
            structs: &di.structs,
            layouts: &di.layouts,
        }
    }
}

fn flatten(di: NativeLayouts<'_>, name: &str, base: u64, out: &mut Vec<(u64, Numeric)>) {
    for (f, layout) in di.structs[name].fields.iter().zip(&di.layouts[name].fields) {
        let offset = base + layout.offset;
        if let Some(n) = Numeric::named(&f.type_name) {
            out.push((offset, n))
        } else if f.type_name == "Array" {
            let n = Numeric::named(&f.type_args[0]).unwrap();
            for i in 0..f.type_args[1].parse::<u64>().unwrap() {
                out.push((offset + i * u64::from(n.bits() / 8), n))
            }
        } else {
            flatten(di, &f.type_name, offset, out)
        }
    }
}

struct Abi {
    arm: bool,
    gp: usize,
    fp: usize,
}
impl Abi {
    fn classify(&mut self, di: NativeLayouts<'_>, ty: &V, result: bool) -> Mode {
        let V::Struct(name) = ty else {
            if !result {
                if ty.numeric().is_some_and(|n| n.float()) {
                    self.fp += 1
                } else {
                    self.gp += 1
                }
            }
            return Mode::Scalar(
                match ty {
                    V::Number(Numeric::U8) => {
                        if result {
                            "zeroext i8"
                        } else {
                            "i8 zeroext"
                        }
                    }
                    V::Nullable(_) => "ptr",
                    _ => llvm_val_type(ty),
                }
                .into(),
            );
        };
        let layout = &di.layouts[name];
        let (size, align) = (layout.size, layout.align);
        let mut fields = vec![];
        // No homogeneous floating-point aggregate exceeds four doubles.
        if size <= 32 {
            flatten(di, name, 0, &mut fields)
        }
        if self.arm
            && let Some((_, n)) = fields.first()
            && n.float()
            && fields.len() <= 4
            && fields.iter().all(|(_, t)| t == n)
            && size == fields.len() as u64 * u64::from(n.bits() / 8)
        {
            let elem = super::numeric::llvm(*n);
            return Mode::Registers(vec![if result {
                format!("%{name}")
            } else {
                format!("[{} x {elem}]", fields.len())
            }]);
        }
        if self.arm && size <= 16 {
            let t = if result && size <= 8 {
                format!("i{}", size * 8)
            } else if size <= 8 {
                "i64".into()
            } else if align == 16 {
                "i128".into()
            } else {
                "[2 x i64]".into()
            };
            return Mode::Registers(vec![t]);
        }
        if !self.arm && size <= 16 {
            let mut parts = vec![];
            let (mut gp, mut fp) = (0, 0);
            for start in (0..size).step_by(8) {
                let chunk: Vec<_> = fields
                    .iter()
                    .filter(|(at, _)| (*at / 8) == start / 8)
                    .collect();
                if chunk.is_empty() {
                    continue;
                }
                if chunk.iter().any(|(_, n)| !n.float()) {
                    gp += 1;
                    let width = if chunk.len() == 1 && chunk[0].0 == start {
                        chunk[0].1.bits() as u64
                    } else {
                        (size - start).min(8) * 8
                    };
                    parts.push(format!("i{width}"))
                } else {
                    fp += 1;
                    parts.push(
                        if chunk.len() == 2 {
                            "<2 x float>"
                        } else {
                            super::numeric::llvm(chunk[0].1)
                        }
                        .into(),
                    )
                }
            }
            if result
                || parts.len() == 1
                || ((gp == 0 || self.gp + gp <= 6) && (fp == 0 || self.fp + fp <= 8))
            {
                if !result {
                    self.gp += gp;
                    self.fp += fp
                }
                return Mode::Registers(parts);
            }
        }
        Mode::Indirect(if result {
            self.gp += 1;
            format!("ptr sret(%{name}) align {align}")
        } else if self.arm {
            "ptr".into()
        } else {
            format!("ptr byval(%{name}) align {}", align.max(8))
        })
    }
}
pub(super) fn signature(di: &ResolvedDi, f: &FunctionAst) -> Result<Signature, String> {
    let ret = extern_return_type(di, f).map_err(|e| e.to_string())?;
    let types = extern_param_types(di, f).map_err(|e| e.to_string())?;
    let mut abi = Abi {
        arm: cfg!(target_arch = "aarch64"),
        gp: 0,
        fp: 0,
    };
    let result = abi.classify(di.into(), &ret, true);
    let params = f
        .params
        .iter()
        .map(|p| {
            let ty = types[&p.name].clone();
            let mode = abi.classify(di.into(), &ty, false);
            (ty, mode)
        })
        .collect();
    Ok(Signature {
        ret,
        result,
        params,
    })
}

impl FunctionEmitter<'_> {
    fn c_inst(&mut self, s: String) -> String {
        let v = self.fresh_tmp();
        self.emit_line(format!("  {v} = {s}"));
        v
    }
    fn c_buffer(&mut self, name: &str) -> String {
        let ptr = self.fresh_tmp();
        let l = &self.di.unwrap().layouts[name];
        // Coercion can round up to a register pair. Never load past the source.
        let size = l.size.next_multiple_of(8);
        self.body.alloca(format!(
            "  {ptr} = alloca [{size} x i8], align {}",
            l.align.max(16)
        ));
        ptr
    }
    fn c_string(&mut self, v: &str) -> Result<String, String> {
        let p = self.c_inst(format!("call ptr @naxus_c_str(ptr {v})"));
        let ok = self.c_inst(format!("icmp ne ptr {p}, null"));
        self.branch_failure(ok, super::entry::INVALID_C_STRING)?;
        Ok(p)
    }
    pub(super) fn c_copy(&mut self, args: &[Expr]) -> Result<(String, V), String> {
        let (p, _) = self.emit_expr(&args[0])?;
        let len = if let Some(n) = args.get(1) {
            let (len, _) = self.emit_expr(n)?;
            let ok = self.c_inst(format!("icmp sge i64 {len}, 0"));
            self.branch_failure(ok, 8)?;
            len
        } else {
            self.c_inst(format!("call i64 @strlen(ptr {p})"))
        };
        let valid = self.c_inst(format!("call i32 @naxus_valid_utf8(ptr {p}, i64 {len})"));
        let ok = self.c_inst(format!("icmp ne i32 {valid}, 0"));
        self.branch_failure(ok, super::entry::INVALID_C_STRING)?;
        let s = self.c_inst(format!("call ptr @naxus_c_copy(ptr {p}, i64 {len})"));
        self.require_allocation(&s)?;
        Ok((s, V::String))
    }
    fn c_arg(&mut self, e: &Expr, t: &V) -> Result<String, String> {
        if matches!(e, Expr::Null) {
            return Ok("null".into());
        }
        let t = if let V::Nullable(inner) = t {
            inner.as_ref()
        } else {
            t
        };
        if t == &V::CStrArray {
            let Expr::Call { args, .. } = e else {
                return Err("cStrings が必要です".into());
            };
            let array = self.fresh_tmp();
            self.body.alloca(format!(
                "  {array} = alloca [{} x ptr], align 8",
                args.len()
            ));
            for (i, arg) in args.iter().enumerate() {
                let v = self.c_arg(arg, &V::CStr)?;
                let slot = self.c_inst(format!("getelementptr ptr, ptr {array}, i64 {i}"));
                self.emit_line(format!("  store ptr {v}, ptr {slot}"))
            }
            return Ok(array);
        }
        let (v, got) = self.emit_expr(e)?;
        match (t, &got) {
            (V::NativeHandle(_), V::Nullable(_)) => {
                let ok = self.c_inst(format!("icmp ne ptr {v}, null"));
                self.branch_failure(ok, 7)?;
                Ok(v)
            }
            (V::CStr, V::String) => {
                // A borrowed runtime view need not have a trailing zero. Only
                // literals, owned locals and owned temporaries guarantee it.
                if matches!(e, Expr::String(_))
                    || matches!(e,Expr::Variable{name,..} if self.local_allocas.contains_key(name))
                    || self.owns_temp(&v)
                {
                    self.c_string(&v)
                } else {
                    let copy = self.c_inst(format!("call ptr @naxus_string_dup(ptr {v})"));
                    self.require_allocation(&copy)?;
                    self.own_temp(&copy, &V::String);
                    self.c_string(&copy)
                }
            }
            (V::CBytes, V::String) => Ok(self.c_inst(format!("load ptr, ptr {v}"))),
            (V::CBytes, V::Slice(_)) => Ok(self.sequence_parts(&v, &got).0),
            _ => Ok(v),
        }
    }
    pub(super) fn c_call(&mut self, f: &FunctionAst, args: &[Expr]) -> Result<(String, V), String> {
        let di = self.di.unwrap();
        let sig = signature(di, f)?;
        let mut values = vec![];
        let dst = if let V::Struct(n) = &sig.ret {
            let p = self.c_buffer(n);
            if let Mode::Indirect(attr) = &sig.result {
                values.push(format!("{attr} {p}"))
            }
            Some(p)
        } else {
            None
        };
        let mut count_check = None;
        for (i, (e, (ty, mode))) in args.iter().zip(&sig.params).enumerate() {
            let v = self.c_arg(e, ty)?;
            if let Some((array, count)) = &f.counted_by
                && f.params[i].name == *count
            {
                let idx = f.params.iter().position(|p| p.name == *array).unwrap();
                let n = if let Expr::Call { args, .. } = &args[idx] {
                    args.len()
                } else {
                    0
                };
                count_check = Some(format!("icmp eq {} {v}, {n}", llvm_val_type(ty)));
            }
            if let V::Struct(n) = ty {
                let copy = self.c_buffer(n);
                let size = di.layouts[n].size;
                if size % 8 != 0 {
                    self.emit_line(format!(
                        "  call void @llvm.memset.p0.i64(ptr {copy}, i8 0, i64 {}, i1 false)",
                        size.next_multiple_of(8)
                    ))
                }
                self.emit_line(format!(
                    "  call void @llvm.memcpy.p0.p0.i64(ptr {copy}, ptr {v}, i64 {size}, i1 false)"
                ));
                if let Mode::Indirect(attr) = mode {
                    values.push(format!("{attr} {copy}"))
                } else {
                    for (i, t) in mode.types().iter().enumerate() {
                        let addr = if i == 0 {
                            copy.clone()
                        } else {
                            self.c_inst(format!("getelementptr i8, ptr {copy}, i64 8"))
                        };
                        let reg = self.c_inst(format!("load {t}, ptr {addr}, align 1"));
                        values.push(format!("{t} {reg}"))
                    }
                }
            } else {
                values.push(format!("{} {v}", mode.types()[0]))
            }
        }
        if let Some(test) = count_check {
            let ok = self.c_inst(test);
            self.branch_failure(ok, 8)?;
        }
        let output = sig.result.output();
        let call = format!("call {output} @{}({})", f.name, values.join(", "));
        let value = if output == "void" {
            self.emit_line(format!("  {call}"));
            "0".into()
        } else {
            self.c_inst(call)
        };
        if let Some(p) = dst {
            if output != "void" {
                self.emit_line(format!("  store {output} {value}, ptr {p}, align 1"))
            }
            return Ok((p, sig.ret));
        }
        if matches!(sig.ret, V::NativeHandle(_) | V::CStr | V::CBytes) {
            let ok = self.c_inst(format!("icmp ne ptr {value}, null"));
            self.branch_failure(ok, 7)?;
            if matches!(sig.ret, V::NativeHandle(_)) {
                self.own_temp(&value, &sig.ret)
            }
        }
        if let V::Nullable(inner) = &sig.ret
            && matches!(**inner, V::NativeHandle(_))
        {
            self.own_temp(&value, inner)
        }
        Ok((value, sig.ret))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use naxus_syntax::{ast::FileDecl, check, load_program, parse_source_file, resolve};
    #[test]
    fn sysv_register_pressure_and_darwin_hfa() {
        let p = load_program(&crate::workspace().join("examples/ffi/main.nx")).unwrap();
        let mut di = resolve(&p).unwrap();
        for source in [
            "struct Mix { x: double; y:i32; }",
            "struct Trio {x:f32; y:f32; z:f32;}",
            "struct Big {x:int; y:int; z:int;}",
        ] {
            let FileDecl::Struct(s) = parse_source_file(source).unwrap().decl else {
                panic!()
            };
            di.structs.insert(s.name.clone(), s);
        }
        check(&mut di).unwrap();
        let mut sysv = Abi {
            arm: false,
            gp: 0,
            fp: 0,
        };
        let mix = V::Struct("Mix".into());
        let trio = V::Struct("Trio".into());
        let big = V::Struct("Big".into());
        assert_eq!(
            sysv.classify((&di).into(), &mix, true).output(),
            "{ double, i32 }"
        );
        assert_eq!(
            sysv.classify((&di).into(), &trio, false).types(),
            ["<2 x float>", "float"]
        );
        sysv.gp = 6;
        assert_eq!(
            sysv.classify((&di).into(), &mix, false).types(),
            ["ptr byval(%Mix) align 8"]
        );
        assert_eq!(
            sysv.classify((&di).into(), &V::Struct("Pair".into()), false)
                .types(),
            ["i64"]
        );
        assert_eq!(
            sysv.classify((&di).into(), &big, true).types(),
            ["ptr sret(%Big) align 8"]
        );
        let mut apple = Abi {
            arm: true,
            gp: 0,
            fp: 0,
        };
        assert_eq!(
            apple.classify((&di).into(), &trio, false).types(),
            ["[3 x float]"]
        );
        assert_eq!(
            apple.classify((&di).into(), &mix, true).output(),
            "[2 x i64]"
        );
        assert_eq!(apple.classify((&di).into(), &big, false).types(), ["ptr"]);
    }
}
