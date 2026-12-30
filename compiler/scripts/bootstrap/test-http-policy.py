"""The browser package owns HTTP semantics, including callback visibility."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "packages/@naxus/browser"
JS = ROOT / "runtime/js"


def check():
    client = (PACKAGE / "http-client.nx").read_text()
    package = "\n".join(path.read_text() for path in PACKAGE.glob("http*.nx"))
    errors = []
    for name in ("request", "write", "writeHeaders", "cancel", "count", "status", "body",
                 "contentType", "text", "segment"):
        if not re.search(rf"\b{name}\([^)]*\): \w+\s*\{{\s*[^\s}}]", client):
            errors.append(f"missing Naxus implementation of HttpClient.{name}")
    for literal in ("15000", '"no-store"', '"error"', '"same-origin"', '"GET"', '"HEAD"',
                    '"POST"', '"PUT"', '"DELETE"', '"XSRF-TOKEN"', '"x-xsrf-token"',
                    '"application/json"', "200", "300", "readSigned(", '"omit"', '"no-referrer"'):
        if literal not in package:
            errors.append(f"missing package rule {literal}")
    for path in (ROOT / "src/codegen/js").glob("*.nx"):
        if ".test." not in path.name and re.search(r"nxHttp|\bHttpClient\b", path.read_text()):
            errors.append(f"{path.name} selects HTTP directly")
    transport = re.compile(r"""\b15000\b|["'](?:same-origin|no-store|no-referrer|omit|GET|HEAD|POST|PUT|DELETE|application/json|x-xsrf-token|XSRF-TOKEN=?)["']|\bstatus\s*[<>]|\.every\(""")
    for path in JS.glob("*.mjs"):
        source = path.read_text()
        if path.name.startswith("nxHttp") or "fetch(" in source:
            for rule in sorted(set(transport.findall(source))):
                errors.append(f"{path.name} still owns {rule}")
    if errors:
        raise AssertionError("\n" + "\n".join(errors))
    print("HTTP rules in Naxus, no HTTP selection in JS codegen")


if __name__ == "__main__":
    check()
