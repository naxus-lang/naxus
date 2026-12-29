mod support;
use support::{TempNx, assert_check_err, assert_check_ok};

#[test]
fn concurrent_access_ends_at_join() {
    let fx = TempNx::new("thread-loan");
    let src = |body: &str| {
        fx.write("main.nx",&format!("class App {{ run() {{ let a=[1,2]; Thread.scope(s => {{ let h=s.spawnMut(a, v => {{ v[0]=3; }}); {body} }}); return 0.0; }} }}"))
    };
    assert_check_ok(&src("h.join(); console.log(a[0]);"));
    assert_check_err(&src("console.log(a[0]);"), &["借用中"]);
    assert_check_err(&src("h.join(); h.join();"), &["二重 join"]);
}

#[test]
fn worker_capture_restrictions() {
    let fx = TempNx::new("thread-capture");
    for (body, message) in [
        (
            "let x=1; Thread.scope(s => { s.spawn(() => { x=3; }); });",
            "キャプチャ",
        ),
        (
            "let a=[1,2]; Thread.scope(s => { s.spawnOwned(a, v => v[0]); }); console.log(a[0]);",
            "移動済み",
        ),
        (
            "let n=new Atomic<int>(1); n.load(MemoryOrder.Release);",
            "メモリ順序",
        ),
        (
            "let a=[1,2]; a.parallelSum(v => { v=3; return v; });",
            "代入先",
        ),
        (
            "let q=new Channel<int>(1); Parallel.invoke(() => q.receive());",
            "Channel",
        ),
        ("Thread.scope(s => { s.spawn(() => this.run()); });", "DI"),
    ] {
        let file = fx.write(
            "main.nx",
            &format!("class App {{ run() {{ {body} return 0.0; }} }}"),
        );
        assert_check_err(&file, &[message]);
    }
}

#[test]
fn concurrency_without_dependency_declarations() {
    let fx = TempNx::new("thread-effects");
    for body in [
        "let x=new Atomic<int>(1); x.fetchAdd(1);",
        "Thread.scope(s => { s.spawn(() => 1); });",
    ] {
        let file = fx.write(
            "main.nx",
            &format!("class App {{ run() {{ {body} return 0.0; }} }}"),
        );
        assert_check_ok(&file);
    }
    for source in [
        "@Requires() class App { run() { return 0.0; } }",
        r#"class App { @Requires("os") run() { return 0.0; } }"#,
        r#"@Requires("os","os") class App { run() { return 0.0; } }"#,
        r#"@Requires("dom") class App { run() { return 0.0; } }"#,
    ] {
        let program = naxus_syntax::load_program(&fx.write("main.nx", source)).unwrap();
        let err = naxus_syntax::resolve(&program)
            .err()
            .expect("retired decorator");
        assert!(err.contains("NX2620 remove @Requires"), "{err}");
    }
}
