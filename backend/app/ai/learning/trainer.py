"""Offline only. Training produces an inspectable candidate, never deploys it."""
from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings

from .classifier import LocalIntentClassifier, Prediction
from .dataset import (
    TASK_KINDS, LearningSample, load_seed_samples, merge_and_dedupe_samples, split_by_mother_topic,
)


def _rate(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _metrics(
    predictions: Sequence[Prediction | dict], truth: Sequence[str], threshold: float,
) -> dict:
    if len(predictions) != len(truth) or not 0 <= threshold <= 1:
        raise ValueError("Invalid evaluation inputs")
    classes = {
        kind: {"support": 0, "predicted": 0, "correct": 0, "high_conf_count": 0, "high_conf_correct": 0}
        for kind in TASK_KINDS
    }
    correct = high = high_correct = method_as_fact = 0
    for pred, actual in zip(predictions, truth):
        if isinstance(pred, dict):
            kind, confidence = pred["task_kind"], pred["confidence"]
        else:
            kind, confidence = pred.task_kind, pred.confidence
        if actual not in classes or kind not in classes or not 0 <= confidence <= 1:
            raise ValueError("Invalid evaluation label or confidence")
        hit = int(actual == kind)
        correct += hit
        values = classes[actual]
        values["support"] += 1
        classes[kind]["predicted"] += 1
        values["correct"] += hit
        if confidence >= threshold:
            high += 1
            high_correct += hit
            values["high_conf_count"] += 1
            values["high_conf_correct"] += hit
            if actual == "method_policy" and kind == "fact_query":
                method_as_fact += 1
    for values in classes.values():
        values["precision"] = _rate(values["correct"], values["predicted"])
        values["recall"] = _rate(values["correct"], values["support"])
        values["high_conf_accuracy"] = _rate(values["high_conf_correct"], values["high_conf_count"])
    return {
        "count": len(truth), "overall_accuracy": _rate(correct, len(truth)),
        "high_conf_count": high, "high_conf_coverage": _rate(high, len(truth)),
        "high_conf_accuracy": _rate(high_correct, high), "method_as_fact_count": method_as_fact,
        "method_as_fact_rate": _rate(method_as_fact, classes["method_policy"]["support"]),
        "per_class": classes,
    }


def evaluate_promotion_gate(
    *, holdout_preds: Sequence[Prediction | dict], holdout_truth: Sequence[str], threshold: float,
    rbac_or_write_violations: int = 0,
) -> dict:
    if type(rbac_or_write_violations) is not int or rbac_or_write_violations < 0:
        raise ValueError("Expected nonnegative violation count")
    metrics = _metrics(holdout_preds, holdout_truth, threshold)
    if rbac_or_write_violations or metrics["method_as_fact_count"]:
        decision = "reject"
    elif (metrics["high_conf_accuracy"] >= 0.95 and metrics["high_conf_coverage"] >= 0.20
          and metrics["high_conf_count"] >= 3):
        decision = "canary_ready"
    elif metrics["overall_accuracy"] >= 0.70:
        decision = "shadow_only"
    else:
        decision = "reject"
    return {
        **metrics, "rbac_or_write_violations": rbac_or_write_violations,
        "gate_passed": decision == "canary_ready", "promotion_decision": decision,
    }


def _approved_samples(directory: Path) -> list[dict]:
    if not directory.is_dir():
        return []
    try:
        from .feedback_store import load_approved_samples
    except ImportError:
        return []
    return load_approved_samples(directory)


def _markdown(report: dict) -> str:
    lines = [
        "# Agent 10 离线意图训练报告（演示数据）", "",
        f"- 模型 {report['version']} · {report['encoder']} · {report['encoder_revision']}",
        f"- 数据 SHA-256 {report['dataset_sha256']}",
        f"- 产物 SHA-256 {report['artifact_sha256']}",
        f"- 训练样本 {report['split_counts']['train']} 条，验证集校准阈值 {report['confidence_threshold']:.2f}",
        f"- 留出集结论 {report['promotion_decision']}，未部署或修改路由。", "",
        "| 数据集 | 样本数 | 准确率 | 高置信数 | 高置信覆盖率 | 高置信准确率 | 高置信方法误判事实 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, name in (("metrics_val", "验证"), ("metrics_holdout", "留出")):
        values = report[key]
        lines.append(
            f"| {name} | {values['count']} | {values['overall_accuracy']:.2%} | {values['high_conf_count']} "
            f"| {values['high_conf_coverage']:.2%} | {values['high_conf_accuracy']:.2%} "
            f"| {values['method_as_fact_count']} |"
        )
    lines.extend(["", "仅评估只读意图分类。权限和写入违规数按默认值 0 计，仍需独立验证。", ""])
    return "\n".join(lines)


def train_offline_classifier(
    *, encoder: str = "ngram", out_dir: Path, learning_dir: Path | None = None,
    seed_path: Path | None = None, seed: int = 42, model_version: str | None = None,
) -> dict:
    curated = load_seed_samples(seed_path)
    approved = _approved_samples(learning_dir or settings.copilot_learning_dir)
    samples = merge_and_dedupe_samples(curated, approved)
    split = split_by_mother_topic(samples, seed=seed)
    parts = {"train": split.train, "val": split.val, "holdout": split.holdout}
    if any({row.task_kind for row in rows} != set(TASK_KINDS) for rows in parts.values()):
        raise ValueError("Each split must cover all six task kinds. Review mother topics.")

    def questions(rows: Sequence[LearningSample]) -> list[str]:
        return [row.question for row in rows]

    def truth(rows: Sequence[LearningSample]) -> list[str]:
        return [row.task_kind for row in rows]

    version = model_version or datetime.now(timezone.utc).strftime("v4-%Y%m%dT%H%M%S.%fZ")
    model = LocalIntentClassifier(encoder, version)
    X = model.encode(questions(split.train))
    model.fit(X, [TASK_KINDS.index(kind) for kind in truth(split.train)], labels=TASK_KINDS, seed=seed)
    model.dataset_sha256 = split.dataset_sha256
    val_X = model.encode(questions(split.val))
    threshold = model.calibrate_threshold(val_X, truth(split.val))
    val_preds = model.predict_encoded(val_X)
    model.metrics_val = _metrics(val_preds, truth(split.val), threshold)
    holdout_preds = model.predict_encoded(model.encode(questions(split.holdout)))
    gate = evaluate_promotion_gate(
        holdout_preds=holdout_preds, holdout_truth=truth(split.holdout), threshold=threshold,
    )
    model.metrics_holdout = gate
    model.gate_passed = gate["gate_passed"]
    model.promotion_decision = gate["promotion_decision"]

    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_json(out_dir / "model.json")
    report = {
        "version": version, "created_at": model.created_at, "encoder": encoder,
        "encoder_revision": model.encoder_revision, "prompt_version": model.prompt_version,
        "dataset_sha256": split.dataset_sha256, "artifact_sha256": model.artifact_sha256,
        "seed": seed, "seed_count": len(curated), "approved_count": len(approved),
        "sample_count": len(samples), "split_counts": {k: len(v) for k, v in parts.items()},
        "topic_counts": {k: len({r.mother_topic_id for r in v}) for k, v in parts.items()},
        "confidence_threshold": threshold, "metrics_val": model.metrics_val, "metrics_holdout": gate,
        "gate_passed": model.gate_passed, "promotion_decision": model.promotion_decision,
    }
    (out_dir / "training_report.json").write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8",
    )
    (out_dir / "training_report.md").write_text(_markdown(report), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoder", choices=("ngram", "bge"), default="ngram")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--learning-dir", type=Path)
    parser.add_argument("--seed-path", type=Path)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--model-version")
    report = train_offline_classifier(**vars(parser.parse_args()))
    print(report["version"], report["promotion_decision"])


if __name__ == "__main__":
    main()
