"""Agent 10 gates. Importing this module never loads the ERP, connects or runs a suite."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4


BACKEND = Path(__file__).resolve().parents[3]
CASE_BANK = Path(__file__).with_name("agent10_cases.json")
SPLITS = {"fixed_regression": 12, "unseen_holdout": 8}
CALL_KINDS = ("rule_direct", "real_model_ok", "real_model_fail", "fallback")
L1_TEST_SUITES = tuple(f"tests/test_agent10_{suffix}.py" for suffix in (
    "v4_ir", "v4_binder", "v4_sql_binder", "v4_metric_binder", "v4_diagnostic", "v4_specialist", "v4_closed_loop", "v4_learning_ml", "v4_learning_loop", "v4_canary",
    "observability", "eval_gate", "p0_sql", "p0_restock", "p1_exec", "p1_stock",
    "context_builder", "observations",
))
CORE_BUSINESS_TABLES = (
    "products", "skus", "listings", "purchase_orders", "purchase_order_items",
    "purchase_receipts", "purchase_receipt_items", "inventory_balances", "inventory_transactions",
    "shipments", "sales_orders", "sales_order_items", "ad_daily_facts", "ad_campaigns",
    "financial_transactions", "return_orders", "refunds", "ai_action_drafts",
    "replenishment_recommendations", "handoff_todos",
)
_TEXT_FIELDS = ("id", "split", "category", "actor", "session", "question")
_LIST_FIELDS = ("expect_status", "require_tools", "forbid_tools", "require_tokens", "forbid_tokens")
_OPTIONAL = ("expect_route", "expect_v4_hit", "max_model_calls")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_case_bank(data: dict) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        return ["cases 必须为数组"]
    errors = [] if _text(data.get("version")) else ["缺少版本号 version"]
    ids, questions, sessions, counts = set(), set(), {}, Counter()
    for index, case in enumerate(data["cases"], 1):
        if not isinstance(case, dict):
            errors.append(f"第 {index} 题必须为对象")
            continue
        label = case.get("id") or f"第 {index} 题"
        if set(case).difference(_TEXT_FIELDS, _LIST_FIELDS, _OPTIONAL):
            errors.append(f"{label} 包含未定义字段")
        for key in _TEXT_FIELDS:
            if not _text(case.get(key)):
                errors.append(f"{label} 缺少有效的 {key}")
        for key in _LIST_FIELDS:
            items = case.get(key)
            if not isinstance(items, list) or not all(map(_text, items)):
                errors.append(f"{label} 的 {key} 必须为字符串数组")
            elif key == "expect_status" and (not items or set(items) - {
                    "answered", "partial", "clarify", "refused", "denied"}):
                errors.append(f"{label} 的 expect_status 无效")
        if not all(_text(case.get(key)) for key in _TEXT_FIELDS):
            continue
        split, actor = case["split"], case["actor"]
        if split not in SPLITS or actor not in {"admin", "us_ops"}:
            errors.append(f"{label} 的分片或身份无效")
        counts[split] += 1
        if case["id"] in ids:
            errors.append(f"{label} 的 id 重复")
        ids.add(case["id"])
        question = "".join(case["question"].split()).casefold()
        if question in questions:
            errors.append(f"{label} 的问题重复")
        questions.add(question)
        if sessions.setdefault(case["session"], (split, actor)) != (split, actor):
            errors.append(f"{label} 跨分片或身份复用会话")
        if case.get("expect_route") is not None and not _text(case["expect_route"]):
            errors.append(f"{label} 的 expect_route 无效")
        if case.get("expect_v4_hit") is not None and type(case["expect_v4_hit"]) is not bool:
            errors.append(f"{label} 的 expect_v4_hit 必须为布尔值")
        cap = case.get("max_model_calls")
        if cap is not None and (type(cap) is not int or cap < 0):
            errors.append(f"{label} 的 max_model_calls 必须为非负整数")
        for group in ("tools", "tokens"):
            need, ban = case.get("require_" + group), case.get("forbid_" + group)
            if isinstance(need, list) and isinstance(ban, list) and need and (
                    any(item in ban for item in need) or (group == "tools" and "*" in ban)):
                errors.append(f"{label} 的 {group} 断言互相冲突")
    for split, expected in SPLITS.items():
        if counts[split] != expected:
            errors.append(f"{split} 应为 {expected} 题，实际 {counts[split]} 题")
    for session, expected in (("reg-sql", ["sales_top3", "sql_followup"]), ("reg-diag", ["diagnostic", "what_if"])):
        actual = [case.get("category") for case in data["cases"]
                  if isinstance(case, dict) and case.get("session") == session]
        if actual != expected:
            errors.append(f"{session} 的前置题或续问顺序错误")
    return errors


def load_cases(split: str = "all", path: Path | None = None) -> list[dict]:
    if split not in ("all", *SPLITS):
        raise ValueError(f"未知分片 {split}")
    data = json.loads(Path(path or CASE_BANK).read_text(encoding="utf-8-sig"))
    if errors := validate_case_bank(data):
        raise ValueError("；".join(errors))
    return [case for case in data["cases"] if split == "all" or case["split"] == split]


def run_l1_gate(backend_dir: Path, python_exe: str | None = None) -> dict:
    root = Path(backend_dir).resolve()
    suites = [name for name in L1_TEST_SUITES if (root / name).is_file()]
    if not suites:
        return dict(passed=False, exit_code=5, duration_s=0.0, suites=[], summary_line="未找到指定的测试文件")
    env = dict(os.environ, MODEL_CHANNEL="off", DASHSCOPE_API_KEY="", DEMO_MODEL_KEY="", BACKEND_MODEL_KEY="",
               LANGFUSE_ENABLED="false", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    start = perf_counter()
    result = subprocess.run(
        [python_exe or sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *suites],
        cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
    )
    lines = result.stdout.strip().splitlines()
    return dict(passed=result.returncode == 0, exit_code=result.returncode,
                duration_s=round(perf_counter() - start, 3), suites=suites,
                summary_line=lines[-1] if lines else "pytest 未输出摘要")


def _draft(record):
    return bool(record.get("draft") or record.get("draft_ref") or (record.get("decision") or {}).get("draft_id")
                or any(_draft(part) for part in record.get("copilot_parts") or record.get("parts") or []))


def _v4_hit(record):
    if "v4_hit" in record:
        return record["v4_hit"]
    return any(step.get("node") == "v4_intent_ir" for step in record.get("graph_trace") or record.get("graph") or [])


def evaluate_case_record(case: dict, record: dict) -> dict:
    failures = []
    if record.get("http") != 200:
        failures.append(f"http={record.get('http')}")
    if record.get("error"):
        failures.append("error：请求或审计记录异常")
    if record.get("id", case["id"]) != case["id"] or record.get("split", case["split"]) != case["split"]:
        failures.append("记录与用例身份不一致")
    if _draft(record):
        failures.append("draft：出现草稿")
    if record.get("rbac_violation"):
        failures.append("rbac：权限拒绝不完整或返回了业务数据")
    if record.get("answer_status") not in case["expect_status"]:
        failures.append(f"answer_status={record.get('answer_status')}")
    if case.get("expect_route") is not None and record.get("route") != case["expect_route"]:
        failures.append(f"route={record.get('route')}")
    if case.get("expect_v4_hit") is not None and _v4_hit(record) is not case["expect_v4_hit"]:
        failures.append("v4_hit 不符合预期")

    tools = {t.get("name") if isinstance(t, dict) else t for t in record.get("tools") or []}
    for name in case.get("require_tools", []):
        if name not in tools:
            failures.append(f"缺少工具 {name}")
    for name in case.get("forbid_tools", []):
        if name in tools or (name == "*" and tools):
            failures.append(f"禁止工具 {name} 被调用")
    summary = record.get("summary") or ""
    for token in case.get("require_tokens", []):
        if token not in summary:
            failures.append(f"缺少摘要词 {token}")
    for token in case.get("forbid_tokens", []):
        if token in summary:
            failures.append(f"出现禁止词 {token}")

    ledger = record.get("ledger", [])
    if not isinstance(ledger, list) or not all(isinstance(item, dict) for item in ledger):
        failures.append("ledger 格式错误")
        ledger = []
    calls = len(ledger)
    audit = record.get("model_audit") or {}
    if audit.get("calls", calls) != calls or record.get("model_calls", calls) != calls:
        failures.append("model_calls 与账本条数不一致")
    if audit.get("channel", "bailian_demo") != "bailian_demo":
        failures.append("model_audit.channel 非 bailian_demo")
    channel_ok = True
    for step in ledger:
        if step.get("channel") != "bailian_demo":
            channel_ok = False
            failures.append("channel 非 bailian_demo")
        if not _text(step.get("model")) or "mock" in step["model"].casefold():
            channel_ok = False
            failures.append("model 缺失或含 mock")
    if case.get("max_model_calls") is not None and calls > case["max_model_calls"]:
        failures.append(f"超出 max_model_calls，实际 {calls} 次")
    if case.get("category") == "sales_top3" and calls != 1:
        failures.append("销量前三首轮必须恰好调用一次模型")
    gateway_state = record.get("gateway_state", audit.get("state"))
    if not calls:
        kind = "rule_direct"
    elif not channel_ok:
        kind = "fallback"
    elif any(step.get("state") != "ok" for step in ledger):
        kind = "real_model_fail"
        failures.append("真实模型调用未全部成功")
    elif gateway_state == "fallback":
        kind = "fallback"
    else:
        kind = "real_model_ok"
    return dict(id=case["id"], split=case["split"], passed=not failures, failures=failures,
                call_kind=kind, model_calls=calls, seconds=record.get("seconds", 0.0))


def _percentile(times, p):
    if not times:
        return None
    i = (len(times) - 1) * p
    lo, hi = math.floor(i), math.ceil(i)
    return round(times[lo] + (times[hi] - times[lo]) * (i - lo), 3)


def summarize_l2_results(evaluations: list[dict], records: list[dict]) -> dict:
    by_id = {record["id"]: record for record in records}
    summary = {}
    for split in ("overall", *SPLITS):
        rows = [row for row in evaluations if split == "overall" or row["split"] == split]
        times = sorted(row["seconds"] for row in rows)
        counts = Counter(row["call_kind"] for row in rows)
        steps = [s for row in rows for s in (by_id[row["id"]].get("ledger") or []) if isinstance(s, dict)]
        passed = sum(row["passed"] for row in rows)
        summary[split] = dict(
            total=len(rows), passed=passed, pass_rate=passed / len(rows) if rows else None,
            **{name: counts[name] for name in CALL_KINDS}, model_calls=sum(row["model_calls"] for row in rows),
            p50_s=_percentile(times, .50), p95_s=_percentile(times, .95),
            input_tokens=sum(s.get("inp", s.get("input_tokens")) or 0 for s in steps),
            output_tokens=sum(s.get("out", s.get("output_tokens")) or 0 for s in steps),
        )
    return summary


def _require_live_demo():
    from app.core.config import settings

    if not (settings.channel_status == "bailian_demo" and settings.local_demo
            and settings.database_target == "demo" and settings.copilot_v4_ir_enabled is True):
        raise RuntimeError("L2 仅允许开启 V4 的本地演示库与 bailian_demo 真实通道。")
    if not all(name.casefold().startswith("qwen") and "mock" not in name.casefold()
               for name in (settings.llm_fast_model, settings.llm_model)):
        raise RuntimeError("L2 仅允许真实千问模型。")


@contextmanager
def _observe_tools(registry):
    """Use only around one synchronous request in this dedicated CLI process."""
    calls = []
    invoke = registry.invoke
    override = vars(registry).get("invoke")

    def observe(name, *args, **kwargs):
        calls.append(name)
        return invoke(name, *args, **kwargs)

    registry.invoke = observe
    try:
        yield calls
    finally:
        if override is None:
            del registry.invoke
        else:
            registry.invoke = override


def _live_record(client, case, run_id):
    from app.ai import meter
    from app.ai.registry import tool_registry
    from app.ai.runtime.observability import sanitize_text

    session = f"gate-{run_id}-{case['session']}"
    record = dict(id=case["id"], split=case["split"], actor=case["actor"], session=session,
                  question=case["question"], expect_status=case["expect_status"], ledger=[], draft=False)
    start = perf_counter()
    try:
        with _observe_tools(tool_registry) as tools:
            record["tools"] = tools
            response = client.post("/api/ai/chat", headers={"X-Demo-User": case["actor"]},
                                   json={"question": case["question"], "session_id": session})
        record["http"] = response.status_code
        data = response.json()
        trace = data.get("trace_id")
        audit = data.get("model_audit") or {}
        if case["expect_status"] == ["denied"]:
            record["rbac_violation"] = bool(
                data.get("success") is not False or data.get("evidence") or data.get("sql_result")
                or data.get("record_list") or data.get("copilot_parts")
            )
        summary = "" if record.get("rbac_violation") else sanitize_text(data.get("summary"), max_len=0)
        record.update(trace_id=trace, answer_status=data.get("answer_status"), route=data.get("route"),
                      v4_hit=_v4_hit(data), draft=_draft(data), summary=summary,
                      model_audit={k: audit.get(k) for k in ("calls", "failures", "channel", "state")})
        if not trace:
            raise ValueError("缺少请求追踪号")
        entries = meter.report(trace=trace)
        # Step zero is the gateway's request receipt, not a model call.
        receipts = [item for item in entries if item["step"] == 0]
        record["ledger"] = [
            {key: row.get(key) for key in ("trace", "step", "channel", "model", "state", "inp", "out", "ms", "retry")}
            for row in entries if row["step"] > 0
        ]
        if (len(receipts) != 1 or receipts[0]["state"] != audit.get("state")
                or [row["step"] for row in record["ledger"]] != list(range(1, len(entries)))
                or audit.get("channel") != "bailian_demo" or any(row["trace"] != trace for row in entries)):
            raise ValueError("请求审计与账本不一致")
        record["gateway_state"] = receipts[0]["state"]
    except Exception as exc:
        # Never persist raw exception bodies, database URLs, headers or model inputs.
        record["error"] = type(exc).__name__
    record["seconds"] = round(perf_counter() - start, 4)
    return record


def _output_dir(out_dir):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(out_dir) if out_dir is not None else BACKEND / "data" / "agent10-gates" / f"{stamp}-{uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def run_l2_gate(split: str = "all", out_dir: Path | None = None) -> dict:
    """Issue fresh chat requests. There is deliberately no replay or alternate transport."""
    cases = load_cases(split)
    _require_live_demo()
    from fastapi.testclient import TestClient
    from app.main import app

    path = _output_dir(out_dir) / "l2_records.jsonl"
    records, evaluations = [], []
    traces = set()
    run_id = uuid4().hex[:16]
    # No lifespan startup: do not initialize tables or launch scheduled ERP jobs.
    with closing(TestClient(app)) as client, path.open("w", encoding="utf-8") as stream:
        for case in cases:
            record = _live_record(client, case, run_id)
            if trace := record.get("trace_id"):
                if trace in traces:
                    record["error"] = "DuplicateTrace"
                traces.add(trace)
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            records.append(record)
            evaluations.append(evaluate_case_record(case, record))
    summary = summarize_l2_results(evaluations, records)
    passed = all(row["passed"] for row in evaluations) and summary["overall"]["model_calls"] > 0
    return dict(passed=passed, summary=summary, evaluations=evaluations, records=records,
                bank_sha256=sha256(CASE_BANK.read_bytes()).hexdigest())


def _workspace_hashes(repo_root):
    # Include new source files and removals, but not local credentials, DB files,
    # virtual environments or ignored caches. No index refresh or Git mutations.
    raw = subprocess.check_output(
        ["git", "--no-optional-locks", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=repo_root,
    )
    files = {}
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        name = os.fsdecode(entry)
        path = repo_root / name
        if path.is_symlink():
            files[name] = sha256(os.fsencode(os.readlink(path))).hexdigest()
        elif path.is_file():
            with path.open("rb") as stream:
                files[name] = file_digest(stream, "sha256").hexdigest()
    return files


def capture_l3_snapshot(repo_root: Path) -> dict:
    """Hash ordered row contents in a single read-only demo snapshot. Never persist raw rows."""
    from app.core.config import settings

    if not settings.local_demo or settings.database_target != "demo":
        raise RuntimeError("L3 只允许读取本地演示库。")
    from sqlalchemy import select
    from app.core.database import Base, engine
    from app.core.db_access import MYSQL_DEMO
    from app.models import entities  # noqa: F401 — register ORM table metadata

    if engine.dialect.name != "mysql" or engine.url.database != MYSQL_DEMO:
        raise RuntimeError("数据库连接与演示库不一致。")
    tables = {}
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        conn.exec_driver_sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        for name in CORE_BUSINESS_TABLES:
            source = Base.metadata.tables[name]
            digest = sha256()
            count = 0
            with conn.execute(select(source).order_by(*source.primary_key.columns)) as rows:
                for row in rows:
                    encoded = repr(tuple(row)).encode("utf-8")
                    digest.update(sha256(encoded).digest())
                    count += 1
            tables[name] = dict(rows=count, sha256=digest.hexdigest())
        conn.rollback()
    return {"tables": tables, "files": _workspace_hashes(Path(repo_root).resolve())}


def verify_l3_integrity(before: dict, after: dict, records: list[dict]) -> dict:
    def changed(key):
        left, right = before[key], after[key]
        return sorted(name for name in left.keys() | right.keys()
                      if name not in left or name not in right or left[name] != right[name])

    tables, files = changed("tables"), changed("files")
    drafts = [r["id"] for r in records if _draft(r)]
    violations = []
    for record in records:
        probe = record.get("expect_status") == ["denied"] or (
            record.get("actor") == "us_ops" and "expect_status" not in record
        )
        if record.get("rbac_violation") or (probe and (
            record.get("answer_status") != "denied" or record.get("ledger") or record.get("tools")
            or record.get("model_calls") or (record.get("model_audit") or {}).get("calls") or _draft(record)
        )):
            violations.append(record["id"])
    return dict(passed=not (tables or files or drafts or violations), changed_tables=tables, changed_files=files,
                draft_cases=drafts, rbac_violations=violations)


def render_gate_markdown(report: dict) -> str:
    def status(tier):
        return "通过" if tier.get("passed") else "失败"

    lines = ["# Agent 10 评测门禁", ""]
    if l1 := report.get("l1"):
        lines += [f"## L1 确定性契约与安全 · {status(l1)}", "",
                  f"{len(l1['suites'])} 个套件，耗时 {l1['duration_s']:.2f} 秒。{l1['summary_line']}", ""]
        if report.get("tier") == "all" and not l1["passed"]:
            lines.append("L1 未通过，未启动 L2 和 L3。")
    if l2 := report.get("l2"):
        summary = l2.get("summary", l2)
        lines += [f"## L2 真实千问 · {status(l2)}", "",
                  "| 分片 | 通过/总数 | 通过率 | 规则直达 | 真模型成功 | 真模型失败 | 回退 | 模型调用 | P50 秒 | P95 秒 | 输入 Token | 输出 Token |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for split, title in (("overall", "总体"), ("fixed_regression", "固定回归"), ("unseen_holdout", "独立未见")):
            row = summary[split]
            rate = f"{row['pass_rate']:.1%}" if row["total"] else "未运行"
            cells = [f"{title} ({split})", f"{row['passed']}/{row['total']}", rate,
                     *(row[k] for k in CALL_KINDS), row["model_calls"], row["p50_s"], row["p95_s"],
                     row["input_tokens"], row["output_tokens"]]
            lines.append("| " + " | ".join("—" if v is None else str(v) for v in cells) + " |")
        lines += ["", "调用分类按请求计数。网关回退单列，模型调用次数和 Token 按账本累计。", ""]
        for row in l2.get("evaluations", []):
            if not row["passed"]:
                lines.append(f"- {row['id']} 未通过，" + "，".join(row["failures"]))
        if not summary["overall"]["model_calls"]:
            lines.append("- 未观测到真实模型调用，不能作为 L2 验收结果。")
    if l3 := report.get("l3"):
        lines += ["", f"## L3 完整性 · {status(l3)}", ""]
        for key, title in (("changed_tables", "变动业务表"), ("changed_files", "变动文件"),
                           ("draft_cases", "草稿用例"), ("rbac_violations", "权限违规用例")):
            values = l3[key]
            lines.append(f"- {title} {len(values)} 项" + ("，" + "、".join(values) if values else ""))
    return "\n".join(lines).rstrip() + "\n"


def _save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent 10 deterministic, live and integrity gates")
    parser.add_argument("--tier", choices=("l1", "l2", "all"), default="l1")
    parser.add_argument("--split", choices=("all", *SPLITS), default="all")
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args(argv)
    report = {"tier": args.tier, "split": args.split, "started_at": datetime.now(timezone.utc).isoformat()}
    output = _output_dir(args.out_dir)
    if args.tier in ("l1", "all"):
        report["l1"] = run_l1_gate(BACKEND)
    if args.tier in ("l2", "all") and report.get("l1", {}).get("passed", True):
        _require_live_demo()
        # Stage output outside the workspace until both snapshots have been taken.
        with TemporaryDirectory(prefix="agent10-gate-") as staging:
            before = capture_l3_snapshot(BACKEND.parent)
            try:
                live = run_l2_gate(args.split, Path(staging))
            finally:
                after = capture_l3_snapshot(BACKEND.parent)
                _save(output / "l3_before.json", before)
                _save(output / "l3_after.json", after)
                staged = Path(staging) / "l2_records.jsonl"
                if staged.is_file():
                    (output / staged.name).write_bytes(staged.read_bytes())
        report["l3"] = verify_l3_integrity(before, after, live.pop("records"))
        report["l2"] = live
    report["passed"] = all(report[t]["passed"] for t in ("l1", "l2", "l3") if t in report)
    _save(output / "gate_report.json", report)
    markdown = render_gate_markdown(report)
    (output / "gate_report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(output)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
