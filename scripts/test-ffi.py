"""Run generated calls against independent C translation units, without a database."""
import os
import sys
from pathlib import Path
from shutil import copytree
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from split_build import clang_path

compiler = 'target/debug/naxus'
runtime = [f'runtime/naxus_{name}.c' for name in ('memory','rt','list','map','json')]
flags = [clang_path(), '-Wno-override-module', '-fsanitize=address,undefined',
         '-fno-sanitize-recover=all']
Path('out').mkdir(exist_ok=True)

def build(main, extra, opt='-O2', split=False):
    dest = root/'units' if split else root/'app.ll'
    run([compiler,'compile',main,'-o',dest,*(['--emit-units','3'] if split else [])],check=True)
    units = list(dest.glob('unit*.ll')) if split else [dest]
    for unit in units:
        s = ''.join(line.replace('{\n','sanitize_address {\n') if line.startswith('define ')
                    else line for line in unit.read_text().splitlines(True))
        for fn in ('malloc','aligned_alloc','free'):
            s=s.replace('@'+fn+'(', '@tracked_'+fn+'(')
        unit.write_text(s)
    run([*flags,opt,*units,*runtime,'scripts/track-alloc.c','-include','scripts/track-alloc.h',
         '-DNX_ALLOC_PROFILE',*extra,'-o',exe],check=True)

def verify(output, status=0, env=None, error=''):
    p=run([exe],capture_output=True,text=True,env={**os.environ,**(env or {})})
    assert p.returncode==status and p.stdout==output and error in p.stderr,p
    assert 'remaining=0 live=0' in p.stderr,p

# The callee checks inputs and mutates only its private copy. Exercise both
# directions independently with values constructed in C.
def aggregates():
    cases=[
        ('Pair','x:i32; y:i32;', 'int x,y;', '.y', '{2,3}'),
        ('Tiny','x:u8;', 'unsigned char x;', '.x', '{3}'),
        ('Big','x:int; y:int; z:int;', 'long long x,y,z;', '.z', '{1,2,3}'),
        ('Mix','x:double; y:i32;', 'double x; int y;', '.y', '{1.5,3}'),
        ('Floats','x:f32; y:f32; z:f32;', 'float x,y,z;', '.z', '{1,2,3}'),
        ('Nested','p:Pair; z:i32;', 'Pair p; int z;', '.p.y', '{{1,3},7}'),
        ('Numbers','v:Array<i32, 3>;', 'int v[3];', '.v[2]', '{{1,2,3}}'),
        ('Wide','x:i32;', '_Alignas(32) int x;', '.x', '{3}')]
    c='#include <stdlib.h>\n'
    imports=decl=body=''
    for name,nx,fields,member,init in cases:
        use=f"import {{ {name} }} from './{name.lower()}.nx';\n"
        imports+=use
        head="import { Repr } from 'stdlib/memory/repr';\n"
        if name=='Nested':
            head+="import { Pair } from './pair.nx';\n"
        if name=='Wide':
            head+="import { Align } from 'stdlib/memory/align';\n@Align(32)\n"
        (root/(name.lower()+'.nx')).write_text(head+f'@Repr("C") struct {name} {{ {nx} }}')
        c+=f'''typedef struct {{ {fields} }} {name};
{name} make{name}(void) {{ return ({name}){init}; }}
{name} step{name}({name} v) {{ if (v{member}!=3) abort(); v{member}++; return v; }}
int see{name}({name} v) {{return v{member};}}
'''
        decl+=f'''extern "C" function make{name}(): {name};
extern "C" function step{name}(p: {name}): {name};
extern "C" function see{name}(p: {name}): CInt;
'''
        body+=f'''let a{name}=make{name}(); let b{name}=step{name}(a{name});
console.log(int(see{name}(a{name}))); console.log(int(see{name}(b{name})));\n'''
    (root/'check.c').write_text(c)
    (root/'check-ffi.nx').write_text(imports+decl)
    main.write_text("import { makePair } from './check-ffi.nx';\nclass App {run(){"+body+'return 0.0;}}')
    for opt in ('-O0','-O2'):
        build(main,[root/'check.c'],opt)
        verify('3\n4\n'*len(cases))
    print('aggregate calls and returns:',len(cases),'passed')

