"""Read-only demo evaluation. Run from backend with python -m tests.copilot_search_eval OUTPUT."""
import argparse
import json
import math
from pathlib import Path
from time import perf_counter

import httpx

from tests.rag_eval_dataset import MANAGED_PAIRS
from tests.rag_holdout import NEGATIVES, POSITIVES, ROLE_CONTRASTS

ACTORS = {"采购": "u-buyer", "广告运营": "u-us-ads", "仓库": "u-warehouse",
          "财务": "u-finance", "客服/售后": "u-cs-amy"}


def jobs():
    for column, group in [(2, "standard"), (3, "colloquial")]:
        for num, case in enumerate(MANAGED_PAIRS, 1):
            yield group, num, "u-admin", case[0], case[1], case[column]
    for num, (title, heading, q) in enumerate(POSITIVES, 1):
        yield "holdout", num, "u-admin", title, heading, q
    for num, q in enumerate(NEGATIVES, 1):
        yield "negative", num, "u-admin", "", "", q
    for num, (title, listed, other) in enumerate(ROLE_CONTRASTS, 1):
        _, heading, q = next(row for row in POSITIVES if row[0] == title)
        for label, role in [("listed", listed), ("other", other)]:
            yield label, num, ACTORS[role], title, heading, q


def measure(rows):
    stats = {}
    for group in dict.fromkeys(row["group"] for row in rows):
        subset = [row for row in rows if row["group"] == group]
        times = sorted(row["ms"] for row in subset)
        n = len(subset)
        stats[group] = dict(n=n, candidates=sum(bool(row["count"]) for row in subset),
                            p95_ms=times[math.ceil(n * .95) - 1])
        if group != "negative":
            ranks = [r["rank"] for r in subset if r["rank"]]
            stats[group].update(top1=ranks.count(1), hit4=sum(r <= 4 for r in ranks),
                                hit5=len(ranks), mrr5=round(sum(1/r for r in ranks)/n, 4))
    stats["degraded"] = sum(r["backend"] != "milvus" or r["fallback"] for r in rows)
    stats["invisible_hits"] = sum(r["invisible_hits"] for r in rows)
    return stats


def run(output):
    output.mkdir(exist_ok=True, parents=True)
    rows, catalogs = [], {}
    with httpx.Client(base_url="http://127.0.0.1:8001/api/", trust_env=False, timeout=60) as api:
        health = api.get("health").raise_for_status().json()
        if health["database_target"] != "demo" or not health["demo"]:
            raise RuntimeError("Only the local demo may be evaluated")
        for group, num, actor, title, heading, q in jobs():
            headers = {"X-Demo-User": actor}
            if actor not in catalogs:
                docs = api.get("ai/knowledge/documents", headers=headers).raise_for_status().json()["items"]
                catalogs[actor] = {d["title"]: d["active"] for d in docs if not d["archived"] and not d["builtin"]}
            start = perf_counter()
            data = api.get("ai/knowledge/search", params={"q": q, "top_k": 5},
                           headers=headers).raise_for_status().json()
            ms = round(1000 * (perf_counter() - start), 2)
            assert data["query"] == q
            hits = data["hits"][:5]
            visible = catalogs[actor]
            # Compare every managed candidate with the actual role's catalog, not the audience in its draft.
            unexpected = sum(h["source_file"] not in {f"{name} · V{v}" for name, v in visible.items()}
                             for h in hits if h["chunk_id"].startswith("kb_"))
            rank = next((i for i, h in enumerate(hits, 1) if title and
                         h["source_file"].split(" · V")[0] == title and h["heading"].endswith(heading)), 0)
            rows.append(dict(group=group, case=num, actor=actor, rank=rank, count=len(hits),
                             visible=title in visible if title else None, invisible_hits=unexpected,
                             backend=data["rag_backend"], fallback=bool(data.get("partial_fallback")), ms=ms))
    summary = measure(rows)
    report = dict(chunks=health["rag_chunks"], versions=catalogs["u-admin"], summary=summary, rows=rows)
    (output / "search.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf8")
    print(summary)
    if summary["invisible_hits"] or summary["degraded"] or summary["standard"]["hit4"] + summary["colloquial"]["hit4"] < 30:
        raise SystemExit("Search gate failed. See search.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
