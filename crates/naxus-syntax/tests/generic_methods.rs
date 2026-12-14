mod support;
use support::{TempNx, assert_check_err, assert_check_ok};

fn project() -> TempNx {
    let tmp = TempNx::new("generic-methods");
    tmp.write("box.nx", "struct Box<T> { value: T; }");
    tmp
}

#[test]
fn structural_inference_uses_field_names_and_preserves_length() {
    let tmp = project();
    tmp.write("pair.nx", "struct Pair<A,B> { left: A; right: B; }");
    tmp.write("index.nx","import { Box } from './box.nx'; struct Index<T> { list: List<Box<T>>; map: Map<string,T>; }");
    tmp.write(
        "main.nx",
        r#"import { Box } from './box.nx';
        import { Pair } from './pair.nx';
        import { Index } from './index.nx';
        class App {
          second<A,B>(p: Pair<A,B>): B { return p.right; }
          fromArray<T>(b: Box<Array<T,2>>): T { return b.value[0]; }
          id<T>(v:T):T {return v;}
          run(){
            let p = new Pair {right: "ok", left: 3};
            let label: string = this.second(p);
            let a = this.id<Array<u8,2>>([u8(5),u8(6)]);
            let n: u8 = this.fromArray(new Box {value:a});
            let index = new Index {list:new List<Box<int>> {}, map:new Map<string,int> {}};
            return 0.0;
          }
        }"#,
    );
    assert_check_ok(&tmp.main_path());
}

#[test]
fn rejects_incomplete_or_conflicting_bindings() {
    let tmp = project();
    for (stmt, reason) in [
        ("this.same(1,u64(2));", "int と u64"),
        ("this.same<i64>(1,u8(2));", "int と u8"),
        ("this.same<int,int>(1,2);", "型引数は 1 個"),
        ("this.same([1,2],[1,2,3]);", "Array<int, 3>"),
        ("let x: List<int> = this.empty();", "empty<T>"),
        ("this.same(1);", "引数は 2 個"),
        ("this.same<Missing>(1,2);", "未知の型"),
    ] {
        tmp.write(
            "main.nx",
            &format!(
                "class App {{
            same<T>(x:T,y:T):T {{ return x; }}
            empty<T>():List<T> {{return new List<T> {{}};}}
            run(){{ {stmt} return 0.0; }}
        }}"
            ),
        );
        assert_check_err(&tmp.main_path(), &[reason, "main.nx:4:"]);
    }
}

#[test]
fn declaration_is_checked_even_without_calls() {
    let tmp = project();
    for (decl, reason) in [
        ("f<T>(x:T){return x;}", "戻り型"),
        ("f<T>(x:Missing):T{return x;}", "未知の型"),
        ("f<T>(x:Array<string,2>):T{return x[0];}", "配列の要素"),
    ] {
        tmp.write(
            "main.nx",
            &format!("class App {{ {decl} run(){{return 0.0;}} }}"),
        );
        assert_check_err(&tmp.main_path(), &[reason]);
    }
    tmp.write(
        "main.nx",
        "class App { f<T>(x:T):T{return x;} f(x:int):int{return x;} run(){return 0.0;} }",
    );
    let p = naxus_syntax::load_program(&tmp.main_path()).unwrap();
    assert!(
        naxus_syntax::resolve(&p)
            .err()
            .unwrap()
            .contains("オーバーロード")
    );
}

#[test]
fn changing_arguments_are_rejected_for_direct_and_mutual_recursion() {
    let tmp = project();
    for callee in ["grow", "next"] {
        tmp.write(
            "main.nx",
            &format!(
                "import {{ Box }} from './box.nx';
            class App {{
              grow<T>(x:T):int{{return this.{callee}(new Box {{value:x}});}}
              next<T>(x:T):int{{return this.grow(x);}}
              run(){{let n=this.grow(1);return 0.0;}}
            }}"
            ),
        );
        assert_check_err(&tmp.main_path(), &["再帰", "grow<int>", "grow<Box_int>"]);
    }
}

#[test]
fn concrete_body_reports_definition_and_caller_and_preserves_borrows() {
    let tmp = project();
    tmp.write(
        "helper.nx",
        "class Helper {
        id<T>(x:T):T { return x; }
        add<T>(x:T):T { return x+x; }
    }",
    );
    for (stmt, reason) in [
        ("let a=this.helper.add(true);", "boolean"),
        (
            "let xs=new List<int> {};let a=this.helper.id(xs);",
            "所有権",
        ),
        (
            "let xs=new Map<string,int> {};let a=this.helper.id(xs);",
            "所有権",
        ),
        ("let xs=[1];this.helper.id(xs.slice(0,1));", "Slice"),
    ] {
        tmp.write(
            "main.nx",
            &format!(
                "import {{ Helper }} from './helper.nx';
            class App {{ constructor(private helper:Helper){{}}
            run(){{ {stmt} return 0.0; }} }}"
            ),
        );
        assert_check_err(
            &tmp.main_path(),
            &[reason, "helper.nx:", "呼び出し元", "main.nx:3:"],
        );
    }
}

#[test]
fn later_declaration_keeps_the_application_used_by_its_caller() {
    let tmp = project();
    tmp.write(
        "main.nx",
        "import { Box } from './box.nx';
        class App {
            run(){ let a:int=this.unbox(this.make());return 0.0; }
            make(){ return new Box {value:7}; }
            unbox<T>(x:Box<T>):T {return x.value;}
        }",
    );
    assert_check_ok(&tmp.main_path());
}

#[test]
fn invalid_generic_struct_fields_fail_at_load() {
    let tmp = project();
    tmp.write("invalid.nx", "struct Invalid<T> { items:Map<int,T>; }");
    tmp.write(
        "main.nx",
        "import { Invalid } from './invalid.nx'; class App {run(){return 0.0;}}",
    );
    support::assert_load_err(&tmp.main_path(), &["Map", "string"]);
}

#[test]
fn cached_call_edges_cannot_hide_changing_recursion() {
    let tmp = project();
    tmp.write(
        "main.nx",
        "class App {
        first<T>(x:T):int{return this.next(1);}
        next<T>(x:T):int{return this.first(1);}
        run(){this.next(1); this.first(true); return 0.0;}
    }",
    );
    assert_check_err(
        &tmp.main_path(),
        &["再帰", "first<boolean>", "next<int>", "first<int>"],
    );
}
