"""Real loopback HTTP requests. A failed response aborts the run."""
import argparse
import csv
import math
import os
from pathlib import Path
import shutil
import socket
import statistics
import subprocess as sp
import time
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'benchmarks/http-src'


def build(out, nx, only, workers=None):
    out.mkdir(parents=True, exist_ok=True)
    def run(*cmd):
        sp.run(cmd, cwd=ROOT, check=True)
    if not nx:
        nx = out/'nx'
        with TemporaryDirectory() as tmp:
            entry = ROOT / 'examples/web/main.nx'
            if workers is not None:
                root = Path(tmp)
                for folder in ('packages', 'stdlib', 'examples/web'):
                    shutil.copytree(ROOT / folder, root / folder)
                config = root / 'examples/web/http-config.nx'
                text = config.read_text()
                assert text.count('this.http.limits(4,') == 1
                config.write_text(text.replace('this.http.limits(4,', f'this.http.limits({workers},'))
                entry = config.parent / 'main.nx'
            run('python3', '-B', 'scripts/build-web.py', entry, '-o', nx)
    run('go', 'build', '-o', out/'load', SRC/'load.go')
    servers = {'Naxus': [nx]}
    if only:
        return servers
    run('clang++', '-std=c++23', '-O3', '-pthread', SRC/'server.cpp', '-o', out/'cpp')
    run('rustc', '-O', SRC/'server.rs', '-o', out/'rs')
    run('go', 'build', '-o', out/'go', SRC/'server.go')
    run('tsc', '--strict', '--target', 'es2022', '--outDir', out, SRC/'server.ts')
    cs = out/'cs'
    cs.mkdir(exist_ok=True)
    for f in ('Program.cs', 'App.csproj'):
        shutil.copyfile(SRC/f, cs/f)
    (cs/'NuGet.Config').write_text('<configuration><packageSources><clear/></packageSources></configuration>')
    run('dotnet', 'build', cs/'App.csproj', '-c', 'Release', '--nologo')
    servers.update({'C++': [out/'cpp'], 'Rust': [out/'rs'], 'Go': [out/'go'],
                    'C#': ['dotnet', cs/'bin/Release/net10.0/App.dll'],
                    'TypeScript': ['node', out/'server.js']})
    return servers


def sample(pid):
    cpu, rss = sp.check_output(['ps', '-p', str(pid), '-o', 'time=,rss='], text=True).split()
    seconds = sum(float(t)*60**i for i, t in enumerate(reversed(cpu.split(':'))))
    return seconds, int(rss)/1024


