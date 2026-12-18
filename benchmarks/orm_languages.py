"""Optional PostgreSQL comparison on the same isolated cluster and load driver."""
import argparse
import csv
import runpy
import shutil
import subprocess
from pathlib import Path
from http_languages import ROOT, test

cluster = runpy.run_path(str(ROOT/'scripts/test-web-pg.py'))['cluster']
src = ROOT/'benchmarks/orm-src'
parser = argparse.ArgumentParser()
parser.add_argument('--out', type=Path, default=ROOT/'out/perf/orm')
parser.add_argument('--runs', type=int, default=3)
parser.add_argument('--clients', type=int, nargs='+', default=[1, 8])
parser.add_argument('--ms', type=int, default=1000)
args = parser.parse_args()
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=True)
if not (out/'node_modules/@prisma/client').is_dir():
    raise SystemExit('Install dependencies in the output directory first. See benchmarks/README.md.')
for file in ('schema.prisma', 'orm.cjs'):
    shutil.copyfile(src/file, out/file)
subprocess.run(['node', 'node_modules/prisma/build/index.js', 'generate', '--schema', 'schema.prisma'],
               cwd=out, check=True)
subprocess.run(['python3', '-B', 'scripts/build-web.py', 'examples/web-pg/main.nx',
                '-o', out/'nx'], cwd=ROOT, check=True)
subprocess.run(['go', 'build', '-o', out/'load', ROOT/'benchmarks/http-src/load.go'], check=True)
with cluster() as (env, sql), (out/'samples.csv').open('w') as fp:
    writer = csv.writer(fp)
    writer.writerow('language route clients run successes req_s p50_us p95_us p99_us cpu_pct rss_MiB errors'.split())
    for name, cmd in [('Naxus', [out/'nx']), ('NestJS-Prisma', ['node', 'orm.cjs', 'prisma']),
                      ('NestJS-Drizzle', ['node', 'orm.cjs', 'drizzle'])]:
        test(out, name, cmd, args, writer, db_env=env)
