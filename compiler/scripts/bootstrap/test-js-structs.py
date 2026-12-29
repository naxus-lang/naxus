"""Compare scalar struct returns and local updates through the public SDK."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


FIXTURE = Path(__file__).with_name("fixtures") / "js-structs"
PROFILES = (("debug", ()), ("release", ("--release",)))
EXPECTED = """9007199254740993
9007199254740994
0
ok
0
failed
0
ok
-17
-9223372036854775808
9223372036854775807
limits
255
-2147483648
4294967295
18446744073709551615
2.5
"""


def verify(cli, work, target):
    shutil.copytree(FIXTURE, work)
    (work / "naxus.toml").write_text('name="probe"\nversion="1"\ntype="application"\n'
                                     f'entry="main.nx"\ntarget="{target}"\n')

    def run(*args, status=0):
        result = subprocess.run(args, cwd=work, capture_output=True, text=True, timeout=30)
        assert result.returncode == status, result
        return result.stdout + result.stderr

    run(cli, "check")
    for profile, flags in PROFILES:
        run(cli, "build", *flags)
        out = work / "out" / profile
        command = [out / "probe"] if target == "native" else ["node", out / "main.mjs"]
        actual = run(*command)
        assert actual == EXPECTED, (target, profile, actual)
        print(target, profile, "scalar struct returns and independent updates passed")

    if target == "js":
        # A fixed array is not a scalar slot. Reject it before publishing any output.
        (work / "packet.nx").write_text("struct Packet { valid: boolean; bytes: Array<u8, 4>; }")
        (work / "main.nx").write_text("""import { Packet } from './packet.nx';
class App {
  read(): Packet { return new Packet { valid: true, bytes: [u8(1), 2, 0xff, 0b11] }; }
  run() { let p = this.read(); if (p.valid) { console.log(p.bytes[0]); } return 0.0; }
}""")
        checked = run(cli, "check", status=1)
        assert "NX2603 unsupported JS operation: inline:ba4; (Packet)" in checked, checked
        for profile, flags in PROFILES:
            output = work / "out" / profile / "main.mjs"
            prior = output.read_bytes()
            assert run(cli, "build", *flags, status=1) == checked
            assert output.read_bytes() == prior


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        for target in ("native", "js"):
            verify(sdk / "bin/naxus", Path(tmp).resolve() / target, target)