def owners():
    copytree('examples/ffi',root,dirs_exist_ok=True)
    # Count frees independently of the runtime's tracked heap.
    c=root/'demo.c'
    c.write_text(c.read_text().replace('return strdup(s);','if (!*s) return NULL; char *p=malloc(strlen(s)+1); return p ? strcpy(p,s) : NULL;')+
        '\n__attribute__((destructor)) static void verify(void){if(drops!=atoi(getenv("EXPECT")))abort();}\n')
    build(main,[c],split=True)
    verify('9\nhello\n1\n1\n',env={'EXPECT':'1'})
    verify('9\nfailed\n0\n1\n',env={'EXPECT':'0','NX_FAIL_AT':'2'})
    verify('9\n',1,{'EXPECT':'1','NX_FAIL_AT':'3'},'OutOfMemoryError')
    with (root/'demo-ffi.nx').open('a') as decl:
        decl.write("""
extern "C" function demo_nonnull(): NativeHandle<Message>;
extern "C" function demo_bytes(p: CBytes, n: CSize): u8;
extern "C" function demo_raw(p: Ptr<i32>): CInt;
""")
    with c.open('a') as f:
        f.write("""
char *demo_nonnull(void) {return demo_new("owned");}
unsigned char demo_bytes(const unsigned char *p, size_t n) {return n==2?p[1]:0;}
int demo_raw(int *p) {return p ? *p : -1;}
""")
    main.write_text("""import { demo_nonnull, demo_bytes, demo_raw } from './demo-ffi.nx';
class App { run() {
  let h=demo_nonnull();
  let bytes=[u8(1),u8(254)];
  console.log(int(demo_bytes(bytes.slice(0,2),CSize(2))));
  console.log(int(demo_raw(null)));
  unsafe {
    let x=i32(-8);
    console.log(int(demo_raw(addressOf(&mut x))));
    console.log(cCopyOwned(h));
  }
  return 0.0;
} }""")
    build(main,[c])
    verify('254\n-1\n-8\nowned\n',env={'EXPECT':'1'})
    for expr, error in [
        ('demo_argv(CInt(2),cStrings("one"))','AllocationSizeError'),
        ('demo_argv(CInt(2147483648),null)','CIntegerRangeError'),
        ('demo_argv(CInt(1),cStrings("a'+chr(0)+'b"))','InvalidCStringError'),
    ]:
        main.write_text("import { demo_argv } from './demo-ffi.nx'; class App {run(){"+expr+"; return 0.0; }}")
        build(main,[c])
        verify('',1,{'EXPECT':'0'},error)
    (root/'failure.nx').write_text('struct Failure { code:int; }')
    head="""import { demo_new, demo_text, demo_count } from './demo-ffi.nx';
import { Failure } from './failure.nx'; class App { run() {"""
    main.write_text(head+'''let first=demo_new("first");
let second=demo_new("");
if (second==null) {throw new Failure { code:1 };}
return 0.0; }}''')
    build(main,[c])
    verify('',1,{'EXPECT':'1'},'unhandled error')
    (root/'store.nx').write_text("""import { Lifecycle } from 'stdlib/di/lifecycle';
import { Message, demo_new, demo_text } from './demo-ffi.nx';
@Lifecycle()
class Store {
  private held: NativeHandle<Message>?;
  open() { this.held=demo_new("di"); return this.held==null ? 1.0 : 0.0; }
  value(): string {let s=demo_text(this.held); return cCopy(s);}
  close() { this.held=null; return 0.0; }
}""")
    main.write_text("""import { Store } from './store.nx';
class App { constructor(private store: Store) {} run(){ console.log(this.store.value()); return 0.0;} }""")
    build(main,[c])
    verify('di\n',env={'EXPECT':'1'})
    store=root/'store.nx'
    store.write_text(store.read_text().replace('return this.held==null ? 1.0 : 0.0;', 'return 1.0;'))
    build(main,[c])
    verify('',1,{'EXPECT':'1'},'lifecycle open failed')
    print('split, ownership, failure injection, lifecycle passed')

with TemporaryDirectory(dir='out') as tmp:
    root=Path(tmp)
    main,exe=root/'main.nx',root/'app'
    if '--pq' in sys.argv:
        def pg(flag):
            return check_output(['pg_config','--'+flag],text=True).strip()
        build('scripts/ffi/main.nx',['scripts/ffi/rows.c','-I'+pg('includedir'),'-L'+pg('libdir'),'-lpq'])
        verify('2\n3\n1\ntitle\n25\n1\n0\n0\n0\n0\n6\n232\n記事\n')
        print('offline libpq passed')
    else:
        aggregates()
        owners()
