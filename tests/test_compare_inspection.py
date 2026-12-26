"""耗时改善不能抵消隐患漏检，也不能只统计成功样本。"""
import json

import pytest

from scripts.backend.compare_inspection import paired_comparison


def sample(folder, key, seconds, labels, **changes):
    final = {"labels": labels, "verdict": "不合规" if labels else "无法判断"}
    trace = dict(inspectionType="sprinkler", version=folder.name, stages=[], summary={"final": final})
    result = {"trace": trace, "sha256": key, "seconds": seconds, **changes}
    (folder / (key + ".json")).write_text(json.dumps(result), encoding="utf-8")


def test_paired_comparison_keeps_regressions_even_with_equal_totals(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    cases = [dict(id=k, sha256=k, branch="sprinkler", hazards=["A"]) for k in ("a", "b")]
    sample(old, "a", 10, ["A"])
    sample(old, "b", 10, [])
    sample(new, "a", 12, ["B"])
    sample(new, "b", 2, ["A"])
    result = paired_comparison(cases, old, new)
    assert result["time_saved_pct"] == 30 and result["slower"] == ["a"]
    assert result["candidate"]["seconds"] == {"total": 14, "median": 7, "p95": 12}
    regression, = result["needs_review"]
    assert regression["id"] == "a" and regression["lost"] == ["A"] and regression["added"] == ["B"]


@pytest.mark.parametrize("seconds,digest", [(0, "a"), (float("nan"), "a"), (True, "a"), (1, None), (1, "b")])
def test_no_speed_claim_with_unmatched_samples(tmp_path, seconds, digest):
    sample(tmp_path, "a", seconds, [], sha256=digest)
    with pytest.raises(ValueError):
        paired_comparison([dict(id="a", sha256="a", branch="sprinkler", hazards=[])], tmp_path, tmp_path)
