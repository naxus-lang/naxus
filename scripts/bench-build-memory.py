"""Sample aggregate RSS of an isolated driver process group; not a timing run."""
from pathlib import Path
from subprocess import check_output, Popen, run
from tempfile import TemporaryDirectory
import sys
from time import sleep
from di_tree import generate
from split_build import ROOT

size = int(sys.argv[1]) if len(sys.argv)>1 else 5000
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    generate(root,size,8)
    exe = root/"app"
    for jobs in (1,4,8):
        cmd = [sys.executable,"-B",ROOT/"scripts/split_build.py",root/"main.nx","-o",exe,
               "--cache",root/f"cache{jobs}","--jobs",str(jobs),"--parse-jobs",str(jobs),
               "--partition","di","-O2"]
        peak = 0
        samples = 0
        with Popen(cmd, start_new_session=True) as p:
            while p.poll() is None:
                rows = check_output(["ps","-axo","pgid=,rss="],text=True).splitlines()
                rss = sum(int(row.split()[1]) for row in rows if row.split()[0]==str(p.pid))
                peak = max(peak,rss)
                samples += 1
                sleep(0.01)
            assert p.returncode==0 and peak>0
        assert run([exe]).returncode==(size*(size-1)//2+36*size)%256
        print(f"{size} files jobs={jobs} samples={samples} peak={peak/1024:.1f} MiB",flush=True)
