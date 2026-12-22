"""Validated, de-identified samples and deterministic group-stratified splits."""
from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.ai.runtime.observability import sanitize_text

TASK_KINDS = ("fact_query", "method_policy", "hypothetical_calc", "diagnostic", "followup", "chat")
DOMAINS = frozenset({
    "stock", "sales", "ads", "profit", "restock", "logistics", "returns", "todos",
    "policy", "brief", "supplier", "listing",
})
SEED_VERSION = "v4-learning-seed-1"
Identifier = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[\w.:-]+$")]


def normalized_question(question: str) -> str:
    normalized = unicodedata.normalize("NFKC", question).casefold()
    return re.sub(r"\s+", "", normalized).strip("?!。,，；;.")


class LearningSample(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    id: Identifier
    mother_topic_id: Identifier
    question: str = Field(min_length=1, max_length=2048)
    task_kind: Literal[*TASK_KINDS]
    domains: list[str] = Field(max_length=5)
    is_write_request: bool = False
    source: Identifier

    @field_validator("question")
    @classmethod
    def redact_question(cls, value: str) -> str:
        clean = sanitize_text(value, max_len=0)
        if not normalized_question(clean):
            raise ValueError("Empty question")
        return clean

    @field_validator("domains")
    @classmethod
    def validate_domains(cls, values: list[str]) -> list[str]:
        if not DOMAINS.issuperset(values):
            raise ValueError("Unsupported domain")
        return list(dict.fromkeys(values))


def load_seed_samples(path: Path | None = None) -> list[LearningSample]:
    path = path or Path(__file__).with_name("seed_samples.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["version"] != SEED_VERSION or not isinstance(data["samples"], list):
        raise ValueError("Invalid seed dataset")
    rows = [LearningSample.model_validate(row) for row in data["samples"]]
    if len({row.id for row in rows}) != len(rows):
        raise ValueError("Duplicate seed ID")
    return rows


def merge_and_dedupe_samples(
    seed: Sequence[LearningSample], approved: Sequence[dict],
) -> list[LearningSample]:
    merged: dict[str, LearningSample] = {}
    for records in (seed, approved):
        for record in records:
            try:
                row = LearningSample.model_validate(record)
            except ValidationError:
                continue
            if not row.is_write_request and row.task_kind in TASK_KINDS:
                merged[normalized_question(row.question)] = row
    return list(merged.values())


@dataclass(frozen=True)
class DatasetSplit:
    train: list[LearningSample]
    val: list[LearningSample]
    holdout: list[LearningSample]
    dataset_sha256: str


def split_by_mother_topic(
    samples: Sequence[LearningSample], *, train_ratio: float = 0.6, val_ratio: float = 0.2,
    seed: int = 42,
) -> DatasetSplit:
    if not (0 < train_ratio < 1 and 0 < val_ratio < 1 - train_ratio):
        raise ValueError("All three ratios must be positive")
    ratios = (train_ratio, val_ratio, 1 - (train_ratio + val_ratio))
    rows = sorted(samples, key=lambda row: (row.id, row.question, row.mother_topic_id))
    canonical = json.dumps(
        [row.model_dump() for row in rows], sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    groups: dict[str, list[LearningSample]] = defaultdict(list)
    for row in rows:
        groups[row.mother_topic_id].append(row)

    # Place large topics first. Randomize ties reproducibly, independent of input order.
    topics = sorted(groups)
    random.Random(seed).shuffle(topics)
    topics.sort(key=lambda name: -len(groups[name]))
    total = Counter(row.task_kind for row in rows)
    counts = [Counter() for _ in ratios]
    parts: list[list[LearningSample]] = [[], [], []]
    for topic in topics:
        group = groups[topic]
        distribution = Counter(row.task_kind for row in group)

        def deficit(index: int) -> float:
            # Maximize the drop in squared per-class error, including mixed-label topics.
            return sum(
                size * (total[kind] * ratios[index] - counts[index][kind])
                for kind, size in distribution.items()
            )

        target = max(range(3), key=lambda i: (deficit(i), len(rows) * ratios[i] - len(parts[i])))
        parts[target].extend(group)
        counts[target].update(distribution)

    train, val, holdout = ({r.mother_topic_id for r in part} for part in parts)
    assert train.isdisjoint(val) and train.isdisjoint(holdout) and val.isdisjoint(holdout)
    return DatasetSplit(*parts, dataset_sha256=digest)
