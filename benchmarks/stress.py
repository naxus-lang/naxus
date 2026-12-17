"""Build sensitivity within each toolchain, independently of the 8-language table."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import shutil
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from adapter import HERE, build, digest, native_links, script
from languages import call, verify
from measure import require
from stress_inputs import generics, graph, graph_answer


def cases():
    for lang in ("naxus", "rust"):
        for variant in ("reuse", "many", "lto"):
            yield lang, variant
    yield "rust", "derive"
    for lang in ("naxus", "rust", "cargo"):
        for variant in ("fan", "chain"):
            yield lang, variant


def commands(root, lang, variant, cc, compiler, repo):
    incremental = variant in ("fan", "chain")
    if lang == "cargo":
        yield ["cargo", "build", "--release", "--offline", "--locked", "--target-dir", "target"]
    elif lang == "rust":
        opts = ["-C", "incremental=cache"] if incremental else []
        if variant == "lto":
            opts += ["-C", "lto=fat"]
        yield ["rustc", "--edition=2024", "-Awarnings", "-C", "opt-level=2", *opts,
               "main.rs", "-o", "App"]
    else:
        yield [compiler, "compile", "main.nx", "-o", "app.ll"] + (["--incremental"] if incremental else [])
        opts = ["-flto=full"] if variant == "lto" else []
        yield [cc, "-Wno-override-module", "-O2", *opts, "app.ll",
               *native_links(repo, root/"app.ll"), "-o", "App"]


def trial(root, lang, variant, args, cc, compiler, repo, rss):
    incremental = variant in ("fan", "chain")
    if incremental:
        main, leaf = graph(root, lang, args.nodes, variant)
        if lang == "cargo":
            call(root, "cargo", "generate-lockfile", "--offline")
    else:
        answer = generics(root, lang, args.types, variant)
    exe = root/("target/release/app" if lang == "cargo" else "App")
    samples = {}
    for phase in (["full", "unchanged", "root", "bottom"] if incremental else ["full"]):
        if phase == "root":
            main.write_text(main.read_text().replace("x = 2;", "x = 3;"))
        if phase == "bottom":
            leaf.write_text(leaf.read_text().replace("x + 1", "x + 2"))
        if incremental:
            answer = graph_answer(args.nodes, variant, phase)
        steps = []
        start = perf_counter_ns()
        for cmd in commands(root, lang, variant, cc, compiler, repo):
            t = perf_counter_ns()
            call(root, *cmd)
            steps.append((perf_counter_ns()-t)/1e6)
        elapsed = (perf_counter_ns()-start)/1e6
        with TemporaryDirectory(dir=root.parent) as folder:
            standalone = Path(folder)/"App"
            shutil.copy2(exe, standalone)
            verify(standalone, folder, answer)
            process = verify(standalone, folder, answer)
            memory = verify(standalone, folder, answer, rss)
        samples[phase] = dict(build_ms=elapsed, commands_ms=steps, process_ms=process,
                              rss_bytes=memory, binary_bytes=exe.stat().st_size, output=answer)
    return samples


def reference(variant, phase):
    if variant in ("fan", "chain"):
        return variant, "full"
    return ("many" if variant in ("lto", "derive") else "reuse"), phase


def markdown(data):
    rows = data["cases"]
    lines = ["# ビルド条件ごとの測定", "",
             f'Naxus {data["compiler"]["commit"][:12]} / バイナリ {data["compiler"]["binary_sha256"][:12]}',
             f'{data["system"]} / {data["cpu"]} / 型・呼び出し各 {data["types"]} / 依存 {data["nodes"]} 個',
             f'予熱 {data["warmups"]} 回後の {data["runs"]} 回の中央値。倍率は同じ処理系内での比較です。',
             "many は reuse、derive と lto は many、各編集は同じ依存構成の初回が基準です。",
             "rust は rustc 単独、cargo は複数クレートです。derive は Rust のみです。", "",
             "| 処理系 | 条件 | 変更 | 完成 ms | 倍率 | 起動込み ms | 実行 RSS MiB | サイズ B | 検算値 |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for key in sorted(rows):
        lang, variant, phase = key.split("/")
        base = "/".join((lang, *reference(variant, phase)))
        def mid(metric, name=key):
            return median(s[metric] for s in rows[name])
        ms = mid("build_ms")
        lines.append(f"| {lang} | {variant} | {phase} | {ms:.2f} | {ms/mid('build_ms',base):.2f} | "
                     f"{mid('process_ms'):.2f} | {mid('rss_bytes')/2**20:.2f} | "
                     f"{mid('binary_bytes'):,.0f} | {rows[key][0]['output']} |")
    return "\n".join(lines + ["", *data["versions"].values(), ""])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, default=HERE.parent)
    p.add_argument("--out", type=Path)
    p.add_argument("--nodes", type=int, default=12)
    p.add_argument("--types", type=int, default=128)
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--warmups", type=int, default=1)
    args = p.parse_args()
    if args.nodes < 3 or args.types < 2 or args.runs < 1 or args.warmups < 0:
        p.error("nodes >= 3, types >= 2, runs >= 1, warmups >= 0")
    repo = args.compiler.resolve()
    out = (args.out or repo/"out/perf").resolve()
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    dest = out/"stress"/label
    dest.mkdir(parents=True)
    cc = script(repo, "split_build").clang_path()
    cpu = platform.machine()
    if platform.system() == "Darwin":
        cpu = call(repo, "sysctl", "-n", "machdep.cpu.brand_string").stdout.strip()
    data = dict(id=label, system=platform.platform(), cpu=cpu, nodes=args.nodes, types=args.types,
                runs=args.runs, warmups=args.warmups, cases={},
                versions={str(t):call(repo,t,"--version").stdout.splitlines()[0] for t in ("cargo","rustc",cc)},
                harness={f:digest(HERE/f) for f in ("stress_inputs.py","stress.py","languages.py","adapter.py","rss.c")})
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        compiler, _, data["compiler"] = build(repo, work, out)
        rss = work/"rss"
        call(work, cc, HERE/"rss.c", "-o", rss)
        order = list(cases())
        for i in range(args.warmups+args.runs):
            for lang, variant in order if i % 2 == 0 else reversed(order):
                with TemporaryDirectory(dir=work) as folder:
                    samples = trial(Path(folder), lang, variant, args, cc, compiler, repo, rss)
                print(i+1, lang, variant, round(samples["full"]["build_ms"], 2), flush=True)
                if i >= args.warmups:
                    for phase, sample in samples.items():
                        data["cases"].setdefault(f"{lang}/{variant}/{phase}", []).append(sample)
    (dest/"report.json").write_text(json.dumps(data, indent=2)+"\n")
    (dest/"report.md").write_text(markdown(data))
    print(dest/"report.md")


if __name__ == "__main__":
    main()
