mod support;
use support::{TempNx, assert_check_err, assert_check_ok};

#[test]
fn fields_are_independent_while_both_references_are_live() {
    let project = TempNx::new("field_borrow");
    project.write("point.nx", "struct Point { x: int; y: int; }");
    let main = project.write(
        "main.nx",
        r#"import { Point } from './point.nx';
class App {
  read<T>(p: Ref<T>): int { return p.x; }
  run() {
    let point = new Point { x: 1, y: 2 };
    {
      let x = &mut point.x;
      let y = &point.y;
      *x = *y;
    }
    console.log(this.read(&point));
    return 0.0;
  }
}"#,
    );
    assert_check_ok(&main);
    let src = std::fs::read_to_string(&main).unwrap();
    project.write("main.nx", &src.replace("&point.y", "&point.x"));
    assert_check_err(&main, &["競合", "point"]);
}

#[test]
fn shared_and_exclusive_arguments_conflict_in_both_orders() {
    let project = TempNx::new("arg_borrow");
    for args in ["&a, &mut a", "&mut a, &a"] {
        let main=project.write("main.nx",&format!("class App {{ f(a:Ref<int>, b:MutRef<int>):void {{ *b=*a; }} run(){{ let a=1; this.f({args}); return 0.0; }} }}"));
        assert_check_err(&main, &["競合"]);
    }
}

#[test]
fn raw_access_requires_a_lexical_unsafe_block() {
    let project = TempNx::new("unsafe_block");
    let main = project.write(
        "main.nx",
        "class App { run(){ let p:Ptr<int> = null; unsafe { let n=1; } *p=1; return 0.0; } }",
    );
    assert_check_err(&main, &["unsafe"]);
}

#[test]
fn last_use_follows_control_flow_and_reborrows() {
    let project = TempNx::new("last_use");
    let source = r#"class App {
      forward(p:Ref<int>):Ref<int>{ return p; }
      run(){
        let x=1;
        let r=this.forward(&x);
        if(x==1){ x=2; return 0.0; }
        console.log(*r);
        x=3;
        let w=&mut x;
        *w=4;
        console.log(x);
        return 0.0;
      }
    }"#;
    let main = project.write("main.nx", source);
    assert_check_ok(&main);
    project.write("main.nx", &source.replace("x=2; return 0.0;", "x=2;"));
    assert_check_err(&main, &["競合"]);
    project.write(
        "main.nx",
        &source.replace(
            "console.log(*r);",
            "for(let i=0;i<2;i=i+1){console.log(*r);x=2;}",
        ),
    );
    assert_check_err(&main, &["競合"]);
}

#[test]
fn views_cannot_own_data_or_escape_to_owned_fields() {
    let project = TempNx::new("view_storage");
    let main = project.write(
        "main.nx",
        "import { ItemView } from './item-view.nx'; class App { run(){return 0.0;} }",
    );
    for ty in [
        "string",
        "MutRef<int>",
        "List<int>",
        "Ptr<int>",
        "Ref<int>?",
        "ItemView",
    ] {
        project.write("item-view.nx", &format!("view ItemView {{ item: {ty}; }}"));
        support::assert_load_err(&main, &["item-view.nx"]);
    }
    project.write("item-view.nx", "view ItemView { item: Ref<int>; }");
    assert_check_ok(&main);
    project.write(
        "main.nx",
        "import { Boxed } from './boxed.nx'; class App { run(){return 0.0;} }",
    );
    project.write(
        "boxed.nx",
        "import { ItemView } from './item-view.nx'; struct Boxed { v: ItemView; }",
    );
    support::assert_load_err(&main, &["ItemView"]);
    project.write(
        "boxed.nx",
        "import { ItemView } from './item-view.nx'; object Boxed { private v: ItemView; }",
    );
    assert_check_err(&main, &["view"]);
}

#[test]
fn returned_references_keep_all_candidate_owners_live() {
    let project = TempNx::new("origins");
    let source = r#"class App {
    choose(a:Ref<int>, b:Ref<int>):Ref<int>{if(*a>0){return a;}return b;}
    run(){let x=1; let y=2; let r=this.choose(&x,&y); console.log(*r); y=3; return 0.0;}
 }"#;
    let main = project.write("main.nx", source);
    assert_check_ok(&main);
    for n in ["x", "y"] {
        project.write(
            "main.nx",
            &source.replace("console.log(*r);", &format!("{n}=4;console.log(*r);")),
        );
        assert_check_err(&main, &["競合"]);
    }
}
