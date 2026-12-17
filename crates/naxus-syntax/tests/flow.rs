mod support;
use support::{TempNx, assert_check_err, assert_check_ok};

#[test]
fn async_ownership() {
    let fx = TempNx::new("async-loans");
    let source = |body: &str| {
        fx.write("main.nx",&format!("class App {{ async read(xs: List<int>): Future<int> {{await Task.yield(); return xs.length();}} async run() {{let xs=new List<int>{{}}; {body} return 0.0;}} }}"))
    };
    assert_check_ok(&source("let f=this.read(xs); let n=await f; xs.add(n);"));
    for (body, msg) in [
        ("let f=this.read(xs); xs.add(2); await f;", "借用中"),
        ("let f=this.read(xs);", "await"),
        ("let f=this.read(xs); await f; await f;", "取得済み"),
        ("let f=this.read(xs); let g=f; await f;", "移動済み"),
        (
            "let t=Task.spawn(this.read(xs)); await t; await t;",
            "取得済み",
        ),
        ("await 1;", "Future"),
        ("this.read(xs);", "未 await"),
        ("let f:Future<string> =this.read(xs); await f;", "結果型"),
        ("await Task.all([this.read(xs),this.read(xs)]);", "借用"),
    ] {
        assert_check_err(&source(body), &[msg]);
    }
}

#[test]
fn callable_types() {
    let fx = TempNx::new("function-types");
    let source = |body: &str| {
        fx.write("main.nx",&format!("type Op = (x:int) => int; class App {{ apply(op: Op) {{ return op(2); }} run() {{ {body} return 0.0; }} }}"))
    };
    assert_check_ok(&source("let a=2; let op: Op=x=>x+a; let b=this.apply(op);"));
    assert_check_err(&source("let op: Op=(a,b)=>a+b;"), &["数"]);
    assert_check_err(&source("let op: Op=(x:string)=>x;"), &["引数型"]);
    assert_check_err(&source("let x=await Task.yield();"), &["async"]);
    assert_check_err(&source("let [a,b]=[1];"), &["個数"]);
    assert_check_err(&source("let x=new Tuple<int,int>{_0:1,_1:2};"), &["Tuple"]);
}

#[test]
fn async_boundaries() {
    let fx = TempNx::new("task-boundaries");
    for (program, msg) in [
        (
            "async a(){return await this.b();} async b(){return await this.a();} run(){return 0.0;}",
            "再帰",
        ),
        (
            "async a(){return 1;} b(){return Task.run(this.a());} async run(){let x=this.b();return 0.0;}",
            "再入",
        ),
        (
            "async run(){let x=1;let f=async ()=>{x=x+1;return x;};await Task.all([f(),f()]);return 0.0;}",
            "競合",
        ),
        (
            "async run(){let x=1;let r=&x;await Task.yield();console.log(*r);return 0.0;}",
            "中断",
        ),
    ] {
        let file = fx.write("main.nx", &format!("class App {{ {program} }}"));
        assert_check_err(&file, &[msg]);
    }
}

#[test]
fn provider_access_through_helpers() {
    let fx = TempNx::new("task-provider");
    fx.write("store.nx","class Store { private current:double; read(){return this.current;} write(n:double):void{if(n>0.0){this.current=n;}} }");
    fx.write("service.nx","import { Store } from './store.nx'; class Service { constructor(private store:Store){} read(){return this.store.read();} set():void{this.store.write(1.0);} }");
    let source = |op: &str| {
        fx.write("main.nx",&format!("import {{ Service }} from './service.nx'; class App {{ constructor(private service:Service){{}} helper():void{{this.service.set();}} async a(){{await Task.yield(); {op} return 1;}} async b(){{return this.service.read();}} async run(){{await Task.all([this.a(),this.b()]);return 0.0;}} }}"))
    };
    assert_check_ok(&source("let v=this.service.read();"));
    assert_check_err(&source("this.helper();"), &["Store", "競合"]);
}

#[test]
fn task_phase_boundaries() {
    let fx = TempNx::new("async-phases");
    let file=fx.write("main.nx", "class App { async item(n:int):Future<int>{let v=n+1;await Task.yield();return v;} async run(){let v=0;let xs=new List<int>{};let r=await Task.all(xs.map(x=>this.item(x)));return 0.0;} }");
    assert_check_ok(&file);
    let file=fx.write("main.nx", "class App { async item(n:int):Future<int>{for(let i=0;i<n;i=i+1){await Task.yield();return i;}return n;} async run(){await Task.all([this.item(2),this.item(3)]);return 0.0;} }");
    assert_check_ok(&file);
}

#[test]
fn dynamic_suspend_rejects_owned_slot() {
    let fx = TempNx::new("dynamic-owned");
    let file=fx.write("main.nx","class App { async item(n:int):Future<int>{let data=new List<int>{};data.add(n);await Task.yield();return data[0];} async run(){let xs=new List<int>{};let values=await Task.all(xs.map(n=>this.item(n)));return 0.0;} }");
    assert_check_err(&file, &["可変長 Task", "ローカル"]);
}
