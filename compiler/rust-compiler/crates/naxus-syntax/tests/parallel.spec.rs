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
fn atomic_only_needs_no_effects() {
    let fx = TempNx::new("thread-effects");
    let src = |args: &str, body: &str| {
        fx.write(
            "main.nx",
            &format!("@Requires({args}) class App {{ run() {{ {body} return 0.0; }} }}"),
        )
    };
    assert_check_ok(&src("", "let x=new Atomic<int>(1); x.fetchAdd(1);"));
    for args in [r#""heap","runtime""#, r#""os","runtime""#, r#""os","heap""#] {
        assert_check_err(
            &src(args, "Thread.scope(s => { s.spawn(() => 1); });"),
            &["Requires"],
        );
    }
    for args in [r#""os","os""#, r#""dom""#] {
        let program = naxus_syntax::load_program(&src(args, "")).unwrap();
        let err = naxus_syntax::resolve(&program).err().expect("invalid dependency");
        assert!(err.contains("@Requires"), "{err}");
    }
}
