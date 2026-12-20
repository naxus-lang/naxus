"""Time the entire path from generated source to a runnable single file."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from adapter import HERE, build, digest, native_links, script
from measure import number, require
from programs import expected, filename, generate, source

STANDARD = ("naxus", "c", "cpp", "rust", "go")
ALL = STANDARD + ("typescript", "csharp", "java")
TOOLS = {"go": ("go@1.26.12",), "typescript": ("npm:typescript@5.9.3", "node@26.15.1"),
         "csharp": ("dotnet@10.0.405",), "java": ("java@graalvm-community-25.0.2",)}

FORMATS = {"naxus": "LLVM + clang -O2", "rust": "rustc -O", "go": "go build",
           "c": "clang -O2（単一翻訳単位）",
           "cpp": "clang++ -std=c++23 -O2（単一翻訳単位）", "typescript": "tsc + Node.js SEA",
           "csharp": ".NET Release 自己完結・単一ファイル",
           "java": "javac + GraalVM Native Image -O2"}


def call(folder, *args):
    p = subprocess.run(args, cwd=folder, text=True, capture_output=True, timeout=1200)
    require(p.returncode == 0, f"{args}: {p.returncode}\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    return p


def rid():
    system = {"Darwin": "osx", "Linux": "linux"}[platform.system()]
    cpu = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64"}[platform.machine()]
    return system + "-" + cpu


def commands(lang, root, cc, compiler, repo, incremental):
    if lang == "naxus":
        yield [compiler, "compile", "main.nx", "-o", "app.ll"] + (["--incremental"] if incremental else [])
        yield [cc, "-Wno-override-module", "-O2", "app.ll", *native_links(repo, root/"app.ll"), "-o", "App"]
    elif lang == "rust":
        yield ["rustc", "--edition=2024", "-O", "main.rs", "-o", "App"]
    elif lang == "c":
        yield [cc, "-O2", "main.c", "-o", "App"]
    elif lang == "cpp":
        yield [Path(cc).with_name("clang++"), "-std=c++23", "-O2", "main.cpp", "-o", "App"]
    elif lang == "go":
        yield ["go", "build", "-o", "App", "."]
    elif lang == "typescript":
        yield ["tsc", "-p", "."]
        yield ["node", "--build-sea", "sea.json"]
        if sys.platform == "darwin":
            yield ["codesign", "--sign", "-", "App"]
    elif lang == "java":
        yield ["javac", "-proc:none", "-d", "classes", "@sources.txt"]
        yield ["native-image", "--no-fallback", "-O2", "-cp", "classes", "Main", "-o", "App"]
    elif lang == "csharp":
        yield ["dotnet", "publish", "App.csproj", "--no-restore", "-c", "Release", "-r", rid(),
               "--self-contained", "true", "-o", "dist", "-p:UseSharedCompilation=false"]


def verify(exe, cwd, answer, rss=None):
    cmd = [rss, exe] if rss else [exe]
    start = perf_counter_ns()
    p = call(cwd, *cmd)
    elapsed = (perf_counter_ns() - start)/1e6
    require(p.stdout.strip() == answer, f"{exe}: expected {answer}, found {p.stdout[:100]}")
    return number(p.stderr, "rss_bytes") if rss else elapsed


def trial(args, root, lang, size, tools, index):
    cc, compiler, repo, rss = tools
    generate(root, lang, size, args.steps, args.rounds)
    if lang == "csharp":
        call(root, "dotnet", "restore", "App.csproj", "-r", rid())
    exe = root / ("dist/App" if lang == "csharp" else "App")
    samples = {}
    answer = args.answers[size][0]
    for mode in (["full", "unchanged", "edit"] if args.edits else ["full"]):
        if mode == "edit":
            (root/filename(lang, size-1)).write_text(
                source(lang, size-1, size, args.steps, args.rounds, 1))
            answer = args.answers[size][1]
        start = perf_counter_ns()
        for cmd in commands(lang, root, cc, compiler, repo, args.edits):
            call(root, *cmd)
        elapsed = (perf_counter_ns() - start)/1e6
        require(exe.is_file() and os.access(exe, os.X_OK), f"missing executable: {exe}")
        with TemporaryDirectory(dir=root.parent) as isolated:
            # Verify without adjacent JS, DLLs or project files.
            standalone = Path(isolated)/"App"
            shutil.copy2(exe, standalone)
            verify(standalone, isolated, answer)
            process = verify(standalone, isolated, answer)
            memory = verify(standalone, isolated, answer, rss)
        samples[mode] = dict(build_ms=elapsed, process_ms=process, rss_bytes=memory,
                             binary_bytes=exe.stat().st_size, output=answer)
        if args.keep and index == args.runs and mode == "full":
            dest = args.folder/str(size)/lang
            dest.mkdir(parents=True)
            shutil.copy2(exe, dest/"App")
    return samples


def display(lang):
    return {"naxus": "Naxus", "rust": "Rust", "go": "Go", "c": "C",
            "cpp": "C++", "typescript": "TypeScript", "csharp": "C#", "java": "Java"}[lang]


def markdown(data):
    title = {"standard": "通常比較", "all": "全言語比較", "custom": "個別指定"}[data["suite"]]
    rows = [f"# 実行ファイル完成までの言語別比較（{title}・{len(data['versions'])} 言語）", "",
            f"{data['system']} / {data['cpu']} / 予熱 {data['warmups']} 回後の {data['runs']} 回の中央値",
            "", "各ノードの加算は " + str(data["steps"]) + " 回、ルートの反復計算は " +
            str(data["rounds"]) + " 回です。実行時間には起動・結果出力・終了を含みます。",
            "実行時 RSS は別実行のピークです。各言語の配布形式はツールチェーン欄に記載します。",
            "", "| ファイル数 | 言語 | 条件 | 実行ファイル完成 (ms) | 実行 (ms) | RSS (MiB) | サイズ (B) | 検算値 |",
            "|---:|---|---|---:|---:|---:|---:|---:|"]
    for size, results in data["cases"].items():
        for lang, samples in results.items():
            for mode in samples[0]:
                def mid(key):
                    return median(s[mode][key] for s in samples)
                rows.append(f"| {size} | {display(lang)} | {mode} | {mid('build_ms'):,.2f} | "
                            f"{mid('process_ms'):.2f} | {mid('rss_bytes')/2**20:.2f} | "
                            f"{mid('binary_bytes'):,.0f} | {samples[0][mode]['output']} |")
    rows += ["", "## ツールチェーン", ""]
    for lang, version in data["versions"].items():
        rows.append(f"- {display(lang)}（{FORMATS[lang]}） {version}")
    rows += ["", "full は新しい作業ディレクトリからの生成です。依存パッケージの復元と入力生成は除きます。",
             "プロセスの初回起動を検証した後で実行時間と RSS を別々に取得します。"]
    if data["edits"]:
        rows.append("unchanged は変更なし、edit は末端 1 件の変更です。各言語で再利用できる工程が異なります。")
    return "\n".join(rows) + "\n"


def selection(all_languages, requested):
    if requested:
        return "custom", requested
    return ("all", ALL) if all_languages else ("standard", STANDARD)


def mise_tools(languages):
    return [tool for lang in languages for tool in TOOLS.get(lang, ())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=HERE.parent)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--sizes", type=int, nargs="+", default=[100])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="compare all eight languages")
    group.add_argument("--languages", nargs="+", choices=ALL)
    parser.add_argument("--mise", action="store_true", help="activate only selected toolchains")
    parser.add_argument("--steps", type=int, default=8)
    parser.add_argument("--rounds", type=int, default=1000000)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--edits", action="store_true")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    suite, args.languages = selection(args.all, args.languages)
    if min(args.sizes) < 1 or args.runs < 1 or args.steps < 1 or args.rounds < 0 or args.warmups < 0:
        parser.error("positive sizes, steps, runs and nonnegative rounds and warmups required")
    if any(len(set(values)) != len(values) for values in (args.sizes, args.languages)):
        parser.error("duplicate inputs")
    maximum = max(args.sizes) * (max(args.sizes)-1 + args.steps*(args.steps+1))//2
    if (maximum+1)*33+17 >= 2**53 or args.rounds >= 2**31:
        parser.error("input exceeds the common integer precision range")
    tools = mise_tools(args.languages)
    if args.mise and tools:
        # Resolve tools once, outside all timed intervals.
        flags = [arg for arg in sys.argv[1:] if arg != "--mise"]
        os.execvp("mise", ["mise", "exec", *tools, "--", "python3", "-B", __file__, *flags])
    args.answers = {n: [expected(n, args.steps, args.rounds, d) for d in (0, 1)] for n in args.sizes}
    repo = args.compiler.resolve()
    out = (args.out or repo/"out/perf").resolve()
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    args.folder = out/"languages"/label
    args.folder.mkdir(parents=True)
    os.environ.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
                      DOTNET_GENERATE_ASPNET_CERTIFICATE="false", GOWORK="off")
    cc = script(repo, "split_build").clang_path()
    compiler = None
    data = dict(id=label, suite=suite, system=platform.platform(), cpu=platform.machine(),
                runs=args.runs, warmups=args.warmups, steps=args.steps, rounds=args.rounds, edits=args.edits,
                versions={}, cases={}, harness={f: digest(HERE/f) for f in
                                               ("programs.py", "languages.py", "App.csproj")})
    if sys.platform == "darwin":
        data["cpu"] = call(repo, "sysctl", "-n", "machdep.cpu.brand_string").stdout.strip()
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        rss = work/"rss"
        call(work, cc, HERE/"rss.c", "-o", rss)
        for lang in args.languages:
            def version(tool, flag="--version"):
                return call(work, tool, flag).stdout.splitlines()[0]
            if lang == "naxus":
                compiler, _, info = build(repo, work, out)
                data["compiler"] = info
                text = info["commit"][:12] + " / " + version(cc)
            elif lang == "typescript":
                text = version("tsc") + " / Node " + version("node")
            elif lang == "java":
                text = version("javac") + " / " + version("native-image")
            elif lang == "go":
                text = version("go", "version")
            else:
                text = version({"rust":"rustc", "c":cc, "cpp":Path(cc).with_name("clang++"), "csharp":"dotnet"}[lang])
            data["versions"][lang] = text
        for size in args.sizes:
            cases = data["cases"][size] = {lang: [] for lang in args.languages}
            for i in range(1-args.warmups, args.runs+1):
                offset = (i+args.warmups-1) % len(args.languages)
                for lang in args.languages[offset:] + args.languages[:offset]:
                    with TemporaryDirectory(dir=work) as tmpdir:
                        samples = trial(args, Path(tmpdir), lang, size, (cc, compiler, repo, rss), i)
                    if i > 0:
                        cases[lang].append(samples)
                    print(size, lang, i if i > 0 else "warmup", round(samples["full"]["build_ms"], 2), flush=True)
            # Keep each completed size if a larger project exhausts a toolchain limit.
            (args.folder/"report.md").write_text(markdown(data))
            (args.folder/"report.json").write_text(json.dumps(data, indent=2)+"\n")
        print(args.folder/"report.md")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
