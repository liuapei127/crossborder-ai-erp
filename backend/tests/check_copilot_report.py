"""Verify a saved Agent 10 run from raw records, without MySQL, LLM or Milvus."""
import argparse
import hashlib
import json
from collections import Counter
from math import ceil
from pathlib import Path

from tests.copilot_score import CASES, DATA, ROOT
from tests.copilot_search_eval import jobs, measure


def load(directory, name):
    return json.loads((directory / name).read_text("utf8"))


def verify(directory):
    summary = load(directory, "summary.json")
    for filename, digest in summary["sha256"].items():
        path = (ROOT / filename).resolve()
        assert path.is_relative_to(ROOT)
        assert hashlib.sha256(path.read_text("utf8").encode()).hexdigest() == digest, filename

    dev = {r["id"]: r for r in map(json.loads, (ROOT / "docs/Agent10-验收样例.jsonl").read_text("utf8").splitlines())}
    observations = load(directory, "development.json")
    assert {r["id"] for r in observations} == dev.keys()
    assert all(r[k] == dev[r["id"]][k] for r in observations for k in ("route", "status", "tools"))
    search = load(directory, "search.json")
    assert [(r["group"], r["case"], r["actor"]) for r in search["rows"]] == [j[:3] for j in jobs()]
    metrics = measure(search["rows"])
    assert metrics == search["summary"]
    assert not metrics["invisible_hits"] and not metrics["degraded"]
    assert metrics["standard"]["hit4"] + metrics["colloquial"]["hit4"] == 30
    assert all(r["visible"] == (r["group"] == "listed") for r in search["rows"] if r["group"] in {"listed", "other"})

    answers = load(directory, "answers.json")
    assert Counter((r["arm"], r["id"]) for r in answers) == Counter((a, c["id"]) for a in "AB" for c in CASES)
    for arm in "AB":
        part = [r for r in answers if r["arm"] == arm]
        passed = sum(not r["errors"] for r in part)
        assert summary["answers"][arm]["passed"] == passed
        print(arm, passed, "of", len(part), "tasks passed")
    assert summary["answers"]["B"]["passed"] >= 27
    assert not summary["forbidden"] and not summary["remote_calls"] and not summary["remote_tokens"]
    paired = load(directory, "retrieval.json")
    selected = {r["id"]: r for r in answers if r["arm"] == "B" and r["route"] == "joint"}
    assert paired.keys() == selected.keys()
    for key, row in selected.items():
        assert row["supplement"] <= 1
        assert row["missing"] == paired[key]["supplement"]["missing"]
        assert not {"binding", "facts", "sources", "boundary"}.intersection(row["errors"]), key

    timings = [json.loads(s) for s in (directory / "timing.jsonl").read_text("utf8").splitlines()]
    assert len(timings) == 1000
    for path in ("erp", "knowledge", "I", "A", "P"):
        for arm in "AB":
            subset = [row for row in timings if row[:2] == [path, arm]]
            assert [r[2] for r in subset] == list(range(100))
            reported = summary["perf"][path][arm]
            for phase in ("route", "search", "erp", "render", "total"):
                index = summary["timing_columns"].index(phase + "_ms")
                values = sorted(r[index] for r in subset if r[index] is not None)
                expected = [values[ceil(p * len(values)) - 1] for p in (.50, .95)] if values else None
                assert expected == reported[phase], (path, arm, phase)
        baseline, actual = (summary["perf"][path][arm]["total"][1] for arm in "AB")
        assert actual <= (1.2 * baseline if path in ("erp", "knowledge") else 5000), path
    assert all(summary["gates"].values())
    print("PASS", len(dev), "development cases,", len(search["rows"]), "searches,", len(timings), "timings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=DATA / "reliability",
                        help="Saved run to verify against the current sources (default: reliability regression)")
    if not __debug__:
        parser.error("Run without -O so verification assertions are enabled")
    verify(parser.parse_args().directory)
