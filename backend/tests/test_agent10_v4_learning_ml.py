"""Pure local tests. Run with --noconftest to isolate the global MySQL fixtures."""
from __future__ import annotations

import ast
import hashlib
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from app.ai.learning.classifier import LocalIntentClassifier, Prediction, encode_texts
from app.ai.learning.dataset import (
    TASK_KINDS, LearningSample, load_seed_samples, merge_and_dedupe_samples,
    normalized_question, split_by_mother_topic,
)
from app.ai.learning.shadow_router import observe_shadow, summarize_shadow_status
from app.ai.learning.trainer import evaluate_promotion_gate, train_offline_classifier

AI = Path(__file__).resolve().parents[1] / "app" / "ai"


def test_curated_seed_distinct_from_fixed_and_unseen():
    rows = load_seed_samples()
    assert len(rows) == len({r.id for r in rows}) == len({normalized_question(r.question) for r in rows}) == 66
    assert Counter(r.task_kind for r in rows) == {kind: 11 for kind in TASK_KINDS}
    assert all(r.source == "curated_seed" and not r.is_write_request for r in rows)
    for kind in TASK_KINDS:
        assert len({r.mother_topic_id for r in rows if r.task_kind == kind}) >= 5
    cases = json.loads((AI / "evals" / "agent10_cases.json").read_text(encoding="utf-8"))["cases"]
    assert len(cases) == 20
    assert {normalized_question(c["question"]) for c in cases}.isdisjoint(
        normalized_question(r.question) for r in rows
    )


def test_review_precedence_validation_and_redaction():
    seed = load_seed_samples()[:2]
    approved = dict(seed[0].model_dump(), source="human_reviewed", id="fb-1", question=" 查 美西仓Ａ２００库存？ ")
    rows = merge_and_dedupe_samples(seed, [
        approved, dict(approved, id="bad", task_kind="other"),
        dict(approved, id="write", is_write_request=True),
        dict(approved, id="new", question="查库存 abc@example.org 13800138000"),
    ])
    assert len(rows) == 3 and rows[0].id == "fb-1" and rows[0].source == "human_reviewed"
    assert "example" not in rows[-1].question and "13800138000" not in rows[-1].question
    for invalid in ({"extra": "secret"}, {"id": " "}, {"domains": ["unknown"]}, {"question": "？"}):
        with pytest.raises(ValidationError):
            LearningSample.model_validate({**approved, **invalid})


def test_group_isolation_and_reproducibility():
    rows = load_seed_samples()
    split = split_by_mother_topic(rows)
    assert split == split_by_mother_topic(rows[::-1])
    assert len(split.dataset_sha256) == 64
    assert split.dataset_sha256 != split_by_mother_topic(rows[:-1]).dataset_sha256
    train, val, holdout = split.train, split.val, split.holdout
    assert sorted(r.id for r in train + val + holdout) == sorted(r.id for r in rows)
    for part in (train, val, holdout):
        assert {r.task_kind for r in part} == set(TASK_KINDS)
    a, b, c = ({r.mother_topic_id for r in part} for part in (train, val, holdout))
    assert a.isdisjoint(b) and b.isdisjoint(c) and c.isdisjoint(a)
    assert any({rows[0].id, rows[1].id} <= {r.id for r in part} for part in (train, val, holdout))
    other = rows[2].model_copy(update={"mother_topic_id": rows[0].mother_topic_id, "task_kind": "chat"})
    mixed = split_by_mother_topic([rows[0], rows[1], other, *rows[3:]])
    assert sum(rows[0] in part and other in part for part in (mixed.train, mixed.val, mixed.holdout)) == 1


def _fit() -> LocalIntentClassifier:
    rows = split_by_mother_topic(load_seed_samples()).train
    X = encode_texts([r.question for r in rows])
    assert X.shape == (len(rows), 512)
    np.testing.assert_allclose(np.linalg.norm(X, axis=1), 1.0)
    y = [TASK_KINDS.index(r.task_kind) for r in rows]
    return LocalIntentClassifier(encoder="ngram").fit(X, y, labels=TASK_KINDS, seed=42)


