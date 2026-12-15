"""Compare warm builds with the same inputs and linked behavior."""
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from split_build import Builder, ROOT

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    source = ROOT / "examples/bench/main.nx"
    exe = root / "bench"
    builder = Builder(ROOT / "target/release/naxus", root / "cache")
    for opt in ("-O0", "-O2"):
        rows = {True: [], False: []}
        for i in range(10):
            for cached in (bool(i%2), not bool(i%2)):
                stats = builder.build(source, exe, [ROOT/"runtime/naxus_rt.c"], opt=opt, cache_runtime=cached)
                assert run([exe]).returncode == 8
                if i:
                    assert stats["reused"] == 4
                    rows[cached].append(stats)
        for cached, values in rows.items():
            print(opt, "cached" if cached else "uncached", *(f"{k}={median(v[k] for v in values)/1e6:.2f}ms"
                  for k in ("objects", "link", "total")))
