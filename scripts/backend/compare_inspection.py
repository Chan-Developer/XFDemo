"""按同一份清单复算两个检测版本。评分只读结构化结果，标注不进入推理。"""
import argparse
import json
from collections import Counter
from pathlib import Path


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


def score(cases, directory):
    ids = [r["id"] for r in cases]
    if not ids or len(set(ids)) != len(ids) or len({r["sha256"] for r in cases}) != len(ids):
        raise ValueError("空清单或重复样本")
    rows = []
    versions = set()
    for case in cases:
        result = read(directory / (case["id"] + ".json"))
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("results", type=Path, nargs="+")
    args = parser.parse_args()
    manifest = read(args.cases)
    print(json.dumps([score(manifest, d) for d in args.results], ensure_ascii=False, indent=2))