def test_numpy_determinism_json_roundtrip_and_tampering(tmp_path):
    first, second = _fit(), _fit()
    np.testing.assert_array_equal(first.weights, second.weights)
    np.testing.assert_array_equal(first.bias, second.bias)
    path = tmp_path / "model.json"
    first.save_json(path)
    stored = LocalIntentClassifier.load_json(path)
    question = "英国站A400库存够不够，要不要加投？"
    pred = stored.predict_one(question)
    assert pred == first.predict_one(question)
    assert pred.scores == stored.predict_proba([question])[0]
    assert sum(pred.scores.values()) == pytest.approx(1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["weights"][0][0] += 1
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="artifact_sha256"):
        LocalIntentClassifier.load_json(path)
    # Even a recomputed checksum cannot make a malformed tensor valid.
    data.pop("artifact_sha256")
    data["bias"].pop()
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    data["artifact_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        LocalIntentClassifier.load_json(path)
    first.weights[0, 0] = np.inf
    with pytest.raises(ValueError):
        first.save_json(path)


def test_threshold_scans_validation_confidence_only():
    model = _fit()
    rows = split_by_mother_topic(load_seed_samples()).val
    X = model.encode([r.question for r in rows])
    preds = model.predict_encoded(X)
    y = [r.task_kind for r in rows]
    candidates = []
    for i in range(55, 96, 2):
        hits = [p.task_kind == label for p, label in zip(preds, y) if p.confidence >= i / 100]
        if hits and sum(hits) / len(hits) >= 0.95:
            candidates.append(i / 100)
    assert model.calibrate_threshold(X, y) == min(candidates, default=0.95)
    assert model.calibrate_threshold(X[:0], []) == 0.95


def test_promotion_veto_and_coverage_boundaries():
    def gate(high: int, *, method_error: bool = False, violations: int = 0) -> dict:
        truth = ["method_policy", "chat", "diagnostic"] * 5
        preds = [
            Prediction("fact_query" if i == 0 and method_error else kind,
                       0.8 if i < high else 0.79, {}, "ngram", "test")
            for i, kind in enumerate(truth)
        ]
        return evaluate_promotion_gate(
            holdout_preds=preds, holdout_truth=truth, threshold=0.8, rbac_or_write_violations=violations,
        )

    ready = gate(3)
    assert ready["gate_passed"] and ready["promotion_decision"] == "canary_ready"
    assert ready["high_conf_coverage"] == 0.2 and ready["high_conf_accuracy"] == 1.0
    assert ready["per_class"]["method_policy"]["support"] == 5
    assert gate(2)["promotion_decision"] == "shadow_only"
    assert gate(3, violations=1)["promotion_decision"] == "reject"
    veto = gate(3, method_error=True)
    assert not veto["gate_passed"] and veto["promotion_decision"] == "reject"
    assert veto["method_as_fact_count"] == 1 and veto["method_as_fact_rate"] == 0.2
    assert gate(0, method_error=True)["promotion_decision"] == "shadow_only"
    empty = evaluate_promotion_gate(holdout_preds=[], holdout_truth=[], threshold=0.8)
    assert empty["promotion_decision"] == "reject" and not empty["gate_passed"]


def test_train_artifacts(tmp_path):
    out = tmp_path / "candidate"
    report = train_offline_classifier(
        encoder="ngram", out_dir=out, learning_dir=tmp_path / "empty", model_version="intent-test",
    )
    assert report == json.loads((out / "training_report.json").read_text(encoding="utf-8"))
    model = LocalIntentClassifier.load_json(out / "model.json")
    assert model.model_version == "intent-test" and model.artifact_sha256 == report["artifact_sha256"]
    assert report["dataset_sha256"] == split_by_mother_topic(load_seed_samples()).dataset_sha256
    assert sum(report["split_counts"].values()) == report["sample_count"] == 66
    assert model.metrics_holdout == report["metrics_holdout"]
    assert model.metrics_val["count"] == report["split_counts"]["val"]
    assert model.metrics_holdout["count"] == report["split_counts"]["holdout"]
    assert model.promotion_decision in (out / "training_report.md").read_text(encoding="utf-8")


def test_shadow_off_observe_redact_and_aggregate(tmp_path):
    model = _fit()
    path = tmp_path / "model.json"
    model.confidence_threshold = 0.0
    model.save_json(path)
    logs = tmp_path / "logs"
    question = "客户 private@example.org 的手机号 13800138000，权限 admin"
    actual = model.predict_one(question).task_kind
    different = next(k for k in TASK_KINDS if k != actual)
    kwargs = {"model_path": str(path), "log_dir": logs}
    assert observe_shadow(question=question, actual_task_kind=actual, mode="off", **kwargs) is None
    assert not logs.exists()
    observed = observe_shadow(question=question, actual_task_kind=actual, mode="shadow", **kwargs)
    assert observed["agreed"] and observed["high_confidence"]
    for _ in range(11):
        observation = observe_shadow(
            question=question, actual_task_kind=different, mode="shadow", trace_id="abc@example.com",
            model_used="Bearer short", actual_domains=["stock", "admin"], **kwargs,
        )
        assert not observation["agreed"]
    log = logs / "shadow_observations.jsonl"
    raw = log.read_text(encoding="utf-8")
    assert len(raw.splitlines()) == 12
    for secret in ("example", "13800138000", "admin", "short"):
        assert secret not in raw
    with log.open("ab") as stream:
        stream.write(b'{"partial":\xff')
    status = summarize_shadow_status(mode="shadow", **kwargs)
    assert status["model_loaded"] and status["model_version"] == model.model_version
    assert status["shadow_total"] == status["high_conf_total"] == 12
    assert status["shadow_agreed"] == status["high_conf_agreed"] == 1
    assert status["shadow_agreement_rate"] == pytest.approx(1 / 12)
    assert len(status["recent_mismatches"]) == 10
    assert status["recent_mismatches"][0]["question"] == "[redacted]"


def test_observation_errors_do_not_escape(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{", encoding="utf-8")
    for candidate in (str(path), str(tmp_path / "missing.json"), ""):
        kwargs = {"model_path": candidate, "log_dir": tmp_path, "mode": "shadow"}
        assert observe_shadow(question="问好", actual_task_kind="chat", **kwargs) is None
        status = summarize_shadow_status(**kwargs)
        assert not status["model_loaded"] and status["shadow_agreement_rate"] is None
    assert not (tmp_path / "shadow_observations.jsonl").exists()


def test_learning_imports_are_acyclic():
    for path in (AI / "learning").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in node.names]
                if isinstance(node, ast.ImportFrom) and node.module:
                    names.append(node.module)
                for name in names:
                    assert {"orchestrator", "v4_router"}.isdisjoint(name.split(".")), path
