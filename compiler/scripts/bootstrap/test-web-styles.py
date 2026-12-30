"""Check the component stylesheet at its own source location."""
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory

WEB = runpy.run_path(str(Path(__file__).with_name("test-web-screens.py")))


def check(sdk, root):
    src = WEB["fixture"](root)
    owner = src / "shell.nx"
    sheet = src / "app.css"
    source = WEB["SHELL"].replace("templateUrl:", 'styleUrl: "./app.css", templateUrl:')
    owner.write_text(source)
    run = WEB["run"]

    def reject():
        reason = "missing or external Web CSS ./app.css"
        check = run(sdk, root, "check", error=reason)
        build = run(sdk, root, "build", error=reason)
        assert check == build, (check, build)
        assert f"{owner}\n1\n{source.index('styleUrl') + 1}\n" in check, check

    reject()
    sheet.write_text(".title { padding: 12px; }\n:host(.compact) .title { padding: 4px; }\n")
    run(sdk, root, "check")
    run(sdk, root, "build")
    sheet.unlink()
    reject()
    print("Web styleUrl initial failure, recovery and deletion matched check and build")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        check(Path(sys.argv[1]).resolve(), Path(temp).resolve())
