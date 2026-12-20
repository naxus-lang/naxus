"""Find feature entry points, tests and ADRs, or inspect a Cargo package."""
import argparse
import json

from inventory import collect, metadata


def select(data, feature, package):
    if feature:
        return {"feature": feature, "entries": data["features"][feature]}
    if package:
        return {"package": package, **data["packages"][package]}
    return {"packages": {name: details["dependencies"] for name, details in data["packages"].items()},
            "features": list(data["features"])}


def display(data):
    if "feature" in data:
        for entry in data["entries"]:
            print(entry["package"], entry["purpose"])
            for key in ("implementation", "tests", "adr"):
                for value in entry[key]:
                    print(" ", key, value)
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
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("feature", nargs="?")
    scope.add_argument("--package")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = select(collect(metadata()), args.feature, args.package)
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
