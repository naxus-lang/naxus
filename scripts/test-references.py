"""Verify explicit loans in both CLI paths and instrument generated LLVM loads/stores."""
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory
import sys
from split_build import clang_path

compiler = "target/debug/naxus"
Path("out").mkdir(exist_ok=True)
with TemporaryDirectory(dir="out") as tmp:
    root = Path(tmp)
    copytree("examples/references", root, dirs_exist_ok=True)
    main, ir, exe = root/"main.nx", root/"test.ll", root/"test"
    (root/"row.nx").write_text("""import { Position } from './position.nx';
struct Row { pos: Position; title: string; }""")
    head = """import { Position } from './position.nx';
import { Row } from './row.nx';
class App {
  both(x: MutRef<int>, y: MutRef<int>): void { *x = *y; }
  read(r: Ref<Position>, n: int): int { return r.x + n; }
  mutate(xs: List<Position>): int { xs.pop(); return 1; }
  first<T>(r: Ref<T>): int { return r.x; }
  update(xs: MutRef<Array<int, 3>>): void { xs[1] = 42; }
  pair(xs: Slice<int>, n: MutRef<int>): void { *n = xs[0]; }
"""
    setup = """run() {
    let p = new Position { x: 1, y: 2 };
    let a = [10,20,30];
    let rows = new List<Position> {};
    rows.add(p);
"""
    end = "\nreturn 0.0; } }"

    def execute(expected, boxed=False, code=0):
        run([compiler,"compile",main,"-o",ir],check=True)
        run(["llvm-as",ir,"-o","/dev/null"],check=True)
        text = ir.read_text().replace("@malloc(", "@tracked_malloc(").replace("@free(", "@tracked_free(")
        # Clang does not add sanitize_address to pre-existing LLVM functions.
        ir.write_text("".join(line.replace("{\n","sanitize_address {\n") if line.startswith("define ") else line
                              for line in text.splitlines(keepends=True)))
        for opt in ("-O0","-O2"):
            run([clang_path(),opt,"-Wno-override-module","-fsanitize=address,undefined",
                 "-fno-sanitize-recover=all","-include","scripts/track-alloc.h",
                 *(["-DNAXUS_BOXED_ROWS"] if boxed else []),ir,"scripts/track-alloc.c",
                 *[f"runtime/naxus_{n}.c" for n in ("rt","map","list","json")],"-o",exe],check=True)
            p = run([exe],capture_output=True,text=True)
            assert p.returncode==code and p.stdout==expected and p.stderr=="live=0\n",p

    if "--reject" not in sys.argv:
        execute("2\n13\n4\n")
        execute("2\n13\n4\n", True)
        main.write_text(head+setup+"""
    { let x = &mut a[0]; a[1] = *x; }
    this.update(&mut a);
    console.log(a[1]);
    { let x = &mut a[0]; let y = &mut a[1]; this.both(x,y); }
    let row = new Row { pos: p, title: "hello" };
    let owned = new List<Row> {};
    owned.add(row);
    { let r = &mut owned[0]; r.pos.x = a[0]; }
    let r = &owned[0];
    console.log(r.pos.x);
    console.log(r.title.length());
    let title = &row.title;
    console.log(title.length());
    console.log(this.first(&row.pos));
    let none: Ptr<int> = null;
    if (none == null) { console.log(1); }
    unsafe {
      let raw = addressOf(&mut a);
      let addr = ptrCast<void>(raw);
      let typed = ptrCast<int>(addr);
      console.log(*typed);
    }
    """+end)
        execute("42\n42\n5\n5\n1\n1\n42\n")

        (root/"errors.nx").write_text("""import { Interceptor } from '@naxus/di/interceptor';
import { BoundsError } from '@naxus/collections/bounds-error';
@Interceptor() class Errors {
  error(e: BoundsError): double { console.log(e.code); return 7.0; }
}""")
        main.write_text("""import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Errors } from './errors.nx';
import { Position } from './position.nx';
import { Row } from './row.nx';
class App {
  constructor(private errors: Errors) {}
  @UseInterceptor(Errors)
  run() {
    let rows = new List<Row> {};
    rows.add(new Row { pos: new Position { x:1, y:2 }, title: "a" + "b" });
    let first = &rows[0];
    let missing = &rows[rows.length()];
    console.log(missing.title);
    return 0.0;
  }
}""")
        execute("1\n", code=7)

        copytree("examples/views", root, dirs_exist_ok=True)
        execute("5\n19\n8\n")
        main.write_text("""import { Position } from './position.nx';
class App {
 id<T>(p:Ref<T>):Ref<T>{return p;}
 at(a:Ref<Array<int,3>>,i:int):Ref<int>{return &a[i];}
 first(a:Ref<List<Position>>):Ref<Position>{return &a[0];}
 edit(a:MutRef<List<Position>>):MutRef<Position>{return &mut a[0];}
 run(){
 let title="abc";
 console.log(this.id(&title).length());
 let v=[1,2,3];
 let n=this.at(&v,1);
 console.log(*n);
 let p=new Position{x:4,y:2};
 let rows=new List<Position>{};
 rows.add(p);
 let w=this.edit(&mut rows);
 w.x=9;
 let r=this.id(this.first(&rows));
 console.log(r.x);
 rows.pop();
 return 0.0;
 }
}
""")
        execute("3\n2\n9\n")
        execute("3\n2\n9\n", True)
        main.write_text(head+setup+"""
    let r=&p;
    if (true) { let w=&mut p; w.x=5; } else { console.log(r.x); }
    let s=a.slice(0,2);
    let t=s.slice(0,1);
    console.log(t[0]);
    a[0]=3;
    let u=&a[0];
    for(let i=0;i<2;i=i+1){console.log(*u);}
    a[0]=0;
    let q=&rows[0];
    console.log(q.x);
    rows.pop();
    """+end)
        execute("10\n3\n3\n1\n")

    cases = [
        ("let r=&a[0]; for(let i=0;i<2;i=i+1){console.log(*r); a[0]=5;}", "競合"),
        ("let r=&p; if(true){let x=&mut p;} console.log(r.x);","競合"),
        ("let r=&mut p; let child=&mut r.x; r.x=5; console.log(*child);","競合"),

        ("let n:int; let r=&n;", "初期化"),
        ("let v=1; let r=&v; v=2; r;", "競合"),
        ("let t=\"hello\"; let r=&t; t=\"x\"; r;", "競合"),
        ("let v=1; let r=&mut v; let x=*r; let y=v; r;", "競合"),
        ("let v=1; let p=addressOf(&mut v);", "unsafe"),
        ("let n:Ptr<int> = null; *n=1;", "unsafe"),
        ("let r=&mut a[1]; a[1]=5; r;", "競合"),
        ("let r=&mut a[1]; let s=a.slice(0,3); r;", "競合"),
        ("let r=&mut p; let q=&p.x; r;", "競合"),
        ("let r=&p; let other=new List<Ref<Position>> {};", "要素"),
        ("let r = &p; let q = p; r;", "借用中"),
        ("let r = &p; r.x = 1;", "MutRef"),
        ("let r = &mut p; let q = r;", "初期化"),
        ("let r = &p; r = &p;", "再代入"),
        ("let r = &new Position { x:1, y:2 };", "名前"),
        ("let r: Ref<int> = null;", "null"),
        ("let r = &a[3];", "範囲外"),
        ("let r = &rows[0]; this.mutate(rows); r;", "競合"),
        ("this.read(&rows[0], this.mutate(rows));", "競合"),
        ("let s=a.slice(0,1); let x=&mut a[0]; s;", "借用"),
        ("this.pair(a.slice(0,1), &mut a[0]);", "競合"),
        ("let l = new List<u8> {}; let r=&l[0];", "struct"),
        ("let n: Ptr<int> = null; let x=*n;", "unsafe"),
        ("let n: Ptr<void> = null; unsafe { let x=*n; }", "集約"),
        ("let r = &mut a[0]; this.both(r,r);", "競合"),
        ("let r = &mut p; if (true) { console.log(p.x); } r;", "競合"),
        ("let r = &mut p; for (let i=0;i<2;i=i+1) { let q=&p; } r;", "競合"),
    ]
    for op in ["rows.pop()", "rows.remove(0)", "rows.add(p)", "rows[0] = p"]:
        cases.append(("let r = &rows[0]; "+op+"; r;", "競合"))
    for owner, paths in [("p",["p","p.x","p.y"]),("a",["a","a[0]","a[1]","a[i]"])]:
        for left in paths:
            for right in paths:
                if left!=right and owner not in (left,right) and "[i]" not in left+right:
                    continue
                for x,y in [("&","&mut "),("&mut ","&"),("&mut ","&mut ")]:
                    cases.append((f"let i=0; let l={x}{left}; let r={y}{right}; l;","競合"))
    programs = [(head+setup+body+end,reason) for body,reason in cases]
    for method,reason in [
        ("bad():Ref<int>{let x=1;return &x;}","返"),
        ("bad(a:List<Position>,b:List<Position>):void{let x=&a[0];b.pop(); x;}","競合"),
        ("bad(a:Ref<Position>):void{a.x=1;}","MutRef"),
    ]:
        programs.append((head+method+setup+end,reason))
    (root/"row-view.nx").write_text("""import { Position } from './position.nx';
view RowView { pos: Ref<Position>; data: Slice<int>; }""")
    vh = "import { RowView } from './row-view.nx';\n"+head+"""
  pick(a:Ref<Position>, b:Ref<Position>):Ref<Position>{return a;}
  id(a:Ref<Position>):Ref<Position>{return a;}
  pass(a:MutRef<Position>):MutRef<Position>{return a;}
  use(v:RowView):int{return v.pos.x+v.data[0];}
"""
    view = "let r=&rows[0]; let v=new RowView{pos:r,data:a.slice(0,1)};"
    for code,reason in [
        (view+"rows.pop(); this.use(v);","競合"),
        (view+"a[0]=1; this.use(v);","競合"),
        (view+"let alias=v.pos; rows.pop(); console.log(alias.x);","競合"),
        (view+"v=new RowView{pos:r,data:a.slice(0,1)};","再代入"),
        ("let q=this.pick(&p,&rows[0]); rows.pop(); console.log(q.x);","競合"),
        ("this.read(this.id(&rows[0]),this.mutate(rows));","競合"),
        ("let r=&mut p; let x=this.pass(r); r.x=2; x.x=1;","競合"),
        ("let x=new List<RowView>{};","要素"),
        ("let x=new RowView{pos:&p};","フィールド"),
    ]:
        programs.append((vh+setup+code+end,reason))
    for method in [
        "bad(v:RowView):RowView{return v;}",
        "bad(v:RowView):Ref<Position>{return v.pos;}",
        "bad(p:Position):Ref<int>{return &p.x;}",
        "bad(p:Ref<Position>):Ref<Position>{let x=new Position{x:0,y:1};return this.pick(p,&x);}",
        "bad():Ref<int>{let n=3; let r=&n; return r;}",
        "bad():MutRef<int>{let n=3; return &mut n;}",
    ]:
        programs.append((vh+method+setup+end,"返"))
    for source,reason in programs:
        main.write_text(source)
        for verb in ("check","compile"):
            p=run([compiler,verb,main,"-o",ir] if verb=="compile" else [compiler,verb,main],capture_output=True,text=True)
            assert p.returncode and reason in p.stderr and "panicked" not in p.stderr,(source,p)
    print(len(programs),"invalid programs rejected by check and compile")
