"""Opt-in paired benchmark on the guarded pytest MySQL schema, with no remote models."""
import hashlib
import importlib.util
import json
import math
import os
import re
import socket
import subprocess
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path
from time import perf_counter

import pytest
from langgraph.graph import StateGraph
from sqlalchemy import delete, event, func, select

from app.ai import registry
from app.ai.copilot import evidence
from app.ai.graphs import copilot_graph as current
from app.ai.rag import library
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import get_current_user
from app.models.entities import AdDailyFact, FinancialTransaction as Tx, SalesOrder, SalesOrderItem
from tests.copilot_cases import CASES as DEV, client
from tests.copilot_score import ADS, BOOKS, CASES, DATA, END, ROOT, RULES, STOCK, score
from tests.copilot_search_eval import jobs, measure

BASE = "ff4bab82725aaf79792db367d4650503ad1e1105"
GRAPH = "backend/app/ai/graphs/copilot_graph.py"
PHASES = {"classify_intent": "route", "joint_facts": "erp", "run_erp_tools": "erp",
          "run_hybrid_rag": "search", "verify_evidence": "search",
          "render_joint": "render", "synthesize_answer": "render"}
SINGLES = {"knowledge": "FNSKU 和 MSKU 的区别是什么？", "erp": "SKU-A100 还有多少可用库存？"}


def test_frozen_question_contract():
    assert len(CASES) == len({c["question"] for c in CASES}) == 30
    assert {c["id"] for c in CASES} == {f"{k}{i:02d}" for k in "IAP" for i in range(1, 11)}
    assert not {c["question"] for c in CASES} & {c["question"] for c in DEV.values()}
    assert all(set(c["needs"]) <= RULES.keys() | {"eta"} for c in CASES)
    assert len(list(jobs())) == 73
    rows = [dict(group="holdout", rank=r, count=5, ms=r, backend="milvus", fallback=False,
                 invisible_hits=0) for r in (0, 1, 4, 5)]
    assert measure(rows)["holdout"] == dict(n=4, candidates=4, p95_ms=5, top1=1, hit4=2, hit5=3, mrr5=.3625)


