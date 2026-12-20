"""Offline checks for preview source contents, local links and lock inventory."""
from pathlib import Path
import re
import sys

from release_privacy import check_data

errors = []
for name in ("LICENSE", "LICENSE-MIT", "LICENSE-APACHE", "THIRD_PARTY.md",
             "README.md", "README.ja.md", "Cargo.lock", "mise.lock"):
    if not Path(name).is_file():
        errors.append(name)
for name in ("README.md", "README.ja.md", "THIRD_PARTY.md", *Path("packages/@naxus").rglob("README.md")):
    path = Path(name)
    for url in re.findall(r'\]\(([^) ]+)\)', path.read_text()):
        if re.search(r'github.com/naxus-lang/naxus-(docs|kickstart)', url):
            errors.append(f"{name} links to a private repository")
        elif not url.startswith(("https://", "http://", "#")):
            if not (path.parent / url.split("#")[0]).exists():
                errors.append(f"{name} missing {url}")
locked = re.findall(r'name = "(.*?)"\nversion = "(.*?)"\nsource', Path("Cargo.lock").read_text())
listed = re.findall(r'^\| \[(.*?)\]\(.*?\) \| (.*?) \|', Path("THIRD_PARTY.md").read_text(), re.M)
if not locked or sorted(locked) != sorted(listed):
    errors.append("Refresh THIRD_PARTY.md from Cargo.lock")
if errors:
    sys.exit("\n".join(errors))
print(f"Preview links and {len(locked)} locked dependencies OK")

# Scan source files only. Local build outputs are deliberately outside the preview.
sensitive = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY|gh[pousr]_[A-Za-z0-9]{30,}|"
    rb"github_pat_[A-Za-z0-9_]{40,}|AKIA[A-Z0-9]{16}|sk-[A-Za-z0-9_-]{32,}|"
    rb"/(?:Users|home)/[^/\s]+/|://[^/\s:@]+:[^@/\s]+@"
)
for root in (".github", "backend", "src", "crates", "packages", "scripts",
             "runtime", "examples", "benchmarks", "tests"):
    for path in Path(root).rglob("*"):
        if "__pycache__" in path.parts:
            continue
        if path.is_symlink():
            sys.exit("Review symlink in preview sources")
        if path.is_file():
            data = path.read_bytes()
            check_data(data, 'preview sources')
            if sensitive.search(data):
                sys.exit("Review sensitive data in preview sources")
