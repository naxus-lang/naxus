"""Static fan-out. Generate the same straight-line listeners in all six languages."""
from pathlib import Path

EVENTS = 256
CASES = ("direct", "fanout")
BACKEND = {k: "static listeners / rolling checksum" for k in
           ("naxus", "rust", "go", "cpp", "typescript", "csharp")}


def workload(case, width):
    total = 0
    for i in range(EVENTS):
        for j in range(width):
            total = (total * 33 + i + j + 1) % 1000003
    return dict(case=case, width=width, answer=total, yields=0, events=EVENTS)


def render(name, spec, rounds, warmup):
    if name == "host.c":
        template = Path(__file__).parent / "async-src/host.c.in"
        return template.read_text().replace("@WARMUP@", str(warmup)).replace(
            "@ROUNDS@", str(rounds)).replace("@ANSWER@", str(spec["answer"]))
    direct = spec["case"] == "direct"
    setup, emit = [], []
    for j in range(1, spec["width"] + 1):
        statement = f"h=(h*33+x+{j})%1000003;"
        if name == "main.nx":
            setup.append(f"s.subscribe(x=>this.record(x+{j}));")
            emit.append(f"this.record(i+{j});")
            continue
        decl, call = {
            "main.cpp": ("auto f@=[&](int x){BODY};", "f@(i);"),
            "main.rs": ("let f@=|h:i64,x:i64|(h*33+x+OFFSET)%1000003;", "h=f@(h,i);"),
            "main.go": ("f@:=func(x int){BODY};", "f@(i);"),
            "main.ts": ("const f@=(x:number)=>{BODY};", "f@(i);"),
            "main.cs": ("void F@(long x){BODY}", "F@(i);"),
        }[name]
        setup.append(decl.replace("@", str(j)).replace("BODY", statement).replace("OFFSET", str(j)))
        emit.append(statement.replace("+x+", "+i+") if direct else call.replace("@", str(j)))
    if name == "main.nx":
        start = "" if direct else "let s=new Subject<int>();" + "\n".join(setup)
        body = "\n".join(emit) if direct else "s.next(i);"
        return f"""class App {{
  private total: int;
  record(x:int):void {{this.total=(this.total*33+x)%1000003;}}
  run() {{
    this.total=0;
    {start}
    for(let i=0;i<{EVENTS};i=i+1){{{body}}}
    return double(this.total);
  }}
}}"""
    template = {
        "main.cpp": """#include <chrono>
#include <cstdio>
static volatile long long seed;
long long batch(){long long h=seed; SETUP for(int i=0;i<EVENTS;i++){EMIT}return h;}
int main(){long long sum=0; for(int w=0;w<WARM;w++)if(batch()!=ANSWER)return 1;
auto t=std::chrono::steady_clock::now(); for(int r=0;r<ROUNDS;r++)sum+=batch();
printf("%lld %lld\\n",sum,(long long)std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-t).count());}""",
        "main.rs": """fn batch()->i64{let mut h:i64=std::hint::black_box(0); SETUP for i in 0..EVENTS{EMIT} h}
fn main(){for _ in 0..WARM{assert_eq!(batch(),ANSWER);}
let t=std::time::Instant::now();let mut sum:i64=0;
for _ in 0..ROUNDS{sum+=batch();}println!("{} {}",sum,t.elapsed().as_nanos());}""",
        "main.go": """package main
import ("fmt";"time")
func batch()int{h:=0; SETUP for i:=0;i<EVENTS;i++{EMIT}; return h}
func main(){sum:=0;for w:=0;w<WARM;w++{if batch()!=ANSWER{panic("warmup")}}
t:=time.Now();for r:=0;r<ROUNDS;r++{sum+=batch()};fmt.Println(sum,time.Since(t).Nanoseconds())}""",
        "main.cs": """using System;
using System.Diagnostics;
class App{static long Batch(){long h=0; SETUP for(long i=0;i<EVENTS;i++){EMIT}return h;}
static void Main(){long sum=0;for(int w=0;w<WARM;w++)if(Batch()!=ANSWER)throw new Exception();
long t=Stopwatch.GetTimestamp();for(int r=0;r<ROUNDS;r++)sum+=Batch();
long ns=Stopwatch.GetElapsedTime(t).Ticks*100;Console.WriteLine($"{sum} {ns}");}}""",
        "main.ts": """declare const process:{hrtime:{bigint():bigint}};
function batch(){let h=0; SETUP for(let i=0;i<EVENTS;i++){EMIT}return h;}
let sum=0;for(let w=0;w<WARM;w++)if(batch()!==ANSWER)throw Error("warmup");
const t=process.hrtime.bigint();for(let r=0;r<ROUNDS;r++)sum+=batch();
console.log(sum,String(process.hrtime.bigint()-t));""",
    }[name]
    for key, value in dict(SETUP="" if direct else "\n".join(setup), EMIT="\n".join(emit),
                           WARM=warmup, ROUNDS=rounds, EVENTS=EVENTS, ANSWER=spec["answer"]).items():
        template = template.replace(key, str(value))
    return template
