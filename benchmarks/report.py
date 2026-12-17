"""Small samples are advisory. Strict checks apply to deterministic changes."""
from collections import Counter
from statistics import median


def verdict(key, before, after, rules, paired=True):
    a, b = median(before), median(after)
    delta = b - a
    if key not in rules:
        return "REVIEW" if delta > 0 else "OK"
    warn, review, floor = rules[key]
    if delta <= floor or delta * 100 < warn * a:
        return "OK"
    if min(len(before), len(after)) < 5:
        return "RECHECK"
    if paired:
        diffs = [y-x for x, y in zip(before, after)]
        center = median(diffs)
        noise = median(abs(v-center) for v in diffs)
        reliable = center > max(floor, 2*noise) and sum(v > 0 for v in diffs) >= 0.8*len(diffs)
    else:
        # Historical comparisons are unpaired and cannot isolate host load.
        noise = sum(median(abs(v-median(s)) for v in s) for s in (before, after))
        reliable = delta > 2*noise
    if not reliable:
        return "RECHECK"
    return "REVIEW" if delta * 100 >= review * a else "WARN"


def compare(data):
    result = []
    target = data["target"]["cases"]
    base = data.get("baseline", {}).get("cases", {})
    if base and set(base) != set(target):
        raise ValueError("different workloads")
    for name, case in target.items():
        old = base.get(name, {})
        prior = old.get("samples", {})
        if old and set(prior) != set(case["samples"]):
            raise ValueError(f"{name}: different metric sets")
        for key, samples in case["samples"].items():
            if "." in key:
                continue
            before = prior.get(key)
            status = verdict(key, before, samples, data["rules"], data["paired"]) if before else "MEASURED"
            result.append([name, key, median(before) if before else None, median(samples), status])
        if old:
            for key in ("libraries", "undefined"):
                added = set(case["details"].get(key, [])) - set(old["details"].get(key, []))
                for symbol in sorted(added):
                    result.append([name, f"{key} +{symbol}", 0, 1, "REVIEW"])
            if old["details"].get("output") != case["details"].get("output"):
                raise ValueError(f"{name}: program output changed")
    return result


def markdown(data):
    env = data["environment"]
    target = data["target"]
    base = data.get("baseline")
    counts = Counter(row[-1] for row in data["summary"])
    lines = ["# Naxus 性能測定", "", " / ".join(f"**{k}** {n} 件" for k, n in counts.items()),
             "", f"- 測定 ID `{data['id']}`（{data['mode']}）",
             f"- 作業ツリー `{target['commit'][:12]}`（バイナリ `{target['binary_sha256'][:12]}`）"]
    if base:
        lines.append(f"- 比較元 `{base['commit'][:12]}`（バイナリ `{base['binary_sha256'][:12]}`）")
    lines += [f"- {env['system']} / {env['cpu']} / {env['clang']}",
              f"- release / ネイティブ生成時は -O2 / 予熱 2 回後の {data['runs']} 回の中央値（RSS は最大 5 回）",
              "", "RECHECK は標本不足やばらつきによる再測定、WARN は警告、REVIEW は要調査です。",
              "runtime_ms は反復全体の時間です。確保量には予熱 100 回を含みます。max_frame_bytes は単一関数の値です。"]

    def table(rows):
        lines.extend(["", "| 入力 | 指標 | 比較元 | 作業ツリー | 増減率 | 判定 |",
                      "|---|---|---:|---:|---:|---|"])
        for name, key, a, b, status in rows:
            fmt = ",.3f" if key.endswith("_ms") else ",.0f"
            old = "—" if a is None else format(a, fmt)
            change = f"{(b/a-1)*100:+.2f}%" if a else "—"
            lines.append(f"| {name} | {key} | {old} | {format(b, fmt)} | {change} | {status} |")

    flagged = [row for row in data["summary"] if row[-1] in ("REVIEW", "WARN", "RECHECK")]
    if flagged:
        lines.extend(["", "## 確認が必要な項目"])
        table(flagged)
    for name, case in target["cases"].items():
        lines.extend(["", f"## {name}"])
        stats = data["inputs"]["generated"].get(name)
        if stats:
            lines.extend(["", f"{stats['files']:,} ファイル / {stats['lines']:,} 行 / "
                          f"依存 {stats['imports']:,} 件 / 編集先の直接参照元 {stats['direct_callers']:,} 件"])
        count = case["details"].get("iterations")
        if count:
            lines.extend(["", f"1 標本あたり {count:,} 回実行"])
        table(row for row in data["summary"] if row[0] == name)
        for mode in ("full", "edit"):
            phases = [f"{k.split('.')[1][:-3]} {median(v):.3f}"
                      for k, v in case["samples"].items() if k.startswith(mode + ".")]
            lines.extend(["", f"作業ツリーの {mode} 工程別中央値（ms） " + " / ".join(phases)])
    return "\n".join(lines) + "\n"
