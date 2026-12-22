"""Run from the compiler root. No database or network required."""
from pathlib import Path
from subprocess import run, check_output, TimeoutExpired
from tempfile import TemporaryDirectory
from standalone import build
import shutil
import sys

def command(*args):
    run(args, check=True)

compiler = Path("target/debug/naxus").resolve()
cc = check_output(["xcrun","--find","clang"],text=True).strip() if sys.platform=="darwin" else "clang"
board = Path("scripts/m20/virt")
with TemporaryDirectory() as tmp:
    d = Path(tmp)
    shutil.copytree("packages", d/"packages")
    app = d/"main.nx"
    ir = d/"app.ll"
    def compile_app(*flags, source=app):
        command(compiler,"compile",source,*flags,"-o",ir)
        command("llvm-as",ir,"-o","/dev/null")
        return ir.read_text()
    def reject(why,*flags):
        p=run([compiler,"compile",app,*flags,"-o",ir],capture_output=True,text=True)
        assert p.returncode and why in p.stderr, p.stderr

    host = d/"host.c"
    host.write_text("""
#include <assert.h>
#include <stdint.h>
extern int32_t naxus_run(double *);
int main(void){
  double value = 9;
  assert(naxus_run(0)==-1);
  for(int i=0;i<1000;i++) {
    assert(!naxus_run(&value));
    assert(value==42);
  }
}
""")
    app.write_text('class App { unused(): void { console.log("unused"); } run() { return 42.0; } }')
    flags = ["--entry","host","--runtime","none","--no-extern"]
    output = compile_app(*flags)
    assert "unused" not in output and "@main(" not in output and "declare " not in output
    for opt in ["-O0","-O2"]:
        obj = d/"app.o"
        build(compiler, app, obj, "host", opt, flags[2:])
        assert not check_output(["nm","-u",obj]).strip()
        command(cc,host,obj,"-o",d/"app")
        command(d/"app")
    for mode in ["main","host","main"]:
        p=run([compiler,"compile",app,"--entry",mode,"--incremental","-o",ir],cwd=d,check=True)
        assert ("@main(" in ir.read_text()) == (mode=="main")
    app.write_text('class App { run(){console.log(1); return 0.0;} }')
    reject("naxus_console_log","--runtime","none")
    for name in ["NoHeap","NoRuntime","NoOs"]:
        (d/"worker.nx").write_text("class Worker { work() {console.log(1); return 0.0;} }")
        app.write_text("import { Worker } from './worker.nx';\nimport { "+name+" } from '@naxus/effects/no-"+name[2:].lower()+".nx';\nclass App { constructor(private worker: Worker) {} @"+name+"() run(){return this.worker.work();} }")
        reject("@"+name)
    app.write_text("import { NoHeap } from '@naxus/effects/no-heap.nx';\n@NoHeap() class App { run(){let a = new List<int> {}; return 0.0;} }")
    reject("@NoHeap")
    (d/"status-ffi.nx").write_text("extern function nx_open(): double; extern function nx_close(): double;")
    (d/"service.nx").write_text("""import { Lifecycle } from '@naxus/di/lifecycle.nx';
import { nx_open, nx_close } from './status-ffi.nx';
@Lifecycle() class Service { open(){return nx_open();} close(){return nx_close();} }""")
    app.write_text("import { Service } from './service.nx'; class App {constructor(private service: Service) {} run(){return 1.0;} }")
    host.write_text("""
#include <assert.h>
extern int naxus_run(double*);
static int opens, closes;
double nx_open(void){return ++opens==1;}
double nx_close(void){return ++closes==1;}
int main(void){
  double value=9;
  assert(naxus_run(&value)==3 && value==9 && closes==0);
  assert(naxus_run(&value)==6 && value==9 && closes==1);
  assert(!naxus_run(&value) && value==1 && closes==2);
}
""")
    for storage in [[],["--di-stack"]]:
        compile_app("--entry","host",*storage)
        command(cc,"-fsanitize=address,undefined",ir,host,"-o",d/"host")
        command(d/"host")
    app.write_text("import { NoHeap } from '@naxus/effects/no-heap.nx'; class App { @NoHeap() size(text: string): int {return text.length();} run(){return 0.0;} }")
    compile_app()
    app.write_text("import { NoHeap } from '@naxus/effects/no-heap.nx'; class App { @NoHeap() join(text: string): string {return text + text;} run(){return 0.0;} }")
    reject("naxus_string_concat")
    app.write_text("class App { run(){return 42.0;} }")
    command(sys.executable,"-B","scripts/split_build.py",app,"--compiler",compiler,"--cache",d/"objects","--no-extern","-o",d/"minimal")
    assert run([d/"minimal"]).returncode==42
    app.write_text("class App { run(){console.log(42); return 0.0;} }")
    command(sys.executable,"-B","scripts/split_build.py",app,"--compiler",compiler,"--cache",d/"objects","-o",d/"console")
    assert check_output([d/"console"]).strip()==b"42"
    pg=compile_app(source="examples/pg/main.nx")
    assert "@PQclear" in pg and "@naxus_json_quote" not in pg
    print("Host calls, lifecycle, diagnostics, cache and typed PG IR passed",flush=True)
    compile_app("--entry","baremetal",source=board/"main.nx")
    for opt in ["-O0","-O2"]:
        elf=d/"virt.elf"
        build(compiler, board/"main.nx", elf, "baremetal", opt, [])
        assert not check_output(["llvm-nm","-u",elf]).strip()
        assert b"NEEDED" not in check_output(["llvm-readelf","-d",elf])
        try:
            run(["qemu-system-aarch64","-M","virt","-cpu","cortex-a53","-nographic","-monitor","none","-kernel",elf],capture_output=True,timeout=2,check=True)
        except TimeoutExpired as e:
            assert e.stdout==b"Hello Naxus!", (e.stdout,e.stderr)
            print(opt,"virt UART and result:",e.stdout.decode())
        else:
            raise AssertionError("expected CPU to wait after returning from App.run")