def test(out, name, cmd, args, writer, db_env=None, *, pair=None):
    port = 19085 if db_env else 19084
    server = sp.Popen(cmd, cwd=out, env=db_env)
    try:
        for _ in range(200):
            assert server.poll() is None, name
            try:
                socket.create_connection(('127.0.0.1', port), .2).close()
                break
            except OSError:
                time.sleep(.025)
        else:
            raise TimeoutError(f'{name} failed to listen')
        for route in (['probe'] if db_env else args.routes):
            for count in args.clients:
                data = []
                for i in range(2 if pair else args.runs+1):
                    duration = args.ms if i else max(300, args.ms//2)
                    cpu, rss = sample(server.pid)
                    start = time.monotonic()
                    load_cmd = [out/'load', route, str(count), str(duration)]
                    if getattr(args, 'stagger', False):
                        load_cmd.append('--stagger')
                    with sp.Popen(load_cmd, stdout=sp.PIPE) as load:
                        while load.poll() is None:
                            time.sleep(.05)
                            rss = max(rss, sample(server.pid)[1])
                        assert load.returncode == 0, name
                        values = list(map(float, load.stdout.read().split()))
                    used = 100*(sample(server.pid)[0]-cpu)/(time.monotonic()-start)
                    if i:
                        assert server.poll() is None
                        row = [*values, round(used, 2), round(rss, 2)]
                        writer.writerow([name, route, count, pair or i, *row, 0])
                        data.append(row)
                print(name, route, count, *map(statistics.median, zip(*data)), flush=True)
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except sp.TimeoutExpired:
                server.kill()
                server.wait()
                raise


def target_summary(rows, target):
    """Count runs meeting every bound together, not independent medians."""
    p99_ms, rate, cpu = target
    groups = {}
    for row in rows:
        key = (row['language'], row['route'], int(row['clients']))
        passed, total = groups.get(key, (0, 0))
        ok = (not int(row['errors']) and float(row['p99_us']) <= p99_ms * 1000
              and float(row['req_s']) >= rate and float(row['cpu_pct']) <= cpu)
        groups[key] = (passed + ok, total + 1)
    return groups


def paired_summary(rows, runs):
    """Compare corresponding rounds, leaving each run's tail percentile intact."""
    groups = {}
    for row in rows:
        key = (row['route'], int(row['clients']))
        pair = int(row['run'])
        label = row['language']
        samples = groups.setdefault(key, {'baseline': {}, 'Naxus': {}})[label]
        if int(row['errors']) or pair in samples:
            raise ValueError(f'invalid sample: {key} {label} {pair}')
        samples[pair] = float(row['p99_us'])
    expected = set(range(1, runs + 1))
    for key, data in groups.items():
        before, after = data['baseline'], data['Naxus']
        if before.keys() != expected or after.keys() != expected:
            raise ValueError(f'incomplete pairs for {key}')
        wins = sum(after[i] < before[i] for i in expected)
        yield (*key, statistics.median(before.values()), statistics.median(after.values()), wins)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--out', type=Path, default=ROOT/'out/perf/http')
    compiler = p.add_mutually_exclusive_group()
    compiler.add_argument('--naxus', type=Path)
    compiler.add_argument('--workers', type=int, metavar='N', choices=range(1, 65))
    p.add_argument('--only-naxus', action='store_true')
    p.add_argument('--stagger', action='store_true',
                   help='Start connections in groups of 32 at 5 ms intervals before measurement')
    p.add_argument('--baseline', type=Path, help='Alternate the given Naxus server and the candidate')
    p.add_argument('--routes', choices=('health', 'wait'), nargs='+', default=['health', 'wait'])
    p.add_argument('--target', nargs=3, type=float, metavar=('MAX_P99_MS', 'MIN_RPS', 'MAX_CPU_PCT'),
                   help='Report how many trials met all three targets together')
    p.add_argument('--clients', type=int, nargs='+', default=[1, 32, 128])
    p.add_argument('--runs', type=int, default=3)
    p.add_argument('--ms', type=int, default=1000)
    a = p.parse_args()
    os.environ.update(DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1')
    out = a.out.resolve()
    if a.target and not all(math.isfinite(x) and x > 0 for x in a.target):
        p.error('targets must be finite and positive')
    if min(a.runs, a.ms, *a.clients) < 1:
        p.error('runs, ms and clients must be positive')
    if a.baseline:
        a.only_naxus = True
        baseline = a.baseline.resolve()
        if not baseline.is_file() or baseline == (a.naxus or out/'nx').resolve():
            p.error('baseline must be a separate existing executable')
    commands = build(out, a.naxus.resolve() if a.naxus else None, a.only_naxus, a.workers)
    with (out/'samples.csv').open('w') as fp:
        writer = csv.writer(fp)
        writer.writerow('language route clients run successes req_s p50_us p95_us p99_us cpu_pct rss_MiB errors'.split())
        if a.baseline:
            # New processes, equal warm-up, AB then BA. Keep the pair number in the CSV.
            variants = [('baseline', [baseline]), ('Naxus', commands['Naxus'])]
            for pair in range(1, a.runs + 1):
                for name, cmd in variants:
                    test(out, name, cmd, a, writer, pair=pair)
                variants.reverse()
        else:
            for name, cmd in commands.items():
                test(out, name, cmd, a, writer)
    if a.baseline:
        with (out/'samples.csv').open() as fp:
            for route, count, old, new, wins in paired_summary(csv.DictReader(fp), a.runs):
                print(f'{route} {count} p99 (ms) {old/1000:.4f} -> {new/1000:.4f}, '
                      f'improved in {wins}/{a.runs} pairs')

    if a.target:
        with (out/'samples.csv').open() as fp:
            results = target_summary(csv.DictReader(fp), a.target)
        for (name, route, count), (passed, total) in results.items():
            print(f'{name} {route} {count} met all targets in {passed}/{total} trials')
