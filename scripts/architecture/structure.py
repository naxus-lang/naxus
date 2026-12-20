"""Find feature entry points, tests and ADRs, or inspect a Cargo package."""
import argparse
import json

from inventory import ADR, collect, metadata

KINDS = ("implementation", "tests", "adr")


def select(data, feature, package, kind=None):
    if kind and not feature:
        raise ValueError(f"--{kind} requires a feature")
    if feature:
        entries = []
        for entry in data["features"][feature]:
            if package and entry["package"] != package:
                continue
            if kind:
                entry = {key: entry[key] for key in ("package", "guide", "purpose", kind, "roles")}
                entry["roles"] = {kind: entry["roles"][kind]}
            entries.append(entry)
        if not entries:
            raise ValueError(f"no feature {feature} in package {package}")
        return {"feature": feature, "entries": entries}
    if package:
        return {"package": package, **data["packages"][package]}
    return {"packages": {name: details["dependencies"] for name, details in data["packages"].items()},
            "features": list(data["features"])}


def display(data):
    if "feature" in data:
        for entry in data["entries"]:
            print(entry["package"], entry["purpose"])
            for key in KINDS:
                if key not in entry:
                    continue
                print(" ", key)
                for role, path in zip(entry["roles"][key], entry[key]):
                    if key == "adr":
                        path = path.replace(ADR, "naxus-docs/adr/compiler/")
                    print(f"    {role}: {path}")
    elif "package" in data:
        print(data["package"], "->", ", ".join(data["dependencies"]) or "(no workspace dependencies)")
        for path, count in data["directories"].items():
            print(" ", path, count)
        for path in data["unit_files"]:
            print("  unit", path)
        for name, path in data["specs"].items():
            print("  spec", name, path)
    else:
        for name, deps in data["packages"].items():
            print(name, "->", ", ".join(deps) or "(no workspace dependencies)")
        print("Features", " ".join(data["features"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feature", nargs="?")
    parser.add_argument("--package", help="inspect a package or restrict a feature to it")
    scope = parser.add_mutually_exclusive_group()
    for kind in KINDS:
        scope.add_argument("--" + kind, dest="kind", action="store_const", const=kind,
                           help=f"show only {kind} links for a feature")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = select(collect(metadata()), args.feature, args.package, args.kind)
    except KeyError as e:
        parser.error(f"unknown feature or package {e}")
    except ValueError as e:
        parser.error(str(e))
    if args.json:
        print(json.dumps(data, ensure_ascii=False, sort_keys=True))
    else:
        display(data)


if __name__ == "__main__":
    main()
