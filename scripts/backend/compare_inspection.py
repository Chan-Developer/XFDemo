"""按同一份清单复算两个检测版本。评分只读结构化结果，标注不进入推理。"""
import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def evaluate(case, result):
    trace = result["trace"]
    if result.get("sha256", case["sha256"]) != case["sha256"]:
        raise ValueError("结果与原图不匹配：" + case["id"])
    routed = trace["inspectionType"] == case["branch"]
    # 路由拒判也必须进入分母，不能只统计产生了检查结论的图片。
    final = ({"labels": [], "verdict": "无法判断"} if trace["inspectionType"] == "unknown"
             else trace["summary"]["final"])
    labels = set(final["labels"])
    expected = set(case["hazards"])
    review = next((s["evidenceReview"] for s in reversed(trace["stages"]) if "evidenceReview" in s), {})
    checks = {c["label"]: c["state"] for c in review.get("checks", [])}
    # 不能用任意告警冲抵指定漏检，也不能把选择不作答算成正常。
    matched = labels & expected if routed else set()
    missed = expected - matched
    if not routed:
        reason = "类别错误"
    elif missed:
        reason = "、".join(f"{x}：{('未覆盖' if x not in checks else checks[x])}" for x in sorted(missed))
    elif labels - expected:
        reason = "存在额外告警"
    elif final["verdict"] == "无法判断":
        reason = "证据不足"
    else:
        reason = ""
    target = case.get("state")
    status = None
    if target:
        # 只读正式采信的目标状态。小阀、局部建议和常开/常闭牌不参与计分。
        rows = review.get("stateReadings", [])
        details = [r["result"].split("，挂牌")[0] for r in rows if r.get("result") and r["part"] == target["part"]]
        status = (routed and len(details) >= target["count"]
                  and all(target["value"] in v for v in details))
    return dict(id=case["id"], routed=routed, status=status, hit=sorted(matched), missed=sorted(missed),
                extra=sorted(labels - matched), reason=reason, undecided=final["verdict"] == "无法判断",
                negative_alert=bool(labels) if not expected else None,
                verdict=final["verdict"], seconds=result.get("seconds"))


def score(cases, directory, *, require_timings=False):
    ids = [r["id"] for r in cases]
    if not ids or len(set(ids)) != len(ids) or len({r["sha256"] for r in cases}) != len(ids):
        raise ValueError("空清单或重复样本")
    rows = []
    versions = set()
    for case in cases:
        result = read(directory / (case["id"] + ".json"))
        if require_timings:
            seconds = result.get("seconds")
            if (not result.get("sha256") or type(seconds) not in (float, int)
                    or not math.isfinite(seconds) or seconds <= 0):
                raise ValueError("配对比较需要原图摘要和有效耗时：" + case["id"])
        versions.add(result["trace"]["version"])
        rows.append(evaluate(case, result))
    if len(versions) != 1:
        raise ValueError("结果版本混用")
    counts = Counter()
    for row in rows:
        counts.update(images=1, routed=int(row["routed"]), undecided=int(row["undecided"]),
                      state_total=int(row["status"] is not None), state_correct=int(bool(row["status"])),
                      positives=int(bool(row["hit"] or row["missed"])), hit_images=int(bool(row["hit"])),
                      hit_items=len(row["hit"]), missed_items=len(row["missed"]),
                      negative_alerts=int(bool(row["negative_alert"])), negatives=int(row["negative_alert"] is not None))
    return {"version": versions.pop(), "metrics": dict(counts), "rows": rows}


def paired_comparison(cases, baseline, candidate):
    """逐图比较，拒绝删掉失败、超时或识别不出的样本后再计算提速。"""
    old, new = [score(cases, folder, require_timings=True) for folder in (baseline, candidate)]
    for report in (old, new):
        elapsed = sorted(row["seconds"] for row in report["rows"])
        report["seconds"] = {
            "median": round(median(elapsed), 2),
            "total": round(sum(elapsed), 2),
            "p95": elapsed[math.ceil(.95 * len(elapsed)) - 1],
        }
    slower, regressions = [], []
    for before, after in zip(old["rows"], new["rows"]):
        assert before["id"] == after["id"]
        if after["seconds"] > before["seconds"]:
            slower.append(after["id"])
        lost = sorted(set(before["hit"]) - set(after["hit"]))
        added = sorted(set(after["extra"]) - set(before["extra"]))
        lost_route = before["routed"] and not after["routed"]
        lost_state = bool(before["status"] and not after["status"])
        abstained = not before["undecided"] and after["undecided"]
        if lost or added or lost_route or lost_state or abstained:
            regressions.append(dict(id=after["id"], lost=lost, added=added, lost_route=lost_route,
                                    lost_state=lost_state, new_undecided=abstained))
    ratio = sum(x["seconds"] for x in new["rows"]) / sum(x["seconds"] for x in old["rows"])
    return dict(baseline=old, candidate=new, time_saved_pct=round(100 * (1 - ratio), 2),
                slower=slower, needs_review=regressions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("results", type=Path, nargs="+")
    parser.add_argument("--paired", action="store_true", help="严格比较两个结果目录的同图耗时与退化项")
    args = parser.parse_args()
    manifest = read(args.cases)
    if args.paired and len(args.results) != 2:
        parser.error("--paired 需要基线、候选两个结果目录")
    output = (paired_comparison(manifest, *args.results) if args.paired
              else [score(manifest, d) for d in args.results])
    print(json.dumps(output, ensure_ascii=False, indent=2))
