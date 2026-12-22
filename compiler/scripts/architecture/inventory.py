"""Collect compiler structure from Cargo, the source tree and short feature guides."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
ADR = "https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/"


def metadata():
    return json.loads(subprocess.check_output(
        ["cargo", "metadata", "--format-version=1", "--locked"], cwd=ROOT
    ))


def relative(path):
    if path.is_relative_to(ROOT.parent / ".github/scripts/release"):
        return "../" + path.relative_to(ROOT.parent).as_posix()
    return path.relative_to(ROOT).as_posix()


def guide_links(guide, text):
    links = {"implementation": [], "tests": [], "adr": []}
    roles = {kind: [] for kind in links}
    for role, target in re.findall(r"\[([^\]]*)\]\(([^)]+)\)", text):
        if not role.strip():
            raise ValueError(f"{guide}: missing role for {target}")
        if target.startswith(ADR):
            name = target[len(ADR):]
            docs = ROOT.parents[1] / "naxus-docs"
            if (not re.fullmatch(r"\d{4}-[\w-]+\.md", name)
                    or docs.is_dir() and not (docs / "adr/compiler" / name).is_file()):
                raise ValueError(f"{guide}: invalid ADR {name}")
            roles["adr"].append(role.strip())
            links["adr"].append(target)
            continue
        path = (guide.parent / target).resolve()
        if not path.is_file():
            raise ValueError(f"{guide}: missing {target}")
        test = (path.name.endswith((".test.rs", ".spec.rs", ".test.nx", ".spec.nx"))
                or path.name.startswith(("check-", "test-")))
        kind = "tests" if test else "implementation"
        links[kind].append(relative(path))
        roles[kind].append(role.strip())
    for kind, paths in links.items():
        if not paths:
            raise ValueError(f"{guide}: missing {kind} link")
    return {**links, "roles": roles}


def guides(root):
    # One section per feature. Multiple layers may contribute to the same name.
    for guide in sorted(root.rglob("README.md")):
        sections = re.split(r"^## ([a-z][a-z0-9_]*)\s*$", guide.read_text(), flags=re.M)
        if len(sections) == 1:
            raise ValueError(f"{guide}: expected a feature heading")
        for name, body in zip(sections[1::2], sections[2::2]):
            lines = body.strip().splitlines()
            if not lines:
                raise ValueError(f"{guide}: empty feature {name}")
            yield name, {"guide": relative(guide), "purpose": lines[0],
                         **guide_links(guide, body)}


def collect(graph):
    packages = {}
    features = {}
    members = {p["id"]: p for p in graph["packages"] if p["id"] in graph["workspace_members"]}
    edges = {n["id"]: n["dependencies"] for n in graph["resolve"]["nodes"]}
    for key, package in sorted(members.items(), key=lambda item: item[1]["name"]):
        name = package["name"]
        root = Path(package["manifest_path"]).parent
        source = root / "src"
        files = sorted(source.rglob("*.rs"))
        units = [p for p in files if p.name.endswith(".test.rs")]
        modules = Counter(relative(p.parent) for p in files if not p.name.endswith(".test.rs"))
        packages[name] = {
            "root": relative(root),
            "dependencies": sorted(members[i]["name"] for i in edges[key] if i in members),
            "directories": dict(sorted(modules.items())),
            "unit_files": [relative(p) for p in units],
            "specs": {t["name"]: relative(Path(t["src_path"]))
                      for t in package["targets"] if "test" in t["kind"]},
        }
        for feature, entry in guides(source):
            features.setdefault(feature, []).append({"package": name, **entry})
    source = ROOT / "src"
    files = sorted(source.rglob("*.nx"))
    packages["naxus-self"] = {
        "root": ".", "dependencies": [],
        "directories": dict(Counter(relative(p.parent) for p in files if not p.name.endswith(".test.nx"))),
        "unit_files": [relative(p) for p in files if p.name.endswith(".test.nx")],
        "specs": {relative(p): relative(p) for p in sorted((source.parent / "spec").rglob("*.spec.nx"))},
    }
    for feature, entry in guides(source):
        features.setdefault(feature, []).append({"package": "naxus-self", **entry})
    return {"packages": packages, "features": dict(sorted(features.items()))}