def baseline(tmp_path, monkeypatch):
    """Load only the pinned graph. Do not check out files or replace the active agent registration."""
    path = tmp_path / "old_copilot.py"
    path.write_bytes(subprocess.check_output(["git", "show", BASE + ":" + GRAPH], cwd=ROOT))
    spec = importlib.util.spec_from_file_location("old_copilot", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # LangGraph resolves deferred TypedDict annotations.
    with monkeypatch.context() as m:
        m.setattr(registry, "agent_registry", registry.AgentRegistry())
        spec.loader.exec_module(module)
    return module


def snapshot(db):
    db.execute(delete(AdDailyFact).where(AdDailyFact.sku_id == "sku-a100"))
    for campaign, spend, sales in ADS.values():
        db.add(AdDailyFact(id="eval-" + campaign, store_id="store-amz-us", sku_id="sku-a100",
                           campaign_id=campaign, fact_date=END, spend=spend, attributed_sales=sales,
                           attribution_window="7d_click", currency="USD"))
    db.execute(delete(Tx).where(Tx.sku_id.in_(["sku-a100", "sku-a400"])))
    for market, sku, currency in [("us", "sku-a100", "USD"), ("uk", "sku-a400", "GBP")]:
        for i, revenue in enumerate(BOOKS[market]):
            day = END + timedelta(days=int(market == "uk") - i)
            for kind, amount in [("revenue", revenue), ("cogs", 0), ("platform_fee", 0)]:
                db.add(Tx(id=f"eval-{market}-{i}-{kind}", store_id="store-amz-" + market, sku_id=sku,
                          txn_date=day, txn_type=kind, amount=amount, currency=currency,
                          ref_type="fixture", ref_id=f"row-{i}"))
    db.commit()
    # Independent sales totals from the seed order lines. Do not read the inventory tool's response.
    valid = (SalesOrder.status.in_(["paid", "partially_shipped", "shipped", "delivered"])
             & SalesOrder.review_status.in_(["reviewed", "pending_verify"])
             & (SalesOrder.fulfillment_channel == "fba"))
    last = db.scalar(select(func.max(SalesOrder.order_date)).where(valid))
    daily = {"end": str(last)}
    for sku in STOCK:
        qty = db.scalar(select(func.sum(SalesOrderItem.ordered_qty)).join(SalesOrder).where(
            valid, SalesOrder.order_date.between(last - timedelta(days=6), last),
            SalesOrder.store_id == ("store-amz-uk" if "uk" in STOCK[sku] else "store-amz-us"),
            SalesOrderItem.unit_price > 0, SalesOrderItem.ordered_qty > 0,
            SalesOrderItem.sku_id == sku.lower()))
        daily[sku] = round(float(qty or 0) / 7, 2)
    return daily


def source_index(users):
    titles = {p.stem[3:]: p.stem[:2] for p in (ROOT / "docs/knowledge_drafts").glob("*.md")}
    sources = {}
    for doc in library.catalog().values():
        audience = [key for key, user in users.items() if library.visible(doc, user)]
        for chunk in library.load_chunks(doc, library.current(doc)):
            heading = re.sub(r"^\d+\.\s*", "", chunk.heading)
            sources[chunk.chunk_id] = dict(text=chunk.content, heading=chunk.heading, audience=audience,
                                           section=titles[doc["title"]] + "/" + heading)
    return sources


class Probe:
    """One serial run, scoped by monkeypatch. Times the actual nodes including the optional second search."""
    def __init__(self, monkeypatch, modules):
        self.violations = Counter()
        invoke = registry.tool_registry.invoke

        def tool(name, db, user, **params):
            self.calls.append(dict(name=name, **params))
            return invoke(name, db=db, user=user, **params)

        def local_model(*args, fallback_text, **kwargs):
            self.fallbacks += 1
            return fallback_text, "deterministic-fallback"

        def block(*args):
            self.violations["outbound"] += 1
            raise AssertionError("Unexpected network connection")

        probe = self

        class TimedGraph(StateGraph):
            def add_node(self, name, fn):
                def timed(state):
                    start = perf_counter()
                    try:
                        result = fn(state)
                        if name == "classify_intent":
                            probe.intent = result["intent"]
                            probe.plan = result.get("plan")
                        if name == "run_hybrid_rag":
                            probe.first = result["rag_result"]
                        return result
                    finally:
                        probe.ms[PHASES[name]] += (perf_counter() - start) * 1000
                return super().add_node(name, timed)

        monkeypatch.setattr(registry.tool_registry, "invoke", tool)
        monkeypatch.setattr(socket.socket, "connect", block)
        for module in modules.values():
            monkeypatch.setattr(module, "StateGraph", TimedGraph)
            monkeypatch.setattr(module, "invoke_qwen_text", local_model)

    def guard(self, conn, cursor, statement, parameters, context, many):
        if not statement.lstrip().upper().startswith("SELECT"):
            self.violations["non_select"] += 1
            raise AssertionError("Unexpected non-SELECT statement in read-only graph")

    def run(self, module, db, user, question):
        self.calls, self.ms = [], Counter()
        self.intent, self.plan, self.first, self.fallbacks = None, None, None, 0
        start = perf_counter()
        result = module.run_agent_10(db, user, {"question": question})
        self.ms["total"] = (perf_counter() - start) * 1000
        self.ms = {k: round(v, 3) for k, v in self.ms.items()}
        self.extra = int(any(t.node.startswith("supplement_") and t.status != "skipped" for t in result.graph_trace))
        return result


def retrieval_comparison(case, probe, user, result, sources):
    """Fixed plan, same role, same local index. Rewritten-only uses plan terms, not the expected labels."""
    needs = [n for n in case["needs"] if n != "eta"]
    rewrite = evidence.missing_query(probe.plan, {"hits": []}, "").strip()
    rewritten = current.search_library(rewrite, user, top_k=4)
    scores = {}
    for name, rag in (("original", probe.first), ("rewrite", rewritten)):
        rows, _ = evidence.select_clauses(probe.plan, rag)
        sections = {sources[h["chunk_id"]]["section"] for h in rag["hits"] if h["chunk_id"] in sources}
        scores[name] = dict(
            missing=[n for n in needs if not any(
                e["source_id"] in sources and sources[e["source_id"]]["section"] in RULES[n][0]
                and re.search(RULES[n][1], e["value"]) for e in rows)],
            absent=[n for n in needs if not sections.intersection(RULES[n][0])])
    scores["supplement"] = {"missing": result["missing"], "extra": probe.extra}
    return scores


def pcts(values):
    values = sorted(values)
    return [values[math.ceil(len(values) * p) - 1] for p in (.5, .95)] if values else None


def perf(probe, modules, db, users):
    # Pair every run, alternating which version goes first. Preheat each path separately.
    paths = {key: [dict(id=key, question=q, actor="u-buyer")] for key, q in SINGLES.items()}
    paths.update({key: [c for c in CASES if c["id"].startswith(key)] for key in "IAP"})
    raw, stats = {}, {}
    for path, cases in paths.items():
        raw[path] = {arm: [] for arm in modules}
        for i in range(-len(cases), 100):
            c = cases[i % len(cases)]
            for arm in ("AB" if i % 2 else "BA"):
                probe.run(modules[arm], db, users[c["actor"]], c["question"])
                if i >= 0:
                    raw[path][arm].append([c["id"], probe.intent, probe.extra, probe.fallbacks,
                                          *(probe.ms.get(k) for k in ("route", "erp", "search", "render", "total"))])
        stats[path] = {}
        for arm, rows in raw[path].items():
            stats[path][arm] = dict(n=len(rows), supplement=sum(r[2] for r in rows),
                                    fallback=sum(r[3] for r in rows), routes=dict(Counter(r[1] for r in rows)),
                                    **{key: pcts([r[i] for r in rows if r[i] is not None])
                                       for i, key in enumerate(("route", "erp", "search", "render", "total"), 4)})
        print(path, stats[path]["A"]["total"], stats[path]["B"]["total"], flush=True)
    return raw, stats


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8")


@pytest.mark.skipif(not os.getenv("COPILOT_EVAL_DIR"), reason="opt in with COPILOT_EVAL_DIR")
def test_paired_evaluation(client, tmp_path, monkeypatch):
    # Logistics fixtures have fixed ETAs, so freeze the decision date for both arms.
    from app.domains.procurement import service
    monkeypatch.setattr(service, "decision_day", lambda: END)
    out = Path(os.environ["COPILOT_EVAL_DIR"])
    out.mkdir(parents=True, exist_ok=True)
    assert settings.app_env == "test" and settings.rag_backend == "local"
    monkeypatch.setattr(settings, "copilot_joint_budget_seconds", 5.0)
    modules = {"A": baseline(tmp_path, monkeypatch), "B": current}
    rows, comparisons, first = [], {}, {}
    with SessionLocal() as db:
        daily = snapshot(db)
        users = {key: get_current_user(key, db) for key in {c["actor"] for c in CASES}}
        sources = source_index(users)
        with monkeypatch.context() as m:
            probe = Probe(m, modules)
            current._shared_graph.cache_clear()
            event.listen(engine, "before_cursor_execute", probe.guard)
            try:
                for arm, module in modules.items():
                    probe.run(module, db, users["u-buyer"], SINGLES["erp"])
                    first[arm] = probe.ms
                for i, case in enumerate(CASES):
                    user = users[case["actor"]]
                    for arm in ("AB" if i % 2 else "BA"):
                        result = probe.run(modules[arm], db, user, case["question"])
                        checks = score(case, result, probe.calls, daily, sources)
                        row = dict(id=case["id"], arm=arm, route=probe.intent, status=result.answer_status,
                                   calls=probe.calls, ms=probe.ms, supplement=probe.extra, fallback=probe.fallbacks,
                                   **checks)
                        rows.append(row)
                        if arm == "B" and probe.plan and probe.first:
                            comparisons[case["id"]] = retrieval_comparison(case, probe, user, checks, sources)
                save(out / "answers.json", rows)
                save(out / "retrieval.json", comparisons)
                raw, stats = perf(probe, modules, db, users)
            finally:
                current._shared_graph.cache_clear()
                event.remove(engine, "before_cursor_execute", probe.guard)
    columns = ["case", "route", "supplement", "offline_fallback", "route_ms", "erp_ms", "search_ms", "render_ms", "total_ms"]
    with (out / "timing.jsonl").open("w", encoding="utf8") as stream:
        for path, arms in raw.items():
            for arm, values in arms.items():
                for i, row in enumerate(values):
                    stream.write(json.dumps([path, arm, i, *row], ensure_ascii=False, separators=(",", ":")) + "\n")
    summary = {}
    for arm in modules:
        part = [row for row in rows if row["arm"] == arm]
        summary[arm] = dict(passed=sum(not r["errors"] for r in part),
                            by_topic={key: sum(not r["errors"] and r["id"][0] == key for r in part) for key in "IAP"},
                            errors=dict(Counter(error for r in part for error in r["errors"])),
                            supplement=sum(r["supplement"] for r in part), fallback=sum(r["fallback"] for r in part),
                            routes=dict(Counter(r["route"] for r in part)), latency_ms=pcts([r["ms"]["total"] for r in part]))
    gates = dict(quality=summary["B"]["passed"] >= 27, read_only=not probe.violations,
                 joint_p95=all(stats[k]["B"]["total"][1] <= 5000 for k in "IAP"),
                 single_p95=all(stats[k]["B"]["total"][1] <= 1.2 * stats[k]["A"]["total"][1] for k in SINGLES))
    files = [ROOT / GRAPH, DATA / "questions.jsonl", Path(__file__), Path(__file__).with_name("copilot_score.py"),
             *sorted((ROOT / "backend/app/ai/copilot").glob("*.py")), *sorted((ROOT / "docs/knowledge_drafts").glob("0[123]*.md"))]
    hashes = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_text("utf8").encode()).hexdigest() for p in files}
    save(out / "summary.json", dict(baseline=BASE, sha256=hashes, daily=daily, answers=summary, gates=gates,
                                   first_graph_ms=first, forbidden=probe.violations, remote_calls=0, remote_tokens=0,
                                   timing_columns=["path", "arm", "iteration", *columns], perf=stats))
    print(summary, gates)
    assert all(gates.values()), gates
