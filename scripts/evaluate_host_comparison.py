"""Compare matched A/B/C host trials without sending documents or prompts anywhere."""
import argparse
import json
import math
from pathlib import Path
from statistics import median

GROUPS = ("A", "B", "C")
FIXED = ("host", "model", "corpus", "grants", "question", "budget")
CHECKS = ("correct", "supported", "scope_ok", "version_ok")


def summarize(rows):
    cases, sessions, hosts = {}, set(), set()
    for index, row in enumerate(rows, 1):
        def require(condition):
            if not condition:
                raise ValueError(f"第 {index} 条记录缺少必要字段、值非法，或存在重复会话、重复分组。")

        require(isinstance(row, dict))
        for key in (*FIXED, "case", "session", "layout"):
            require(isinstance(row.get(key), str) and row[key].strip())
        hosts.add((row["host"], row["model"]))
        group = row.get("group")
        require(group in GROUPS and row["session"] not in sessions)
        sessions.add(row["session"])
        case = cases.setdefault(row["case"], {})
        require(group not in case)
        require(all(type(row.get(key)) is bool for key in CHECKS))
        require(type(row.get("seconds")) in (int, float) and math.isfinite(row["seconds"]) and row["seconds"] >= 0)
        for key in ("tool_calls", "search_calls"):
            require(type(row.get(key)) is int and row[key] >= 0)
        require(row["search_calls"] <= row["tool_calls"] and (group == "C") == (row["search_calls"] > 0))
        require("tokens" in row and (row["tokens"] is None or type(row["tokens"]) is int and row["tokens"] >= 0))
        case[group] = row
    if len(hosts) != 1:
        raise ValueError("每次仅比较同一宿主和回答模型，记录不能为空。")
    for case in cases.values():
        if case.keys() != set(GROUPS) or any(len({r[k] for r in case.values()}) != 1 for k in FIXED):
            raise ValueError("每个任务都需要相同条件下各一份 A、B、C 记录。")
        if case["B"]["layout"] != case["C"]["layout"]:
            raise ValueError("B 和 C 必须复用同一整理结果。")

    output = {}
    for group in GROUPS:
        items = [case[group] for case in cases.values()]
        unknown = sum(i["tokens"] is None for i in items)
        output[group] = dict(
            cases=len(items), passed=sum(all(i[k] for k in CHECKS) for i in items),
            failures={k: sum(not i[k] for i in items) for k in CHECKS},
            median_seconds=median(i["seconds"] for i in items),
            tool_calls=sum(i["tool_calls"] for i in items), search_calls=sum(i["search_calls"] for i in items),
            unknown_usage=unknown, total_tokens=None if unknown else sum(i["tokens"] for i in items),
        )
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Local UTF-8 JSONL, one fresh host session per line.")
    args = parser.parse_args()
    try:
        records = [json.loads(line) for line in args.input.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        print(json.dumps(summarize(records), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
