mod support;
use naxus_syntax::{load_program, resolve};
use support::{TempNx, assert_check_err, assert_check_ok};

fn fixture() -> TempNx {
    let fx = TempNx::new("c-abi");
    fx.write(
        "native-resource.nx",
        include_str!("../../../../packages/@naxus/io/native-resource.nx"),
    );
    fx.write(
        "probe-ffi.nx",
        r#"import { NativeResource } from './native-resource.nx';
@NativeResource("release")
extern type Resource;
extern "C" function acquire():NativeHandle<Resource>?;
extern "C" function release(r:NativeHandle<Resource>):void;
extern "C" function size(r:NativeHandle<Resource>):CInt;
@BorrowedFrom("r")
extern "C" function text(r:NativeHandle<Resource>):CStr;
extern "C" function read(s:CStr):CInt;
extern "C" function run_two(a:MutRef<int>,b:MutRef<int>):void;
extern "C" function array(a:CStrArray):void;
extern "C" function consume(a:CInt):void;
"#,
    );
    fx
}
fn run(fx: &TempNx, body: &str) {
    fx.write("main.nx",&format!("import {{ acquire, size, text, read, release, run_two, array, consume }} from './probe-ffi.nx'; class App {{ run() {{ {body} return 0.0; }} }}"));
}
#[test]
fn c_lifetime_ends_at_last_use() {
    let fx = fixture();
    let head = "let h=acquire(); if(h==null){return 1.0;} let s=text(h);";
    run(&fx, &format!("{head} read(s); size(h);"));
    assert_check_ok(&fx.main_path());
    for (body, diagnostic) in [
        ("size(h); read(s);", "競合"),
        ("let x=s;", "直接初期化"),
        ("release(h);", "直接呼び出せません"),
        ("return s;", "return"),
        ("let x=h;", "NativeHandle"),
    ] {
        run(&fx, &format!("{head} {body}"));
        assert_check_err(&fx.main_path(), &[diagnostic]);
    }
}
#[test]
fn reject_invalid_arguments() {
    let fx = fixture();
    for (body, diagnostic) in [
        ("let h=acquire(); size(h);", "NULL"),
        ("let h=acquire(); let copy=h;", "直接初期化"),
        ("let x=0; run_two(&mut x,&mut x);", "競合"),
        ("let x=0; run_two(&x,&mut x);", "競合"),
        ("array(cStrings(1));", "string"),
        ("consume(1);", "i32"),
        ("read(null);", "null"),
    ] {
        run(&fx, body);
        assert_check_err(&fx.main_path(), &[diagnostic]);
    }
}
#[test]
fn check_unused_declarations() {
    let fx = fixture();
    fx.write("row.nx", "struct Row { x:i32; }");
    fx.write(
        "main.nx",
        "import { bad } from './probe-ffi.nx'; class App { run(){return 0.0;} }",
    );
    for (decl, err) in [
        ("(r:Row):void", "@Repr"),
        ("(r:Ref<Row>):void", "@Repr"),
        ("(s:string):void", "C ABI"),
        ("(s:List<int>):void", "C ABI"),
        ("():CStr", "@BorrowedFrom"),
        ("():CInt?", "nullable"),
    ] {
        fx.write(
            "probe-ffi.nx",
            &format!("import {{ Row }} from './row.nx'; extern \"C\" function bad{decl};"),
        );
        let msg = resolve(&load_program(&fx.main_path()).unwrap()).unwrap_err();
        assert!(msg.contains(err), "{msg}");
    }
}

#[test]
fn method_handle_is_an_exclusive_loan() {
    let fx = fixture();
    let program = |body: &str| {
        fx.write("main.nx",&format!(r#"
        import {{ acquire, size, text }} from './probe-ffi.nx';
        class App {{
            read(h: NativeHandle<Resource>): int {{ return int(size(h)); }}
            pair(a: NativeHandle<Resource>, b: NativeHandle<Resource>): int {{ return this.read(a) + this.read(b); }}
            run() {{ let h = acquire(); if (h == null) {{return 1.0;}} {body} return 0.0; }}
        }}"#))
    };
    assert_check_ok(&program("this.read(h); size(h);"));
    assert_check_err(
        &program("let s=text(h); this.read(h); cCopy(s);"),
        &["競合"],
    );
    assert_check_err(&program("this.pair(h,h);"), &["競合"]);
    assert_check_err(&program("this.read(acquire());"), &["ローカル"]);
}

#[test]
fn fields_expand_without_a_database() {
    let fx = TempNx::new("fields");
    fx.write("record.nx", "struct Record { n: int; label?: string; }");
    let src = r#"import { Record } from './record.nx';
    class App {
      make<T>(): T {
        return Fields.map<T>(Field.value(true, Field.name, Field.index, 1.0, 1m, true));
      }
      run() {
        let row=this.make<Record>();
        let col=0;
        console.log(Fields.count<Record>());
        console.log(Fields.kind<Record>(col));
        console.log(row.n);
        return 0.0;
      }
    }"#;
    assert_check_ok(&fx.write("main.nx", src));
    assert_check_err(
        &fx.write("main.nx", &src.replace("Field.index", "true")),
        &["型が一致"],
    );
}

#[test]
fn shared_ffi_does_not_export_native_transfers_to_the_rust_compiler() {
    let fx = fixture();
    let declarations = r#"import { NativeResource } from './native-resource.nx';
import { Permit } from './request-only.nx';
@NativeResource("release")
extern type Resource;
extern "C" function acquire(key:CStr):NativeHandle<Resource>?;
extern "C" function release(r:NativeHandle<Resource>):void;
@TakeOrOpen("acquire")
extern "C" function take(p:NativeHandle<Permit>,key:CStr):NativeHandle<Resource>?;
@Store("take")
extern "C" function put(p:NativeHandle<Permit>,r:NativeHandle<Resource>):void;
extern "C" function size(r:NativeHandle<Resource>):CInt;"#;
    fx.write("probe-ffi.nx", declarations);
    let main = "import { acquire, size } from './probe-ffi.nx';
class App { run(){ let h=acquire(\"ok\"); if(h==null){return 1.0;} size(h); return 0.0; } }";
    fx.write("main.nx", main);
    assert_check_ok(&fx.main_path());
    for name in ["take", "put"] {
        fx.write(
            "main.nx",
            &main.replace("size }", &format!("size, {name} }}")),
        );
        support::assert_load_err(&fx.main_path(), &[name, "所有権移転"]);
    }
    fx.write("main.nx", main);
    // The same dependency cannot be skipped for an ordinary C argument.
    fx.write(
        "probe-ffi.nx",
        &format!("{declarations}\nextern \"C\" function check(p:NativeHandle<Permit>):void;"),
    );
    support::assert_load_err(&fx.main_path(), &["request-only"]);
    for bad in [
        "@Store()",
        "@Store(1)",
        "@Store(\"\")",
        "@Store(\"take\") @Store(\"take\")",
    ] {
        fx.write(
            "probe-ffi.nx",
            &declarations.replace("@Store(\"take\")", bad),
        );
        support::assert_load_err(&fx.main_path(), &["C 宣言"]);
    }
}
